"""Execution Ledger: reservas idempotentes, leases con fencing e historial.

Reglas en docs/fase3-plan.md (sección 3.3). Toda operación pública abre su propia
conexión y trabaja dentro de una transacción BEGIN IMMEDIATE, así que es segura con
varios hilos y procesos. Sin exactly-once: el ledger solo conoce lo que el cliente
reporta. No depende del transporte MCP.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from shared import db
from shared.redaction import redact

STATES = ("reserved", "running", "succeeded", "failed", "unknown", "abandoned")
LIVE = ("reserved", "running")
CLASSES = ("safe", "verifiable", "non_idempotent")

MAX_KEY = 200
MAX_REQUEST = 64 * 1024
MAX_SUMMARY = 500
MAX_TEXT = 8 * 1024
MIN_LEASE_S, MAX_LEASE_S = 10, 3600
MAX_PAGE = 100
_TYPE_RE = re.compile(r"^[a-z0-9_.:-]{1,64}$")


class LedgerError(Exception):
    """Error de contrato: `code` es estable y se devuelve al cliente."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def request_hash(request: Any) -> str:
    """SHA-256 del JSON canónico: independiente del orden de las claves."""
    try:
        raw = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise LedgerError("invalid_argument", f"'request' no es serializable a JSON: {exc}") from exc
    if len(raw.encode("utf-8")) > MAX_REQUEST:
        raise LedgerError("invalid_argument", f"'request' supera {MAX_REQUEST} bytes.")
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _clip(text: str | None, limit: int) -> str | None:
    """Redacta y limita el texto libre antes de persistirlo."""
    if text is None:
        return None
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False, default=str)
    text = redact(text)
    if len(text) > limit:
        text = text[:limit] + " ...[truncado]"
    return text


def _lease_ms(lease_seconds: int) -> int:
    if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool) \
            or not MIN_LEASE_S <= lease_seconds <= MAX_LEASE_S:
        raise LedgerError("invalid_argument",
                          f"'lease_seconds' debe ser un entero entre {MIN_LEASE_S} y {MAX_LEASE_S}.")
    return lease_seconds * 1000


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _row(cur, row) -> dict:
    return {d[0]: v for d, v in zip(cur.description, row)}


def _validate_reserve(idempotency_key, operation_type, op_class) -> None:
    if not isinstance(idempotency_key, str) or not 0 < len(idempotency_key) <= MAX_KEY:
        raise LedgerError("invalid_argument", f"'idempotency_key' debe tener entre 1 y {MAX_KEY} caracteres.")
    if not isinstance(operation_type, str) or not _TYPE_RE.match(operation_type):
        raise LedgerError("invalid_argument", "'operation_type' debe cumplir [a-z0-9_.:-]{1,64}.")
    if op_class not in CLASSES:
        raise LedgerError("invalid_argument", f"'op_class' debe ser uno de {', '.join(CLASSES)}.")


def _can_retry(op: dict) -> bool:
    return op["state"] == "abandoned" or (op["state"] == "failed" and op["op_class"] != "non_idempotent")


def _reconciliation_message(op: dict) -> str:
    if op["op_class"] == "verifiable" and op["state"] == "unknown":
        return "Operación verifiable en unknown: compruebe el estado real y use ledger_resolve_tool."
    return ("Operación non_idempotent: solo una persona la resuelve "
            "(.\\ai-context.ps1 ledger -Operation <id> -Resolve ...).")


def _check_resolvable(actor: str, op: dict) -> None:
    if actor == "client" and not (op["state"] == "unknown" and op["op_class"] == "verifiable"):
        raise LedgerError("not_allowed", "El cliente solo resuelve operaciones verifiable en unknown.")
    if actor == "human" and op["state"] not in ("unknown", "failed"):
        raise LedgerError("not_allowed", f"La operación está en '{op['state']}'; no requiere resolución.")


