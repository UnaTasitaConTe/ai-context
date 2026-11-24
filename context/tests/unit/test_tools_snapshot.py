"""Foto de la superficie MCP: nombres, orden, parámetros y obligatorios de las tools.

Cambiar una tool a propósito exige actualizar `tools_snapshot.json` (Fase 10).
"""
import asyncio
import json
from pathlib import Path

from repo_context import mcp_server

SNAPSHOT = Path(__file__).with_name("tools_snapshot.json")


def _current() -> dict:
    tools = asyncio.run(mcp_server.mcp.list_tools())
    return {t.name: {"properties": sorted((t.inputSchema.get("properties") or {}).keys()),
                     "required": sorted(t.inputSchema.get("required") or [])} for t in tools}


def test_tools_igual_a_la_foto():
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    current = _current()
    assert list(current) == list(expected), "cambió el conjunto o el orden de las tools"
    assert current == expected
