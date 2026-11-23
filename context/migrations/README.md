# Migraciones SQLite

Las aplica `shared.db.migrate()` al arrancar `context-mcp` (y `python -m shared migrate`).

- Nombre: `NNNN_<nombre>.sql` (4 dígitos, minúsculas, dígitos y `_`). Otro `.sql` es un error.
- Cada archivo se aplica en una transacción `BEGIN IMMEDIATE`; no incluir `BEGIN` ni `COMMIT`.
- Una migración aplicada no se edita: su checksum (SHA-256 con finales de línea normalizados)
  se guarda en `schema_migrations` y el servicio no arranca si cambia. Los cambios van en una
  migración nueva.
- El servicio tampoco arranca si la base tiene versiones que el código no conoce.
