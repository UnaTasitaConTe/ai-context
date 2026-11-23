-- Execution Ledger (Fase 3). Tiempos en milisegundos UTC del servidor.
-- Estados: reserved, running, succeeded, failed, unknown, abandoned.
-- Clases: safe, verifiable, non_idempotent. Ver docs/fase3-plan.md, sección 3.

CREATE TABLE operation (
    id               TEXT PRIMARY KEY,
    scope            TEXT NOT NULL,
    idempotency_key  TEXT NOT NULL,
    operation_type   TEXT NOT NULL,
    op_class         TEXT NOT NULL CHECK (op_class IN ('safe', 'verifiable', 'non_idempotent')),
    request_hash     TEXT NOT NULL,
    state            TEXT NOT NULL CHECK (state IN ('reserved', 'running', 'succeeded', 'failed', 'unknown', 'abandoned')),
    fence            INTEGER NOT NULL DEFAULT 0,
    current_attempt  TEXT,
    client           TEXT,
    summary          TEXT,
    result           TEXT,
    created_at       INTEGER NOT NULL,
    updated_at       INTEGER NOT NULL,
    UNIQUE (scope, idempotency_key)
);

CREATE INDEX operation_scope_state ON operation (scope, state, updated_at);
CREATE INDEX operation_state ON operation (state);

CREATE TABLE attempt (
    id                TEXT PRIMARY KEY,
    operation_id      TEXT NOT NULL REFERENCES operation (id),
    attempt_no        INTEGER NOT NULL,
    fencing_token     INTEGER NOT NULL,
    state             TEXT NOT NULL CHECK (state IN ('reserved', 'running', 'succeeded', 'failed', 'unknown', 'abandoned')),
    holder            TEXT,
    lease_expires_at  INTEGER NOT NULL,
    created_at        INTEGER NOT NULL,
    started_at        INTEGER,
    heartbeat_at      INTEGER,
    ended_at          INTEGER,
    error             TEXT,
    UNIQUE (operation_id, attempt_no)
);

CREATE INDEX attempt_live_lease ON attempt (state, lease_expires_at);

CREATE TABLE event (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id  TEXT NOT NULL REFERENCES operation (id),
    attempt_id    TEXT REFERENCES attempt (id),
    at            INTEGER NOT NULL,
    type          TEXT NOT NULL,
    from_state    TEXT,
    to_state      TEXT,
    actor         TEXT NOT NULL CHECK (actor IN ('client', 'system', 'human')),
    detail        TEXT
);

CREATE INDEX event_operation ON event (operation_id, id);

-- El historial de eventos solo admite anexar.
CREATE TRIGGER event_no_update BEFORE UPDATE ON event
BEGIN
    SELECT RAISE(ABORT, 'event es solo anexar');
END;

CREATE TRIGGER event_no_delete BEFORE DELETE ON event
BEGIN
    SELECT RAISE(ABORT, 'event es solo anexar');
END;
