"""Hooks de Claude Code (Fase 8): sin red, sin Docker; el servicio se simula."""
import asyncio
import io
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from repo_context import claude_hooks as ch
from repo_context import shim

ROOT = r"C:\REPOSITORIOS\p1"
PROJECT = {"id": "p1", "root": ROOT, "enabled": True}


class FakeService:
    def __init__(self, responses=None):
        self.calls = []
        self.responses = responses or {}

    def __call__(self, calls):
        out = []
        for tool, args in calls:
            self.calls.append((tool, args))
            r = self.responses.get(tool)
            out.append(r(args) if callable(r) else r)
        return out


# --------------------------------------------------------------------------- #
# Reglas puras
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("cmd,efecto", [
    ("git push origin main", True), ("git status", False), ("git pushd", False),
    ("dotnet ef database update --project X", True), ("dotnet ef migrations add Y", False),
    ("az group create -n x", True), ("cd az; ls", False), ("echo hola && az account show", True),
    ("kubectl apply -f k.yaml", True), ("kubectl get pods", False),
    ("terraform apply -auto-approve", True), ("terraform plan", False),
    (r".\ai-context.ps1 start -Target context -Build", True), (r".\ai-context.ps1 doctor", False),
])
def test_patrones_con_efectos(cmd, efecto):
    assert (ch.effect_command({"command": cmd}) is not None) is efecto


def test_hash_estable_y_por_proyecto():
    assert ch.command_hash("git  push   origin", ROOT) == ch.command_hash("git push origin", ROOT)
    assert ch.command_hash("git push", ROOT) != ch.command_hash("git push", r"C:\REPOSITORIOS\p2")


def test_main_fuera_de_proyecto_no_hace_nada(monkeypatch, capsys):
    monkeypatch.setattr(ch, "_setup_log", lambda: None)
    monkeypatch.setattr(ch, "project_for", lambda cwd: None)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": r"C:\otro"})))
    assert ch.main(["session-start"]) == 0
    assert capsys.readouterr().out == ""


def test_main_nunca_rompe(monkeypatch, capsys):
    monkeypatch.setattr(ch, "_setup_log", lambda: None)
    monkeypatch.setattr(ch, "project_for", lambda cwd: PROJECT)
    monkeypatch.setattr(ch, "session_start", lambda d, p: 1 / 0)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": ROOT})))
    assert ch.main(["session-start"]) == 0
    assert capsys.readouterr().out == ""


def test_main_salida_ascii(monkeypatch, capsys):
    monkeypatch.setattr(ch, "_setup_log", lambda: None)
    monkeypatch.setattr(ch, "project_for", lambda cwd: PROJECT)
    monkeypatch.setattr(ch, "session_start", lambda d, p: {"x": "aprobación"})
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": ROOT})))
    ch.main(["session-start"])
    out = capsys.readouterr().out
    assert out.isascii() and json.loads(out) == {"x": "aprobación"}


# --------------------------------------------------------------------------- #
# SessionStart
# --------------------------------------------------------------------------- #
def test_inicio_de_sesion_con_pendientes_en_una_llamada():
    svc = FakeService({"ai_context_status_tool": {
        "status": "ok", "proposals_pending": 2, "stale_memories": 3, "ledger_attention": 2,
        "recent_24h": {"approved": 1, "rejected": 0, "revoked": 1}}})
    out = ch.session_start({}, PROJECT, call=svc)
    text = out["hookSpecificOutput"]["additionalContext"]
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "'p1'" in text and "memory_search_tool" in text
    assert "2 propuestas" in text and "3 memorias aprobadas desactualizadas" in text
    assert "2 operaciones del Execution Ledger" in text
    assert "1 memorias aprobadas y 1 revocadas" in text
    assert svc.calls == [("ai_context_status_tool", {"workspace": ROOT})]


