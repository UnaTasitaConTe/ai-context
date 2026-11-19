# Hoja de ruta de IA Context

Documento de traspaso para retomar el trabajo. Estado al 2026-11-19, último commit de
código: ver `git log` (la última entrada indica la fase). Léelo completo antes de continuar.

## 1. Objetivo

Evolucionar IA Context hacia una memoria híbrida, persistente, modular y local, usable desde
Kiro CLI y desde Claude Code, con estos módulos:

- Repository Context: indexación, búsqueda y recuperación (ya existe).
- Execution Ledger: historial persistente y prevención de ejecuciones duplicadas.
- Memory Engine: propuestas, aprobación humana, versiones y recuperación.
- Graph Engine: relaciones del código y análisis de impacto.
- Invalidation Engine: detectar conocimiento desactualizado por cambios en el código.
- Capa MCP: exposición a los clientes. Los módulos de dominio no dependen del transporte.
- SQLite como autoridad transaccional; Valkey como caché, índice y coordinación.

Principios: separar por responsabilidad, no crear un microservicio por módulo (los módulos
nuevos viven en el proceso del servicio `context-mcp`), sin exactly-once, nunca Valkey como
única fuente de verdad, mínimo privilegio en ACL, y ninguna fase sin autorización expresa.

## 2. Dónde nos quedamos

| Fase                                                                 | Estado                                |
| -------------------------------------------------------------------- | ------------------------------------- |
| 0. Línea base (backup, git, tests, eval)                             | Hecha                                 |
| 1. Separación en stacks `context` y `pg-cache` y script de operación | Hecha (1.1 a 1.8)                     |
| 1.9 Retiro del stack anterior                                        | **Parcial**, ver sección 3            |
| 1.10 Registro de los MCP en Claude Code                              | Hecho (alcance `user`), ver sección 4 |
| 2 a 8                                                                | Sin iniciar                           |

Estado operativo verificado:

- 4 contenedores sanos: `context-valkey`, `context-mcp`, `pg-cache-valkey`, `pg-cache-mcp`.
- `.\ai-context.ps1 doctor`: 0 FAIL. Warnings esperados: `mcp.json` de Kiro aún apunta a la raíz,
  y 21 namespaces en Valkey frente a 19 proyectos.
- Tests: 63 en `context` y 23 en `pg-cache`.
- Calidad de búsqueda (línea base): principal MRR 0,628 y recall@5 0,72; holdout MRR 0,283 y
  recall@5 0,417. Cualquier cambio de ranking debe compararse con estos valores.
- Datos: `context-valkey` 122.762 claves; `pg-cache-valkey` 331 (105 tablas y 221 fragmentos).

## 3. Pendiente de cerrar antes de la Fase 2

### 3.1 Aplicar el cambio de `mcp.json` de Kiro (lo hace el usuario)

Una regla de permisos de Kiro impide que el agente escriba en `~/.kiro/settings/`. El usuario
debe ejecutarlo en su terminal (probado antes sobre una copia: JSON válido, sin BOM, 2 cambios):

```powershell
$f = "$env:USERPROFILE\.kiro\settings\mcp.json"
Copy-Item $f "$f.bak"
$j = Get-Content $f -Raw | ConvertFrom-Json
$j.mcpServers.'repo-context'.args[2]   = 'C:\REPOSITORIOS\.ai-context\context'
$j.mcpServers.'postgres-cache'.args[2] = 'C:\REPOSITORIOS\.ai-context\pg-cache'
[IO.File]::WriteAllText($f, ($j | ConvertTo-Json -Depth 10), (New-Object Text.UTF8Encoding $false))
```

Luego reiniciar Kiro y ejecutar `.\ai-context.ps1 doctor`: debe mostrar `OK` en las rutas de Kiro.
Copia del original: `~\ai-context-backups\fase1\mcp.json.20261119-142738`.

### 3.2 Retiro del resto del stack anterior (1.9b), solo después de 3.1

Ya se retiraron `docker-compose.yml`, `Dockerfile`, `.dockerignore`, los `.example`, `scripts/`,
`tests/`, `eval/`, `valkey/` de la raíz y las 3 imágenes viejas. Siguen en la raíz porque el
`mcp.json` de Kiro y 4 procesos shim aún los usan: `pyproject.toml`, `uv.lock`, `repo_context/`,
`pg_cache_mcp/`, `.venv/`, `.env`, `pg-mcp.env`, `projects.json`.

Cuando 3.1 esté aplicado, Kiro reiniciado y `doctor` en verde:

```powershell
cd C:\REPOSITORIOS\.ai-context
$dst = "$env:USERPROFILE\ai-context-backups\fase1\root-legacy"
Copy-Item .env, pg-mcp.env, projects.json $dst          # copia protegida de lo no versionado
Remove-Item .venv -Recurse -Force
git ls-files pyproject.toml uv.lock repo_context pg_cache_mcp | ForEach-Object { git rm -q -- $_ }
Remove-Item .env, pg-mcp.env, projects.json
git commit -m "semver:feature Retirar el runtime de la raiz (Fase 1, paso 1.9 final)"
```

Comprobar antes que ningún shim vivo use `C:\REPOSITORIOS\.ai-context\.venv`.

### 3.3 Otros pendientes menores

- Dos namespaces en `context-valkey` sin proyecto registrado, y claves `pgmcp:v1:*` antiguas en
  el mismo volumen. Limpiar solo con autorización.
- Volumen anónimo `c5900cf9...` de origen desconocido: no tocar.
- Caché de build de Docker (~700 MB recuperables) y `.cache/` de la raíz (modelo fastembed del uso
  en host): opcional.
- El hook de reindexado automático documentado en el README no está instalado (Fase 7).
- `registry.normalize` no resuelve `..` en rutas de Windows: no es explotable hoy, pero conviene
  endurecerlo y cubrirlo con un test.
- El holdout de calidad es bajo (MRR 0,283): oportunidad de mejora del ranking, separada de lo anterior.

## 4. Claude Code

Registrado con la CLI oficial en alcance `user` (disponible en todos tus proyectos), sin secretos
en la configuración: el shim lee el token de `context\.env` o `pg-cache\.env`.

```
claude mcp add repo-context --scope user -e REPO_CONTEXT_ROOT=. -e PYTHONUNBUFFERED=1 -- uv run --project C:\REPOSITORIOS\.ai-context\context python -m repo_context.shim
claude mcp add postgres-cache --scope user -e PYTHONUNBUFFERED=1 -- uv run --project C:\REPOSITORIOS\.ai-context\pg-cache --extra postgres python -m pg_cache_mcp.shim
```

- Ambos aparecen `✔ Connected` en `claude mcp get`. Copia previa de `~/.claude.json` en
  `~\ai-context-backups\fase1\claude.json.20261119-143744`.
- Para quitarlos: `claude mcp remove repo-context -s user` y `claude mcp remove postgres-cache -s user`.
- El workspace sale del directorio de trabajo con el que Claude Code lanza el servidor. Debe estar
  bajo `C:\REPOSITORIOS` y registrado en `context\projects.json`; si no, las herramientas devuelven
  `out_of_scope` o `unregistered`. Las herramientas aceptan además un parámetro `workspace`.
- `postgres-cache` requiere `database` (`fvp` o `reports`) porque hay dos bases.
- Nombres de herramienta en Claude Code: `mcp__repo-context__<herramienta>` y
  `mcp__postgres-cache__<herramienta>` (útil para reglas de permisos).
- **No verificado:** una llamada real desde el modelo. El usuario decidió no hacer esa prueba.
  La conexión sí se comprobó con `claude mcp get` y con el handshake stdio.
- Claude Desktop no está instalado. Los conectores de claude.ai son remotos: los servicios locales
  escuchan solo en loopback y no son alcanzables desde ahí. No se configuró nada de eso.

## 5. Plan de fases pendientes

Cada fase requiere autorización expresa, se entrega con plan, pruebas y criterios de aceptación, y
no toca producción sin avisar. Estimaciones de orden de magnitud (días de trabajo).

### Fase 2. Persistencia y base compartida (4 a 6 días)

- Volumen nombrado nuevo para SQLite montado en el servicio `context-mcp` (el rootfs sigue
  `read_only`); el Dockerfile crea el punto de montaje con propietario UID 10001.
- Un archivo `context.db`, WAL, `synchronous=FULL`, `busy_timeout`, `foreign_keys=ON`, escrituras
  con `BEGIN IMMEDIATE`, tabla `schema_migrations`. Diseñar para varios escritores: no suponer uno solo.
- Paquete `shared` mínimo (configuración, ids, redacción de secretos, validación de workspace, auth).
- ACL: añadir solo 4 patrones de clave `~repoctx:{ledger,memory,graph,invalidation}:v1:*`. Cero
  comandos nuevos. Aplicar con `ACL LOAD` o recreando `context-valkey`.
- `ai-context.ps1`: `backup` y `restore` incluyen SQLite (`Connection.backup()` dentro del contenedor y
  `docker cp`); `doctor` ejecuta `integrity_check`.
