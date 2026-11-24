-- Fase 9: revocación de memorias, invalidación por fragmento y limpieza del grafo.
-- Solo se añaden tablas y columnas (sin reconstruir tablas con claves foráneas).
-- Ver docs/fase9-plan.md.
-- A. Revocación firmada de la versión aprobada vigente de una memoria. Solo anexar.
CREATE TABLE revocation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    payload TEXT NOT NULL,
    signature TEXT NOT NULL,
    key_id TEXT NOT NULL REFERENCES trusted_key (key_id),
    nonce TEXT NOT NULL UNIQUE REFERENCES used_nonce (nonce),
    issued_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    received_at INTEGER NOT NULL,
    reason TEXT,
    FOREIGN KEY (memory_id, version) REFERENCES memory_version (memory_id, version)
);

CREATE INDEX revocation_memory ON revocation (memory_id, version);

CREATE TRIGGER revocation_no_update
    BEFORE UPDATE ON revocation
BEGIN
    SELECT
        RAISE (ABORT,
        'revocation es solo anexar');

END;

CREATE TRIGGER revocation_no_delete
    BEFORE DELETE ON revocation
BEGIN
    SELECT
        RAISE (ABORT,
        'revocation es solo anexar');

END;

-- Índice de trabajo (la autoridad es la firma en `revocation`).
ALTER TABLE memory_version
    ADD COLUMN revoked_at INTEGER;

-- C. Hashes del texto de los fragmentos del índice que cubren las líneas citadas (JSON).
ALTER TABLE binding
    ADD COLUMN chunk_hashes TEXT;

-- B. Última consulta del grafo de cada proyecto (para borrar los que no se usan).
ALTER TABLE graph_build
    ADD COLUMN last_used_at INTEGER;
