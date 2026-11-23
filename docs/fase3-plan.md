# Fase 3: Execution Ledger

Plan del 2026-11-23, autorizado por el usuario. Alcance: stack `context` (servicio `context-mcp` y
shim). Referencias: `docs/hoja-de-ruta.md` (sección 5), `docs/rules.md` (Execution Ledger) y
`docs/fase2-plan.md` (base SQLite sobre la que se construye).

## 1. Objetivo

Registrar de forma persistente las operaciones que ejecutan los agentes y evitar que una operación
ya hecha, o en curso, se ejecute dos veces. Sin exactly-once: el ledger solo sabe lo que el cliente
le reporta, y su cobertura depende de que el cliente lo consulte antes de ejecutar (los hooks que
lo garantizan son de las Fases 7 y 8).

## 2. Hechos de partida (verificados en el código actual)

| Tema                    | Estado actual                                                                                       |
| ----------------------- | --------------------------------------------------------------------------------------------------- |
| SQLite                  | `shared.db`: WAL, `synchronous=FULL`, `write_tx()` con `BEGIN IMMEDIATE`, migraciones con checksum; esquema 0 en producción |
| Tools                   | `@mcp.tool()` + `@instrumented` en `repo_context/mcp_server.py`; validación con `_check_str`; errores genéricos sin trazas |
| Resolución de proyecto  | `_active_project(workspace)` devuelve `out_of_scope`, `unregistered`, `disabled` o el proyecto      |
| Shim                    | Proxy dinámico: publica cualquier tool nueva del servicio sin cambios e inyecta `workspace`; `reindex_tool` corre en el host (`_reindex_local`) |
| Lock de reindexado      | `core._acquire_lock`: `SET NX EX` en Valkey (independiente del ledger)                              |
| Hilos del servicio      | Las tools síncronas corren en hilos; ya existe un hilo de fondo (`_warm_worker`)                    |
| ACL `repoctx`           | `~repoctx:v1:*`; el prefijo `repoctx:ledger:v1:*` no está permitido                                 |

## 3. Diseño

### 3.1 Módulos

| Ubicación                         | Responsabilidad                                                                 |
| --------------------------------- | ------------------------------------------------------------------------------- |
| `context/execution_ledger/`       | Dominio: modelo, máquina de estados, reservas, leases, expiración. No importa `mcp` |
| `context/execution_ledger/__main__.py` | CLI de operación para personas (`docker exec`): listar, ver, resolver      |
| `context/shared/redaction.py`     | Redacción de secretos antes de persistir texto libre (decisión D2)              |
| `context/repo_context/mcp_server.py` | Capa MCP: tools `ledger_*`, validación de argumentos y resolución del scope  |
| `context/repo_context/shim.py`    | Registra cada `reindex_tool` local en el ledger a través del servicio           |
| `context/migrations/0001_execution_ledger.sql` | Tablas, índices y triggers                                         |

El ledger vive en el proceso de `context-mcp` (sin contenedor nuevo). El shim y el CLI del host
nunca abren SQLite: llaman al servicio.

### 3.2 Modelo (migración `0001_execution_ledger.sql`)

| Tabla       | Contenido                                                                                                  |
| ----------- | ---------------------------------------------------------------------------------------------------------- |
| `operation` | `id`, `scope`, `idempotency_key`, `operation_type`, `op_class`, `request_hash`, `state`, `fence`, `current_attempt`, `client`, `summary`, `result`, fechas. `UNIQUE (scope, idempotency_key)` |
| `attempt`   | `id`, `operation_id`, `attempt_no`, `fencing_token`, `state`, `holder`, `lease_expires_at`, `started_at`, `heartbeat_at`, `ended_at`, `error`. `UNIQUE (operation_id, attempt_no)` |
| `event`     | `id` autoincremental, `operation_id`, `attempt_id`, `at`, `type`, `from_state`, `to_state`, `actor` (`client`, `system` o `human`), `detail` JSON. **Solo anexar**: triggers `BEFORE UPDATE` y `BEFORE DELETE` con `RAISE(ABORT)` |

