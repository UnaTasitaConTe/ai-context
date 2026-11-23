import functools
import hmac
import json
import logging
import sys
import threading
import time
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from .core import (search, file_context, stats, outline, index, IndexLockedError,
                   RootUnavailableError,
                   warm, loaded_repo_ids, index_is_stale, has_index, repo_id)
from . import registry
from . import config
from . import metrics

log = logging.getLogger("repo_context.server")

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

# Workspace por defecto (modo stdio clásico): se inyecta vía REPO_CONTEXT_ROOT
# (".": el cwd del servidor es la raíz del workspace). En modo HTTP permanente
# el workspace llega por llamada (parámetro `workspace`), porque un mismo
# servidor sirve a varios repos. Se admite el alias histórico FVP_REPO_ROOT.
DEFAULT_WORKSPACE = config.workspace_root()

# Límites de entrada (defensa en profundidad frente a argumentos abusivos).
_MAX_QUERY_CHARS = 500
_MAX_ARG_CHARS = 300
_MAX_RESULTS = 20
_MAX_RESPONSE_CHARS = 30_000


def _clamp(value, lo, hi):
    try:
        return max(lo, min(int(value), hi))
    except (TypeError, ValueError):
        return lo


def _bad_arg(message):
    return {"status": "invalid_argument", "message": message}


def _check_str(name, value, limit=_MAX_ARG_CHARS):
    """Devuelve un mensaje de error si `value` es una cadena demasiado larga."""
    if value is not None and (not isinstance(value, str) or len(value) > limit):
        return f"'{name}' debe ser texto de hasta {limit} caracteres."
    return None


