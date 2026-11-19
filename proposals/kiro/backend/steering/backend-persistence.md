---
inclusion: fileMatch
fileMatchPattern: "src/Modules/**/Infrastructure/**/*.cs"
---

# Backend FVP: persistencia

Detalle en `docs/conventions/development-rules.md` (§3.1, §6) y `docs/domain/*.md`.

- `I{Entity}Repository` en Domain; implementación en Infrastructure. EF Core por defecto; Dapper con SQL explícito para lecturas de alto rendimiento.
- Un `DbContext` y un esquema por módulo, registrado como `IUnitOfWork`.
- Concurrencia optimista con `IHasRowVersion` (`row_version`); `DbUpdateConcurrencyException` se traduce a un error de dominio.
- Ordenamiento dinámico solo con lista blanca de columnas.
- No ejecutar migraciones ni tocar bases de datos sin autorización explícita.