- `CHECK` sobre los estados y las clases; claves foráneas activas (`foreign_keys=ON`).
- Tiempos en milisegundos UTC del servidor. El cliente nunca envía tiempos.
- `request_hash`: SHA-256 del JSON canónico de `request` (`sort_keys`, separadores compactos). El
  `request` no se guarda; solo su hash.
- `fencing_token`: contador `operation.fence`, que se incrementa en cada intento. Heartbeat,
  start y complete exigen el token del intento vigente.

### 3.3 Estados y reglas

Estados de operación e intento: `reserved`, `running`, `succeeded`, `failed`, `unknown` y
`abandoned`. Clases: `safe` (repetir no tiene efectos), `verifiable` (el resultado puede
comprobarse mirando el estado) y `non_idempotent`.

Respuesta de `reserve` según el estado de la operación con la misma `(scope, idempotency_key)`:

| Estado actual                       | `safe`          | `verifiable`                 | `non_idempotent`             |
| ----------------------------------- | --------------- | ---------------------------- | ---------------------------- |
| No existe                           | `reserved`      | `reserved`                   | `reserved`                   |
| Otro `request_hash`                 | `conflict`      | `conflict`                   | `conflict`                   |
| `reserved` o `running` con lease vigente | `in_progress` | `in_progress`             | `in_progress`                |
| `succeeded`                         | `already_succeeded` (con resultado) | igual    | igual                        |
| `failed`                            | nuevo intento   | nuevo intento                | `needs_reconciliation`       |
| `abandoned`                         | nuevo intento   | nuevo intento                | nuevo intento                |
| `unknown`                           | (no ocurre)     | `needs_reconciliation`       | `needs_reconciliation`       |

Expiración del lease (sin heartbeat a tiempo):

| Estado del intento | `safe`      | `verifiable` y `non_idempotent` |
| ------------------ | ----------- | ------------------------------- |
| `reserved`         | `abandoned` | `unknown`                       |
| `running`          | `abandoned` | `unknown`                       |

Se aplica la regla prudente también a `reserved`: un cliente pudo ejecutar sin llamar a `start`.

- `unknown` en `verifiable`: el cliente comprueba el estado real y lo informa con
  `ledger_resolve_tool` y una evidencia; queda `actor=client` en el evento.
- `unknown` o `failed` en `non_idempotent`: solo una persona resuelve, con el CLI (decisión D3).
  Nunca se reintenta solo.
- La expiración se evalúa al leer o reservar (perezosa), en un hilo de fondo cada 30 s y al
  arrancar el servicio (recuperación).
- Toda transición escribe un `event` en la misma transacción `BEGIN IMMEDIATE`.

### 3.4 Tools MCP

Todas con `workspace` (lo inyecta el shim) e `@instrumented`. El `scope` lo calcula el servidor
como `project:<id>` a partir del workspace (decisión D4); el cliente no lo elige.

| Tool                       | Uso                                                                                       |
| -------------------------- | ----------------------------------------------------------------------------------------- |
| `ledger_reserve_tool`      | `idempotency_key`, `operation_type`, `op_class`, `request`, `lease_seconds`, `summary`, `client`. Devuelve la decisión y, si hay intento nuevo, `attempt_id` y `fencing_token` |
| `ledger_start_tool`        | `reserved` → `running`                                                                     |
| `ledger_heartbeat_tool`    | Renueva el lease                                                                          |
| `ledger_complete_tool`     | `succeeded` o `failed`, con `result` o `error` (redactados y limitados)                   |
| `ledger_resolve_tool`      | Resuelve un `unknown` de clase `verifiable` con evidencia                                 |
| `ledger_get_tool`          | Operación con sus intentos y eventos, por `idempotency_key` u `operation_id`              |
| `ledger_history_tool`      | Operaciones del scope filtradas por estado o tipo, paginadas                              |

Límites: `idempotency_key` hasta 200 caracteres; `operation_type` con `[a-z0-9_.:-]{1,64}`;
`request` hasta 64 KB (solo se guarda el hash); `summary` hasta 500; `result` y `error` hasta 8 KB
después de redactar; lease de 10 a 3600 s. Un token obsoleto devuelve `stale_attempt` y no cambia
nada.

