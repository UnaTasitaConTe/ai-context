"""MCP mínimo con la biblioteca estándar: cliente streamable HTTP y relé stdio (Fase 10).

Los procesos de corta vida (shims stdio y hooks) no importan el SDK `mcp`: cuesta casi 2 s
por arranque, más que cualquier llamada. Este módulo no depende de nada fuera de la
biblioteca estándar; `pg-cache` lleva una copia idéntica (`pg_cache_mcp/mini_mcp.py`,
comprobada por `tests/unit/test_mini_mcp.py`).

- `McpClient`: sesión streamable HTTP (initialize, notificación `initialized`, peticiones
  JSON-RPC) con `mcp-session-id`. Si el servicio se reinicia (sesión desconocida o conexión
  caída), reabre la sesión y reintenta la petición una vez.
- `run_relay`: lee JSON-RPC por stdin (una línea por mensaje), deja que un `handler` atienda
  localmente lo que quiera y reenvía el resto al servicio. Atiende peticiones en paralelo.
"""
from __future__ import annotations

import json
import logging
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger("mini_mcp")

PROTOCOL = "2025-06-18"
CLIENT_INFO = {"name": "ai-context-mini-mcp", "version": "1"}


class McpError(Exception):
    """Error JSON-RPC devuelto por el servicio (no es de conexión)."""

    def __init__(self, error: dict):
        super().__init__(error.get("message", "error JSON-RPC"))
        self.error = error


class SessionLost(Exception):
    """El servicio no reconoce la sesión o no responde: hay que reabrirla."""


class McpClient:
    def __init__(self, url: str, token: str | None, timeout: float = 30.0,
                 init_params: dict | None = None, retry_for: float = 0.0, retry_delay: float = 1.0):
        self.url, self.token, self.timeout = url, token, timeout
        self.init_params = init_params or {"protocolVersion": PROTOCOL, "capabilities": {},
                                           "clientInfo": CLIENT_INFO}
        self.retry_for, self.retry_delay = retry_for, retry_delay
        self.session: str | None = None
        self.protocol = self.init_params.get("protocolVersion") or PROTOCOL
        self.init_result: dict | None = None
        self.generation = 0
        self._id = 0
        self._lock = threading.Lock()

    # -- transporte --------------------------------------------------------- #
    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
             "mcp-protocol-version": self.protocol}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if self.session:
            h["mcp-session-id"] = self.session
        return h

    def _post(self, body: dict, session_header: bool = True) -> dict | None:
        headers = self._headers()
        if not session_header:
            headers.pop("mcp-session-id", None)
        req = urllib.request.Request(self.url, data=json.dumps(body).encode("utf-8"), headers=headers,
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                sid = resp.headers.get("mcp-session-id")
                if sid:
                    self.session = sid
                raw = resp.read().decode("utf-8")
                ctype = resp.headers.get("Content-Type") or ""
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 400) and self.session and session_header:
                raise SessionLost(f"HTTP {exc.code}") from exc
            raise
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            raise SessionLost(str(exc)) from exc
        if not raw.strip():
            return None
        return _pick_response(raw, ctype, body.get("id"))

    # -- sesión ------------------------------------------------------------- #
    def _open(self) -> None:
        self.session = None
        self._id += 1
        msg = self._post({"jsonrpc": "2.0", "id": self._id, "method": "initialize",
                          "params": self.init_params}, session_header=False) or {}
        if "error" in msg:
            raise McpError(msg["error"])
        self.init_result = msg.get("result") or {}
        self.protocol = self.init_result.get("protocolVersion") or self.protocol
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.generation += 1

    def connect(self) -> dict:
        """Abre la sesión; con `retry_for` espera a que el servicio responda."""
        deadline = time.monotonic() + self.retry_for
        while True:
            try:
                with self._lock:
                    self._open()
                return self.init_result
            except SessionLost:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(self.retry_delay)

    def _reopen(self, seen_generation: int) -> None:
        with self._lock:
            if self.generation == seen_generation:  # otro hilo ya la reabrió
                self._open()

    # -- peticiones --------------------------------------------------------- #
    def request(self, method: str, params: dict | None = None) -> dict:
        """Petición JSON-RPC; devuelve `result` o lanza McpError. Reintenta una vez si
        se perdió la sesión."""
        if self.session is None:
            self.connect()
        for attempt in (1, 2):
            generation = self.generation
            with self._lock:
                self._id += 1
                rid = self._id
            try:
                msg = self._post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}) or {}
            except SessionLost as exc:
                if attempt == 2:
                    raise
                log.warning("%s: sesión perdida (%s); se reabre y reintenta", method, exc)
                self._reopen(generation)
                continue
            if "error" in msg:
                raise McpError(msg["error"])
            return msg.get("result") or {}
        raise SessionLost("sin respuesta")  # no se alcanza

    def notify(self, method: str, params: dict | None = None) -> None:
        if self.session is None:
            return
        try:
            self._post({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})
        except Exception as exc:  # noqa: BLE001 - una notificación perdida no rompe nada
            log.warning("notificación %s no entregada: %s", method, exc)

    def call_tool(self, name: str, args: dict) -> dict:
        """`tools/call` devolviendo el JSON del texto de la respuesta (tools de este proyecto)."""
        res = self.request("tools/call", {"name": name, "arguments": args})
        return json.loads(tool_text(res))

    def close(self) -> None:
        if not self.session:
            return
        req = urllib.request.Request(self.url, headers=self._headers(), method="DELETE")
        try:
            urllib.request.urlopen(req, timeout=2).close()
        except Exception:  # noqa: BLE001
            pass
        self.session = None


