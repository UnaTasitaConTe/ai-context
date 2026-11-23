# Operación de IA Context

Estado tras el corte de la Fase 1 (2026-11-19). Para el diseño y las decisiones de
arquitectura ver `docs/rules.md`; para la línea base de producción, `docs/fase0-baseline.md`.

## Estructura

```
.ai-context/
├── ai-context.ps1          Único punto de entrada operativo
├── context/                Stack context: repo-context (MCP) + su Valkey
│   ├── repo_context/       Código (el nombre del paquete no cambia: lo usa Kiro)
│   ├── Dockerfile  compose.yml  pyproject.toml  uv.lock
│   ├── scripts/            index-*, register-project, discover-projects, valkey-acl
│   ├── tests/  eval/
│   └── .env  projects.json  valkey/users.acl      (locales, ignorados por git)
└── pg-cache/               Stack pg: postgres-cache (MCP) + su Valkey
    ├── pg_cache_mcp/
    ├── Dockerfile  compose.yml  pyproject.toml  uv.lock
    ├── scripts/valkey-acl.ps1
    ├── tests/
    └── .env  pg-mcp.env  valkey/users.acl         (locales, ignorados por git)
```

El stack anterior de la raíz se retiró por completo en la Fase 1 (pasos 1.9 y 1.9 final).
Su código queda en el historial de git (commit anterior a `910f8b7`) y los archivos no
versionados (`.env`, `pg-mcp.env`, `projects.json`) en `~\ai-context-backups\fase1\root-legacy`.

## Stacks

|                  | context                                                   | pg                                        |
| ---------------- | --------------------------------------------------------- | ----------------------------------------- |
| Proyecto Compose | `context`                                                 | `pg-cache`                                |
| MCP              | `context-mcp` (127.0.0.1:8848)                            | `pg-cache-mcp` (127.0.0.1:8849)           |
| Valkey           | `context-valkey` (127.0.0.1:6379)                         | `pg-cache-valkey` (sin puerto en el host) |
| Volumen          | `fvp-context_fvp_valkey_data` (externo, nombre histórico) | `pg-cache_valkey_data`                    |
| Red              | `context_default`                                         | `pg-cache_default`                        |
| Usuario Valkey   | `repoctx` sobre `repoctx:v1:*`                            | `pgmcp` sobre `pgmcp:v1:*` (+ `FT.*`)     |
| Imagen           | `context-mcp:local`                                       | `pg-cache-mcp:local`                      |

Ambos Valkey usan `valkey/valkey-bundle` fijado por digest (Valkey 9.1.3).

## Comandos

```powershell
.\ai-context.ps1 start   [-Target context|pg|all] [-Build]
.\ai-context.ps1 stop    [-Target ...]
.\ai-context.ps1 status  [-Target ...]
.\ai-context.ps1 logs    [-Target ...] [-Tail 100] [-Follow] [-Service valkey|mcp|pg-mcp]
.\ai-context.ps1 doctor  [-Target ...]
.\ai-context.ps1 backup  [-Target ...]
.\ai-context.ps1 restore -Target context|pg -From .\backups\<carpeta> [-VerifyOnly] [-Force]
```

- `start` se niega si un contenedor con el mismo nombre pertenece a otro proyecto Compose.
- `doctor` es de solo lectura y sale con código 1 si hay algún `FAIL`.
- `backup` genera `backups\<stack>-<fecha>\` con `dump.rdb`, `dump.rdb.sha256` e `info.txt`.

### Restauración

`restore` verifica el SHA-256 y `valkey-check-rdb`; con `-VerifyOnly` se detiene ahí. Sin
`-Force` no ejecuta nada. Con `-Force` hace un backup de seguridad, detiene el stack, aparta
`appendonlydir` y `dump.rdb` actuales como `*.pre-restore-<fecha>` (no los borra), carga el RDB,
reconstruye el AOF y arranca.

Con `appendonly yes` y solo un `dump.rdb`, Valkey arranca vacío e ignora el RDB. Por eso
el procedimiento carga el RDB con `appendonly no`, activa AOF y espera la reescritura antes de
arrancar con AOF. No se debe restaurar copiando solo el archivo.

## Reversión al stack anterior

Los datos de `context` no se movieron: el stack nuevo usa el mismo volumen. El stack anterior
ya no está en la raíz; revertir exige recuperar sus archivos del historial de git
(`git show 910f8b7^:<ruta>`) y de `~\ai-context-backups\fase1\root-legacy`, y reconstruir
su imagen. No es una operación inmediata.

## Configuración de Kiro

`~\.kiro\settings\mcp.json` apunta a `C:\REPOSITORIOS\.ai-context\context` y
`C:\REPOSITORIOS\.ai-context\pg-cache` (aplicado por el usuario; `doctor` comprueba esas rutas).
Copia del original: `~\ai-context-backups\fase1\mcp.json.20261119-142738`.
Los nombres de servidor (`repo-context`, `postgres-cache`) no cambian.

## Pendientes conocidos

- Dos namespaces en el Valkey de `context` sin proyecto registrado (21 frente a 19 proyectos).
- Claves `pgmcp:v1:*` antiguas siguen en el volumen de `context` (no se tocaron).
- El hook de reindexado automático documentado en el README no está instalado.
- `registry.normalize` no resuelve `..` en rutas de Windows (no explotable hoy).

## Claude Code

Los dos MCP están registrados en alcance `user` (`claude mcp get repo-context`). El workspace sale del
directorio desde el que se lanza Claude Code. Detalle y comandos en `docs/hoja-de-ruta.md`, sección 4.

## Próximos pasos

Estado, pendientes y fases 2 a 8 en `docs/hoja-de-ruta.md`.
