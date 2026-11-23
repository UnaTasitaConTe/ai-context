-- Memory Engine (Fase 4). Tiempos en milisegundos UTC del servidor.
-- La autoridad de una aprobación es su firma ECDSA (tabla approval), que el servicio
-- revalida al leer; los campos de estado son índices de trabajo, no la fuente de verdad.
-- Ver docs/fase4-plan.md.

CREATE TABLE memory (
    id               TEXT PRIMARY KEY,
    scope            TEXT NOT NULL,
    current_version  INTEGER,
    latest_version   INTEGER NOT NULL,
    created_at       INTEGER NOT NULL,
    updated_at       INTEGER NOT NULL
);

CREATE INDEX memory_scope ON memory (scope, updated_at);

CREATE TABLE memory_version (
    memory_id     TEXT NOT NULL REFERENCES memory (id),
    version       INTEGER NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('fact', 'decision', 'convention', 'gotcha')),
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,
    tags          TEXT NOT NULL,
    evidence      TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('proposed', 'approved', 'rejected', 'superseded')),
    proposed_by   TEXT,
    proposed_at   INTEGER NOT NULL,
    decided_at    INTEGER,
    PRIMARY KEY (memory_id, version)
);

CREATE INDEX memory_version_state ON memory_version (state, proposed_at);

CREATE TABLE trusted_key (
    key_id        TEXT PRIMARY KEY,
    public_key    TEXT NOT NULL,
    pinned_at     INTEGER NOT NULL,
    rotated_from  TEXT REFERENCES trusted_key (key_id),
    active        INTEGER NOT NULL CHECK (active IN (0, 1))
);

CREATE TABLE used_nonce (
    nonce    TEXT PRIMARY KEY,
    purpose  TEXT NOT NULL,
    at       INTEGER NOT NULL
);

CREATE TABLE approval (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id    TEXT NOT NULL,
    version      INTEGER NOT NULL,
    decision     TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
    payload      TEXT NOT NULL,
    signature    TEXT NOT NULL,
    key_id       TEXT NOT NULL REFERENCES trusted_key (key_id),
    nonce        TEXT NOT NULL UNIQUE REFERENCES used_nonce (nonce),
    issued_at    INTEGER NOT NULL,
    expires_at   INTEGER NOT NULL,
    received_at  INTEGER NOT NULL,
    FOREIGN KEY (memory_id, version) REFERENCES memory_version (memory_id, version)
);

CREATE INDEX approval_memory ON approval (memory_id, version);

-- Solo versiones aprobadas vigentes. Sin tildes en la búsqueda (remove_diacritics 2).
CREATE VIRTUAL TABLE memory_fts USING fts5 (
    memory_id UNINDEXED,
    version UNINDEXED,
    scope UNINDEXED,
    title,
    body,
    tags,
    tokenize = 'unicode61 remove_diacritics 2'
);

CREATE TABLE audit (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         INTEGER NOT NULL,
    actor      TEXT NOT NULL CHECK (actor IN ('client', 'human', 'operator', 'system')),
    action     TEXT NOT NULL,
    entry      TEXT NOT NULL,
    prev_hash  TEXT NOT NULL,
    hash       TEXT NOT NULL UNIQUE
);

-- Auditoría y aprobaciones: solo anexar.
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit
BEGIN
    SELECT RAISE(ABORT, 'audit es solo anexar');
END;

CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit
BEGIN
    SELECT RAISE(ABORT, 'audit es solo anexar');
END;

CREATE TRIGGER approval_no_update BEFORE UPDATE ON approval
BEGIN
    SELECT RAISE(ABORT, 'approval es solo anexar');
END;

CREATE TRIGGER approval_no_delete BEFORE DELETE ON approval
BEGIN
    SELECT RAISE(ABORT, 'approval es solo anexar');
END;