- Experimentos pendientes: escritura de UID 10001 en volumen nuevo, creación de `-wal` y `-shm` con
  rootfs de solo lectura, `docker kill -s KILL` con transacción abierta, escritores concurrentes,
  reinicios y restauración.
- Aceptación: los datos sobreviven a `restart` y a un kill; backup y restore verificados; las tools
  actuales y el `eval` sin regresión.

### Fase 3. Execution Ledger (6 a 8 días)

- Tablas `operation`, `attempt` y `event` (solo anexar). Clave `(scope, idempotency_key)` y
  `request_hash` para detectar el mismo key con otro payload.
- Estados: `reserved`, `running`, `succeeded`, `failed`, `unknown`, `abandoned`. Reserva atómica,
  leases con heartbeat y `fencing_token` (un proceso zombi no puede cerrar un intento nuevo).
- Clases de operación: `safe`, `verifiable` y `non_idempotent`. Las `non_idempotent` nunca se
  reintentan solas. Un lease vencido pasa a `unknown` y se reconcilia con un verificador por tipo o
  con una persona.
- Sin exactly-once. El ledger solo conoce lo que el cliente reporta, así que su cobertura depende de
  consultarlo antes de ejecutar (hook `PreToolUse` o consulta explícita guiada por instrucciones).
- Valkey solo como pista opcional (`SET NX EX`), nunca decisiva. Recuperación al arrancar.
- El reindex del shim (corre en el host) reporta `begin/complete` al servicio; nunca escribe SQLite.
- Aceptación: misma clave concurrente ejecuta una vez; un lease vencido se reconcilia; el historial
  sobrevive a reinicios.

### Fase 4. Memory Engine y aprobación humana (6 a 8 días)

- Estados `proposed`, `approved`, `rejected` y `superseded`; versiones y evidencias; recuperación
  con FTS5 (verificado disponible); redacción de secretos antes de persistir.
