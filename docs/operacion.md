# Operación de IA Context

Estado tras la Fase 10 (2026-11-24: persistencia SQLite, Execution Ledger, Memory Engine,
Invalidation Engine y Graph Engine en `context`; integración con Claude Code y Kiro; gateway nginx,
límites de recursos y arranque rápido de los MCP). Para el diseño y las decisiones de
arquitectura ver `docs/rules.md`; para la línea base de producción, `docs/fase0-baseline.md`.

## Estructura

```
.ai-context/
├── ai-context.ps1          Único punto de entrada operativo
├── ops/                    Funciones de cada comando de ai-context.ps1 (Fase 10)
├── gateway/                Stack gateway: nginx, única puerta de entrada de los MCP (Fase 10)
├── context/                Stack context: repo-context (MCP) + su Valkey
│   ├── repo_context/       Código (el nombre del paquete no cambia: lo usa Kiro)
│   ├── shared/             Persistencia SQLite (Fase 2) y redacción de secretos (Fase 3)
│   ├── execution_ledger/   Execution Ledger (Fase 3)
│   ├── memory_engine/      Memory Engine (Fase 4)
│   ├── invalidation_engine/ Invalidation Engine (Fase 5)
│   ├── graph_engine/       Graph Engine (Fase 6)
│   ├── kiro/               Hooks y steering de Kiro versionados (Fase 7)
├── tools/formatear/        Formateador de los hooks de Claude Code y Kiro (independiente de ambos)
│   ├── migrations/         Migraciones SQLite NNNN_<nombre>.sql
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
| MCP              | `context-mcp` (sin puerto; se accede por el gateway en 127.0.0.1:8848) | `pg-cache-mcp` (sin puerto; por el gateway en 127.0.0.1:8849) |
| Valkey           | `context-valkey` (127.0.0.1:6379)                         | `pg-cache-valkey` (sin puerto en el host) |
| Volumen          | `fvp-context_fvp_valkey_data` (externo, nombre histórico) | `pg-cache_valkey_data`                    |
| Volumen SQLite   | `context_sqlite_data` (externo) en `/var/lib/ai-context`  | -                                         |
| Red              | `context_default`                                         | `pg-cache_default`                        |
| Usuario Valkey   | `repoctx` sobre `repoctx:v1:*`                            | `pgmcp` sobre `pgmcp:v1:*` (+ `FT.*`)     |
| Imagen           | `context-mcp:local`                                       | `pg-cache-mcp:local`                      |

Ambos Valkey usan `valkey/valkey-bundle` fijado por digest (Valkey 9.1.3).

Límites de recursos (Fase 10, `mem_limit` y `cpus`; RAM medida el 2026-11-24 tras desplegar):

| Contenedor        | Límite               | Uso medido | Notas |
| ----------------- | -------------------- | ---------- | ----- |
| `context-valkey`  | 1 GB, 1 CPU          | 213 MB     | `maxmemory 512mb`, `noeviction`: al llenarse, las escrituras fallan con error visible |
| `context-mcp`     | 1,5 GB, 2 CPU        | 644 MB     | Modelos BM25 bajo demanda; se descargan tras 2 h sin uso |
| `pg-cache-valkey` | 384 MB, 0,5 CPU      | 16 MB      | `maxmemory 128mb`, `noeviction` |
| `pg-cache-mcp`    | 1 GB, 2 CPU          | 627 MB     | Modelo ONNX descargado tras 30 min sin uso |
| `gateway-nginx`   | 64 MB, 0,5 CPU       | 2,4 MB     | |

Total medido: unos 1.500 MB (antes de la Fase 10, unos 1.690 MB). `doctor` avisa si el Valkey pasa del 80 %
de su `maxmemory`; en ese caso hay que subir `maxmemory` y `mem_limit` en el `compose.yml` del stack.

## Gateway (Fase 10)

`gateway-nginx` (`nginxinc/nginx-unprivileged:1.28-alpine`, read-only, `cap_drop ALL`,
`no-new-privileges`, usuario sin privilegios) publica `127.0.0.1:8848` y `127.0.0.1:8849` y reenvía a
`context-mcp` y `pg-cache-mcp` por sus redes de Docker. Los dos `*-mcp` ya no publican puertos.
Configuración en `gateway\nginx.conf`.

- Aplica `limit_req` (100 r/s, ráfaga 200, responde 429), `client_max_body_size 4m`, tiempos de espera y
  `proxy_buffering off` para el flujo SSE. No hace caché ni gzip. Conserva `Host` y `Authorization`:
  los MCP siguen validando Host/Origin y el token Bearer.
- Resuelve el nombre del servicio con el DNS de Docker en cada petición: recrear un `*-mcp` no exige
  reiniciar el gateway. A cambio, no mantiene conexiones persistentes hacia el servicio (medido: 0,5 ms
  de media añadidos por llamada; criterio: menos de 5 ms).
- El registro de accesos (`.\ai-context.ps1 logs -Target gateway`) lleva `rt` (total) y `urt` (servicio).
  `/gw-healthz` es la salud del propio gateway.
- Orden: `start` arranca context, pg y gateway; `stop` los detiene a la inversa. El gateway exige que
  los dos `*-mcp` estén en ejecución.
- `doctor -Target gateway` comprueba compose, salud, loopback, hardening, que los `*-mcp` no publiquen
  puertos, `/healthz`, el 401 sin token y la latencia añadida.
- Reversión: volver a añadir `ports: "127.0.0.1:8848:8848"` (y 8849) en el `compose.yml` de cada
  `*-mcp`, `start -Target context -Build` y `start -Target pg -Build`, y `stop -Target gateway`.
- Los shims se lanzan con el `python.exe` del venv del host (sin `uv run`) y sin el SDK `mcp`
  (`mini_mcp.py`, solo biblioteca estándar): arranque medido de 0,9 s (`postgres-cache`) y 1,1 s
  (`repo-context`) frente a unos 5 s. `start` ejecuta `uv sync --frozen` de esos venv.
- Conexión directa de Kiro por Streamable HTTP, sin shim: descartada. El cliente de Kiro 3.5.0 lo
  soporta (rmcp 3.9.0), pero el servidor devuelve `out_of_scope` sin `workspace`, y el shim aporta
  `reindex_tool` local, `memory_approve_tool` (firma en el host) y `client`.
- Limpieza de Docker (2026-11-24): se borraron imágenes sin uso (`aws-glue-libs`, `valkey-bundle:8.1`,
  `valkey:8-alpine`) y la caché de build: unos 15 GB. No se tocaron los volúmenes.

## Comandos

```powershell
.\ai-context.ps1 start   [-Target context|pg|gateway|all] [-Build]
.\ai-context.ps1 stop    [-Target ...]
.\ai-context.ps1 status  [-Target ...]
.\ai-context.ps1 logs    [-Target ...] [-Tail 100] [-Follow] [-Service valkey|mcp|pg-mcp|nginx]
.\ai-context.ps1 doctor  [-Target ...]
.\ai-context.ps1 backup  [-Target ...]
.\ai-context.ps1 restore -Target context|pg -From .\backups\<carpeta> [-VerifyOnly] [-Force]
.\ai-context.ps1 ledger  [-State <estado>] [-All] [-Limit 50]
.\ai-context.ps1 ledger  -Operation <id> [-Resolve succeeded|failed|abandoned -Note "<texto>"]
.\ai-context.ps1 memory  [-Show <id>] [-Approve <id> | -Reject <id>] [-Version n] [-Keygen [-Rotate] [-NoPassword]] [-Stale]
.\ai-context.ps1 memory  -Revoke <id> -Note "<motivo>"
.\ai-context.ps1 baseline
```

- `start` se niega si un contenedor con el mismo nombre pertenece a otro proyecto Compose.
- `doctor` es de solo lectura y sale con código 1 si hay algún `FAIL`.
- `backup` genera `backups\<stack>-<fecha>\` con `dump.rdb`, `dump.rdb.sha256` e `info.txt`. En
  `context` añade `context.db` y `context.db.sha256`: copia en caliente con la API de backup de
  SQLite (`python -m shared backup` dentro de `context-mcp`, que debe estar en ejecución),
  preparada en `/var/lib/ai-context/backup/` y sacada con `docker cp`.
- `start` crea `context_sqlite_data` si no existe. Al arrancar, `context-mcp` comprueba la base
  y aplica las migraciones pendientes; si fallan, no arranca y `doctor` da FAIL.
- `doctor` comprueba en `context` el montaje del volumen, la escritura del UID 10001,
  `integrity_check`, `journal_mode=wal` y que no haya migraciones pendientes, alteradas ni
  desconocidas (`python -m shared check`), y da WARN si el Execution Ledger tiene operaciones
  que necesitan atención (`unknown`, o `failed` de clase `non_idempotent`).

### Execution Ledger (Fase 3)

Historial e idempotencia de operaciones de los agentes, en `context.db` (diseño en
`docs/fase3-plan.md`). Las tools `ledger_reserve_tool`, `ledger_start_tool`,
`ledger_heartbeat_tool`, `ledger_complete_tool`, `ledger_resolve_tool`, `ledger_get_tool` y
`ledger_history_tool` las publica `context-mcp`, y el shim las reexpone. Cada `reindex_tool` del
shim queda registrado como `operation_type=reindex`.

- `ledger` sin opciones lista lo que necesita atención; `-State` o `-All` amplían la lista.
- `-Operation <id>` muestra intentos y eventos.
- `-Operation <id> -Resolve <estado> -Note "<texto>"` es la resolución humana (`actor=human`).
  `abandoned` permite un nuevo intento. Queda registrada, pero no es infalsificable: quien tenga
  acceso a Docker puede ejecutarla (la aprobación firmada es de la Fase 4).
- El historial es solo anexar: los eventos no se pueden modificar ni borrar.

### Memory Engine (Fase 4)

Memorias sobre el código que solo se recuperan tras la aprobación firmada de una persona (diseño
y modelo de amenazas en `docs/fase4-plan.md`). Tools: `memory_propose_tool`, `memory_search_tool`,
`memory_get_tool` y `memory_proposals_tool`. No hay tool de aprobación.

- `memory` sin opciones lista las propuestas pendientes; `-Show <id>` muestra una.
- `-Approve <id>` o `-Reject <id>` ejecuta `context\scripts\memory-approve.ps1`: muestra el texto
  exacto que se firma, pide escribir el id y firma con la clave CNG (Windows pide su contraseña).
- `-Keygen` crea la clave (una vez) y la fija en el servicio; `-Keygen -Rotate` la rota con la
  firma de la actual. La clave privada no es exportable ni se puede respaldar: si se pierde o se
  borra (borrarla no pide contraseña), hace falta una nueva y reinicializar la fijada
  (`docker exec context-mcp /app/.venv/bin/python -m memory_engine reset-keys --note "..."` y luego
  `-Keygen`), lo que queda en la auditoría.
- Clave pública: `%LOCALAPPDATA%\ai-context\memory-approver.pub.json`, montada `:ro` en
  `/run/ai-context`. El servicio verifica con la clave fijada en la base, no con el archivo.
- `doctor` da FAIL si no coinciden la clave montada, la fijada y la privada del usuario, si la
  auditoría encadenada está rota o si hay memorias aprobadas sin firma válida.
- Revocar (Fase 9): `-Revoke <id> -Note "<motivo>"` (o `memory_approve_tool` con
  `decision="revoked"` y `reason` desde el chat) retira la versión aprobada vigente con una firma; la
  memoria deja de devolverse. Para recuperarla, proponer y aprobar una versión nueva.
- `doctor` y el contexto de inicio de Claude Code avisan de las aprobaciones, rechazos y revocaciones
  de las últimas 24 h: con la clave sin contraseña, una firma no esperada debe verse.
- Riesgo aceptado: quien tenga acceso a Docker puede alterar el despliegue (decisión D3). Para
  detectarlo, `start -Target context` guarda la referencia al terminar sano (también a mano con
  `.\ai-context.ps1 baseline`); `doctor` avisa de cualquier
  cambio en la imagen, `compose.yml`, `Dockerfile`, `users.acl`, la clave pública montada o la
  seguridad del contenedor (`context\deploy-baseline.json`, fuera de git).

### Invalidation Engine (Fase 5)

Detecta memorias desactualizadas por cambios en el código (diseño en `docs/fase5-plan.md`).

- Al proponer, cada evidencia se liga al `sha256` que su archivo tiene en el índice del proyecto
  (queda dentro del contenido firmado). Una ruta que no está en el índice se rechaza.
- Con `lines` (Fase 9), se ligan además los fragmentos del índice que cubren esas líneas
  (`evidence.chunks`): la memoria solo pasa a `stale` si cambia alguno de ellos, aunque cambie otra
  parte del archivo o el fragmento se mueva. Sin `lines`, cuenta el archivo completo.
- Frescura: `fresh`, `stale` (un archivo ligado cambió o ya no está), `unknown` (índice no
  disponible) o `unbound` (sin evidencias). `memory_search_tool` oculta las `stale` salvo
  `include_stale=true` e informa cuántas ocultó (`stale_hidden`).
- El índice es la referencia: un archivo editado no invalida nada hasta el siguiente reindexado.
- El servicio barre cada 30 s los proyectos cuyo `index_version` cambió y registra los cambios de
  estado (solo anexar). Un cambio deshecho antes del siguiente barrido no queda en el historial.
- `memory -Stale` lista las aprobadas desactualizadas con el archivo y los hashes; `doctor` da WARN
  si hay alguna. Revalidar es proponer una versión nueva y aprobarla.
- CLI: `docker exec context-mcp /app/.venv/bin/python -m invalidation_engine stale|sweep|events`.

### Graph Engine (Fase 6)

Relaciones del código y análisis de impacto (diseño y medición en `docs/fase6-plan.md`).

- Tools: `graph_impact_tool` (qué depende de un tipo o archivo, hasta 4 niveles), `graph_neighbors_tool`
  (aristas directas) y `graph_status_tool` (estado; `build=true` lo construye ahora).
- Se deriva de los fragmentos del índice (C#, TypeScript y GraphQL) y se construye bajo demanda: la primera
  consulta de un proyecto y de nuevo cuando cambia su `index_version` (unos 5 s en un proyecto de 5.000
  archivos). Es aproximado (regex): cada arista trae ruta, línea, `sha256` y confianza (`high`/`low`).
- Aristas: `declares`, `inherits`, `implements`, `handles` (MediatR), `uses`, `tests`, `imports` (TS) y
  `resolves` (GraphQL → C#, heurística, siempre `low`).
- SQLite (`graph_node`, `graph_edge`, `graph_build`) es la fuente de verdad; la proyección en Valkey
  (`repoctx:graph:v1:<proyecto>:<build>:in:<nodo>`) acelera el impacto y, si falla, se usa SQLite. La ACL
  de `repoctx` incluye `~repoctx:graph:v1:*` (`context\scripts\valkey-acl.ps1`, aplicado con `ACL LOAD`).
- Medición: `context\eval\graph_eval.py` con `context\eval\graph-cases.json` (75 casos conocidos).
- Limpieza (Fase 9): cada 6 h el servicio borra el grafo (SQLite y Valkey) de proyectos deshabilitados,
  fuera del registro o sin consultar en `REPO_CONTEXT_GRAPH_MAX_AGE_DAYS` días (30 por defecto).
  `doctor` lista los grafos y su último uso. CLI: `python -m graph_engine stats|prune`.

### Estado en una llamada (Fase 9)

`ai_context_status_tool` devuelve propuestas pendientes, memorias aprobadas `stale`, operaciones del
ledger que necesitan atención, aprobaciones y revocaciones de 24 h y estado del grafo. La usa el hook
`SessionStart`, que habla con el servicio con un cliente MCP mínimo de la biblioteca estándar (sin el
SDK `mcp`): el inicio de sesión tarda unos 1,5 s.

### Restauración

`restore` verifica el SHA-256 y `valkey-check-rdb`; en `context`, si el backup trae `context.db`,
verifica además su SHA-256, `integrity_check` y que la imagen conozca todas sus migraciones. Con
`-VerifyOnly` se detiene ahí. Sin `-Force` no ejecuta nada. Con `-Force` hace un backup de
seguridad, detiene el stack, aparta `appendonlydir` y `dump.rdb` actuales como
`*.pre-restore-<fecha>` (no los borra), carga el RDB, reconstruye el AOF, aparta `context.db*` de la
misma forma, copia la base (UID 10001, modo 0640) y arranca. Para volver a los archivos
apartados, renombrar juntos `context.db`, `-wal` y `-shm` con el mismo sufijo.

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

Integración de la Fase 7 (detalle en `docs/fase7-plan.md`; copias en `~\ai-context-backups\fase7\`):

- `repo-context` lleva `REPO_CONTEXT_CLIENT=kiro`: ledger y propuestas registran `client=kiro`.
- `~\.kiro\hooks\ai-context.json` (copia versionada en `context\kiro\`): solo `Stop`, que reindexa
  en segundo plano con `claude_hooks stop --client kiro`.
- `~\.kiro\steering\ai-context-memoria-ledger.md` (copia versionada en `context\kiro\`): mismas reglas
  de memorias y ledger que en Claude Code.
- Reglas globales de enrutado y método (2026-11-24; copias previas en `~\ai-context-backups\fase10\`):
  `context-memory` envía las búsquedas de código a `repo-context` y las de base de datos a
  `postgres-cache` (si no hay información, búsqueda normal y luego guardar lo comprobado con
  `reindex_tool`, `pg_index_schema` y `memory_propose_tool`); `politica-trabajo` reúne la investigación
  mínima, el uso mínimo de contexto y pruebas, y el formato breve de las respuestas (Problema, Causa,
  Solución, Validación). Existen en `~\.kiro\steering\` y `~\.claude\rules\`. `idioma-espanol` fija el
  español para la comunicación y la documentación (el código conserva sus convenciones).
- `memory_approve_tool`: Kiro pide permiso antes de ejecutarla (sin `autoApprove`). Si el usuario
  responde "trust", deja de preguntar en esa sesión.
- Limitaciones de Kiro 3.5: `AgentSpawn` no se dispara desde `~\.kiro\hooks` (sin contexto al iniciar)
  y los hooks de tools no ven su shell (sin registro de comandos en el ledger).

## Pendientes conocidos

- Dos namespaces en el Valkey de `context` sin proyecto registrado (21 frente a 19 proyectos).
- Claves `pgmcp:v1:*` antiguas siguen en el volumen de `context` (no se tocaron).
- El hook de reindexado documentado en el README (`repo-context-reindex-stop.json`) se sustituyó
  por `~\.kiro\hooks\ai-context.json` (Fase 7); en Claude Code, por el hook `Stop` (Fase 8).
- `registry.normalize` no resuelve `..` en rutas de Windows (no explotable hoy).

## Claude Code

Los dos MCP están registrados en alcance `user` (`claude mcp get repo-context`). El workspace sale del
directorio desde el que se lanza Claude Code. Detalle y comandos en `docs/hoja-de-ruta.md`, sección 4.

Integración de la Fase 8 (diseño y pruebas en `docs/fase8-plan.md`):

- `repo-context` se registra con `REPO_CONTEXT_CLIENT=claude`: el shim lo inyecta como `client` en el
  ledger y en las propuestas de memoria. El shim se reconecta solo si `context-mcp` se reinicia.
- Hooks en `~/.claude/settings.json`, todos con
  `context\.venv\Scripts\python.exe -m repo_context.claude_hooks <evento>`; no hacen nada fuera de
  un proyecto registrado y nunca bloquean (log en `logs\claude-hooks.log`):
  - `SessionStart`: contexto breve (proyecto, propuestas pendientes, memorias desactualizadas, ledger).
  - `Stop`: reindexado incremental en segundo plano, como máximo cada 20 s por proyecto; solo se
    registra en el ledger si cambió algo o falló.
  - `PreToolUse`/`PostToolUse`/`PostToolUseFailure` (Bash y PowerShell): para `git push`,
    `dotnet ef database update`, `az`, `kubectl apply`, `terraform apply` y `ai-context.ps1
    start|restore`, historial del ledger antes y registro después (`claude.command`), sin bloquear.
- Aprobación de memorias desde el chat: el agente muestra la propuesta y pregunta "¿aceptas?";
  con un "sí" llama a `memory_approve_tool` (tool del shim, no del servicio), Claude Code muestra
  su diálogo de permiso (regla `ask`) y el shim firma en el host con `memory-approve.ps1
  -Confirmed`. Requiere la clave sin contraseña (`memory -Keygen -Rotate -NoPassword`); con ella,
  cualquier proceso del usuario puede firmar (riesgo aceptado, `docs/fase8-plan.md` 8.9).
- Permisos: `allow` para `mcp__repo-context__*`; `ask` (confirmación) para `memory_approve_tool`, `docker
  compose|run|exec|cp|rm|volume|kill` y `ai-context.ps1 start|restore|memory -Keygen`. Son un freno,
  no una frontera: se pueden rodear con otro intérprete o un script.
- Instrucciones para el modelo: `~/.claude/rules/ai-context-memoria-ledger.md`.
- Reversión: copias en `~\ai-context-backups\fase8\<fecha>\` (`settings.json`, `.claude.json`, reglas).

## Próximos pasos

Estado, pendientes y fases 2 a 8 en `docs/hoja-de-ruta.md`.