def instrumented(tool_name):
    """Mide latencia y tamaño de respuesta, y convierte excepciones internas en
    una respuesta de error genérica (sin filtrar trazas ni rutas internas)."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            t0 = time.perf_counter()
            ok, result = True, None
            try:
                result = fn(*args, **kwargs)
                ok = not (isinstance(result, dict) and result.get("status") == "error")
            except Exception:
                log.exception("Fallo en %s", tool_name)
                ok = False
                result = {"status": "error",
                          "message": "Error interno del servicio de contexto. "
                                     "Revise los logs del servidor."}
            ms = (time.perf_counter() - t0) * 1000
            try:
                chars = len(json.dumps(result, ensure_ascii=False, default=str))
            except Exception:
                chars = 0
            project = result.get("project") if isinstance(result, dict) else None
            metrics.record(tool_name, ms, chars, ok, project if isinstance(project, str) else None)
            return result
        return wrapper
    return deco


def _active_project(workspace: str | None = None):
    """Resuelve el proyecto del workspace indicado contra el registro central.

    `workspace` permite que un servidor HTTP permanente atienda cualquier repo
    (lo envía el cliente/shim en cada llamada). Si no se pasa, se usa el
    workspace por defecto del proceso (modo stdio).

    Devuelve (root, info). Nunca recurre a un 'último proyecto' global: si el
    workspace no está dentro de la raíz o no está registrado, no se usa memoria.
    """
    ws = registry.normalize(workspace) if workspace else DEFAULT_WORKSPACE
    if not registry.is_within_root(ws):
        return None, {
            "status": "out_of_scope",
            "message": (
                f"El workspace {ws} está fuera de la raíz configurada "
                f"{registry.normalize(registry.REPOSITORY_ROOT)}."
            ),
        }
    project = registry.find_for_workspace(ws)
    if not project:
        return None, {
            "status": "unregistered",
            "message": (
                f"El workspace {ws} está dentro de la raíz pero no está "
                "registrado en projects.json. Regístrelo con register-project.ps1."
            ),
        }
    if not project.get("enabled", True):
        return None, {"status": "disabled",
                      "message": f"El proyecto {project['id']} está deshabilitado."}
    return Path(project["root"]), {"status": "active", "project": project}


@mcp.tool()
@instrumented("search_context_tool")
def search_context_tool(
    query: str,
    max_results: int = 5,
    max_chars: int = 10000,
    exclude_tests: bool = False,
    kind: str | None = None,
    path_glob: str | None = None,
    workspace: str | None = None,
) -> dict:
    """Busca fragmentos relevantes del repositorio del workspace activo.

    Usa ranking híbrido BM25 con señales de símbolo, ruta y frase. Los chunks
    de código C# se parten por símbolo (clase/método), de modo que cada
    resultado es una unidad completa con metadatos `kind`/`symbol`/`is_test`.
    Markdown se parte por sección (`kind='section'`).

    Parámetros de filtrado (opcionales):
      - exclude_tests: descarta archivos de prueba del resultado.
      - kind: filtra por tipo de símbolo ('class', 'interface', 'record',
        'struct', 'enum', 'method', 'section').
      - path_glob: patrón glob sobre la ruta (p. ej. 'src/Modules/Reports/**').
      - workspace: ruta del workspace activo (uso interno del shim; en modo
        stdio se omite y se usa el workspace del proceso).
    """
    if not isinstance(query, str) or not query.strip():
        return _bad_arg("'query' no puede estar vacío.")
    if len(query) > _MAX_QUERY_CHARS:
        return _bad_arg(f"'query' excede {_MAX_QUERY_CHARS} caracteres.")
    for name, val in (("kind", kind), ("path_glob", path_glob), ("workspace", workspace)):
        err = _check_str(name, val)
        if err:
            return _bad_arg(err)
    root, info = _active_project(workspace)
    if root is None:
        return info
    return {
        "project": info["project"]["id"],
        **search(root, query, _clamp(max_results, 1, _MAX_RESULTS),
                 _clamp(max_chars, 500, _MAX_RESPONSE_CHARS),
                 exclude_tests=exclude_tests, kind=kind, path_glob=path_glob),
    }


@mcp.tool()
@instrumented("get_outline_tool")
def get_outline_tool(
    path_glob: str | None = None,
    max_symbols: int = 150,
    include_docs: bool = False,
    offset: int = 0,
    signatures: bool = False,
    layout: str = "grouped",
    workspace: str | None = None,
) -> dict:
    """Esqueleto de símbolos (nivel 1: descubrimiento), sin cuerpos.

    Use SIEMPRE `path_glob` (p. ej. 'src/Modules/Configuracion/Application/**'):
    el repo tiene miles de símbolos y sin filtro solo verá la primera página.
    Pagine con `offset` (`next_offset` indica el siguiente). `signatures=True`
    añade la declaración de cada símbolo. Para ver código use después
    search_context_tool (nivel 2) o get_file_context_tool (nivel 3).
    `layout`: 'grouped' (por archivo, compacto) o 'flat' (lista original).
    Máximo 500 símbolos por página; las secciones .md requieren include_docs."""
    for name, val in (("path_glob", path_glob), ("workspace", workspace)):
        err = _check_str(name, val)
        if err:
            return _bad_arg(err)
    if layout not in ("grouped", "flat"):
        return _bad_arg("'layout' debe ser 'grouped' o 'flat'.")
    root, info = _active_project(workspace)
    if root is None:
        return info
    return {"project": info["project"]["id"],
            **outline(root, path_glob, _clamp(max_symbols, 1, 500), include_docs,
                      _clamp(offset, 0, 1_000_000), bool(signatures), layout)}


@mcp.tool()
@instrumented("get_file_context_tool")
def get_file_context_tool(
    path: str,
    max_chars: int = 8000,
    workspace: str | None = None,
) -> dict:
    """Recupera fragmentos indexados de una ruta relativa al repositorio activo."""
    for name, val in (("path", path), ("workspace", workspace)):
        err = _check_str(name, val, 1000)
        if err:
            return _bad_arg(err)
    root, info = _active_project(workspace)
    if root is None:
        return info
    return {"project": info["project"]["id"],
            **file_context(root, path, _clamp(max_chars, 500, _MAX_RESPONSE_CHARS))}


@mcp.tool()
@instrumented("get_repo_overview")
def get_repo_overview(include_metrics: bool = False, workspace: str | None = None) -> dict:
    """Devuelve estadísticas del índice del repositorio del workspace activo.
    Con `include_metrics=True` añade latencias y tamaños de respuesta del
    servidor desde su arranque."""
    err = _check_str("workspace", workspace)
    if err:
        return _bad_arg(err)
    root, info = _active_project(workspace)
    if root is None:
        return info
    out = {"project": info["project"]["id"], "root": str(root), **stats(root)}
    if include_metrics:
        out["metrics"] = metrics.snapshot()
    return out


@mcp.tool()
@instrumented("reindex_tool")
def reindex_tool(full: bool = False, workspace: str | None = None) -> dict:
    """Reindexa el repositorio del workspace activo contra Valkey.

    Actualiza el índice de búsqueda de forma incremental (solo archivos cuyo
    contenido cambió) para que las búsquedas reflejen el estado actual del
    código. Use `full=True` para forzar un reindexado completo. Si otro
    proceso ya está indexando el mismo repo, devuelve estado `locked`.
    """
    err = _check_str("workspace", workspace)
    if err:
        return _bad_arg(err)
    root, info = _active_project(workspace)
    if root is None:
        return info
    try:
        return {"project": info["project"]["id"], "status": "ok", **index(root, full)}
    except IndexLockedError as exc:
        return {"project": info["project"]["id"], "status": "locked",
                "message": str(exc)}
    except RootUnavailableError as exc:
        return {"project": info["project"]["id"], "status": "unavailable",
                "message": str(exc)}


# --------------------------------------------------------------------------- #
# Precalentamiento de modelos (solo servicio permanente)
# --------------------------------------------------------------------------- #
def _warm_worker(stop: threading.Event) -> None:
    """Carga los modelos al arrancar y los refresca cuando cambia el índice."""
    first = True
    while not stop.is_set():
        try:
            for project in registry.list_projects():
                if stop.is_set():
                    return
                if not project.get("enabled", True):
                    continue
                root = Path(project["root"])
                try:
                    if first:
                        if has_index(root):
                            info = warm(root)
                            log.info("warm %s: %s", project["id"], info)
                    elif repo_id(root) in loaded_repo_ids() and index_is_stale(root):
                        info = warm(root)
                        log.info("refresh %s: %s", project["id"], info)
                except Exception:
                    log.exception("warm falló para %s", project.get("id"))
        except Exception:
            log.exception("warm worker")
        first = False
        stop.wait(config.WARM_INTERVAL_SECONDS)


# --------------------------------------------------------------------------- #
# Autenticación del endpoint HTTP
# --------------------------------------------------------------------------- #
class BearerAuthMiddleware:
    """Middleware ASGI: exige `Authorization: Bearer <token>` en todo el
    tráfico HTTP salvo `/healthz` (solo responde 'ok', sin datos)."""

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
        supplied = b""
        for key, value in scope.get("headers", []):
            if key == b"authorization":
                supplied = value
                break
        prefix = b"Bearer "
        ok = supplied.startswith(prefix) and hmac.compare_digest(
            supplied[len(prefix):], self._token)
        if not ok:
            await self._respond(
                send, 401, b'{"error":"unauthorized"}',
                headers=[(b"www-authenticate", b'Bearer realm="repo-context"')])
            return
        await self.app(scope, receive, send)


def main():
    """Punto de entrada. El transport se elige por REPO_CONTEXT_TRANSPORT
    ('stdio' por defecto, o 'streamable-http' para el servicio permanente)."""
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if config.TRANSPORT != "streamable-http":
        mcp.run(transport=config.TRANSPORT)
        return

    if not config.AUTH_TOKEN or len(config.AUTH_TOKEN) < 24:
        sys.exit("REPO_CONTEXT_AUTH_TOKEN es obligatorio (mínimo 24 caracteres) "
                 "en modo streamable-http. Defínalo en .env.")

    # Persistencia SQLite (Fase 2): solo si el despliegue define la ruta. Si la base
    # o las migraciones fallan, el servicio no arranca.
    from shared import config as shared_config
    if shared_config.DB_PATH:
        from shared import db
        try:
            state = db.init()
        except Exception as exc:  # noqa: BLE001
            sys.exit(f"SQLite no disponible en {shared_config.DB_PATH}: {exc}")
        log.info("SQLite listo: %s, esquema %s, migraciones aplicadas %s",
                 shared_config.DB_PATH, state["schema_version"], state["applied"])

    import uvicorn
    app = BearerAuthMiddleware(mcp.streamable_http_app(), config.AUTH_TOKEN)
    if config.WARM_ON_START:
        threading.Thread(target=_warm_worker, args=(threading.Event(),),
                         name="warm-worker", daemon=True).start()
    uvicorn.run(app, host=config.HTTP_HOST, port=config.HTTP_PORT, log_level="info")


if __name__ == "__main__":
    main()
