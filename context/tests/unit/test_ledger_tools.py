"""Capa MCP del ledger (tools de mcp_server) y registro del reindexado en el shim."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from repo_context import mcp_server, shim
from shared import config as shared_config
from shared import db


@pytest.fixture
def servicio(tmp_path, monkeypatch):
    path = tmp_path / "context.db"
    db.init(path)
    monkeypatch.setattr(shared_config, "DB_PATH", str(path))
    monkeypatch.setattr(mcp_server, "_LEDGER", None)
    monkeypatch.setattr(mcp_server, "_active_project",
                        lambda ws=None: (Path("C:/REPOSITORIOS/p1"),
                                         {"status": "active", "project": {"id": "p1"}}))
    yield
    mcp_server._LEDGER = None


def test_flujo_completo_por_tools(servicio):
    r = mcp_server.ledger_reserve_tool("k1", "deploy.test", "verifiable", request={"a": 1},
                                       summary="prueba", client="claude")
    assert r["decision"] == "reserved" and r["scope"] == "project:p1" and r["project"] == "p1"
    assert mcp_server.ledger_start_tool(r["attempt_id"], r["fencing_token"])["state"] == "running"
    assert mcp_server.ledger_heartbeat_tool(r["attempt_id"], r["fencing_token"], 60)["status"] == "ok"
    done = mcp_server.ledger_complete_tool(r["attempt_id"], r["fencing_token"], "succeeded", result="ok")
    assert done["state"] == "succeeded"
    again = mcp_server.ledger_reserve_tool("k1", "deploy.test", "verifiable", request={"a": 1})
    assert again["decision"] == "already_succeeded"
    got = mcp_server.ledger_get_tool(idempotency_key="k1")
    assert got["status"] == "ok" and got["operation"]["client"] == "claude"
    hist = mcp_server.ledger_history_tool(state="succeeded")
    assert [o["idempotency_key"] for o in hist["operations"]] == ["k1"]
    assert mcp_server.ledger_get_tool(idempotency_key="no-existe")["status"] == "not_found"


def test_errores_de_contrato(servicio):
    r = mcp_server.ledger_reserve_tool("k1", "deploy.test", "safe")
    stale = mcp_server.ledger_complete_tool(r["attempt_id"], 99, "succeeded")
    assert stale["status"] == "error" and stale["code"] == "stale_attempt"
    bad = mcp_server.ledger_reserve_tool("k2", "deploy.test", "otra")
    assert bad["status"] == "error" and bad["code"] == "invalid_argument"
    nores = mcp_server.ledger_resolve_tool(r["operation_id"], "succeeded", "evidencia")
    assert nores["code"] == "not_allowed"


def test_argumentos_demasiado_largos(servicio):
    out = mcp_server.ledger_reserve_tool("x" * 201, "deploy.test", "safe")
    assert out["status"] == "invalid_argument"


def test_sin_base_el_ledger_no_esta_disponible(servicio, monkeypatch):
    monkeypatch.setattr(shared_config, "DB_PATH", None)
    monkeypatch.setattr(mcp_server, "_LEDGER", None)
    out = mcp_server.ledger_history_tool()
    assert out["status"] == "unavailable"


def test_workspace_fuera_de_la_raiz(tmp_path, monkeypatch):
    path = tmp_path / "context.db"
    db.init(path)
    monkeypatch.setattr(shared_config, "DB_PATH", str(path))
    monkeypatch.setattr(mcp_server, "_LEDGER", None)
    out = mcp_server.ledger_history_tool(workspace=r"C:\Windows")
    assert out["status"] == "out_of_scope"
    mcp_server._LEDGER = None


# --------------------------------------------------------------------------- #
# Shim: el reindexado local se registra y nunca se bloquea
# --------------------------------------------------------------------------- #
class Upstream:
    """Servicio falso: enruta las tools del ledger a las funciones reales."""

    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    async def call_tool(self, name, args):
        self.calls.append(name)
        if self.fail:
            raise ConnectionError("servicio caido")
        out = getattr(mcp_server, name)(**args)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(out))])


@pytest.mark.parametrize("resultado,estado", [
    ({"status": "ok", "files": 3}, "succeeded"),
    ({"status": "locked", "message": "otro proceso indexa"}, "failed"),
])
def test_shim_registra_el_reindexado(servicio, resultado, estado):
    up = Upstream()

    async def run():
        ids = await shim._ledger_begin(up, {"workspace": "C:/REPOSITORIOS/p1", "full": False})
        await shim._ledger_end(up, ids, resultado)

    asyncio.run(run())
    assert up.calls == ["ledger_reserve_tool", "ledger_start_tool", "ledger_complete_tool"]
    ops = mcp_server.ledger_history_tool(operation_type="reindex")["operations"]
    assert len(ops) == 1 and ops[0]["state"] == estado and ops[0]["op_class"] == "safe"


def test_shim_sin_ledger_no_bloquea(servicio):
    up = Upstream(fail=True)

    async def run():
        ids = await shim._ledger_begin(up, {"workspace": "C:/REPOSITORIOS/p1"})
        await shim._ledger_end(up, ids, {"status": "ok"})
        return ids

    assert asyncio.run(run()) is None
    assert up.calls == ["ledger_reserve_tool"]
