"""Instancia FastMCP del servicio; los módulos de tools se registran en ella."""
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from .. import config

mcp = FastMCP(
    config.MCP_SERVER_NAME,
    host=config.HTTP_HOST,
    port=config.HTTP_PORT,
    # Protección contra DNS rebinding: solo se aceptan las cabeceras Host/Origin
    # de la lista permitida (por defecto, loopback).
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=config.ALLOWED_HOSTS,
        allowed_origins=[
            "http://127.0.0.1:*", "http://localhost:*",
        ],
    ),
)