def _history_filters(scope, state, operation_type, attention) -> tuple[list[str], list]:
    filters = ((scope is not None, "scope = ?", scope),
               (bool(state), "state = ?", state),
               (bool(operation_type), "operation_type = ?", operation_type))
    where = [clause for active, clause, _ in filters if active]
    args = [value for active, _, value in filters if active]
    if attention:
        where.append("(state = 'unknown' OR (state = 'failed' AND op_class = 'non_idempotent'))")
    return where, args


@dataclass(frozen=True)
class _ReserveRequest:
    scope: str
    idempotency_key: str
    operation_type: str
    op_class: str
    request_hash: str
    lease_ms: int
    holder: str | None
    client: str | None
    summary: str | None


class Ledger:
    def __init__(self, path=None, clock: Callable[[], int] | None = None):
        self.path = path
        self.clock = clock or (lambda: int(time.time() * 1000))

    # ------------------------------------------------------------------ #
    # Infraestructura
    # ------------------------------------------------------------------ #
    def _connect(self):
        return db.connect(self.path)

    def _tx(self, fn):
        conn = self._connect()
        try:
            with db.write_tx(conn):
                now = self.clock()
                self._expire_due(conn, now)
                return fn(conn, now)
        finally:
            conn.close()

    @staticmethod
    def _event(conn, op_id, attempt_id, now, type_, from_state, to_state, actor, detail=None):
        conn.execute(
            "INSERT INTO event (operation_id, attempt_id, at, type, from_state, to_state, actor, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (op_id, attempt_id, now, type_, from_state, to_state, actor,
             json.dumps(detail, ensure_ascii=False) if detail is not None else None))

    @staticmethod
    def _op(conn, where: str, args: tuple) -> dict | None:
        cur = conn.execute(f"SELECT * FROM operation WHERE {where}", args)
        row = cur.fetchone()
        return _row(cur, row) if row else None

    @staticmethod
    def _attempt(conn, attempt_id: str) -> dict | None:
        cur = conn.execute("SELECT * FROM attempt WHERE id = ?", (attempt_id,))
        row = cur.fetchone()
        return _row(cur, row) if row else None

    def _find(self, conn, scope, idempotency_key, operation_id) -> dict | None:
        if not operation_id:
            return self._op(conn, "scope = ? AND idempotency_key = ?", (scope, idempotency_key))
        op = self._op(conn, "id = ?", (operation_id,))
        return None if op and scope is not None and op["scope"] != scope else op

    def _expire_due(self, conn, now: int) -> int:
        """Leases vencidos: `safe` pasa a abandoned; el resto, a unknown."""
        cur = conn.execute(
            "SELECT a.id, a.operation_id, a.state, o.op_class FROM attempt a "
            "JOIN operation o ON o.id = a.operation_id AND o.current_attempt = a.id "
            "WHERE a.state IN ('reserved', 'running') AND a.lease_expires_at <= ?", (now,))
        due = cur.fetchall()
        for attempt_id, op_id, state, op_class in due:
            new = "abandoned" if op_class == "safe" else "unknown"
            conn.execute("UPDATE attempt SET state = ?, ended_at = ? WHERE id = ?", (new, now, attempt_id))
            conn.execute("UPDATE operation SET state = ?, updated_at = ? WHERE id = ?", (new, now, op_id))
            self._event(conn, op_id, attempt_id, now, "lease_expired", state, new, "system")
        return len(due)

    def _new_attempt(self, conn, op: dict, now: int, lease_ms: int, holder, retry: bool) -> dict:
        fence = op["fence"] + 1
        attempt_no = conn.execute("SELECT COALESCE(MAX(attempt_no), 0) + 1 FROM attempt WHERE operation_id = ?",
                                  (op["id"],)).fetchone()[0]
        attempt_id = _new_id("at")
        conn.execute(
            "INSERT INTO attempt (id, operation_id, attempt_no, fencing_token, state, holder, "
            "lease_expires_at, created_at) VALUES (?, ?, ?, ?, 'reserved', ?, ?, ?)",
            (attempt_id, op["id"], attempt_no, fence, holder, now + lease_ms, now))
        conn.execute("UPDATE operation SET state = 'reserved', fence = ?, current_attempt = ?, "
                     "updated_at = ? WHERE id = ?", (fence, attempt_id, now, op["id"]))
        self._event(conn, op["id"], attempt_id, now, "retry_reserved" if retry else "reserved",
                    op["state"] if retry else None, "reserved", "client", {"attempt_no": attempt_no})
        return {"decision": "reserved", "operation_id": op["id"], "attempt_id": attempt_id,
                "attempt_no": attempt_no, "fencing_token": fence, "lease_expires_at": now + lease_ms}

    def _owned_attempt(self, conn, scope, attempt_id, token) -> tuple[dict, dict]:
        """Intento vigente con su token; si no, `stale_attempt` o `not_found`."""
        att = self._attempt(conn, attempt_id) if isinstance(attempt_id, str) else None
        op = self._op(conn, "id = ?", (att["operation_id"],)) if att else None
        if not att or not op or (scope is not None and op["scope"] != scope):
            raise LedgerError("not_found", "El intento no existe en este scope.")
        if op["current_attempt"] != att["id"] or att["fencing_token"] != token:
            raise LedgerError("stale_attempt",
                              "El intento ya no es el vigente o el fencing_token no coincide; no se cambia nada.")
        return att, op

    # ------------------------------------------------------------------ #
    # Operaciones del cliente
    # ------------------------------------------------------------------ #
    def reserve(self, scope: str, idempotency_key: str, operation_type: str, op_class: str,
                request: Any = None, lease_seconds: int = 300, summary: str | None = None,
                client: str | None = None, holder: str | None = None) -> dict:
        _validate_reserve(idempotency_key, operation_type, op_class)
        lease_ms = _lease_ms(lease_seconds)
        r = _ReserveRequest(scope, idempotency_key, operation_type, op_class, request_hash(request),
                            lease_ms, holder, client, summary)

        def fn(conn, now):
            op = self._op(conn, "scope = ? AND idempotency_key = ?", (scope, idempotency_key))
            if op is None:
                return self._reserve_new(conn, now, r)
            return self._reserve_existing(conn, now, op, r)

        return self._tx(fn)

    def _reserve_new(self, conn, now: int, r: _ReserveRequest) -> dict:
        op = {"id": _new_id("op"), "fence": 0, "state": None}
        conn.execute(
            "INSERT INTO operation (id, scope, idempotency_key, operation_type, op_class, request_hash, "
            "state, fence, client, summary, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'reserved', 0, ?, ?, ?, ?)",
            (op["id"], r.scope, r.idempotency_key, r.operation_type, r.op_class, r.request_hash,
             _clip(r.client, 64), _clip(r.summary, MAX_SUMMARY), now, now))
        return self._new_attempt(conn, op, now, r.lease_ms, r.holder, retry=False)

    def _reserve_existing(self, conn, now: int, op: dict, r: _ReserveRequest) -> dict:
        base = {"operation_id": op["id"], "state": op["state"]}
        if (op["request_hash"], op["operation_type"], op["op_class"]) != (r.request_hash, r.operation_type, r.op_class):
            return {"decision": "conflict", **base,
                    "message": "La misma idempotency_key ya se usó con otro request, tipo o clase."}
        if op["state"] in LIVE:
            att = self._attempt(conn, op["current_attempt"])
            return {"decision": "in_progress", **base, "attempt_no": att["attempt_no"],
                    "lease_expires_at": att["lease_expires_at"], "holder": att["holder"]}
        if op["state"] == "succeeded":
            return {"decision": "already_succeeded", **base, "result": op["result"]}
        if _can_retry(op):
            if r.client:
                conn.execute("UPDATE operation SET client = ? WHERE id = ?", (_clip(r.client, 64), op["id"]))
            return self._new_attempt(conn, op, now, r.lease_ms, r.holder, retry=True)
        return {"decision": "needs_reconciliation", **base, "message": _reconciliation_message(op)}

    def start(self, scope: str | None, attempt_id: str, fencing_token: int,
              lease_seconds: int | None = None) -> dict:
        lease_ms = _lease_ms(lease_seconds) if lease_seconds is not None else None

        def fn(conn, now):
            att, op = self._owned_attempt(conn, scope, attempt_id, fencing_token)
            if att["state"] == "running":
                return {"status": "ok", "state": "running", "lease_expires_at": att["lease_expires_at"]}
            if att["state"] != "reserved":
                raise LedgerError("stale_attempt", f"El intento está en '{att['state']}'; no puede iniciarse.")
            lease = now + lease_ms if lease_ms else att["lease_expires_at"]
            conn.execute("UPDATE attempt SET state = 'running', started_at = ?, heartbeat_at = ?, "
                         "lease_expires_at = ? WHERE id = ?", (now, now, lease, att["id"]))
            conn.execute("UPDATE operation SET state = 'running', updated_at = ? WHERE id = ?", (now, op["id"]))
            self._event(conn, op["id"], att["id"], now, "started", "reserved", "running", "client")
            return {"status": "ok", "state": "running", "lease_expires_at": lease}

        return self._tx(fn)

    def heartbeat(self, scope: str | None, attempt_id: str, fencing_token: int, lease_seconds: int = 300) -> dict:
        lease_ms = _lease_ms(lease_seconds)

        def fn(conn, now):
            att, _ = self._owned_attempt(conn, scope, attempt_id, fencing_token)
            if att["state"] not in LIVE:
                raise LedgerError("stale_attempt", f"El intento está en '{att['state']}'; el lease ya venció.")
            conn.execute("UPDATE attempt SET heartbeat_at = ?, lease_expires_at = ? WHERE id = ?",
                         (now, now + lease_ms, att["id"]))
            return {"status": "ok", "state": att["state"], "lease_expires_at": now + lease_ms}

        return self._tx(fn)

    def complete(self, scope: str | None, attempt_id: str, fencing_token: int, outcome: str,
                 result: Any = None, error: str | None = None) -> dict:
        if outcome not in ("succeeded", "failed"):
            raise LedgerError("invalid_argument", "'outcome' debe ser succeeded o failed.")

        def fn(conn, now):
            att, op = self._owned_attempt(conn, scope, attempt_id, fencing_token)
            if att["state"] in ("succeeded", "failed"):
                raise LedgerError("stale_attempt", f"El intento ya terminó en '{att['state']}'.")
            # Un cierre tardío del intento vigente (lease vencido, sin intento nuevo) se acepta:
            # el cliente que ejecutó es la mejor evidencia de lo que pasó.
            late = att["state"] in ("unknown", "abandoned")
            conn.execute("UPDATE attempt SET state = ?, ended_at = ?, error = ? WHERE id = ?",
                         (outcome, now, _clip(error, MAX_TEXT), att["id"]))
            conn.execute("UPDATE operation SET state = ?, result = ?, updated_at = ? WHERE id = ?",
                         (outcome, _clip(result, MAX_TEXT), now, op["id"]))
            self._event(conn, op["id"], att["id"], now, "late_completed" if late else "completed",
                        att["state"], outcome, "client")
            return {"status": "ok", "operation_id": op["id"], "state": outcome, "late": late}

        return self._tx(fn)

    def resolve(self, operation_id: str, outcome: str, note: str, actor: str = "client",
                scope: str | None = None) -> dict:
        """Reconciliación. `client`: solo `verifiable` en unknown, con evidencia.
        `human` (CLI): unknown o failed de cualquier clase; `abandoned` permite reintentar."""
        allowed = ("succeeded", "failed") if actor == "client" else ("succeeded", "failed", "abandoned")
        if actor not in ("client", "human"):
            raise LedgerError("invalid_argument", "actor inválido.")
        if outcome not in allowed:
            raise LedgerError("invalid_argument", f"'outcome' debe ser uno de {', '.join(allowed)}.")
        if not isinstance(note, str) or not note.strip():
            raise LedgerError("invalid_argument", "Se requiere una evidencia o nota.")

        def fn(conn, now):
            op = self._op(conn, "id = ?", (operation_id,)) if isinstance(operation_id, str) else None
            if not op or (scope is not None and op["scope"] != scope):
                raise LedgerError("not_found", "La operación no existe en este scope.")
            _check_resolvable(actor, op)
            conn.execute("UPDATE operation SET state = ?, updated_at = ? WHERE id = ?", (outcome, now, op["id"]))
            if op["current_attempt"]:
                # Un intento que terminó en failed conserva su estado; solo se cierra el incierto.
                conn.execute("UPDATE attempt SET state = ?, ended_at = COALESCE(ended_at, ?) "
                             "WHERE id = ? AND state = 'unknown'", (outcome, now, op["current_attempt"]))
            self._event(conn, op["id"], op["current_attempt"], now, "resolved", op["state"], outcome, actor,
                        {"note": _clip(note, MAX_TEXT)})
            return {"status": "ok", "operation_id": op["id"], "state": outcome}

        return self._tx(fn)

    # ------------------------------------------------------------------ #
    # Consultas
    # ------------------------------------------------------------------ #
    def get(self, scope: str | None, idempotency_key: str | None = None,
            operation_id: str | None = None, max_events: int = MAX_PAGE) -> dict | None:
        if not idempotency_key and not operation_id:
            raise LedgerError("invalid_argument", "Indique 'idempotency_key' u 'operation_id'.")

        def fn(conn, now):
            op = self._find(conn, scope, idempotency_key, operation_id)
            if not op:
                return None
            cur = conn.execute("SELECT id, attempt_no, fencing_token, state, holder, lease_expires_at, created_at, "
                               "started_at, heartbeat_at, ended_at, error FROM attempt "
                               "WHERE operation_id = ? ORDER BY attempt_no", (op["id"],))
            attempts = [_row(cur, r) for r in cur.fetchall()]
            cur = conn.execute("SELECT id, attempt_id, at, type, from_state, to_state, actor, detail FROM event "
                               "WHERE operation_id = ? ORDER BY id DESC LIMIT ?", (op["id"], max_events))
            events = [_row(cur, r) for r in cur.fetchall()][::-1]
            for e in events:
                e["detail"] = json.loads(e["detail"]) if e["detail"] else None
            return {**op, "attempts": attempts, "events": events}

        return self._tx(fn)

    def history(self, scope: str | None, state: str | None = None, operation_type: str | None = None,
                limit: int = 20, offset: int = 0, attention: bool = False) -> list[dict]:
        if state is not None and state not in STATES:
            raise LedgerError("invalid_argument", f"'state' debe ser uno de {', '.join(STATES)}.")
        limit = max(1, min(int(limit), MAX_PAGE))
        offset = max(0, int(offset))
        where, args = _history_filters(scope, state, operation_type, attention)
        sql = ("SELECT id, scope, idempotency_key, operation_type, op_class, state, fence, client, summary, "
               "created_at, updated_at FROM operation"
               + (" WHERE " + " AND ".join(where) if where else "")
               + " ORDER BY updated_at DESC, id LIMIT ? OFFSET ?")

        def fn(conn, now):
            cur = conn.execute(sql, (*args, limit, offset))
            return [_row(cur, r) for r in cur.fetchall()]

        return self._tx(fn)

    def expire(self) -> int:
        """Barrido de leases vencidos (hilo de fondo y arranque)."""
        conn = self._connect()
        try:
            with db.write_tx(conn):
                return self._expire_due(conn, self.clock())
        finally:
            conn.close()

    def attention_count(self) -> int:
        conn = self._connect()
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM operation WHERE state = 'unknown' "
                "OR (state = 'failed' AND op_class = 'non_idempotent')").fetchone()[0]
        finally:
            conn.close()
