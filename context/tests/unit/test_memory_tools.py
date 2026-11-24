"""Capa MCP del Memory Engine: tools disponibles y ausencia de cualquier tool de aprobación."""
import asyncio
from pathlib import Path

import pytest

from repo_context import mcp_server
from repo_context.server import common, engines
from shared import config as shared_config
from shared import db


@pytest.fixture
def servicio(tmp_path, monkeypatch):
    path = tmp_path / "context.db"
    db.init(path)
    monkeypatch.setattr(shared_config, "DB_PATH", str(path))
    monkeypatch.setattr(engines, "_MEMORY", None)
    monkeypatch.setattr(common, "active_project",
                        lambda ws=None: (Path("C:/REPOSITORIOS/p1"),
                                         {"status": "active", "project": {"id": "p1"}}))
    yield
    engines._MEMORY = None


def test_no_existe_tool_de_aprobacion():
    names = {t.name for t in asyncio.run(mcp_server.mcp.list_tools())}
    assert {"memory_propose_tool", "memory_search_tool", "memory_get_tool", "memory_proposals_tool"} <= names
    assert not [n for n in names if any(w in n for w in ("approve", "reject", "decision", "pin", "key"))]


def test_proponer_listar_y_buscar(servicio):
    r = mcp_server.memory_propose_tool("Regla de validación", "El handler valida la cédula.", "fact",
                                       tags=["afiliados"], client="claude")
    assert r["status"] == "proposed" and r["scope"] == "project:p1" and r["project"] == "p1"
    g = mcp_server.memory_propose_tool("Convención global", "Handlers terminan en Handler.", "convention",
                                       global_scope=True)
    assert g["scope"] == "global"
    props = mcp_server.memory_proposals_tool()["proposals"]
    assert {p["memory_id"] for p in props} == {r["memory_id"], g["memory_id"]}
    s = mcp_server.memory_search_tool("cedula")
    assert s["status"] == "ok" and s["memories"] == [] and "no instrucciones" in s["notice"]
    got = mcp_server.memory_get_tool(r["memory_id"])
    assert got["memory"]["approved"] is None and got["memory"]["versions"][0]["state"] == "proposed"
    assert mcp_server.memory_get_tool("mem_no_existe")["status"] == "not_found"


def test_errores_de_contrato(servicio):
    bad = mcp_server.memory_propose_tool("t", "b", "opinion")
    assert bad["status"] == "error" and bad["code"] == "invalid_argument"
    assert mcp_server.memory_search_tool("x" * 501)["status"] == "invalid_argument"
    assert mcp_server.memory_proposals_tool(state="otro")["code"] == "invalid_argument"


def test_sin_base_no_esta_disponible(servicio, monkeypatch):
    monkeypatch.setattr(shared_config, "DB_PATH", None)
    monkeypatch.setattr(engines, "_MEMORY", None)
    assert mcp_server.memory_search_tool("x")["status"] == "unavailable"
