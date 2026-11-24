"""Cliente y relé MCP mínimos (Fase 10) contra un servidor streamable HTTP simulado."""
import http.server
import io
import json
import threading
from pathlib import Path

import pytest

from repo_context import shim
from repo_context.mini_mcp import McpClient, McpError, run_relay

TOOLS = [{"name": "search_context_tool", "inputSchema": {"properties": {"query": {}, "workspace": {}}}},
         {"name": "memory_propose_tool", "inputSchema": {"properties": {"client": {}, "workspace": {}}}}]


class FakeService:
    """Servicio MCP falso: sesiones, SSE en initialize, 404 si la sesión no existe."""

    def __init__(self):
        self.sessions, self.calls, self.n = set(), [], 0
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="application/json", sid=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                if sid:
                    self.send_header("mcp-session-id", sid)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_DELETE(self):
                service.sessions.discard(self.headers.get("mcp-session-id"))
                self._send(200)

            def do_POST(self):
                msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                sid, method = self.headers.get("mcp-session-id"), msg.get("method")
                service.calls.append((method, sid, msg.get("params")))
                if method == "initialize":
                    service.n += 1
                    new = f"s-{service.n}"
                    service.sessions.add(new)
                    res = {"jsonrpc": "2.0", "id": msg["id"], "result": {
                        "protocolVersion": msg["params"]["protocolVersion"], "serverInfo": {"name": "fake"},
                        "capabilities": {"tools": {}}}}
                    note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {}}
                    body = f"event: message\ndata: {json.dumps(note)}\n\nevent: message\ndata: {json.dumps(res)}\n\n"
                    return self._send(200, body.encode(), "text/event-stream", sid=new)
                if sid not in service.sessions:
                    return self._send(404, b'{"error":"session not found"}')
                if "id" not in msg:
                    return self._send(202)
                if method == "tools/list":
                    result = {"tools": TOOLS}
                elif method == "tools/call" and msg["params"]["name"] == "falla_tool":
                    body = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32602, "message": "argumento malo"}}
                    return self._send(200, json.dumps(body).encode())
                else:
                    text = json.dumps({"status": "ok", **msg["params"]}, ensure_ascii=False)
                    result = {"content": [{"type": "text", "text": text}]}
                self._send(200, json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}).encode())

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/mcp"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def restart(self):
        self.sessions.clear()


@pytest.fixture
def svc():
    s = FakeService()
    yield s
    s.srv.shutdown()


def test_cliente_sesion_y_reconexion(svc):
    c = McpClient(svc.url, "t" * 32)
    assert c.connect()["serverInfo"] == {"name": "fake"}  # en SSE toma la respuesta, no la notificación
    assert c.call_tool("x_tool", {"a": "ñ"}) == {"status": "ok", "name": "x_tool", "arguments": {"a": "ñ"}}
    svc.restart()                                          # el servicio olvida la sesión (despliegue)
    assert c.call_tool("y_tool", {})["name"] == "y_tool" and c.session == "s-2"
    with pytest.raises(McpError) as exc:
        c.request("tools/call", {"name": "falla_tool"})
    assert exc.value.error["code"] == -32602 and c.session == "s-2"
    c.close()
    assert svc.sessions == set()


def test_cliente_sin_servicio_falla_pronto():
    c = McpClient("http://127.0.0.1:1/mcp", None, timeout=1, retry_for=0.2, retry_delay=0.05)
    with pytest.raises(Exception):
        c.connect()


def relay(svc, lines, handler_factory=None):
    c = McpClient(svc.url, "t" * 32)
    out = io.StringIO()
    stdin = io.StringIO("".join(json.dumps(m) + "\n" for m in lines))
    run_relay(c, handler_factory(c) if handler_factory else None, stdin=stdin, stdout=out)
    return {m["id"]: m for m in map(json.loads, out.getvalue().splitlines())}


INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-code"}}}


def test_rele_reenvia_tal_cual(svc):
    out = relay(svc, [INIT, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                      {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                      {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                      {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "falla_tool"}}])
    assert out[0]["result"]["serverInfo"] == {"name": "fake"}
    assert [t["name"] for t in out[1]["result"]["tools"]] == ["search_context_tool", "memory_propose_tool"]
    assert out[2]["result"] == {} and out[3]["error"]["message"] == "argumento malo"
    inits = [p for m, _, p in svc.calls if m == "initialize"]
    assert inits == [INIT["params"]]                       # se reenvían los parámetros del cliente
    assert [m for m, _, _ in svc.calls].count("notifications/initialized") == 1


def test_shim_inyecta_workspace_y_cliente_y_agrega_aprobacion(svc):
    approved = []

    def factory(c):
        return shim.ShimHandler(c, workspace="C:/REPOSITORIOS/p1", client_name="claude",
                                approve=lambda a: approved.append(a) or {"status": "ok"})

    call = lambda i, name, args: {"jsonrpc": "2.0", "id": i, "method": "tools/call",  # noqa: E731
                                  "params": {"name": name, "arguments": args}}
    out = relay(svc, [INIT, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                      call(2, "search_context_tool", {"query": "q"}),
                      call(3, "memory_propose_tool", {"title": "t"}),
                      call(4, "search_context_tool", {"query": "q", "workspace": "C:/otro"}),
                      call(5, "memory_approve_tool", {"memory_id": "mem_1", "title": "t"})], factory)
    assert [t["name"] for t in out[1]["result"]["tools"]][-1] == "memory_approve_tool"
    args = lambda i: json.loads(out[i]["result"]["content"][0]["text"])["arguments"]  # noqa: E731
    assert args(2) == {"query": "q", "workspace": "C:/REPOSITORIOS/p1"}          # sin `client`: no lo acepta
    assert args(3) == {"title": "t", "workspace": "C:/REPOSITORIOS/p1", "client": "claude"}
    assert args(4)["workspace"] == "C:/otro"
    assert json.loads(out[5]["result"]["content"][0]["text"]) == {"status": "ok"}
    assert approved == [{"memory_id": "mem_1", "title": "t"}]
    assert not any(p and p.get("name") == "memory_approve_tool" for _, _, p in svc.calls)


def test_shim_reindexa_en_el_host(svc):
    seen = []

    def factory(c):
        return shim.ShimHandler(c, workspace="C:/REPOSITORIOS/p1", client_name="kiro",
                                reindex=lambda a: seen.append(a) or {"status": "ok", "indexed": 1})

    out = relay(svc, [INIT, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": "reindex_tool", "arguments": {"full": True}}}], factory)
    assert json.loads(out[1]["result"]["content"][0]["text"]) == {"status": "ok", "indexed": 1}
    assert seen == [{"full": True, "workspace": "C:/REPOSITORIOS/p1"}]
    names = [p["name"] for m, _, p in svc.calls if m == "tools/call"]
    assert names[0] == "ledger_reserve_tool" and "reindex_tool" not in names


def test_copia_de_pg_cache_identica():
    here = Path(__file__).resolve().parents[2] / "repo_context" / "mini_mcp.py"
    copy = Path(__file__).resolve().parents[3] / "pg-cache" / "pg_cache_mcp" / "mini_mcp.py"
    assert here.read_bytes() == copy.read_bytes(), "pg-cache/pg_cache_mcp/mini_mcp.py debe ser una copia exacta"
