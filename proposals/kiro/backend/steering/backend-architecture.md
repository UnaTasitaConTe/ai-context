---
inclusion: fileMatch
fileMatchPattern: "src/Modules/**/Application/**/*.cs"
---

# Backend FVP: arquitectura y flujo

Detalle en `docs/architecture/backend-architecture.md` y `docs/conventions/development-rules.md` (§1, §2, §5). Léelos solo si la tarea lo requiere.

- Monolito modular, Clean Architecture + DDD por módulo (`src/Modules/<Module>`).
- Flujo obligatorio: GraphQL -> MediatR -> Handler -> Repository.
- Application se organiza por feature (carpeta con command/query + handler + validator).
- Handlers `internal sealed` que devuelven `Result`/`Result<T>`; abstracciones en `Common.SharedKernel.Application/Messaging`.
- Los módulos se comunican por RPC in-memory y eventos (`Integrations`/`IntegrationEvents`); evitar referencias directas entre capas de negocio de módulos distintos (docs/architecture/backend-architecture.md).
