"""External framework MCP client adapters for Google ADK and Microsoft Agent Framework.

Provides real HTTP/SSE wire clients matching:
  - Google ADK `McpToolset` (`StreamableHTTPConnectionParams`)
  - Microsoft Agent Framework `MCPStreamableHTTPTool`

Plus explicit optional native SDK builders (`try_build_native_adk_toolset`,
`try_build_native_maf_tool`) that never fake SDK availability.
"""

from __future__ import annotations

import importlib
import json
from typing import Any, Dict, List, Optional, Tuple

import httpx

MCP_PROTOCOL_VERSION = "2025-03-26"
_GEMINI_UNSUPPORTED_KEYS = frozenset({
    "$defs",
    "$ref",
    "$schema",
    "additionalProperties",
    "allOf",
    "anyOf",
    "oneOf",
    "prefixItems",
    "title",
    "default",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "pattern",
    "const",
    "not",
    "if",
    "then",
    "else",
})
_GEMINI_ALLOWED_KEYS = frozenset({
    "type",
    "description",
    "properties",
    "required",
    "enum",
    "items",
    "nullable",
    "format",
    "minimum",
    "maximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
})


class McpRpcError(RuntimeError):
    """Structured error raised when an MCP server returns a JSON-RPC or HTTP error."""

    def __init__(
        self,
        code: int,
        message: str,
        *,
        data: Optional[Dict[str, Any]] = None,
        status_code: int = 200,
    ):
        super().__init__(f"MCP error {code}: {message}")
        self.code = code
        self.message = message
        self.data = data
        self.status_code = status_code


def _parse_sse_json_messages(text: str) -> List[Dict[str, Any]]:
    messages: List[Dict[str, Any]] = []
    event_name: Optional[str] = None
    data_lines: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if line == "":
            if data_lines:
                payload = "\n".join(data_lines)
                ev = event_name
                event_name = None
                data_lines.clear()
                if ev in (None, "", "message") and payload.strip():
                    messages.append(json.loads(payload))
            else:
                event_name = None
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            val = line[6:]
            event_name = val[1:] if val.startswith(" ") else val
        elif line.startswith("data:"):
            val = line[5:]
            data_lines.append(val[1:] if val.startswith(" ") else val)
    if data_lines and event_name in (None, "", "message"):
        tail = "\n".join(data_lines)
        if tail.strip():
            messages.append(json.loads(tail))
    return messages


def _decode_mcp_response(response: httpx.Response, *, expected_id: Optional[Any] = None) -> Any:
    ct = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if ct == "text/event-stream":
        try:
            events = _parse_sse_json_messages(response.text)
        except ValueError as exc:
            raise McpRpcError(
                -32700,
                f"Malformed SSE MCP response (HTTP {response.status_code})",
                status_code=response.status_code,
            ) from exc
        if not events:
            raise McpRpcError(-32700, "Empty SSE MCP response", status_code=response.status_code)
        if expected_id is not None:
            for ev in events:
                if isinstance(ev, dict) and ev.get("id") == expected_id and ("result" in ev or "error" in ev):
                    return ev
        for ev in reversed(events):
            if isinstance(ev, dict) and ("result" in ev or "error" in ev):
                return ev
        return events[-1]
    if not response.text.strip():
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise McpRpcError(
            -32700,
            f"Non-JSON MCP response (HTTP {response.status_code})",
            status_code=response.status_code,
        ) from exc


