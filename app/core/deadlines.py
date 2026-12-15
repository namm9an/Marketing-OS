"""
Request-Level Wall-Clock Deadline Budgets (ContextVar-backed).
"""

import contextlib
import time
from contextvars import ContextVar
from typing import Iterator, Optional

from app.core.exceptions import RequestTimeoutError

_REQUEST_DEADLINE: ContextVar[Optional[float]] = ContextVar("assay_request_deadline", default=None)


@contextlib.contextmanager
def request_deadline(seconds: Optional[float]) -> Iterator[Optional[float]]:
    """Bind a monotonic wall-clock deadline for the current request or background job."""
    if seconds is None or seconds <= 0:
        yield None
        return
    deadline = time.monotonic() + float(seconds)
    token = _REQUEST_DEADLINE.set(deadline)
    try:
        yield deadline
    finally:
        _REQUEST_DEADLINE.reset(token)


def has_active_deadline() -> bool:
    return _REQUEST_DEADLINE.get() is not None


def remaining_budget(default: float = 30.0) -> float:
    """Return remaining seconds before the active deadline, or `default` if none is set."""
    deadline = _REQUEST_DEADLINE.get()
    if deadline is None:
        return default
    return max(0.0, deadline - time.monotonic())


def ensure_budget(min_seconds: float = 0.05, *, default: float = 30.0) -> float:
    """Return remaining seconds, or raise RequestTimeoutError (504) if the active deadline expired."""
    deadline = _REQUEST_DEADLINE.get()
    if deadline is None:
        return default
    rem = deadline - time.monotonic()
    if rem < min_seconds:
        raise RequestTimeoutError("Request deadline exceeded before upstream operation could complete.")
    return rem
