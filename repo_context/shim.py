"""Shim stdio -> servicio HTTP permanente de repo-context.

Kiro lanza este proceso por sesión (transport stdio). El shim no carga el
modelo BM25. Solo:

  1. Detecta el workspace activo (cwd del proceso, que Kiro fija en la raíz del
     workspace) y lo resuelve a su ruta absoluta.
  2. Se conecta como cliente al servicio HTTP permanente (streamable-http),
     normalmente corriendo en Docker y caliente entre sesiones.
  3. Re-expone, por stdio, las mismas tools que publica el servicio, pero
     inyectando `workspace=<cwd>` en cada llamada. Así un único servicio
     permanente puede atender cualquier repositorio.
  4. Excepción: `reindex_tool` se ejecuta localmente (el servicio en Docker no
     monta los repositorios y no puede leer el código).

El proxy es dinámico: descubre las tools del servicio en el arranque, de modo
que al añadir tools nuevas al servidor no hay que tocar el shim.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.client.streamable_http import streamablehttp_client
from mcp import ClientSession

from . import config

# Workspace activo: cwd del proceso (Kiro lo fija en la raíz del workspace).
WORKSPACE = str(Path(os.getenv("REPO_CONTEXT_ROOT", ".")).resolve())


def _reindex_local(args: dict) -> dict:
    """Ejecuta `reindex_tool` en el host con las mismas reglas del servidor
    (proyecto registrado y habilitado, lock por repo, raíz accesible)."""
    from . import mcp_server
    return mcp_server.reindex_tool(full=bool(args.get("full", False)),
                                   workspace=args.get("workspace"))


async def _run() -> None:
    url = config.HTTP_URL
    server: Server = Server(config.MCP_SERVER_NAME)

    headers = {"Authorization": f"Bearer {config.AUTH_TOKEN}"} if config.AUTH_TOKEN else None

    async with streamablehttp_client(url, headers=headers) as (read, write, _get_session_id):
        async with ClientSession(read, write) as upstream:
            await upstream.initialize()
            tool_list = (await upstream.list_tools()).tools

            @server.list_tools()
            async def list_tools() -> list[types.Tool]:
                # Se exponen tal cual las del servicio (incluyen el parámetro
                # opcional `workspace`, que el shim rellena automáticamente).
                return tool_list

            @server.call_tool()
            async def call_tool(name: str, arguments: dict) -> list[types.ContentBlock]:
                args = dict(arguments or {})
                # Inyecta el workspace del shim salvo que ya venga uno explícito.
                args.setdefault("workspace", WORKSPACE)
                if name == "reindex_tool":
                    # El servicio en Docker no monta los repos: el reindexado se
                    # hace aquí, en el host, que sí lee el código.
                    result = await asyncio.to_thread(_reindex_local, args)
                    return [types.TextContent(type="text",
                                              text=json.dumps(result, ensure_ascii=False))]
                result = await upstream.call_tool(name, args)
                return list(result.content)

            opts = server.create_initialization_options()
            async with stdio_server() as (read_stream, write_stream):
                await server.run(read_stream, write_stream, opts)


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
