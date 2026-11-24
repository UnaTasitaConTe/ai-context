"""Graph Engine (Fase 6): grafo de relaciones y análisis de impacto."""
from __future__ import annotations

from . import common, engines
from .app import mcp
from .common import MAX_ARG_CHARS, bad_arg, clamp, instrumented


def _graph_call(workspace, checks, fn):
    _, project, err = common.resolve(workspace, [("workspace", workspace, MAX_ARG_CHARS), *checks])
    if err:
        return err
    engine = engines.graph()
    if engine is None:
        return common.unavailable(project, "El Graph Engine")
    from graph_engine import APPROX_NOTICE, GraphError
    try:
        out = fn(engine, project)
    except GraphError as exc:
        return {"project": project, "status": "error", "code": exc.code, "message": exc.message}
    return {"project": project, "status": "ok", "notice": APPROX_NOTICE, **out}


def _edge_types_arg(edge_types):
    if edge_types is None:
        return None, None
    if not isinstance(edge_types, list) or not all(isinstance(t, str) and len(t) <= 20 for t in edge_types):
        return None, bad_arg("'edge_types' debe ser una lista de tipos de arista.")
    return edge_types, None


@mcp.tool()
@instrumented("graph_impact_tool")
def graph_impact_tool(target: str, depth: int = 2, include_low: bool = False,
                      edge_types: list[str] | None = None, limit: int = 100,
                      workspace: str | None = None) -> dict:
    """Análisis de impacto: qué depende de `target` (nombre de tipo, nombre calificado o
    ruta de archivo), siguiendo aristas entrantes hasta `depth` niveles (1 a 4).

    Tipos de arista: handles (handler → comando/consulta), implements, inherits, uses,
    tests, imports (TypeScript) y resolves (GraphQL → C#, heurística). Cada dependiente
    trae la arista que lo une, con ruta y línea como evidencia. Por defecto se omiten las
    aristas de confianza `low` (ambiguas); `include_low=true` las incluye. El grafo es
    aproximado (regex): confirme en el código.
    """
    types, err = _edge_types_arg(edge_types)
    if err:
        return err
    return _graph_call(workspace, [("target", target, 300)], lambda g, p: g.impact(
        p, target, depth=clamp(depth, 1, 4), include_low=include_low, edge_types=types,
        limit=clamp(limit, 1, 300)))


@mcp.tool()
@instrumented("graph_neighbors_tool")
def graph_neighbors_tool(target: str, direction: str = "both", edge_types: list[str] | None = None,
                         include_low: bool = True, limit: int = 100, workspace: str | None = None) -> dict:
    """Aristas directas de un tipo o archivo: entrantes (`in`), salientes (`out`) o ambas,
    con su evidencia (ruta y línea) y confianza."""
    types, err = _edge_types_arg(edge_types)
    if err:
        return err
    return _graph_call(workspace, [("target", target, 300), ("direction", direction, 8)],
                       lambda g, p: g.neighbors(p, target, direction=direction, edge_types=types,
                                                include_low=include_low, limit=clamp(limit, 1, 300)))


@mcp.tool()
@instrumented("graph_status_tool")
def graph_status_tool(build: bool = False, workspace: str | None = None) -> dict:
    """Estado del grafo del proyecto: si está construido, para qué index_version, conteos y
    si está desactualizado. Con `build=true` lo construye o actualiza ahora."""
    def fn(g, p):
        if build:
            g.ensure_built(p)
        return g.status(p)
    return _graph_call(workspace, [], fn)