def test_inicio_de_sesion_sin_pendientes_ni_servicio():
    quiet = FakeService({"ai_context_status_tool": {"status": "ok", "proposals_pending": 0, "stale_memories": 0,
                                                   "ledger_attention": 0, "recent_24h": {"approved": 0}}})
    text = ch.session_start({}, PROJECT, call=quiet)["hookSpecificOutput"]["additionalContext"]
    assert text.count("\n") == 0
    out = ch.session_start({}, PROJECT, call=FakeService())
    assert "no respondió" in out["hookSpecificOutput"]["additionalContext"]


# --------------------------------------------------------------------------- #
# Stop y reindexado
# --------------------------------------------------------------------------- #
def test_stop_lanza_desacoplado_con_limite(monkeypatch, tmp_path):
    monkeypatch.setattr(ch, "STATE_DIR", tmp_path)
    spawned = []
    assert ch.stop({}, PROJECT, spawn=spawned.append, now=1000.0) == {}
    ch.stop({}, PROJECT, spawn=spawned.append, now=1010.0)
    ch.stop({}, PROJECT, spawn=spawned.append, now=1025.0)
    assert len(spawned) == 2
    assert spawned[0][-4:] == ["reindex-worker", ROOT, "--client", "claude"]


def test_client_kiro(monkeypatch):
    monkeypatch.setattr(ch, "CLIENT", "claude")
    assert ch._take_client(["stop", "--client", "kiro"]) == ["stop"] and ch.CLIENT == "kiro"
    assert ch._take_client(["reindex-worker", ROOT, "--client", "otro"]) == ["reindex-worker", ROOT]
    assert ch.CLIENT == "kiro"


@pytest.mark.parametrize("resultado,error,registra", [
    ({"status": "ok", "indexed": 0, "removed": 0}, None, False),
    ({"status": "ok", "indexed": 2, "removed": 0}, None, True),
    ({"status": "locked", "message": "otro proceso"}, None, True),
    (None, RuntimeError("valkey caido"), True),
])
def test_worker_registra_solo_cambios_o_fallos(resultado, error, registra):
    records = []

    def reindex():
        if error:
            raise error
        return resultado

    ch.reindex_worker(ROOT, reindex=reindex, record=lambda *a: records.append(a))
    assert bool(records) is registra


# --------------------------------------------------------------------------- #
# Pre/PostToolUse
# --------------------------------------------------------------------------- #
def test_pre_tool_ignora_comandos_sin_efectos():
    svc = FakeService()
    assert ch.pre_tool({"tool_input": {"command": "git status"}}, PROJECT, call=svc) == {}
    assert svc.calls == []


def test_pre_tool_informa_el_historial():
    prefix = f"cmd:{ch.command_hash('git push origin main', ROOT)}:"
    ops = [{"idempotency_key": prefix + "t2", "state": "succeeded", "updated_at": 1_800_000_000_000},
           {"idempotency_key": prefix + "t1", "state": "failed", "updated_at": 1_700_000_000_000},
           {"idempotency_key": "cmd:otro:t0", "state": "succeeded", "updated_at": 1}]
    svc = FakeService({"ledger_history_tool": {"status": "ok", "operations": ops}})
    out = ch.pre_tool({"tool_input": {"command": "git push origin main"}}, PROJECT, call=svc)
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "2 vez/veces" in text and "'succeeded'" in text
    svc2 = FakeService({"ledger_history_tool": {"status": "ok", "operations": []}})
    out2 = ch.pre_tool({"tool_input": {"command": "git push origin main"}}, PROJECT, call=svc2)
    assert "no hay ejecuciones previas" in out2["hookSpecificOutput"]["additionalContext"]


