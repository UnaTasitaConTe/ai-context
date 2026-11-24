-- Graph Engine (Fase 6). El grafo es derivado del índice: se reconstruye por proyecto
-- (reemplazo atómico) cuando cambia su index_version. Ver docs/fase6-plan.md.

CREATE TABLE graph_build (
    project        TEXT PRIMARY KEY,
    index_version  TEXT,
    build_id       TEXT NOT NULL,
    built_at       INTEGER NOT NULL,
    files          INTEGER NOT NULL,
    nodes          INTEGER NOT NULL,
    edges          INTEGER NOT NULL,
    duration_ms    INTEGER NOT NULL
);

CREATE TABLE graph_node (
    project  TEXT NOT NULL,
    id       TEXT NOT NULL,
    kind     TEXT NOT NULL,
    name     TEXT NOT NULL,
    fqname   TEXT NOT NULL,
    lang     TEXT NOT NULL,
    path     TEXT NOT NULL,
    line     INTEGER NOT NULL,
    PRIMARY KEY (project, id)
);

CREATE INDEX graph_node_name ON graph_node (project, name);
CREATE INDEX graph_node_path ON graph_node (project, path);

CREATE TABLE graph_edge (
    project     TEXT NOT NULL,
    src         TEXT NOT NULL,
    dst         TEXT NOT NULL,
    type        TEXT NOT NULL CHECK (type IN ('declares', 'inherits', 'implements', 'handles', 'uses', 'tests', 'imports', 'resolves')),
    confidence  TEXT NOT NULL CHECK (confidence IN ('high', 'low')),
    path        TEXT NOT NULL,
    line        INTEGER NOT NULL,
    sha256      TEXT,
    PRIMARY KEY (project, src, dst, type)
);

CREATE INDEX graph_edge_dst ON graph_edge (project, dst, type);
