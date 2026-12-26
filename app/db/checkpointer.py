"""SQLite-backed LangGraph checkpointer (Phase 4, Item 063).

Zero external dependencies: persists checkpoints, channel blobs, and pending writes
in the existing WAL-mode SQLite database (`lg_checkpoints`, `lg_checkpoint_blobs`,
`lg_checkpoint_writes`) behind the standard `BaseCheckpointSaver` interface so
Phase 5 can swap directly to `PostgresSaver`.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import random
import threading
from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    WRITES_IDX_MAP,
    get_checkpoint_id,
    get_checkpoint_metadata,
    writes_sort_key,
)

from app.core.config import settings
from app.db.backend import is_postgres, normalize_pg_url
from app.db.database import get_connection, init_db, retry_on_locked, safe_rollback


def scoped_thread_id(tenant_id: str, thread_id: str) -> str:
    """Tenant-namespace checkpoint thread IDs to eliminate cross-tenant collisions."""
    clean_tenant = (tenant_id or "default").strip() or "default"
    clean_thread = (thread_id or "").strip()
    if not clean_thread:
        raise ValueError("thread_id must be non-empty")
    return f"{clean_tenant}:{clean_thread}"


def checkpoint_exists(tenant_id: str, thread_id: str) -> bool:
    """Return True if a checkpoint exists for `(tenant_id, thread_id)` on active backend."""
    if not (thread_id or "").strip():
        return False
    init_db()
    key = scoped_thread_id(tenant_id, thread_id)
    if is_postgres():
        saver = get_active_checkpointer()
        return saver.get_tuple({"configurable": {"thread_id": key}}) is not None
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT 1 FROM lg_checkpoints WHERE thread_id = ? LIMIT 1",
            (key,),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


class SqliteSaver(BaseCheckpointSaver[str]):
    """Durable SQLite checkpointer supporting LangGraph `interrupt()` and `Command(resume=...)`."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._scope_lock = threading.RLock()
        self._scoped: dict[str, list[Any]] = {}

    @contextlib.contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[Any]:
        path_key = os.path.abspath(str(settings.DB_PATH))
        with self._scope_lock:
            entry = self._scoped.get(path_key)
            if entry is not None:
                yield entry[0]
                return
        conn = get_connection(isolation_level=None if write else "")
        try:
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def _batch_scope(self) -> Iterator[None]:
        if is_postgres():
            yield
            return
        init_db()
        path_key = os.path.abspath(str(settings.DB_PATH))
        with self._scope_lock:
            entry = self._scoped.get(path_key)
            if entry is not None:
                entry[1] += 1
            else:
                conn = get_connection(isolation_level=None, check_same_thread=False)
                self._scoped[path_key] = [conn, 1]
        try:
            yield
        finally:
            conn_to_close = None
            with self._scope_lock:
                entry = self._scoped.get(path_key)
                if entry is not None:
                    entry[1] -= 1
                    if entry[1] <= 0:
                        self._scoped.pop(path_key, None)
                        conn_to_close = entry[0]
            if conn_to_close is not None:
                try:
                    safe_rollback(conn_to_close)
                finally:
                    conn_to_close.close()

    def _close_scoped(self) -> None:
        with self._scope_lock:
            conns = [entry[0] for entry in self._scoped.values()]
            self._scoped.clear()
        for conn in conns:
            try:
                safe_rollback(conn)
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    def _load_blobs(
        self,
        conn,
        thread_id: str,
        checkpoint_ns: str,
        versions: ChannelVersions,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for channel, version in versions.items():
            row = conn.execute(
                "SELECT type, value FROM lg_checkpoint_blobs "
                "WHERE thread_id = ? AND checkpoint_ns = ? AND channel = ? AND version = ?",
                (thread_id, checkpoint_ns, channel, str(version)),
            ).fetchone()
            if row is None or row["type"] == "empty":
                continue
            blob = bytes(row["value"]) if row["value"] is not None else b""
            result[channel] = self.serde.loads_typed((row["type"], blob))
        return result

    def _ordered_writes(
        self,
        conn,
        thread_id: str,
        checkpoint_ns: str,
        checkpoint_id: str,
    ) -> list[tuple[str, str, Any]]:
        rows = conn.execute(
            "SELECT task_id, idx, channel, type, value, task_path "
            "FROM lg_checkpoint_writes "
            "WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?",
            (thread_id, checkpoint_ns, checkpoint_id),
        ).fetchall()
        ordered = sorted(
            rows,
            key=lambda r: writes_sort_key(r["task_path"] or "", r["task_id"], int(r["idx"])),
        )
        return [
            (
                r["task_id"],
                r["channel"],
                self.serde.loads_typed((r["type"], bytes(r["value"]) if r["value"] is not None else b"")),
            )
            for r in ordered
        ]

    def _load_metadata(self, raw_meta: Any) -> CheckpointMetadata:
        if isinstance(raw_meta, bytes):
            meta_type, meta_payload = raw_meta.split(b"\x00", 1) if b"\x00" in raw_meta[:24] else (b"json", raw_meta)
            return self.serde.loads_typed((meta_type.decode("ascii"), meta_payload))
        return {}

    def _dump_metadata(self, config: RunnableConfig, metadata: CheckpointMetadata) -> bytes:
        meta_type, meta_bytes = self.serde.dumps_typed(get_checkpoint_metadata(config, metadata))
        return meta_type.encode("ascii") + b"\x00" + meta_bytes

    def get_tuple(self, config: RunnableConfig) -> Optional[CheckpointTuple]:
        init_db()
        thread_id = config["configurable"]["thread_id"]
        checkpoint_ns = config["configurable"].get("checkpoint_ns", "")
        checkpoint_id = get_checkpoint_id(config)
        with self._connection(write=False) as conn:
            if checkpoint_id:
                row = conn.execute(
                    "SELECT checkpoint_id, parent_checkpoint_id, type, checkpoint, metadata "
                    "FROM lg_checkpoints WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?",
                    (thread_id, checkpoint_ns, checkpoint_id),
                ).fetchone()
                out_config = config
            else:
                row = conn.execute(
                    "SELECT checkpoint_id, parent_checkpoint_id, type, checkpoint, metadata "
                    "FROM lg_checkpoints WHERE thread_id = ? AND checkpoint_ns = ? "
                    "ORDER BY checkpoint_id DESC LIMIT 1",
                    (thread_id, checkpoint_ns),
                ).fetchone()
                out_config = (
                    {
                        "configurable": {
                            "thread_id": thread_id,
                            "checkpoint_ns": checkpoint_ns,
                            "checkpoint_id": row["checkpoint_id"],
                        }
                    }
                    if row is not None
                    else config
                )
            if row is None:
                return None
            cp_id = row["checkpoint_id"]
            parent_id = row["parent_checkpoint_id"]
            cp_data: Checkpoint = self.serde.loads_typed((row["type"], bytes(row["checkpoint"])))
            metadata = self._load_metadata(bytes(row["metadata"]) if row["metadata"] is not None else b"")
            return CheckpointTuple(
                config=out_config,
                checkpoint={
                    **cp_data,
                    "channel_values": self._load_blobs(conn, thread_id, checkpoint_ns, cp_data["channel_versions"]),
                },
                metadata=metadata,
                pending_writes=self._ordered_writes(conn, thread_id, checkpoint_ns, cp_id),
                parent_config=(
                    {
                        "configurable": {
                            "thread_id": thread_id,
                            "checkpoint_ns": checkpoint_ns,
                            "checkpoint_id": parent_id,
                        }
                    }
                    if parent_id
                    else None
                ),
            )

    def list(
        self,
        config: Optional[RunnableConfig],
        *,
        filter: Optional[dict[str, Any]] = None,
        before: Optional[RunnableConfig] = None,
        limit: Optional[int] = None,
    ) -> Iterator[CheckpointTuple]:
        init_db()
        clauses: list[str] = []
        params: list[Any] = []
        if config:
            clauses.append("thread_id = ?")
            params.append(config["configurable"]["thread_id"])
            if "checkpoint_ns" in config["configurable"]:
                clauses.append("checkpoint_ns = ?")
                params.append(config["configurable"]["checkpoint_ns"])
            cp_id = get_checkpoint_id(config)
            if cp_id:
                clauses.append("checkpoint_id = ?")
                params.append(cp_id)
        if before and (before_id := get_checkpoint_id(before)):
            clauses.append("checkpoint_id < ?")
            params.append(before_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = get_connection()
        try:
            rows = conn.execute(
                f"SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, type, checkpoint, metadata "
                f"FROM lg_checkpoints {where} ORDER BY checkpoint_id DESC",
                params,
            ).fetchall()
            emitted = 0
            for row in rows:
                metadata = self._load_metadata(bytes(row["metadata"]) if row["metadata"] is not None else b"")
                if filter and not all(v == metadata.get(k) for k, v in filter.items()):
                    continue
                if limit is not None and emitted >= limit:
                    break
                emitted += 1
                tid = row["thread_id"]
                cns = row["checkpoint_ns"]
                cid = row["checkpoint_id"]
                pid = row["parent_checkpoint_id"]
                cp_data: Checkpoint = self.serde.loads_typed((row["type"], bytes(row["checkpoint"])))
                yield CheckpointTuple(
                    config={"configurable": {"thread_id": tid, "checkpoint_ns": cns, "checkpoint_id": cid}},
                    checkpoint={
                        **cp_data,
                        "channel_values": self._load_blobs(conn, tid, cns, cp_data["channel_versions"]),
                    },
                    metadata=metadata,
                    pending_writes=self._ordered_writes(conn, tid, cns, cid),
                    parent_config=(
                        {"configurable": {"thread_id": tid, "checkpoint_ns": cns, "checkpoint_id": pid}}
                        if pid
                        else None
                    ),
                )
        finally:
            conn.close()

    @retry_on_locked()
    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        init_db()
        c = checkpoint.copy()
        thread_id = config["configurable"]["thread_id"]
        checkpoint_ns = config["configurable"].get("checkpoint_ns", "")
        parent_id = config["configurable"].get("checkpoint_id")
        values: dict[str, Any] = c.pop("channel_values", {})  # type: ignore[misc]
        cp_type, cp_bytes = self.serde.dumps_typed(c)
        meta_blob = self._dump_metadata(config, metadata)

        with self._connection(write=True) as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                for channel, version in new_versions.items():
                    if channel in values:
                        val_type, val_bytes = self.serde.dumps_typed(values[channel])
                    else:
                        val_type, val_bytes = "empty", b""
                    conn.execute(
                        "INSERT OR REPLACE INTO lg_checkpoint_blobs "
                        "(thread_id, checkpoint_ns, channel, version, type, value) VALUES (?, ?, ?, ?, ?, ?)",
                        (thread_id, checkpoint_ns, channel, str(version), val_type, val_bytes),
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO lg_checkpoints "
                    "(thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, type, checkpoint, metadata) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (thread_id, checkpoint_ns, checkpoint["id"], parent_id, cp_type, cp_bytes, meta_blob),
                )
                conn.execute("COMMIT")
            except Exception:
                safe_rollback(conn)
                raise
        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint["id"],
            }
        }

    @retry_on_locked()
    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        init_db()
        thread_id = config["configurable"]["thread_id"]
        checkpoint_ns = config["configurable"].get("checkpoint_ns", "")
        checkpoint_id = config["configurable"]["checkpoint_id"]
        with self._connection(write=True) as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                for idx, (channel, value) in enumerate(writes):
                    write_idx = WRITES_IDX_MAP.get(channel, idx)
                    val_type, val_bytes = self.serde.dumps_typed(value)
                    verb = "INSERT OR IGNORE" if write_idx >= 0 else "INSERT OR REPLACE"
                    conn.execute(
                        f"{verb} INTO lg_checkpoint_writes "
                        "(thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, value, task_path) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (thread_id, checkpoint_ns, checkpoint_id, task_id, write_idx, channel, val_type, val_bytes, task_path or ""),
                    )
                conn.execute("COMMIT")
            except Exception:
                safe_rollback(conn)
                raise

    @retry_on_locked()
    def delete_thread(self, thread_id: str) -> None:
        init_db()
        with self._connection(write=True) as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM lg_checkpoints WHERE thread_id = ?", (thread_id,))
                conn.execute("DELETE FROM lg_checkpoint_blobs WHERE thread_id = ?", (thread_id,))
                conn.execute("DELETE FROM lg_checkpoint_writes WHERE thread_id = ?", (thread_id,))
                conn.execute("COMMIT")
            except Exception:
                safe_rollback(conn)
                raise

    async def aget_tuple(self, config: RunnableConfig) -> Optional[CheckpointTuple]:
        return self.get_tuple(config)

    async def alist(
        self,
        config: Optional[RunnableConfig],
        *,
        filter: Optional[dict[str, Any]] = None,
        before: Optional[RunnableConfig] = None,
        limit: Optional[int] = None,
    ) -> AsyncIterator[CheckpointTuple]:
        for item in self.list(config, filter=filter, before=before, limit=limit):
            yield item

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return self.put(config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        return self.put_writes(config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        return self.delete_thread(thread_id)

    def get_next_version(self, current: Optional[str], channel: None) -> str:
        if current is None:
            current_v = 0
        elif isinstance(current, int):
            current_v = current
        else:
            current_v = int(str(current).split(".")[0])
        next_v = current_v + 1
        next_h = random.random()
        return f"{next_v:032}.{next_h:016}"


_SQLITE_SAVER = SqliteSaver()
_PG_LOCK = threading.RLock()
_PG_SAVER: Optional[BaseCheckpointSaver] = None
_PG_POOL: Any = None
_PG_URL: Optional[str] = None


def _get_postgres_saver(*, run_setup: bool = False) -> BaseCheckpointSaver:
    global _PG_SAVER, _PG_POOL, _PG_URL
    from app.core.config import settings
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool
    from langgraph.checkpoint.postgres import PostgresSaver

    target_url = normalize_pg_url(settings.DATABASE_URL)
    with _PG_LOCK:
        if _PG_SAVER is not None and _PG_URL == target_url and not getattr(_PG_POOL, "closed", False):
            if run_setup:
                _PG_SAVER.setup()  # type: ignore[attr-defined]
            return _PG_SAVER
        if _PG_POOL is not None:
            try:
                _PG_POOL.close()
            except Exception:
                pass
        pool = ConnectionPool(
            conninfo=target_url,
            min_size=1,
            max_size=max(2, int(settings.PG_POOL_MAX)),
            kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
            open=True,
            timeout=10.0,
        )
        saver = PostgresSaver(pool)
        if run_setup:
            saver.setup()
        _PG_POOL = pool
        _PG_SAVER = saver
        _PG_URL = target_url
        return saver


def get_active_checkpointer() -> BaseCheckpointSaver:
    """Return the concrete active saver (PostgresSaver when DATABASE_URL is Postgres, else SqliteSaver)."""
    if is_postgres():
        return _get_postgres_saver(run_setup=False)
    return _SQLITE_SAVER


def ensure_checkpointer_setup() -> None:
    """Initialize PostgresSaver checkpoint tables when running on PostgreSQL."""
    if is_postgres():
        _get_postgres_saver(run_setup=True)


def reset_checkpointer_state() -> None:
    """Close and reset cached PostgresSaver connection pool and scoped SQLite handles."""
    global _PG_SAVER, _PG_POOL, _PG_URL
    _SQLITE_SAVER._close_scoped()
    with _PG_LOCK:
        pool = _PG_POOL
        _PG_SAVER = None
        _PG_POOL = None
        _PG_URL = None
    if pool is not None:
        try:
            pool.close()
        except Exception:
            pass


def sqlite_checkpoint_scope():
    """Reuse a single serialized SQLite connection across one graph invocation, closing deterministically."""
    return _SQLITE_SAVER._batch_scope()


class DynamicCheckpointer(BaseCheckpointSaver[str]):
    """Proxy checkpointer routing dynamically to PostgresSaver or SqliteSaver."""

    def get_tuple(self, config: RunnableConfig) -> Optional[CheckpointTuple]:
        return get_active_checkpointer().get_tuple(config)

    def list(
        self,
        config: Optional[RunnableConfig],
        *,
        filter: Optional[dict[str, Any]] = None,
        before: Optional[RunnableConfig] = None,
        limit: Optional[int] = None,
    ) -> Iterator[CheckpointTuple]:
        return get_active_checkpointer().list(config, filter=filter, before=before, limit=limit)

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return get_active_checkpointer().put(config, checkpoint, metadata, new_versions)

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        return get_active_checkpointer().put_writes(config, writes, task_id, task_path)

    def delete_thread(self, thread_id: str) -> None:
        return get_active_checkpointer().delete_thread(thread_id)

    async def aget_tuple(self, config: RunnableConfig) -> Optional[CheckpointTuple]:
        return self.get_tuple(config)

    async def alist(
        self,
        config: Optional[RunnableConfig],
        *,
        filter: Optional[dict[str, Any]] = None,
        before: Optional[RunnableConfig] = None,
        limit: Optional[int] = None,
    ) -> AsyncIterator[CheckpointTuple]:
        for item in self.list(config, filter=filter, before=before, limit=limit):
            yield item

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return self.put(config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        return self.put_writes(config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        return self.delete_thread(thread_id)

    def get_next_version(self, current: Optional[str], channel: None) -> str:
        return get_active_checkpointer().get_next_version(current, channel)


_CHECKPOINTER = DynamicCheckpointer()
atexit.register(reset_checkpointer_state)


def get_checkpointer() -> BaseCheckpointSaver:
    """Return the process-wide dynamic checkpointer proxy."""
    return _CHECKPOINTER