### 3.5 Shim y reindexado

`_reindex_local` reporta al servicio `reserve` y `start` antes de indexar, y `complete` al terminar,
con `operation_type=reindex`, `op_class=safe` y una clave única por ejecución (es historial, no
deduplicación: el lock de Valkey sigue evitando reindexados simultáneos). Si el ledger no
responde, el reindexado se hace igual y se registra en el log del shim: el ledger nunca bloquea
la función existente.

### 3.6 Operación

| Comando                                                                 | Uso                                                   |
| ----------------------------------------------------------------------- | ----------------------------------------------------- |
| `.\ai-context.ps1 ledger [-State unknown] [-Limit 50]`                  | Lista operaciones (por defecto, las que necesitan atención) |
| `.\ai-context.ps1 ledger -Operation <id>`                               | Detalle con intentos y eventos                        |
| `.\ai-context.ps1 ledger -Operation <id> -Resolve succeeded\|failed\|abandoned -Note "<texto>"` | Resolución humana (`actor=human`); `abandoned` permite un nuevo intento |

Usan `docker exec context-mcp python -m execution_ledger ...`. `doctor` añade un WARN si hay
operaciones en `unknown` o `failed` de clase `non_idempotent`. `backup` y `restore` no cambian:
el ledger está dentro de `context.db`.

## 4. Pasos

| Paso | Contenido                                                                     | Toca producción       | Horas |
| ---- | ----------------------------------------------------------------------------- | --------------------- | ----- |
| 3.0  | Backup de `context` y foto de las tools (script de la Fase 2)                 | No (solo lectura)     | 1     |
| 3.1  | Migración `0001_execution_ledger.sql`                                         | No                    | 3     |
| 3.2  | Paquete `execution_ledger` (dominio, máquina de estados, expiración)           | No                    | 12    |
| 3.3  | `shared/redaction.py`                                                         | No                    | 3     |
| 3.4  | Tools MCP y hilo de expiración en el servicio                                 | No                    | 5     |
| 3.5  | Integración del shim con el reindexado                                        | No                    | 3     |
| 3.6  | CLI de operación, comando `ledger` y `doctor` en `ai-context.ps1`              | No                    | 5     |
| 3.7  | Pruebas unitarias y de concurrencia (sección 5)                               | No                    | 10    |
| 3.8  | Prueba en un stack aislado (como la 5.1 de la Fase 2)                          | No                    | 3     |
| 3.9  | Despliegue y validación (sección 6)                                           | **Sí** (aviso previo) | 3     |
| 3.10 | Documentación y commit                                                        | No                    | 2     |
|      | **Total**                                                                     |                       | **50** (unos 6 a 7 días) |

### Avance

| Paso      | Estado                                                                                              |
| --------- | --------------------------------------------------------------------------------------------------- |
| 3.0       | Hecho: `backups\context-20261123-131448`; tools idénticas a la foto posterior a la Fase 2            |
| 3.1 a 3.7 | Hecho: `migrations/0001_execution_ledger.sql`, `execution_ledger/` (`ledger.py`, `__main__.py`), `shared/redaction.py`, 7 tools e hilo `ledger-sweeper` en `mcp_server.py`, registro del reindexado en `shim.py`, comando `ledger` y aviso de `doctor` en `ai-context.ps1`, Dockerfile y `pyproject.toml`; 159 pruebas en verde (88 previas y 71 nuevas) |
| 3.8       | Hecho: prueba en un stack aislado (ver abajo); todo eliminado al terminar                            |
| 3.9       | Hecho (ver abajo). La resolución humana de la operación de aceptación `non_idempotent` la hizo el usuario el 2026-11-23 con `ai-context.ps1 ledger -Resolve abandoned` |
| 3.10      | Hecho: `operacion.md`, `hoja-de-ruta.md` y este documento                                           |

Despliegue y validación en producción (paso 3.9, 2026-11-23):

