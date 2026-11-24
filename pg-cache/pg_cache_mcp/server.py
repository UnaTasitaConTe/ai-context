"""Servidor MCP: PostgreSQL de solo lectura con caché en Valkey e índice semántico del esquema."""
import hmac
import logging
import sys
import threading

import redis

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from . import config, core, semantic

log = logging.getLogger("pg_cache_mcp.server")
mcp = FastMCP(
    config.SERVER_NAME,
    host=config.HTTP_HOST,
    port=config.HTTP_PORT,
    # Protección contra DNS rebinding: solo Host/Origin de loopback.
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*"],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*"],
    ),
)


def _safe(fn, *args, **kwargs) -> dict:
    """Convierte errores en respuestas genéricas (sin filtrar DSN ni trazas)."""
    try:
        return fn(*args, **kwargs)
    except core.QueryRejected as exc:
        return {"status": "invalid_argument", "message": str(exc)}
    except semantic.SemanticUnavailable as exc:
        return {"status": "unavailable", "message": str(exc)}
    except redis.ResponseError as exc:
        # Errores de Valkey (p. ej. ACL o índice): no contienen credenciales.
        log.exception("Error de Valkey")
        return {"status": "error", "message": f"Valkey: {exc}"}
    except Exception as exc:
        log.exception("Fallo en consulta")
        # Mensaje de PostgreSQL (diag) si existe; nunca el DSN.
        detail = getattr(getattr(exc, "diag", None), "message_primary", None)
        return {"status": "error", "message": detail or "Error interno. Revise los logs."}


@mcp.tool()
def pg_query(sql: str, params: list | None = None, ttl_seconds: int | None = None,
             max_rows: int | None = None, refresh: bool = False,
             database: str | None = None) -> dict:
    """Ejecuta una consulta SELECT de solo lectura en PostgreSQL con caché en Valkey.

    Flujo cache-aside: si el resultado está en Valkey responde al instante
    (`cache: "hit"`); si no, consulta PostgreSQL y guarda el resultado con TTL
    (`cache: "miss"`). Use `refresh=True` para saltar la caché y volver a cargarla.

    - sql: una sola sentencia SELECT o WITH (CTE); JOIN y subconsultas permitidos.
      Prohibido todo lo que modifique datos/estructura/permisos, comentarios y funciones de sistema peligrosas. Use `%s`
      como marcador y pase los valores en `params` (nunca concatene valores).
      Si usa `params`, escriba un `%` literal como `%%`.
    - database: alias de la base (ver pg_list_databases). Opcional si hay una sola.
    - ttl_seconds: vida de la caché (por defecto 3600, máximo 86400).
    - max_rows: tope de filas devueltas (máximo 500); `truncated` indica si hubo más.
    Prefiera SELECT con columnas y LIMIT explícitos en vez de SELECT * masivos.
    """
    return _safe(core.run_query, sql, params, ttl_seconds, max_rows, refresh, database)


@mcp.tool()
def pg_list_databases() -> dict:
    """Lista los alias de bases PostgreSQL configurados (PG_MCP_DSN_<ALIAS> en .env).
    Use el alias en el parámetro `database` de las demás herramientas."""
    return {"status": "ok", "databases": sorted(config.databases())}


@mcp.tool()
def pg_describe_schema(schema: str = "public", table: str | None = None,
                       database: str | None = None) -> dict:
    """Lista tablas y columnas (nombre, tipo, nullable) de un esquema de PostgreSQL.
    Úsela ANTES de pg_query para conocer la estructura. Resultado cacheado."""
    sql = ("SELECT table_name, column_name, data_type, is_nullable "
           "FROM information_schema.columns WHERE table_schema = %s")
    params = [schema]
    if table:
        sql += " AND table_name = %s"
        params.append(table)
    sql += " ORDER BY table_name, ordinal_position"
    return _safe(core.run_query, sql, params, 3600, config.MAX_ROWS, False, database)


@mcp.tool()
def pg_find_tables(question: str, database: str | None = None, top_k: int = 5,
                   schema: str | None = None) -> dict:
    """Busca por SIGNIFICADO qué tablas responden una pregunta (índice vectorial del esquema).

    Úsela PRIMERO cuando no sepa en qué tabla está un dato, p. ej.
    "rendimientos diarios de los fideicomisos" o "dónde se guardan los retiros".
    Devuelve las tablas candidatas con columnas, tipos, PK, FK y filas estimadas,
    listas para escribir el SQL de pg_query. Solo indexa estructura, nunca datos.

    - question: pregunta en lenguaje natural (español o inglés).
    - schema: limita la búsqueda a un esquema (opcional).
    - top_k: número de tablas (máximo 20).
    Si la base aún no tiene índice, se construye automáticamente la primera vez.
    """
    return _safe(semantic.find_tables, question, database, top_k, schema)


@mcp.tool()
def pg_index_schema(database: str | None = None) -> dict:
    """(Re)construye el índice semántico del esquema de una base.
    Úsela cuando se agreguen o cambien tablas/columnas. Solo lee el catálogo."""
    return _safe(semantic.build_index, database)


@mcp.tool()
def pg_cache_invalidate(sql: str | None = None, params: list | None = None,
                        database: str | None = None) -> dict:
    """Invalida la caché: de una consulta concreta (`sql` + `params` idénticos a
    los usados) o, sin `sql`, de todos los resultados (de `database` si se indica, o de todas las bases).
    Úsela cuando sepa que los datos de origen cambiaron."""
    return _safe(core.invalidate, sql, params, database)


@mcp.tool()
def pg_cache_stats() -> dict:
    """Aciertos/fallos acumulados de la caché y ratio de aciertos."""
    return _safe(core.stats)


class BearerAuthMiddleware:
    """ASGI: exige `Authorization: Bearer <token>` salvo en /healthz."""

    def __init__(self, app, token: str):
        self.app = app
        self._token = token.encode()

    async def _respond(self, send, status, body, headers=()):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), *headers]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope.get("path") == "/healthz":
            await self._respond(send, 200, b'{"status":"ok"}')
            return
        supplied = next((v for k, v in scope.get("headers", []) if k == b"authorization"), b"")
        prefix = b"Bearer "
        if not (supplied.startswith(prefix)
                and hmac.compare_digest(supplied[len(prefix):], self._token)):
            await self._respond(send, 401, b'{"error":"unauthorized"}',
                                headers=[(b"www-authenticate", b'Bearer realm="postgres-cache"')])
            return
        await self.app(scope, receive, send)


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if config.TRANSPORT != "streamable-http":
        mcp.run(transport="stdio")
        return
    if not config.AUTH_TOKEN or len(config.AUTH_TOKEN) < 24:
        sys.exit("PG_MCP_AUTH_TOKEN es obligatorio (mínimo 24 caracteres) en modo "
                 "streamable-http. Defínalo en .env.")
    import uvicorn
    if config.EMBED_WARM_ON_START:
        threading.Thread(target=semantic.warm, name="embed-warm", daemon=True).start()
    if config.EMBED_IDLE_MINUTES > 0:
        threading.Thread(target=semantic.idle_unloader, name="embed-unloader", daemon=True).start()
    app = BearerAuthMiddleware(mcp.streamable_http_app(), config.AUTH_TOKEN)
    uvicorn.run(app, host=config.HTTP_HOST, port=config.HTTP_PORT, log_level="info")


if __name__ == "__main__":
    main()