@pytest.mark.parametrize("fallo", [False, True])
def test_post_tool_registra_en_el_ledger(fallo):
    svc = FakeService({"ledger_reserve_tool": {"decision": "reserved", "attempt_id": "at_1", "fencing_token": 1},
                       "ledger_start_tool": {"status": "ok"}, "ledger_complete_tool": {"status": "ok"}})
    data = {"tool_input": {"command": "git push origin main"}, "tool_use_id": "tu_9", "cwd": ROOT,
            "tool_response": {"stdout": "ok", "stderr": "", "otro": "x"}, "error": "rechazado" if fallo else None}
    ch.post_tool(data, PROJECT, failed=fallo, call=svc)
    names = [c[0] for c in svc.calls]
    assert names == ["ledger_reserve_tool", "ledger_start_tool", "ledger_complete_tool"]
    reserve, complete = svc.calls[0][1], svc.calls[2][1]
    assert reserve["client"] == "claude" and reserve["operation_type"] == "claude.command"
    assert reserve["idempotency_key"].endswith(":tu_9") and reserve["op_class"] == "non_idempotent"
    assert complete["outcome"] == ("failed" if fallo else "succeeded")
    assert complete["result"] == {"stdout": "ok", "stderr": ""}


# --------------------------------------------------------------------------- #
# Shim: reconexión y client
# --------------------------------------------------------------------------- #
class FakeSession:
    instances = []

    def __init__(self, read, write):
        self.n = len(FakeSession.instances) + 1
        FakeSession.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def initialize(self):
        pass

    async def list_tools(self):
        tool = SimpleNamespace(name="memory_propose_tool", inputSchema={"properties": {"client": {}}})
        return SimpleNamespace(tools=[tool])

    async def call_tool(self, name, args):
        if name == "falla_tool":
            raise ValueError("error propio de la tool")
        if self.n == 1:
            raise RuntimeError("Session terminated")
        return f"sesion {self.n}: {name}"


@asynccontextmanager
async def fake_client(url, headers=None):
    yield (None, None, None)


def test_shim_reconecta_y_reintenta_una_vez(monkeypatch):
    FakeSession.instances = []
    monkeypatch.setattr(shim, "_RETRY_DELAY_S", 0.01)

    async def run():
        up = shim.Upstream("http://x/mcp", None, client_factory=fake_client, session_factory=FakeSession)
        task = asyncio.create_task(up.run())
        try:
            await up.wait_ready()
            assert up.generation == 1
            out = await up.call_tool("memory_search_tool", {})
            assert out == "sesion 2: memory_search_tool" and up.generation == 2
            with pytest.raises(ValueError):
                await up.call_tool("falla_tool", {})
            assert up.generation == 2
            assert shim._accepts(up.tools, "memory_propose_tool", "client")
            assert not shim._accepts(up.tools, "search_context_tool", "client")
        finally:
            task.cancel()

    asyncio.run(run())


def test_tool_de_aprobacion_solo_si_hay_memorias():
    mem = SimpleNamespace(name="memory_search_tool", inputSchema={})
    other = SimpleNamespace(name="search_context_tool", inputSchema={})
    assert [t.name for t in shim._tool_list([other])] == ["search_context_tool"]
    assert [t.name for t in shim._tool_list([other, mem])][-1] == "memory_approve_tool"


@pytest.mark.parametrize("args", [
    {"memory_id": "x", "title": "t"}, {"memory_id": "mem_1"}, {"memory_id": "mem_1", "title": " "},
    {"memory_id": "mem_1", "title": "t", "decision": "quizas"}, {"memory_id": "mem_1", "title": "t", "version": -1},
])
def test_aprobacion_valida_argumentos(args, monkeypatch):
    monkeypatch.setattr("subprocess.run", lambda *a, **k: pytest.fail("no debe ejecutar nada"))
    assert shim._approve_local(args)["status"] == "invalid_argument"