| Criterio                       | Resultado                                                                                     |
| ------------------------------ | --------------------------------------------------------------------------------------------- |
| Backups                        | Previo `context-20261123-132928` (esquema 0); posterior `context-20261123-133416` (esquema 1), verificado con `restore -VerifyOnly` |
| Despliegue                     | `start -Target context -Build`: solo se recreó `context-mcp`; migración 0001 aplicada al arrancar |
| `doctor`                       | 0 FAIL; WARN previo de namespaces y WARN esperado del ledger (la operación de aceptación pendiente) |
| Tools actuales                 | Las 6 respuestas de la foto, idénticas antes y después; 7 tools nuevas `ledger_*`              |
| `eval`                         | Idéntico a la línea base (principal MRR 0,628, r@5 0,72; holdout MRR 0,283, r@5 0,417)        |
| Pruebas                        | 159 en verde                                                                                  |
| Misma clave concurrente        | 10 sesiones HTTP: 1 `reserved`, 9 `in_progress` (`acceptance-race-20261123`)                   |
| Lease vencido, `verifiable`    | `unknown` tras el barrido; `ledger_resolve_tool` → `succeeded`; la misma clave devuelve después `already_succeeded` |
| Lease vencido, `non_idempotent`| `unknown`; aparece en `ai-context.ps1 ledger` y en `doctor`; pendiente de resolución humana   |
| Shim sobre HTTP real           | Registra `reindex` `succeeded` con `client=shim`. El resultado era simulado (`"nota": "resultado simulado"`): no hubo reindexado real |
| Persistencia                   | 3 operaciones y 8 eventos antes y después de `docker restart`                                 |

Operaciones de aceptación que quedan en el historial de producción (solo anexar): `acceptance.race`,
`acceptance.verifiable` y un `reindex` simulado del proyecto `makers-module-mffvp-backend`.

Prueba en un stack aislado (paso 3.8, 2026-11-23): copia de `context` como `context-test`
(puertos 16379 y 18848, volúmenes `context-test_*`, imagen `context-mcp-test:local`).

| Caso                                                         | Resultado                                                                 |
| ------------------------------------------------------------ | ------------------------------------------------------------------------- |
| `start -Build`                                               | El servicio aplica la migración 0001 al arrancar; `doctor` 0 FAIL y `ledger: ninguna operacion necesita atencion` |
| 10 sesiones HTTP reservan la misma clave a la vez            | 1 `reserved` y 9 `in_progress`                                           |
| Shim (`_ledger_begin`/`_ledger_end`) sobre HTTP real         | Operación `reindex`, clase `safe`, `client=shim`, `succeeded`              |
| Lease vencido (`verifiable`, 10 s; `non_idempotent`, 60 s)   | El hilo de barrido los pasa a `unknown` (`lease_expired`, `actor=system`) |
| `ledger_resolve_tool` sobre la `verifiable`                  | `succeeded`, `actor=client`                                               |
| `doctor` con la `non_idempotent` pendiente                   | WARN `ledger: 1 operaciones necesitan atencion`                          |
| `ai-context.ps1 ledger` / `-Operation` / `-Resolve abandoned -Note` con tildes | Lista, detalle con intentos y eventos, y resolución `actor=human` con la nota intacta |
| `restart`, recreación y `docker kill -s KILL`                | 3 operaciones y 9 eventos en los tres casos; `integrity_check` = `ok`      |
| `backup` y `restore -VerifyOnly`                             | `context.db` con el ledger (esquema 1) respaldado y verificado            |

Detalles de implementación que precisan el diseño:

- `conflict` también cuando la misma clave llega con otro `operation_type` u `op_class`.
- Cierre tardío: si el lease venció pero no hay un intento nuevo, el titular del token vigente aún
  puede cerrar con `complete` (evento `late_completed`). Con un intento nuevo, `stale_attempt`.
- Los heartbeats no generan eventos (no son transiciones).
- Al resolver un `failed`, el intento conserva su estado `failed`; solo cambia la operación.
- El CLI escribe JSON con escapes ASCII: PowerShell 5.1 decodifica mal la salida UTF-8 de `docker exec`.
- Hasta reconstruir la imagen, `execution_ledger` no está en el contenedor: el Dockerfile ya lo copia.

