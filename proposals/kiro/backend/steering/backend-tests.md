---
inclusion: fileMatch
fileMatchPattern: "**/test/**/*.cs"
---

# Backend FVP: pruebas

Detalle en `docs/conventions/development-rules.md` (§9).

- Cada módulo tiene `test/UnitTests` y `test/IntegrationTests`; la solución tiene `test/MFFVP.ArchitectureTests` y `test/MFFVP.IntegrationTests`.
- Revisar las pruebas existentes antes de implementar cambios.
- No agregar pruebas nuevas salvo que se soliciten explícitamente.