- Aprobación que el agente no puede falsificar: el agente tiene shell, Docker y lee tus archivos, así
  que un script o un token compartido no son una frontera. Diseño: firma ECDSA P-256 con clave
  privada en `C:\ProgramData\ai-context\` con ACL solo para Administradores. `approve.ps1` se
  auto-eleva (UAC en escritorio seguro), muestra la propuesta y firma `{id, hash, versión, decisión,
nonce, expiración}`. El servicio solo guarda la clave pública (montada de solo lectura), verifica
  la firma en una ruta `/admin` que no existe como tool MCP, y la revalida al leer. `cryptography` ya
  está en `uv.lock`, no hay dependencia nueva.
- Condición: Kiro y Claude nunca se ejecutan elevados (el usuario confirmó que no). Es una defensa
  frente a un agente normal o una inyección de prompt, no frente a malware con control total.
- Auditoría append-only con hash encadenado. Las memorias aprobadas se tratan como datos, no como
  instrucciones.
- Aceptación: una memoria pendiente no aparece en búsquedas; una aprobada sí; los secretos se
  redactan; la aprobación es imposible vía MCP.

### Fase 5. Invalidation Engine (4 a 6 días)

- Ligar memorias, resultados y aristas a hashes de archivo (ya existe `sha256` por archivo en el
  índice) y marcarlos `stale` cuando cambian. Enganche mínimo y opcional en `core._index_locked`.
- Aceptación: cambiar un archivo invalida solo lo ligado a él, sin falsos positivos.

### Fase 6. Graph Engine (8 a 12 días)

- Nodos desde el outline (`path`, `kind`, `symbol`) y aristas por extractores por lenguaje (imports,
  referencias, herencia, test-de) con evidencia por arista; análisis de impacto; proyección en Valkey.
- Limitación conocida: el chunking actual es por regex, no AST; la precisión de aristas será limitada.
- Aceptación: consulta de impacto sobre un caso conocido con evidencia por arista.

### Fase 7. Integración con Kiro (2 a 3 días)

- Hooks `AgentSpawn`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse` y `Stop` (existen como cadenas
  en el binario 3.5.0). Verificado: `PreToolUse` puede bloquear ("PreToolHook blocked the tool
  execution"). **Pendiente de verificar:** convención de exit code, matcher para tools MCP y la
  sintaxis de `toolsSettings`, `allowed_commands` y `denied_tools`. Configurar `cache_ttl_seconds` = 0
  en los hooks de decisión.
- Instalar el hook de reindexado (`Stop`) que el README documenta y no existe.
- Agente propio con permisos restrictivos y steering equivalente a `context-memory`.

### Fase 8. Integración con Claude Code (2 a 3 días)

- Instrucciones equivalentes al steering de Kiro en `CLAUDE.md` (cuándo usar outline, search y
  file_context, y que el código actual prevalece sobre el índice).
- Reglas de permisos para las herramientas `mcp__repo-context__*` y `mcp__postgres-cache__*`.
- Hooks de Claude Code para el ledger y la reindexación. **Pendiente de verificar** su semántica
  de bloqueo contra la versión instalada (2.1.317) antes de diseñar nada.
- Ledger y memoria viven en el servidor, así que se comparten entre Kiro y Claude. Añadir un campo
  `client` para distinguir el origen, y mantener la aprobación independiente del cliente.
- Aceptación: una memoria aprobada desde la terminal se recupera desde ambos clientes.

## 6. Decisiones ya tomadas

| Tema                 | Decisión                                                                                                                                                                          |
| -------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Nombres              | Proyectos `context` y `pg-cache`; contenedores `context-valkey`, `context-mcp`, `pg-cache-valkey`, `pg-cache-mcp`; servidores MCP `repo-context` y `postgres-cache` (sin cambios) |
| Valkey               | Uno por stack, `valkey-bundle` fijado por digest (9.1.3)                                                                                                                          |
| Volumen de `context` | Se conserva el nombre `fvp-context_fvp_valkey_data` (declarado `external`)                                                                                                        |
| Estructura           | Un Dockerfile y un Compose por stack, un único script de entrada; sin split infraestructura/aplicaciones                                                                          |
| Código               | Cada paquete en la raíz de su stack para no tocar `parents[1]`; los nombres de paquete no cambian                                                                                 |
| Pruebas              | `uv run --frozen --project <stack> --with pytest`, sin añadir pytest al proyecto                                                                                                  |
| Backups              | Fuera de `C:\REPOSITORIOS` (si no, `discover` los registraría como proyectos)                                                                                                     |
| Valkey de `pg-cache` | Se regeneró desde cero; los datos son caché reconstruible                                                                                                                         |

## 7. Reglas del usuario y particularidades a respetar

- Responder en español, conciso y técnico. Distinguir hecho, inferencia, propuesta y pendiente.
- No modificar nada sin autorización expresa; trabajar por fases pequeñas con plan previo.
- Modificar solo las líneas necesarias, sin espacios finales; 4 espacios en Python, C# y SQL.
- Git: `semver:feature` o `semver:fix` en el commit; nunca `git add .`, `-A` ni carpetas; agregar por
  ruta explícita; no rebase, merge ni reset sin autorización. Rama `main`, sin remoto.
- No ejecutar pruebas que el usuario no pidió (rechazó una llamada de prueba a Claude).
- **El hook `limpiar-formato` (Prettier) reformatea archivos tras `fs_write` y `str_replace`.** Reformateó
  el README completo. Para editar archivos existentes sin efectos colaterales, usar PowerShell.
- **Una regla de Kiro impide escribir en `~/.kiro/settings/`** con las herramientas de archivo. No
  esquivarla: dar el comando al usuario.
- PowerShell 5.1: no nombrar funciones `Cli` (alias de `Clear-Item`); `(valor)[0]` sobre un string
  devuelve el primer carácter; con `$ErrorActionPreference='Stop'` y `2>&1`, el progreso de docker
  falla; los scripts `.ps1` deben ser ASCII; la consola muestra mal las tildes pero los archivos son UTF-8.
- Con `appendonly yes` y solo un `dump.rdb`, Valkey arranca vacío: restaurar siempre con
  `ai-context.ps1 restore`.
- `redis-py` envía `INCR` como `INCRBY`: las ACL deben permitir ambos.

## 8. Cómo retomar

```powershell
cd C:\REPOSITORIOS\.ai-context
git log --oneline -n 8                 # dónde terminó el trabajo
.\ai-context.ps1 doctor                # estado real
.\ai-context.ps1 status
```

Después: aplicar 3.1, cerrar 3.2 y pedir autorización para la Fase 2. Documentación relacionada:
`docs/operacion.md` (comandos y reversión), `docs/fase0-baseline.md` (línea base) y `docs/rules.md`
(PBI de arquitectura de referencia).

Backups: `backups\` (RDB de Valkey con SHA-256) y `~\ai-context-backups\` (copia del proyecto de la
Fase 0, `fase1\` con `mcp.json`, `.claude.json` y archivos de la raíz). Contienen secretos: no mover
a una carpeta sincronizada.
