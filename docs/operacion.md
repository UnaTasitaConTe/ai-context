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

Los archivos de la raíz (`docker-compose.yml`, `Dockerfile`, `repo_context/`,
`pg_cache_mcp/`, `scripts/`, `tests/`, `eval/`, `pyproject.toml`, `uv.lock`,
`projects.json`, `.env`, `pg-mcp.env`, `valkey/`) pertenecen al stack anterior.
Se conservan solo para poder revertir y su retiro requiere autorización expresa.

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

Los datos de `context` no se movieron: el stack nuevo usa el mismo volumen.

```powershell
docker compose -f context\compose.yml down       # sin -v
docker compose -f pg-cache\compose.yml down      # sin -v
docker compose -p fvp-context -f docker-compose.yml up -d
```

## Configuración de Kiro (pendiente de aplicar por el usuario)

`~\.kiro\settings\mcp.json` sigue apuntando a `C:\REPOSITORIOS\.ai-context` (raíz). Funciona,
porque los puertos y tokens no cambiaron, pero usa el `.venv` del stack anterior. Para apuntar
a los stacks nuevos, desde una terminal propia:

```powershell
$f = "$env:USERPROFILE\.kiro\settings\mcp.json"
Copy-Item $f "$f.bak"
$j = Get-Content $f -Raw | ConvertFrom-Json
$j.mcpServers.'repo-context'.args[2]   = 'C:\REPOSITORIOS\.ai-context\context'
$j.mcpServers.'postgres-cache'.args[2] = 'C:\REPOSITORIOS\.ai-context\pg-cache'
[IO.File]::WriteAllText($f, ($j | ConvertTo-Json -Depth 10), (New-Object Text.UTF8Encoding $false))
```

Después reiniciar Kiro y ejecutar `.\ai-context.ps1 doctor`, que comprueba esas rutas.
Los nombres de servidor (`repo-context`, `postgres-cache`) no cambian.

## Pendientes conocidos

- Terminar el retiro del runtime de la raíz (`pyproject.toml`, `repo_context/`, `.venv`, `.env`, etc.): ver `docs/hoja-de-ruta.md`, sección 3.
- Dos namespaces en el Valkey de `context` sin proyecto registrado (21 frente a 19 proyectos).
- Claves `pgmcp:v1:*` antiguas siguen en el volumen de `context` (no se tocaron).
- El hook de reindexado automático documentado en el README no está instalado.
- `registry.normalize` no resuelve `..` en rutas de Windows (no explotable hoy).

## Claude Code

Los dos MCP están registrados en alcance `user` (`claude mcp get repo-context`). El workspace sale del
directorio desde el que se lanza Claude Code. Detalle y comandos en `docs/hoja-de-ruta.md`, sección 4.

## Próximos pasos

Estado, pendientes y fases 2 a 8 en `docs/hoja-de-ruta.md`.