def test_aprobacion_ejecuta_el_script_confirmado(monkeypatch):
    import base64
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return SimpleNamespace(returncode=0, stdout='ruido\n{"status":"ok","memory_id":"mem_1","version":2,"state":"rejected"}\n',
                               stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    out = shim._approve_local({"memory_id": "mem_1", "title": "Validación de cédula", "decision": "rejected",
                               "version": 2})
    assert out == {"status": "ok", "memory_id": "mem_1", "version": 2, "state": "rejected"}
    cmd = seen["cmd"]
    assert cmd[0] == "powershell.exe" and cmd[cmd.index("-File") + 1].endswith("memory-approve.ps1")
    assert "-Confirmed" in cmd and "-Reject" in cmd and cmd[cmd.index("-Version") + 1] == "2"
    title = base64.b64decode(cmd[cmd.index("-ExpectTitleB64") + 1]).decode("utf-8")
    assert title == "Validación de cédula"


def test_revocacion_exige_motivo_y_pasa_revoke(monkeypatch):
    import base64
    seen = {}
    monkeypatch.setattr("subprocess.run", lambda cmd, **kw: seen.setdefault("cmd", cmd) and SimpleNamespace(
        returncode=0, stdout='{"status":"ok","memory_id":"mem_1","version":1,"state":"revoked"}', stderr=""))
    assert shim._approve_local({"memory_id": "mem_1", "title": "t", "decision": "revoked"})["status"] == \
        "invalid_argument"
    out = shim._approve_local({"memory_id": "mem_1", "title": "t", "decision": "revoked", "reason": "ya no aplica"})
    assert out["state"] == "revoked"
    cmd = seen["cmd"]
    assert "-Revoke" in cmd and "-Reject" not in cmd
    assert base64.b64decode(cmd[cmd.index("-NoteB64") + 1]).decode() == "ya no aplica"


def test_aprobacion_informa_el_fallo(monkeypatch):
    monkeypatch.setattr("subprocess.run", lambda *a, **k: SimpleNamespace(
        returncode=1, stdout="", stderr="El titulo confirmado no coincide con el de la propuesta. No se firma."))
    out = shim._approve_local({"memory_id": "mem_1", "title": "otro"})
    assert out["status"] == "error" and "no coincide" in out["message"]


def test_cliente_mcp_minimo(monkeypatch):
    import http.server
    import threading
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((body.get("method"), self.headers.get("mcp-session-id"), self.headers.get("Authorization")))
            if body.get("method") == "initialize":
                msg = {"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "2025-06-18"}}
                data = f"event: message\ndata: {json.dumps(msg)}\n\n".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("mcp-session-id", "s-1")
            elif body.get("method") == "notifications/initialized":
                data = b""
                self.send_response(202)
            else:
                text = json.dumps({"status": "ok", "tool": body["params"]["name"]})
                msg = {"jsonrpc": "2.0", "id": body["id"], "result": {"content": [{"type": "text", "text": text}]}}
                data = json.dumps(msg).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(ch.config, "HTTP_URL", f"http://127.0.0.1:{srv.server_port}/mcp")
        monkeypatch.setattr(ch.config, "AUTH_TOKEN", "t" * 32)
        out = ch.call_service([("ai_context_status_tool", {"workspace": ROOT}), ("otra_tool", {})])
        assert out == [{"status": "ok", "tool": "ai_context_status_tool"}, {"status": "ok", "tool": "otra_tool"}]
        assert [m for m, _, _ in seen] == ["initialize", "notifications/initialized", "tools/call", "tools/call"]
        assert seen[2][1] == "s-1" and seen[0][2] == "Bearer " + "t" * 32
    finally:
        srv.shutdown()
    monkeypatch.setattr(ch.config, "HTTP_URL", "http://127.0.0.1:1/mcp")
    assert ch.call_service([("x", {})]) == [None]


def test_errores_de_conexion():
    import httpx
    assert shim._is_connection_error(RuntimeError("Session terminated"))
    assert shim._is_connection_error(httpx.ConnectError("x"))
    assert not shim._is_connection_error(ValueError("argumento invalido"))
