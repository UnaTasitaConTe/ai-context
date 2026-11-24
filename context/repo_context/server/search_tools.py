"""Tools de búsqueda sobre el índice: recuperación progresiva, resumen y reindexado."""
from __future__ import annotations

from .. import metrics
from ..indexer import IndexLockedError, RootUnavailableError, index, stats
from ..retrieval import file_context, outline, search
from . import common
from .app import mcp
from .common import MAX_ARG_CHARS, MAX_QUERY_CHARS, MAX_RESPONSE_CHARS, MAX_RESULTS, bad_arg, clamp, instrumented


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
        return bad_arg("'query' no puede estar vacío.")
    if len(query) > MAX_QUERY_CHARS:
        return bad_arg(f"'query' excede {MAX_QUERY_CHARS} caracteres.")
    root, project, err = common.resolve(workspace, [
        ("kind", kind, MAX_ARG_CHARS), ("path_glob", path_glob, MAX_ARG_CHARS),
        ("workspace", workspace, MAX_ARG_CHARS)])
    if err:
        return err
    return {
        "project": project,
        **search(root, query, clamp(max_results, 1, MAX_RESULTS),
                 clamp(max_chars, 500, MAX_RESPONSE_CHARS),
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
        msg = common.check_str(name, val)
        if msg:
            return bad_arg(msg)
    if layout not in ("grouped", "flat"):
        return bad_arg("'layout' debe ser 'grouped' o 'flat'.")
    root, project, err = common.resolve(workspace, [])
    if err:
        return err
    return {"project": project,
            **outline(root, path_glob, clamp(max_symbols, 1, 500), include_docs,
                      clamp(offset, 0, 1_000_000), bool(signatures), layout)}


@mcp.tool()
@instrumented("get_file_context_tool")
def get_file_context_tool(
    path: str,
    max_chars: int = 8000,
    workspace: str | None = None,
) -> dict:
    """Recupera fragmentos indexados de una ruta relativa al repositorio activo."""
    root, project, err = common.resolve(workspace, [("path", path, 1000), ("workspace", workspace, 1000)])
    if err:
        return err
    return {"project": project,
            **file_context(root, path, clamp(max_chars, 500, MAX_RESPONSE_CHARS))}


@mcp.tool()
@instrumented("get_repo_overview")
def get_repo_overview(include_metrics: bool = False, workspace: str | None = None) -> dict:
    """Devuelve estadísticas del índice del repositorio del workspace activo.
    Con `include_metrics=True` añade latencias y tamaños de respuesta del
    servidor desde su arranque."""
    root, project, err = common.resolve(workspace, [("workspace", workspace, MAX_ARG_CHARS)])
    if err:
        return err
    out = {"project": project, "root": str(root), **stats(root)}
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
    root, project, err = common.resolve(workspace, [("workspace", workspace, MAX_ARG_CHARS)])
    if err:
        return err
    try:
        return {"project": project, "status": "ok", **index(root, full)}
    except IndexLockedError as exc:
        return {"project": project, "status": "locked", "message": str(exc)}
    except RootUnavailableError as exc:
        return {"project": project, "status": "unavailable", "message": str(exc)}
