# formatear

Formateador de archivos para los hooks de los agentes (Claude Code, Kiro u otros). Vive en este
repositorio para no depender de `~/.claude` ni de `~/.kiro`: si se borra la configuración de un
cliente, basta con volver a apuntar su hook aquí.

| Extensión                                                                      | Herramienta                                                          |
| ------------------------------------------------------------------------------ | -------------------------------------------------------------------- |
| `.js`, `.ts`, `.jsx`, `.tsx`, `.html`, `.css`, `.json`, `.md`, `.yml`, `.yaml` | Prettier (`prettier` en el PATH)                                     |
| `.cs`                                                                          | CSharpier (`%USERPROFILE%\.dotnet\tools\csharpier.exe`)              |
| `.sql`                                                                         | pgFormatter 5.6 (incluido en `vendor/`, con Perl de Git for Windows) |

Por defecto **no** se formatean `.md`, `.json`, `.yml` ni `.yaml`: reformatear un documento entero
por editar una línea choca con la regla de modificar solo lo necesario. `FORMATEAR_OMITIR` cambia la
lista (vacía, `FORMATEAR_OMITIR=`, formatea todo).

El hook pasa por stdin el JSON del evento; el archivo sale de `tool_input.file_path` (Claude Code)
o `tool_input.path` (Kiro). Nunca hace fallar el hook. Otras variables opcionales: `PRETTIER`,
`CSHARPIER`, `PERL`, `PG_FORMAT_DIR`.

## Hooks

- Claude Code (`~/.claude/settings.json`, `PostToolUse`, matcher `Edit|Write`):
  `node "C:\REPOSITORIOS\.ai-context\tools\formatear\formatear.js"`
- Kiro (`~/.kiro/hooks/limpiar-formato.json`, `PostToolUse`, matcher `write`): el mismo comando.

`vendor/pgFormatter-5.6` contiene solo `pg_format`, `lib/pgFormatter/*.pm` y `LICENSE` de
pgFormatter 5.6 (Gilles Darold, licencia tipo PostgreSQL).
