"""Execution Ledger (Fase 3): adaptador MCP del módulo `execution_ledger`."""
from __future__ import annotations

from typing import Any

from . import common, engines
from .app import mcp
from .common import MAX_ARG_CHARS, clamp, instrumented


def _ledger_call(workspace, checks, fn):
    """Valida argumentos, resuelve el scope del proyecto del workspace y traduce
    los errores de contrato del ledger a respuestas estables."""
    _, project, err = common.resolve(workspace, [("workspace", workspace, MAX_ARG_CHARS), *checks])
    if err:
        return err
    ledger = engines.ledger()
    if ledger is None:
        return common.unavailable(project, "El ledger")
    from execution_ledger import LedgerError
    scope = f"project:{project}"
    try:
        out = fn(ledger, scope)
    except LedgerError as exc:
        return {"project": project, "status": "error", "code": exc.code, "message": exc.message}
    return {"project": project, "scope": scope, **out}


@mcp.tool()
@instrumented("ledger_reserve_tool")
def ledger_reserve_tool(
    idempotency_key: str,
    operation_type: str,
    op_class: str,
    request: Any = None,
    lease_seconds: int = 300,
    summary: str | None = None,
    client: str | None = None,
    workspace: str | None = None,
) -> dict:
    """Consulta y reserva una operación ANTES de ejecutarla (Execution Ledger).

    `idempotency_key` identifica la operación dentro del proyecto; `request` son
    sus parámetros (solo se guarda su hash). `op_class`: `safe` (repetir no tiene
    efectos), `verifiable` (el resultado se puede comprobar) o `non_idempotent`.
    Decisiones: `reserved` (ejecútela: devuelve attempt_id y fencing_token),
    `in_progress`, `already_succeeded` (no la repita), `conflict` (misma clave con
    otro request) o `needs_reconciliation` (no la ejecute). Tras `reserved`:
    `ledger_start_tool`, `ledger_heartbeat_tool` si dura más que el lease, y
    `ledger_complete_tool`. Sin exactly-once: solo protege si se consulta antes.
    """
    checks = [("idempotency_key", idempotency_key, 200), ("operation_type", operation_type, 64),
              ("op_class", op_class, 32), ("summary", summary, 2000), ("client", client, 64)]
    return _ledger_call(workspace, checks, lambda lg, scope: lg.reserve(
        scope, idempotency_key, operation_type, op_class, request=request,
        lease_seconds=lease_seconds, summary=summary, client=client, holder=client))


@mcp.tool()
@instrumented("ledger_start_tool")
def ledger_start_tool(attempt_id: str, fencing_token: int, lease_seconds: int | None = None,
                      workspace: str | None = None) -> dict:
    """Marca como iniciado (`running`) un intento reservado. Llámela justo antes de ejecutar."""
    return _ledger_call(workspace, [("attempt_id", attempt_id, 64)], lambda lg, scope: lg.start(
        scope, attempt_id, fencing_token, lease_seconds))


@mcp.tool()
@instrumented("ledger_heartbeat_tool")
def ledger_heartbeat_tool(attempt_id: str, fencing_token: int, lease_seconds: int = 300,
                          workspace: str | None = None) -> dict:
    """Renueva el lease de un intento en curso. Si vence sin renovar, la operación
    pasa a `abandoned` (safe) o `unknown` (resto)."""
    return _ledger_call(workspace, [("attempt_id", attempt_id, 64)], lambda lg, scope: lg.heartbeat(
        scope, attempt_id, fencing_token, lease_seconds))


@mcp.tool()
@instrumented("ledger_complete_tool")
def ledger_complete_tool(attempt_id: str, fencing_token: int, outcome: str, result: Any = None,
                         error: str | None = None, workspace: str | None = None) -> dict:
    """Cierra un intento con `outcome` = `succeeded` o `failed`. `result` y `error`
    se guardan redactados (sin secretos) y limitados a 8 KB. Un fencing_token
    obsoleto devuelve `stale_attempt` y no cambia nada."""
    return _ledger_call(workspace, [("attempt_id", attempt_id, 64), ("outcome", outcome, 32)],
                        lambda lg, scope: lg.complete(scope, attempt_id, fencing_token, outcome,
                                                      result=result, error=error))


@mcp.tool()
@instrumented("ledger_resolve_tool")
def ledger_resolve_tool(operation_id: str, outcome: str, evidence: str,
                        workspace: str | None = None) -> dict:
    """Resuelve una operación `verifiable` en `unknown` tras comprobar su estado real.
    `outcome` = `succeeded` o `failed`; `evidence` describe la comprobación. Las
    `non_idempotent` solo las resuelve una persona."""
    return _ledger_call(workspace, [("operation_id", operation_id, 64), ("outcome", outcome, 32),
                                    ("evidence", evidence, 8000)],
                        lambda lg, scope: lg.resolve(operation_id, outcome, evidence, actor="client",
                                                     scope=scope))


@mcp.tool()
@instrumented("ledger_get_tool")
def ledger_get_tool(idempotency_key: str | None = None, operation_id: str | None = None,
                    workspace: str | None = None) -> dict:
    """Devuelve una operación del proyecto con sus intentos y eventos, por
    `idempotency_key` u `operation_id`."""
    def fn(lg, scope):
        op = lg.get(scope, idempotency_key=idempotency_key, operation_id=operation_id)
        return {"status": "ok", "operation": op} if op else {"status": "not_found"}
    return _ledger_call(workspace, [("idempotency_key", idempotency_key, 200),
                                    ("operation_id", operation_id, 64)], fn)


@mcp.tool()
@instrumented("ledger_history_tool")
def ledger_history_tool(state: str | None = None, operation_type: str | None = None,
                        limit: int = 20, offset: int = 0, workspace: str | None = None) -> dict:
    """Lista las operaciones del proyecto, de la más reciente a la más antigua,
    filtrando opcionalmente por `state` u `operation_type` (máximo 100 por página)."""
    def fn(lg, scope):
        ops = lg.history(scope, state=state, operation_type=operation_type,
                         limit=clamp(limit, 1, 100), offset=clamp(offset, 0, 1_000_000))
        return {"status": "ok", "operations": ops}
    return _ledger_call(workspace, [("state", state, 32), ("operation_type", operation_type, 64)], fn)
