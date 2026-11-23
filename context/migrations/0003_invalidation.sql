-- Invalidation Engine (Fase 5). Tiempos en milisegundos UTC del servidor.
-- Una ligadura une un sujeto (p. ej. 'memory:<id>:<version>') con el sha256 que tenía un
-- archivo en el índice de un proyecto. La frescura se evalúa contra el índice actual.
-- Ver docs/fase5-plan.md.

CREATE TABLE binding (
    subject     TEXT NOT NULL,
    project     TEXT NOT NULL,
    path        TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    PRIMARY KEY (subject, project, path)
);

CREATE INDEX binding_project ON binding (project);

-- Último estado conocido por sujeto (lo escribe el barrido).
CREATE TABLE freshness (
    subject       TEXT PRIMARY KEY,
    state         TEXT NOT NULL CHECK (state IN ('fresh', 'stale', 'unknown', 'unbound')),
    reasons       TEXT NOT NULL,
    evaluated_at  INTEGER NOT NULL
);

-- Última index_version evaluada por proyecto: el barrido solo reevalúa lo que cambió.
CREATE TABLE index_seen (
    project        TEXT PRIMARY KEY,
    index_version  TEXT,
    evaluated_at   INTEGER NOT NULL
);

CREATE TABLE invalidation_event (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          INTEGER NOT NULL,
    subject     TEXT NOT NULL,
    from_state  TEXT,
    to_state    TEXT NOT NULL,
    reasons     TEXT NOT NULL
);

CREATE INDEX invalidation_event_subject ON invalidation_event (subject, id);

CREATE TRIGGER invalidation_event_no_update BEFORE UPDATE ON invalidation_event
BEGIN
    SELECT RAISE(ABORT, 'invalidation_event es solo anexar');
END;

CREATE TRIGGER invalidation_event_no_delete BEFORE DELETE ON invalidation_event
BEGIN
    SELECT RAISE(ABORT, 'invalidation_event es solo anexar');
END;
