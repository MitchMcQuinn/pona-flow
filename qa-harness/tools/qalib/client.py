"""HTTP client for a local Pona Flow instance: sessions, spaces, agent keys, runs, MCP."""

from __future__ import annotations

import json
import time
from typing import Any, Callable

import httpx

from . import config

SESSION_COOKIE = "pona_session"
AGENT_KEY_HEADER = "X-Pona-Flow-Key"
MCP_ACCEPT = "application/json, text/event-stream"

TERMINAL_STATUSES = ("inactive", "error", "cancelled")


class ApiError(Exception):
    """A request the caller expected to succeed did not."""

    def __init__(self, method: str, path: str, status: int, body: str):
        self.method = method
        self.path = path
        self.status = status
        self.body = body
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:600]}")


def _short(value: Any, limit: int = 300) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"


class PonaClient:
    """One identity talking to the API: anonymous, a signed-in human, or an agent key.

    Every request is appended to ``trace`` as a one-line step (method, path, body
    summary, status). A scenario's trace becomes the repro steps of any defect it files.
    """

    def __init__(
        self,
        base_url: str | None = None,
        trace: list[str] | None = None,
        label: str = "anonymous",
        timeout: float = 60.0,
    ) -> None:
        self.base_url = (base_url or config.API_BASE).rstrip("/")
        config.assert_local(self.base_url, "the Pona Flow API")
        self.trace: list[str] = trace if trace is not None else []
        self.label = label
        self.http = httpx.Client(base_url=self.base_url, timeout=timeout)
        self.session_token: str = ""
        self.agent_key: str = ""
        self.me: dict[str, Any] = {}

    # -- identities -------------------------------------------------------

    def close(self) -> None:
        self.http.close()

    def clone(self, label: str | None = None) -> "PonaClient":
        """A second connection with the same identity (for worker threads)."""
        other = PonaClient(self.base_url, trace=self.trace, label=label or self.label)
        other.session_token = self.session_token
        other.agent_key = self.agent_key
        other.me = dict(self.me)
        if self.session_token:
            other.http.headers["Authorization"] = f"Bearer {self.session_token}"
        if self.agent_key:
            other.http.headers[AGENT_KEY_HEADER] = self.agent_key
        return other

    def anonymous(self) -> "PonaClient":
        return PonaClient(self.base_url, trace=self.trace, label="anonymous")

    def as_agent(self, token: str, label: str = "agent") -> "PonaClient":
        other = PonaClient(self.base_url, trace=self.trace, label=label)
        other.agent_key = token
        other.http.headers[AGENT_KEY_HEADER] = token
        return other

    def _adopt_session(self, response: httpx.Response) -> None:
        token = response.cookies.get(SESSION_COOKIE) or self.http.cookies.get(SESSION_COOKIE) or ""
        if token:
            self.session_token = token
            # Bearer instead of the cookie: cookie-authenticated writes are subject to the
            # browser same-origin check, a scripted client is not a browser.
            self.http.cookies.clear()
            self.http.headers["Authorization"] = f"Bearer {token}"
        try:
            self.me = response.json()
        except ValueError:
            self.me = {}

    # -- transport --------------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        content: bytes | str | None = None,
        note: str = "",
        timeout: float | None = None,
    ) -> httpx.Response:
        kwargs: dict[str, Any] = {"params": params, "headers": headers}
        if content is not None:
            kwargs["content"] = content
        elif json_body is not None:
            kwargs["json"] = json_body
        if timeout is not None:
            kwargs["timeout"] = timeout
        started = time.monotonic()
        try:
            response = self.http.request(method, path, **kwargs)
        except httpx.HTTPError as err:
            self.trace.append(f"[{self.label}] {method} {path} -> transport error: {err!r}")
            raise
        elapsed_ms = int((time.monotonic() - started) * 1000)
        parts = [f"[{self.label}] {method} {path}"]
        if params:
            parts.append(f"query={_short(params, 200)}")
        if content is not None:
            raw = content if isinstance(content, str) else content.decode("utf-8", "replace")
            parts.append(f"raw-body={_short(raw, 300)}")
        elif json_body is not None:
            parts.append(f"body={_short(json_body, 300)}")
        parts.append(f"-> {response.status_code} in {elapsed_ms} ms")
        if response.status_code >= 400:
            parts.append(f"response={_short(response.text, 300)}")
        if note:
            parts.append(f"({note})")
        self.trace.append(" ".join(parts))
        return response

    def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, json_body: Any = None, **kwargs: Any) -> httpx.Response:
        return self.request("POST", path, json_body=json_body, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", path, **kwargs)

    def ok(self, response: httpx.Response) -> Any:
        """The JSON body of a response that must be 2xx."""
        if response.status_code >= 400:
            raise ApiError(
                response.request.method, response.request.url.path, response.status_code, response.text
            )
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {"raw": response.text}

    # -- auth -------------------------------------------------------------

    def healthz(self, deep: bool = False) -> httpx.Response:
        return self.get("/healthz", params={"deep": 1} if deep else None)

    def auth_status(self) -> dict[str, Any]:
        return self.ok(self.get("/api/auth/status"))

    def setup_admin(self, email: str, password: str, display_name: str = "") -> dict[str, Any]:
        response = self._credential_post("/api/auth/setup", email, password, display_name)
        data = self.ok(response)
        self._adopt_session(response)
        self.label = "admin"
        return data

    def login(self, email: str, password: str, label: str = "admin") -> dict[str, Any]:
        response = self._credential_post("/api/auth/login", email, password)
        data = self.ok(response)
        self._adopt_session(response)
        self.label = label
        return data

    def _credential_post(self, path: str, email: str, password: str, display_name: str = "") -> httpx.Response:
        """POST credentials without writing the password into the step trace."""
        body: dict[str, Any] = {"email": email, "password": password}
        if display_name:
            body["display_name"] = display_name
        response = self.http.post(path, json=body)
        self.trace.append(
            f"[{self.label}] POST {path} body={{\"email\": \"{email}\", \"password\": \"<redacted>\"}} "
            f"-> {response.status_code}"
        )
        return response

    def ensure_admin(self) -> dict[str, Any]:
        """Sign in as the QA instance admin, creating the account on a fresh instance."""
        status = self.auth_status()
        if status.get("mode") != "local":
            raise RuntimeError(
                f"auth mode is {status.get('mode')!r}; the harness needs PONA_FLOW_AUTH_MODE=local"
            )
        creds = config.admin_credentials()
        if status.get("setup_required"):
            return self.setup_admin(creds["email"], creds["password"], creds["display_name"])
        try:
            return self.login(creds["email"], creds["password"])
        except ApiError as err:
            raise RuntimeError(
                "this instance already has an admin the harness does not know "
                f"({err.status}). Either export QA_ADMIN_EMAIL / QA_ADMIN_PASSWORD, or wipe the "
                "local instance with `qa-harness/tools/stack.sh fresh`."
            ) from err

    # -- spaces and keys --------------------------------------------------

    def list_spaces(self) -> list[dict[str, Any]]:
        return list(self.ok(self.get("/api/spaces")).get("spaces") or [])

    def create_space(self, name: str, description: str = "") -> dict[str, Any]:
        return self.ok(self.post("/api/spaces/create", {"name": name, "description": description}))

    def ensure_space(self, name: str, description: str = "") -> dict[str, Any]:
        wanted = name.strip().upper().replace(" ", "_")
        for space in self.list_spaces():
            if space.get("id") == wanted:
                return space
        return self.create_space(name, description)

    def delete_space(self, space_id: str) -> httpx.Response:
        return self.post("/api/spaces/delete", {"space_id": space_id})

    def mint_agent_key(self, space_id: str, name: str, role_id: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"name": name}
        if role_id:
            body["role_id"] = role_id
        return self.ok(self.post(f"/api/spaces/{space_id}/agent-keys", body))

    def revoke_agent_key(self, space_id: str, key_id: str) -> httpx.Response:
        return self.delete(f"/api/spaces/{space_id}/agent-keys/{key_id}")

    def generate_id(self) -> str:
        return str(self.ok(self.get("/api/generate-id"))["id"])

    # -- sequences --------------------------------------------------------

    def list_sequences(self, space_id: str) -> list[dict[str, Any]]:
        return list(self.ok(self.get(f"/api/spaces/{space_id}/sequences")).get("sequences") or [])

    def run_sequence(
        self,
        space_id: str,
        sequence_id: str,
        params: dict[str, Any] | None = None,
        state_id: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"params": params or {}}
        if state_id:
            body["state_id"] = state_id
        return self.ok(self.post(f"/api/spaces/{space_id}/sequences/{sequence_id}/run", body))

    def sequence_status(self, state_id: str) -> httpx.Response:
        return self.get("/api/sequence/status", params={"state_id": state_id})

    def run_to_completion(
        self,
        space_id: str,
        sequence_id: str,
        params: dict[str, Any] | None = None,
        answers: dict[str, Any] | Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        timeout: float = 60.0,
        poll: float = 0.5,
        max_turns: int = 50,
    ) -> list[dict[str, Any]]:
        """Drive a run until it is terminal. Returns every response, in order.

        ``pending`` pauses are answered from ``answers`` (a dict of parameter values, or
        a function of the pending response). ``waiting`` parks are polled by calling run
        again with the same ``state_id`` and no new parameters, as the API guide says.
        """
        history = [self.run_sequence(space_id, sequence_id, params)]
        deadline = time.monotonic() + timeout
        while history[-1].get("status") not in TERMINAL_STATUSES:
            if len(history) >= max_turns or time.monotonic() > deadline:
                break
            last = history[-1]
            state_id = str(last.get("state_id") or "")
            if not state_id:
                break
            if last.get("status") == "pending":
                supplied = answers(last) if callable(answers) else dict(answers or {})
                wanted = {str(p.get("name")) for p in last.get("parameters") or []}
                supplied = {k: v for k, v in supplied.items() if k in wanted} or supplied
                if not supplied:
                    break
                history.append(self.run_sequence(space_id, sequence_id, supplied, state_id=state_id))
            else:
                time.sleep(poll)
                history.append(self.run_sequence(space_id, sequence_id, {}, state_id=state_id))
        return history

    # -- runtime MCP gateway ---------------------------------------------

    def mcp(
        self,
        space_id: str,
        method: str,
        params: dict[str, Any] | None = None,
        rpc_id: int | str | None = 1,
        raw: Any = None,
        documented_path: bool = False,
    ) -> tuple[httpx.Response, dict[str, Any] | None]:
        """One JSON-RPC call to a space's runtime MCP gateway.

        Returns the HTTP response and the decoded JSON-RPC message (None when the body
        is not JSON-RPC, e.g. an auth error). ``raw`` sends an arbitrary body instead.

        The gateway is mounted at ``.../mcp/``; the documented ``.../mcp`` answers with a
        307 redirect. ``documented_path=True`` posts to the URL exactly as documented.
        """
        payload: Any = raw
        if payload is None:
            payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
            if rpc_id is not None:
                payload["id"] = rpc_id
        kwargs: dict[str, Any] = {"headers": {"Accept": MCP_ACCEPT}}
        if isinstance(payload, (bytes, str)):
            kwargs["content"] = payload
            kwargs["headers"]["Content-Type"] = "application/json"
        else:
            kwargs["json_body"] = payload
        path = f"/api/spaces/{space_id}/mcp" + ("" if documented_path else "/")
        response = self.request("POST", path, **kwargs)
        return response, decode_mcp_body(response)

    def mcp_tools(self, space_id: str) -> list[dict[str, Any]]:
        response, message = self.mcp(space_id, "tools/list")
        if response.status_code >= 400 or not message or "result" not in message:
            raise ApiError("POST", f"/api/spaces/{space_id}/mcp", response.status_code, response.text)
        return list(message["result"].get("tools") or [])

    def mcp_call(self, space_id: str, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Call a runtime tool and return ``{"is_error", "payload", "message"}``."""
        response, message = self.mcp(space_id, "tools/call", {"name": tool, "arguments": arguments or {}})
        if response.status_code >= 400 or not message:
            raise ApiError("POST", f"/api/spaces/{space_id}/mcp", response.status_code, response.text)
        return summarize_tool_result(message)


def decode_mcp_body(response: httpx.Response) -> dict[str, Any] | None:
    """Decode a Streamable HTTP reply: plain JSON, or the first SSE ``data:`` message."""
    content_type = response.headers.get("content-type", "")
    text = response.text
    if "text/event-stream" in content_type:
        for line in text.splitlines():
            if line.startswith("data:"):
                try:
                    data = json.loads(line[5:].strip())
                except ValueError:
                    continue
                if isinstance(data, dict):
                    return data
        return None
    try:
        data = response.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) and ("jsonrpc" in data or "result" in data or "error" in data) else None


def summarize_tool_result(message: dict[str, Any]) -> dict[str, Any]:
    """Flatten a JSON-RPC tools/call reply into is_error / payload / message."""
    if "error" in message:
        return {"is_error": True, "payload": None, "message": json.dumps(message["error"]), "rpc_error": message["error"]}
    result = message.get("result") or {}
    text = ""
    for block in result.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            text += str(block.get("text") or "")
    payload: Any = None
    try:
        payload = json.loads(text) if text else None
    except ValueError:
        payload = None
    if payload is None and isinstance(result.get("structuredContent"), dict):
        payload = result["structuredContent"]
    return {
        "is_error": bool(result.get("isError")),
        "payload": payload,
        "message": text,
        "rpc_error": None,
    }
