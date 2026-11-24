"""Estado en una sola llamada (Fase 9): lo usa el hook SessionStart."""
from __future__ import annotations

from . import common, engines
from .app import mcp
from .common import MAX_ARG_CHARS, instrumented, log


@mcp.tool()
@instrumented("ai_context_status_tool")
def ai_context_status_tool(workspace: str | None = None) -> dict:
    """Resumen de IA Context para el proyecto del workspace, en una sola llamada:
    propuestas de memoria pendientes, memorias aprobadas desactualizadas, operaciones del
    ledger que necesitan atención, aprobaciones y revocaciones de las últimas 24 h y estado
    del grafo."""
    _, project, err = common.resolve(workspace, [("workspace", workspace, MAX_ARG_CHARS)])
    if err:
        return err
    mem = engines.memory()
    if mem is None:
        return common.unavailable(project, "El estado")
    from memory_engine import GLOBAL_SCOPE
    scopes = (f"project:{project}", GLOBAL_SCOPE)
    out = {"project": project, "status": "ok"}

    def part(name, fn):
        try:
            out[name] = fn()
        except Exception:  # noqa: BLE001 - una parte no tumba el resumen
            log.exception("ai_context_status_tool: %s", name)
            out[name] = None

    def stale():
        from invalidation_engine import memory_subject
        inv = engines.invalidation()
        approved = mem.approved_current(scopes)
        if inv is None or not approved:
            return 0
        states = inv.evaluate([memory_subject(m, v) for m, v in approved])
        return sum(1 for s in states.values() if s["state"] == "stale")

    part("proposals_pending", lambda: len(mem.proposals(scopes, state="proposed", limit=50)))
    part("stale_memories", stale)
    part("ledger_attention", lambda: len(engines.ledger().history(f"project:{project}", attention=True, limit=100)))
    part("recent_24h", lambda: mem.recent(24))
    part("graph", lambda: engines.graph().status(project))
    return out
