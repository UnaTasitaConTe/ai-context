---
inclusion: fileMatch
fileMatchPattern: "src/Modules/**/Presentation/**/*.cs"
---

# Backend FVP: contratos API (GraphQL e Integrations)

Detalle en `docs/conventions/development-rules.md` (§4, §7, §8).

- GraphQL (HotChocolate): cada módulo expone `<Module>ExperienceQueries` / `<Module>ExperienceMutations` en Presentation; el esquema se une en el gateway `MFFVP.BFF`.
- Actualizaciones parciales con semántica PATCH `Optional<T>` (omitido = conserva; vacío = error).
- Errores de negocio con `Result`/`Error`; mutations envuelven la respuesta en `GraphqlResult`.
- Los contratos públicos entre módulos viven en `Integrations` (namespace `<Module>.Integrations.*`); mantener compatibilidad con los existentes.
