# Hoja de ruta de IA Context

Documento de traspaso para retomar el trabajo. Estado al 2026-11-24: las fases 0 a 10 están
cerradas; lo que queda está en la sección 3. Último commit: ver `git log`.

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
| 1.9 Retiro del stack anterior                                        | Hecho (1.9 y 1.9b, 2026-11-23)        |
| 1.10 Registro de los MCP en Claude Code                              | Hecho (alcance `user`), ver sección 4 |
| 2. Persistencia SQLite                                               | Hecha (2026-11-23), ver `fase2-plan.md` |
| 3. Execution Ledger                                                  | Hecha (2026-11-23), ver `fase3-plan.md` |
| 4. Memory Engine                                                     | Hecha (2026-11-23), ver `fase4-plan.md` |
| 5. Invalidation Engine                                               | Hecha (2026-11-23), ver `fase5-plan.md` |
| 6. Graph Engine                                                      | Hecha (2026-11-23), ver `fase6-plan.md` |
| 7. Integración con Kiro                                              | Hecha (2026-11-23), ver `fase7-plan.md` |
| 8. Integración con Claude Code                                       | Hecha (2026-11-23), ver `fase8-plan.md` |
| 9. Mejoras sobre limitaciones (revocación, estado, grafo, fragmentos, `baseline`) | Hecha (2026-11-24), ver `fase9-plan.md` |
| 10. Optimización (arranque de los MCP, límites de recursos, código modular, gateway nginx, limpieza de Docker) | Hecha (2026-11-24), ver `fase10-plan.md` |

Estado operativo verificado (2026-11-24):

- 5 contenedores sanos: `context-valkey`, `context-mcp`, `pg-cache-valkey`, `pg-cache-mcp` y
  `gateway-nginx` (única puerta de entrada de los MCP en 127.0.0.1:8848 y :8849).
- `.\ai-context.ps1 doctor`: 0 FAIL. Warnings esperados: 21 namespaces en Valkey frente a 19
  proyectos y, durante 24 h, el aviso de aprobaciones o revocaciones recientes. Comprueba también
  SQLite (esquema 5), ledger, memorias (clave, auditoría, firmas), invalidación, grafos, ACL del grafo y
  la referencia del despliegue (`baseline`).
- Pruebas: 287 en `context` (incluye la foto de las 20 tools, `tests\unit\tools_snapshot.json`) y 24 en
  `pg-cache`; `eval` del grafo 75 casos (25/25 por tipo).
- `repo-context` publica 20 tools (búsqueda, ledger, memorias, grafo y estado) más `memory_approve_tool`
  del shim.
- Datos: `context-valkey` unas 128.800 claves (incluida la proyección del grafo); `context.db` 34 MB
  (grafo de `makers-module-mffvp-backend`); `pg-cache-valkey` 331 claves.
- Calidad de búsqueda (medida el 2026-11-24 tras la Fase 10; línea base de la Fase 0 entre paréntesis):
  principal MRR 0,608 (0,628), recall@1 0,52, recall@5 0,72 (0,72), recall@10 0,80; holdout MRR 0,283
  (0,283), recall@5 0,417 (0,417). La variación del principal viene del reindexado del 2026-11-23.
