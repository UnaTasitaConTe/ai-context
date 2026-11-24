"""Shim stdio -> servicio HTTP permanente de postgres-cache.

Claude Code y Kiro lanzan este proceso por sesión (stdio); el shim reenvía cada mensaje MCP
al servicio caliente (streamable-http) y devuelve sus respuestas tal cual. Las tools se
descubren del servicio, así que agregar tools al servidor no exige tocarlo.

Fase 10: sin el SDK `mcp` (solo biblioteca estándar, `mini_mcp`), para arrancar en menos de
1 s; si el servicio se reinicia, reabre la sesión y reintenta una vez.
"""
from __future__ import annotations

from . import config
from .mini_mcp import McpClient, run_relay

_READY_TIMEOUT_S = 30
_CALL_TIMEOUT_S = 120


def main() -> None:
    client = McpClient(config.HTTP_URL, config.AUTH_TOKEN, timeout=_CALL_TIMEOUT_S, retry_for=_READY_TIMEOUT_S)
    run_relay(client)


if __name__ == "__main__":
    main()
