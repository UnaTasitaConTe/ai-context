"""Shim stdio -> servicio HTTP permanente de postgres-cache.

Kiro lanza este proceso por sesión (stdio); el shim reenvía cada llamada al
servicio caliente (streamable-http) y re-expone sus tools tal cual. Las tools
se descubren dinámicamente, así que agregar tools al servidor no exige tocarlo.
"""
from __future__ import annotations

import asyncio

import mcp.types as types
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from . import config


async def _run() -> None:
    server: Server = Server(config.SERVER_NAME)
    headers = {"Authorization": f"Bearer {config.AUTH_TOKEN}"} if config.AUTH_TOKEN else None

    async with streamablehttp_client(config.HTTP_URL, headers=headers) as (read, write, _sid):
        async with ClientSession(read, write) as upstream:
            await upstream.initialize()
            tool_list = (await upstream.list_tools()).tools

            @server.list_tools()
            async def list_tools() -> list[types.Tool]:
                return tool_list

            @server.call_tool()
            async def call_tool(name: str, arguments: dict) -> list[types.ContentBlock]:
                result = await upstream.call_tool(name, dict(arguments or {}))
                return list(result.content)

            async with stdio_server() as (r, w):
                await server.run(r, w, server.create_initialization_options())


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