- Clientes: Claude Code (hooks, permisos, reglas en `~/.claude/rules`, skill `azure-tasks-estimation`)
  y Kiro (hook `Stop`, steering en `~/.kiro/steering`), con `client=claude`/`kiro`. El formateador de
  los hooks vive en `tools\formatear\` (no formatea `.md`, `.json` ni `.yml`).

## 3. Pendientes

Hechos de fases anteriores que ya no aplican: el cambio de `mcp.json` de Kiro y el retiro del stack de
la raíz (Fase 1) y el hook de reindexado del README (sustituido en las Fases 7 y 8).

### 3.1 Acción del usuario

- **Rotar `KIRO_API_KEY`.** El sondeo de la Fase 7 la registró y quedó en el historial de una sesión de
  Claude Code (`docs/fase7-plan.md`, incidente). El log ya se borró.

### 3.2 Verificaciones abiertas

- **Reconexión del shim** ante un reinicio real de `context-mcp`: probada solo con sesiones simuladas
  (la prueba real se canceló por su duración). Se confirma si una sesión abierta sigue funcionando tras
  el próximo despliegue.
- **Línea base de búsqueda.** Medida de nuevo el 2026-11-24 (ver sección 2): el principal bajó de MRR 0,628
  a 0,608 tras el reindexado del 2026-11-23 (249 archivos cambiados y 3 borrados). Antes del próximo
  cambio de ranking, repetir la medición y comparar con estos valores.
- **Formateo desde Kiro** en una sesión real (que su tool de escritura envíe la ruta en `path`): probado
  solo con un evento simulado.
- **Detección de cambios del despliegue** (`baseline`): comprobado que coincide tras generarla; no
  probado en vivo que una diferencia real dé WARN.

### 3.3 Limitaciones conocidas (aceptadas o por decidir)

| Área         | Limitación                                                                              | Referencia        |
| ------------ | --------------------------------------------------------------------------------------- | ----------------- |
| Seguridad    | Quien tenga acceso a Docker puede alterar el despliegue; las reglas `ask` son un freno, no una frontera. **Mitigado (Fase 9):** `baseline` y `doctor` detectan los cambios, pero un agente con Docker también podría rehacer la referencia | Fase 4 D3, Fase 8 D1, Fase 9 D |
| Seguridad    | La clave de aprobación no tiene contraseña: cualquier proceso del usuario puede firmar. No se puede respaldar; si se borra, hay que crear otra y reinicializar la fijada. **Mitigado (Fase 9):** avisos de aprobaciones y revocaciones de 24 h y revocación firmada | Fase 8, 8.9; Fase 9 A |
| Seguridad    | En Kiro, responder "trust" al permiso de `memory_approve_tool` deja de pedirlo en esa sesión | Fase 7 |
| Ledger       | Sin política de retención de `event`; quedan operaciones de aceptación y un `reindex` simulado de la Fase 3 | Fase 3 |
| Invalidación | El índice es la referencia (un cambio no cuenta hasta reindexar); el barrido de 30 s no registra cambios deshechos entre barridos; las evidencias sin `lines` siguen la regla de archivo completo | Fase 5, Fase 9 C |
| Grafo        | Aproximado (regex): 15,7 % de `uses` con confianza `low`; líneas aproximadas; solo C#, TypeScript y GraphQL; se reconstruye en la siguiente consulta, sin hilo de fondo | Fase 6 |
| Kiro         | Sin contexto al iniciar (`AgentSpawn` no se dispara) ni registro de comandos en el ledger (sus hooks no ven la shell) | Fase 7 |

Resueltas en la Fase 9: revocación de memorias, crecimiento del grafo (limpieza automática), latencia
de los hooks de Claude Code (inicio de sesión de 4,4 s a 1,5 s; aviso previo a comandos de 3,6 s a 1,6 s)
e invalidación por archivo completo cuando la evidencia cita líneas.

### 3.4 Mantenimiento menor (requiere autorización)

- `backups\` acumula unas 24 carpetas y más de 2 GB de las pruebas y despliegues del 2026-11-23 y 24:
  definir una política de retención y limpiar.
- Dos namespaces en `context-valkey` sin proyecto registrado y claves `pgmcp:v1:*` antiguas en el mismo
  volumen.
- Volumen anónimo `c5900cf9...` de origen desconocido: no tocar.
- Caché de build de Docker (hecho en la Fase 10) y `.cache/` de la raíz (modelo fastembed del uso en host): opcional.
- `registry.normalize` no resuelve `..` en rutas de Windows: no es explotable hoy, pero conviene
  endurecerlo y cubrirlo con un test.
- El holdout de búsqueda es bajo (MRR 0,283): oportunidad de mejora del ranking.
- `logs\claude-hooks.log` contiene líneas `ERROR` de pruebas manuales del 2026-11-23 (no son fallos).

## 4. Claude Code

Registrado con la CLI oficial en alcance `user` (disponible en todos tus proyectos), sin secretos
en la configuración: el shim lee el token de `context\.env` o `pg-cache\.env`.

```
claude mcp add repo-context --scope user -e REPO_CONTEXT_ROOT=. -e PYTHONUNBUFFERED=1 -e REPO_CONTEXT_CLIENT=claude -- C:\REPOSITORIOS\.ai-context\context\.venv\Scripts\python.exe -m repo_context.shim
claude mcp add postgres-cache --scope user -e PYTHONUNBUFFERED=1 -- C:\REPOSITORIOS\.ai-context\pg-cache\.venv\Scripts\python.exe -m pg_cache_mcp.shim
```

- Desde la Fase 10 se lanzan con el `python.exe` del venv (sin `uv run`); `ai-context.ps1 start`
  mantiene los venv con `uv sync --frozen`.
- Ambos aparecen `✔ Connected` en `claude mcp get`. Copia previa de `~/.claude.json` en
  `~\ai-context-backups\fase1\claude.json.20261119-143744`.
- Para quitarlos: `claude mcp remove repo-context -s user` y `claude mcp remove postgres-cache -s user`.
- El workspace sale del directorio de trabajo con el que Claude Code lanza el servidor. Debe estar
  bajo `C:\REPOSITORIOS` y registrado en `context\projects.json`; si no, las herramientas devuelven
  `out_of_scope` o `unregistered`. Las herramientas aceptan además un parámetro `workspace`.
- `postgres-cache` requiere `database` (`fvp` o `reports`) porque hay dos bases.
- Nombres de herramienta en Claude Code: `mcp__repo-context__<herramienta>` y
  `mcp__postgres-cache__<herramienta>` (útil para reglas de permisos).
- Verificado en uso real (Fase 8): sesiones nuevas de Claude Code usan las tools, el contexto de
  inicio y la aprobación desde el chat.
- Claude Desktop no está instalado. Los conectores de claude.ai son remotos: los servicios locales
  escuchan solo en loopback y no son alcanzables desde ahí. No se configuró nada de eso.

## 5. Plan original de las fases (histórico)

Plan del 2026-11-19, conservado como referencia: todas las fases están hechas y lo implementado,
con sus cambios respecto a este plan, está en `docs/faseN-plan.md`. Cada fase requirió autorización
expresa, plan, pruebas y criterios de aceptación.

### Fase 2. Persistencia y base compartida (4 a 6 días)

- Volumen nombrado nuevo para SQLite montado en el servicio `context-mcp` (el rootfs sigue
  `read_only`); el Dockerfile crea el punto de montaje con propietario UID 10001.
- Un archivo `context.db`, WAL, `synchronous=FULL`, `busy_timeout`, `foreign_keys=ON`, escrituras
  con `BEGIN IMMEDIATE`, tabla `schema_migrations`. Diseñar para varios escritores: no suponer uno solo.
- Paquete `shared` mínimo (configuración, ids, redacción de secretos, validación de workspace, auth).
- ACL: sin cambios en la Fase 2 (decisión D3 de `fase2-plan.md`); cada prefijo
  `~repoctx:<módulo>:v1:*` se añade en la fase de su módulo, sin comandos nuevos.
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
- No ejecutar pruebas que el usuario no pidió; preferir pruebas rápidas y proponer antes las largas
  (por ejemplo, un stack aislado) con su duración.
- **Editar archivos solo con las herramientas nativas** (`Read`, `Edit`, `Write` en Claude Code;
  `fs_write`, `str_replace` en Kiro): nada de `python -c`, `sed`, heredocs, `Set-Content` ni scripts
  que escriban archivos. La shell queda para pruebas, compilaciones, git y comandos del sistema.
- **Formateador de los hooks** (`tools\formatear\formatear.js`, en Claude Code y Kiro): formatea `.cs`,
  `.sql`, `.ts`/`.js`, `.html` y `.css` tras cada edición; no toca `.md`, `.json` ni `.yml` para no
  reformatear documentos enteros (antes reformateó el README completo).
- La configuración de `~/.kiro` la aplica Claude Code con copia previa (decisión D1 de la Fase 7; antes
  se daban los comandos al usuario por una regla del agente de Kiro).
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

Todas las fases (0 a 10) están cerradas; lo que queda está en la sección 3. Documentación
relacionada: `docs/operacion.md` (comandos y reversión), `docs/faseN-plan.md` (diseño, pruebas y
validación de cada fase), `docs/fase0-baseline.md` (línea base) y `docs/rules.md` (PBI de
arquitectura de referencia).

Backups: `backups\` (RDB de Valkey y `context.db` con SHA-256) y `~\ai-context-backups\` (copia del
proyecto de la Fase 0 y copias previas de configuración: `fase1\`, `fase7\` con `~/.kiro`, `fase8\`
con `~/.claude` y `users.acl.pre-fase6`). Contienen secretos: no mover a una carpeta sincronizada.