def _pick_response(raw: str, ctype: str, rid) -> dict:
    """La respuesta JSON-RPC de la petición `rid` (en SSE puede haber otros mensajes antes)."""
    if "text/event-stream" not in ctype:
        return json.loads(raw)
    messages = [json.loads(ln[5:].strip()) for ln in raw.splitlines()
                if ln.startswith("data:") and ln[5:].strip()]
    for m in messages:
        if rid is not None and m.get("id") == rid and ("result" in m or "error" in m):
            return m
    return messages[-1] if messages else {}


def tool_text(result: dict) -> str:
    return "".join(c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text")


def text_result(payload) -> dict:
    """Resultado de `tools/call` con un JSON como texto."""
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], "isError": False}


# --------------------------------------------------------------------------- #
# Relé stdio
# --------------------------------------------------------------------------- #
NOT_HANDLED = object()


def run_relay(client: McpClient, handler=None, stdin=None, stdout=None, workers: int = 8) -> None:
    """Atiende un cliente MCP por stdio reenviando al servicio.

    `handler(method, params)` puede devolver un `result` (dict) para responder localmente,
    lanzar McpError o devolver NOT_HANDLED para reenviar. `initialize` se reenvía con los
    parámetros del cliente; su respuesta se devuelve tal cual.
    """
    if stdin is None:
        # MCP por stdio es UTF-8 con '\n'; en Windows la consola usaría cp1252 y '\r\n'.
        sys.stdin.reconfigure(encoding="utf-8")
        stdin = sys.stdin
    if stdout is None:
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        stdout = sys.stdout
    out_lock = threading.Lock()

    def initialize(params: dict) -> dict:
        client.init_params = params or client.init_params
        return client.connect()

    builtin = {"initialize": initialize, "ping": lambda params: {}}   # métodos que el relé atiende solo

    def send(msg: dict) -> None:
        line = json.dumps(msg, ensure_ascii=False)
        with out_lock:
            stdout.write(line + "\n")
            stdout.flush()

    def answer(msg: dict) -> None:
        rid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        try:
            if method in builtin:
                result = builtin[method](params)
            else:
                result = handler(method, params) if handler else NOT_HANDLED
                if result is NOT_HANDLED:
                    result = client.request(method, params)
            send({"jsonrpc": "2.0", "id": rid, "result": result})
        except McpError as exc:
            send({"jsonrpc": "2.0", "id": rid, "error": exc.error})
        except Exception as exc:  # noqa: BLE001 - el relé nunca se cae por una petición
            log.warning("%s falló: %s", method, exc)
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}})

    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="relay")
    try:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON inválido"}})
                continue
            if "method" not in msg:
                continue  # respuestas del cliente a peticiones del servidor: no se usan
            if "id" not in msg:
                if msg["method"] != "notifications/initialized":  # el cliente HTTP ya la envió
                    client.notify(msg["method"], msg.get("params"))
                continue
            if msg["method"] == "initialize":
                answer(msg)  # síncrono: el resto espera a que haya sesión
            else:
                pool.submit(answer, msg)
    finally:
        pool.shutdown(wait=True)
        client.close()