## 5. Pruebas

En `context/tests/unit/`, sin Valkey ni red, con reloj inyectable:

- Tabla completa de la sección 3.3: cada estado por cada clase.
- Concurrencia: 8 hilos y 2 procesos reservan la misma clave a la vez; exactamente uno recibe
  `reserved` y el resto `in_progress`.
- Fencing: tras expirar y reintentar, el token viejo recibe `stale_attempt` en heartbeat, start y
  complete, y no altera nada.
- Expiración por clase, recuperación al reabrir la base y barrido del hilo.
- `event` rechaza `UPDATE` y `DELETE`; cada transición deja exactamente un evento.
- `conflict` con el mismo key y otro payload; hash estable ante el orden de claves.
- Redacción: tokens Bearer, `password=`, cadenas de conexión, claves privadas PEM, claves de API
  conocidas; y que el texto sin secretos no cambia.
- Tools: validación de argumentos, scope por workspace (`out_of_scope`, `unregistered`).
- Shim: el reindexado se registra, y si el ledger falla se reindexa igual.
- CLI: listar, ver y resolver.

## 6. Criterios de aceptación

1. La misma clave enviada a la vez desde dos clientes HTTP ejecuta una sola vez (en producción,
   con un `operation_type` de prueba).
2. Un lease vencido pasa a `unknown` o `abandoned` según la clase, y se reconcilia con
   `ledger_resolve_tool` (verifiable) o con `ai-context.ps1 ledger -Resolve` (non_idempotent).
3. El historial sobrevive a `restart`, a la recreación del contenedor y a `docker kill -s KILL`.
4. Un `reindex_tool` desde el shim aparece en `ledger_history_tool` como `succeeded`.
5. Sin regresión: las 5 tools actuales responden igual; el `eval` no cambia; `doctor` 0 FAIL;
   todas las pruebas en verde; `uv.lock` sin cambios.

Las operaciones de prueba de producción se marcan con `operation_type=acceptance.*` y quedan en el
historial: el ledger es solo anexar y no se borran.

## 7. Reversión

- Código: `git revert` y `ai-context.ps1 start -Target context -Build`. La imagen anterior falla al
  arrancar si la base tiene la migración 0001 y su código no la conoce (protección de la Fase 2):
  hay que restaurar el `context.db` del backup del paso 3.0 con `restore`, o apartar la base.
- Datos: el backup del paso 3.0 contiene la base sin ledger.

## 8. Riesgos

| Riesgo                                                        | Mitigación                                                       |
| ------------------------------------------------------------- | ---------------------------------------------------------------- |
| Los agentes no consultan el ledger antes de ejecutar          | Fuera de alcance: hooks de las Fases 7 y 8; aquí, tools y guía   |
| Reloj del contenedor ajustado hacia atrás                     | Leases holgados (mínimo 10 s) y tiempos solo del servidor        |
| Crecimiento ilimitado de `event`                              | Volumen bajo previsto; política de retención como decisión futura |
| La resolución humana por CLI no es infalsificable             | Es la de la Fase 4 (firma ECDSA); aquí queda registrada como `actor=human` |
| Un secreto llega a `result` con un formato no reconocido      | Límite de tamaño y patrones ampliables; el `request` nunca se guarda |

## 9. Decisiones (tomadas por el usuario el 2026-11-23)

| Id | Decisión                                         | Resultado                                                                    |
| -- | ------------------------------------------------ | ---------------------------------------------------------------------------- |
| D1 | Pista en Valkey (`SET NX EX`)                    | No implementarla: `BEGIN IMMEDIATE` ya decide y la pista no aporta; la ACL no cambia |
| D2 | Redacción de secretos                            | Adelantar una versión mínima a `shared/redaction.py`, porque el ledger guarda texto libre |
| D3 | Resolución humana de `non_idempotent`            | CLI por `docker exec` ahora (registrada, no infalsificable); la firma llega en la Fase 4 |
| D4 | Scope                                            | Solo `project:<id>` del workspace; sin scope global                          |