def _resolve_refs(node: Any, defs: Dict[str, Any], seen: frozenset[str]) -> Any:
    if isinstance(node, list):
        return [_resolve_refs(item, defs, seen) for item in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        name = ref[len("#/$defs/"):]
        if name in defs and name not in seen:
            merged = dict(_resolve_refs(defs[name], defs, seen | {name}))
            for key, val in node.items():
                if key != "$ref":
                    merged[key] = _resolve_refs(val, defs, seen)
            return merged
    return {key: _resolve_refs(val, defs, seen) for key, val in node.items() if key != "$defs"}


def _to_gemini_schema(node: Any) -> Dict[str, Any]:
    if not isinstance(node, dict):
        return {"type": "object"}
    out: Dict[str, Any] = {}
    if "anyOf" in node and isinstance(node["anyOf"], list):
        non_null = [b for b in node["anyOf"] if not (isinstance(b, dict) and b.get("type") == "null")]
        has_null = len(non_null) < len(node["anyOf"])
        if len(non_null) == 1:
            out.update(_to_gemini_schema(non_null[0]))
            if has_null:
                out["nullable"] = True
        else:
            out["type"] = "string"
            if has_null:
                out["nullable"] = True
    for key, val in node.items():
        if key in _GEMINI_UNSUPPORTED_KEYS or key not in _GEMINI_ALLOWED_KEYS:
            continue
        if key == "properties" and isinstance(val, dict):
            out["properties"] = {prop: _to_gemini_schema(sub) for prop, sub in val.items()}
        elif key == "items" and isinstance(val, dict):
            out["items"] = _to_gemini_schema(val)
        elif key == "required" and isinstance(val, list):
            out["required"] = [str(item) for item in val]
        else:
            out[key] = val
    if "type" not in out:
        if "properties" in out:
            out["type"] = "object"
        elif "items" in out:
            out["type"] = "array"
        else:
            out["type"] = "object"
    return out


def validate_gemini_schema_compatibility(schema: Dict[str, Any]) -> None:
    """Raise ValueError if a converted function schema contains Gemini/OpenAPI-incompatible keywords."""
    stack: List[Tuple[str, Any]] = [("$", schema)]
    while stack:
        path, node = stack.pop()
        if isinstance(node, dict):
            for key, val in node.items():
                if key in _GEMINI_UNSUPPORTED_KEYS:
                    raise ValueError(f"Unsupported Gemini/OpenAPI schema keyword '{key}' at {path}")
                if key == "properties" and isinstance(val, dict):
                    # Property names are user field names (e.g. "title"), not schema keywords.
                    for prop_name, prop_schema in val.items():
                        stack.append((f"{path}.properties.{prop_name}", prop_schema))
                else:
                    stack.append((f"{path}.{key}", val))
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                stack.append((f"{path}[{idx}]", item))


def mcp_tool_to_adk_declaration(tool: Dict[str, Any]) -> Dict[str, Any]:
    """Convert an MCP tool descriptor into a Gemini/ADK function declaration."""
    raw_schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
    defs = raw_schema.get("$defs") if isinstance(raw_schema.get("$defs"), dict) else {}
    inlined = _resolve_refs(raw_schema, defs, frozenset())
    parameters = _to_gemini_schema(inlined)
    if parameters.get("type") != "object":
        parameters = {"type": "object", "properties": {}}
    validate_gemini_schema_compatibility(parameters)
    return {
        "name": str(tool.get("name") or ""),
        "description": str(tool.get("description") or ""),
        "parameters": parameters,
    }


class _BaseMcpStreamableClient:
    """Shared Streamable HTTP JSON-RPC 2.0 wire transport over httpx.Client."""

    def __init__(
        self,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        accept: str = "application/json, text/event-stream",
        protocol_version: str = MCP_PROTOCOL_VERSION,
        timeout: float = 30.0,
        client: Optional[httpx.Client] = None,
    ):
        self.url = url
        self._base_headers = dict(headers or {})
        self.accept = accept
        self.protocol_version = protocol_version
        self._owns_client = client is None
        self._client = client if client is not None else httpx.Client(timeout=timeout)
        self.session_id: Optional[str] = None
        self.server_info: Dict[str, Any] = {}
        self.capabilities: Dict[str, Any] = {}
        self._initialized = False
        self._next_id = 1
        self.last_content_type: str = ""

    def _build_headers(self, *, include_protocol: bool = True) -> Dict[str, str]:
        hdrs = {
            **self._base_headers,
            "Content-Type": "application/json",
            "Accept": self.accept,
        }
        if include_protocol and self.protocol_version:
            hdrs["MCP-Protocol-Version"] = self.protocol_version
        if self.session_id:
            hdrs["Mcp-Session-Id"] = self.session_id
        return hdrs

    def _next_rpc_id(self) -> int:
        rid = self._next_id
        self._next_id += 1
        return rid

    def _post_rpc(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        is_notification: bool = False,
        include_protocol: bool = True,
    ) -> Any:
        body: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not is_notification:
            body["id"] = self._next_rpc_id()
        if params is not None:
            body["params"] = params
        response = self._client.post(
            self.url,
            content=json.dumps(body).encode("utf-8"),
            headers=self._build_headers(include_protocol=include_protocol),
        )
        self.last_content_type = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        sid = response.headers.get("Mcp-Session-Id") or response.headers.get("mcp-session-id")
        if sid and method == "initialize":
            self.session_id = sid
        if is_notification:
            if response.status_code not in (200, 202, 204):
                parsed = _decode_mcp_response(response, expected_id=body.get("id"))
                if isinstance(parsed, dict) and "error" in parsed:
                    err = parsed["error"]
                    raise McpRpcError(
                        int(err.get("code", -32000)),
                        str(err.get("message", "Notification failed")),
                        data=err.get("data"),
                        status_code=response.status_code,
                    )
                raise McpRpcError(
                    -32000,
                    f"Notification '{method}' rejected with HTTP {response.status_code}",
                    status_code=response.status_code,
                )
            return None

        parsed = _decode_mcp_response(response, expected_id=body.get("id"))
        if isinstance(parsed, dict) and "error" in parsed:
            err = parsed["error"]
            raise McpRpcError(
                int(err.get("code", -32000)),
                str(err.get("message", "MCP request failed")),
                data=err.get("data"),
                status_code=response.status_code,
            )
        if response.status_code >= 400:
            raise McpRpcError(
                -32000,
                f"HTTP {response.status_code} from MCP server",
                status_code=response.status_code,
            )
        if not isinstance(parsed, dict) or "result" not in parsed:
            raise McpRpcError(-32603, "Malformed JSON-RPC response from MCP server", status_code=response.status_code)
        return parsed["result"]

    def initialize(self, *, client_name: str, client_version: str = "1.0.0") -> Dict[str, Any]:
        result = self._post_rpc(
            "initialize",
            {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": client_name, "version": client_version},
            },
            include_protocol=False,
        )
        if isinstance(result, dict):
            negotiated = result.get("protocolVersion")
            if isinstance(negotiated, str) and negotiated:
                self.protocol_version = negotiated
            self.server_info = dict(result.get("serverInfo") or {})
            self.capabilities = dict(result.get("capabilities") or {})
        self._post_rpc("notifications/initialized", is_notification=True)
        self._initialized = True
        return result

    def ensure_initialized(self) -> None:
        if not self._initialized:
            self.initialize(client_name=self.__class__.__name__)

    def ping(self) -> Dict[str, Any]:
        self.ensure_initialized()
        return self._post_rpc("ping")

    def list_tools(self) -> List[Dict[str, Any]]:
        self.ensure_initialized()
        result = self._post_rpc("tools/list")
        return list(result.get("tools") or []) if isinstance(result, dict) else []

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        self.ensure_initialized()
        result = self._post_rpc("tools/call", {"name": name, "arguments": arguments or {}})
        return result if isinstance(result, dict) else {}

    def close(self) -> Optional[int]:
        status: Optional[int] = None
        try:
            if self.session_id:
                try:
                    resp = self._client.delete(self.url, headers=self._build_headers())
                    status = resp.status_code
                finally:
                    self.session_id = None
                    self._initialized = False
        finally:
            if self._owns_client:
                self._client.close()
        return status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class ADKMcpWireClient(_BaseMcpStreamableClient):
    """Wire-faithful Google ADK `McpToolset` (`StreamableHTTPConnectionParams`) client."""

    def initialize(self, *, client_name: str = "google-adk-wire-client", client_version: str = "1.0.0") -> Dict[str, Any]:
        return super().initialize(client_name=client_name, client_version=client_version)

    def get_function_declarations(self) -> List[Dict[str, Any]]:
        """Return Gemini/OpenAPI-compatible function declarations derived from MCP tools/list."""
        return [mcp_tool_to_adk_declaration(tool) for tool in self.list_tools()]


class MAFMcpStreamableClient(_BaseMcpStreamableClient):
    """Wire-faithful Microsoft Agent Framework `MCPStreamableHTTPTool` client."""

    def initialize(self, *, client_name: str = "maf-streamable-http-client", client_version: str = "1.0.0") -> Dict[str, Any]:
        return super().initialize(client_name=client_name, client_version=client_version)

    def list_resources(self) -> List[Dict[str, Any]]:
        self.ensure_initialized()
        result = self._post_rpc("resources/list")
        return list(result.get("resources") or []) if isinstance(result, dict) else []

    def read_resource(self, uri: str) -> Dict[str, Any]:
        self.ensure_initialized()
        result = self._post_rpc("resources/read", {"uri": uri})
        return result if isinstance(result, dict) else {}


def try_build_native_adk_toolset(
    url: str,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[bool, Any]:
    """Attempt to build a real Google ADK `McpToolset` without faking SDK availability."""
    try:
        mcp_mod = importlib.import_module("google.adk.tools.mcp_tool.mcp_toolset")
        toolset_cls = getattr(mcp_mod, "McpToolset", None) or getattr(mcp_mod, "MCPToolset", None)
        params_cls = getattr(mcp_mod, "StreamableHTTPConnectionParams", None)
        if params_cls is None:
            session_mod = importlib.import_module("google.adk.tools.mcp_tool.mcp_session_manager")
            params_cls = getattr(session_mod, "StreamableHTTPConnectionParams", None)
        if toolset_cls is None or params_cls is None:
            return False, "google-adk installed but McpToolset/StreamableHTTPConnectionParams symbols are unavailable"
        conn_params = params_cls(url=url, headers=dict(headers or {}))
        return True, toolset_cls(connection_params=conn_params)
    except (ImportError, ModuleNotFoundError) as exc:
        return False, f"google-adk SDK not installed: {exc}"
    except Exception as exc:
        return False, f"google-adk McpToolset initialization failed: {exc}"


def try_build_native_maf_tool(
    url: str,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[bool, Any]:
    """Attempt to build a real Microsoft Agent Framework `MCPStreamableHTTPTool` without faking SDK availability."""
    try:
        af_mod = importlib.import_module("agent_framework")
        tool_cls = getattr(af_mod, "MCPStreamableHTTPTool", None)
        if tool_cls is None:
            return False, "agent-framework installed but MCPStreamableHTTPTool symbol is unavailable"
        return True, tool_cls(name="assay_mcp", url=url, headers=dict(headers or {}))
    except (ImportError, ModuleNotFoundError) as exc:
        return False, f"agent-framework SDK not installed: {exc}"
    except Exception as exc:
        return False, f"agent-framework MCPStreamableHTTPTool initialization failed: {exc}"
