# Fase 2: persistencia SQLite y paquete `shared`

Plan del 2026-11-23, autorizado por el usuario. Alcance: stack `context` únicamente. El stack
`pg-cache` no se toca. Referencias: `docs/hoja-de-ruta.md` (sección 5) y `docs/rules.md` (PBI).

## 1. Objetivo

Dejar lista una base SQLite durable dentro del servicio `context-mcp`, con migraciones,
backup, restauración y diagnóstico, sin tablas de dominio todavía (Ledger y Memory llegan en las
Fases 3 y 4). Al terminar, las herramientas actuales y el `eval` no deben cambiar su resultado.

## 2. Hechos de partida (verificados en el código actual)

| Tema                    | Estado actual                                                                                   |
| ----------------------- | ----------------------------------------------------------------------------------------------- |
| `context-mcp`           | `read_only: true`, `tmpfs: /tmp`, `cap_drop: ALL`, `no-new-privileges`, UID 10001, `mem_limit: 2g` |
| Volúmenes del servicio  | Solo `./projects.json:/app/projects.json:ro`; ningún volumen escribible                          |
| Proceso                 | `uvicorn` de un solo proceso; las tools síncronas corren en hilos, más el hilo `_warm_worker`   |
| Shim y CLI              | Corren en el host y comparten `repo_context.config`; no deben abrir SQLite                       |
| Configuración           | `repo_context/config.py`, todo por variable de entorno                                         |
| ACL `repoctx`           | `~repoctx:v1:*` y 19 comandos; generada por `context/scripts/valkey-acl.ps1`                    |
| `ai-context.ps1`        | `backup`/`restore` solo manejan el RDB de Valkey; `doctor` no conoce SQLite                      |
| `.dockerignore`         | Ya excluye `*.db`, `*.db-wal` y `*.db-shm`                                                       |
| SQLite en la imagen     | 3.46.1 con FTS5 y WAL (Fase 0)                                                                  |
| Pruebas                 | 63 en `context/tests`, sin red ni Valkey (`conftest.py` bloquea `VALKEY_URL`)                   |

## 3. Diseño

### 3.1 Ubicación de los datos

- Volumen nombrado dedicado, **declarado `external`** en `compose.yml`, como el de Valkey, para que
  `docker compose down -v` nunca lo borre. Nombre propuesto: `context_sqlite_data`. Lo crea
  `ai-context.ps1 start` (`docker volume create`) si no existe.
- Montaje en `/var/lib/ai-context`; base `/var/lib/ai-context/context.db`. El rootfs sigue
  `read_only`.
- El Dockerfile crea `/var/lib/ai-context` con propietario `10001:10001`: al montar un volumen
  nombrado vacío, Docker copia la propiedad del punto de montaje de la imagen (a validar en E1).
- Descartado el bind mount a una carpeta de Windows: SQLite con WAL sobre el sistema de archivos
  compartido de Docker Desktop no garantiza bloqueos ni memoria compartida fiables.

### 3.2 Conexión y transacciones (`shared/db.py`)

- `sqlite3.connect(path, timeout=..., isolation_level=None)` y transacciones explícitas.
- PRAGMA por conexión: `journal_mode=WAL`, `synchronous=FULL`, `foreign_keys=ON` y
  `busy_timeout` (por defecto 5000 ms, configurable).
- Escrituras siempre con `BEGIN IMMEDIATE` mediante un gestor de contexto `write_tx()`. Lecturas
  con `BEGIN` diferido.
- Una conexión por hilo u operación, nunca compartida entre hilos. Pensado para varios escritores:
  hilos del servicio, el `docker exec` de backup y procesos futuros.
- Solo se abre si `REPO_CONTEXT_DB_PATH` está definido. En el host no lo está, así que el shim y
  el CLI no tocan SQLite.

### 3.3 Migraciones

- Carpeta `context/migrations/` con archivos `NNNN_<nombre>.sql`, copiada a la imagen.
- El ejecutor crea `schema_migrations(version INTEGER PRIMARY KEY, name TEXT NOT NULL,
checksum TEXT NOT NULL, applied_at TEXT NOT NULL)` y aplica las pendientes, cada una en su propio
  `BEGIN IMMEDIATE`: varios procesos que arrancan a la vez no pueden aplicar dos veces la misma.
- Si el checksum de una migración ya aplicada cambió, el servicio se niega a arrancar.
- En la Fase 2 no hay migraciones de dominio: solo el ejecutor y `schema_migrations`. Las tablas
  de Ledger y Memory llegan en sus fases.
- El servicio migra al arrancar y falla en el arranque si algo sale mal; así el contenedor queda
  _unhealthy_ y `doctor` lo detecta.

### 3.4 Paquete `shared` (mínimo)

`context/shared/`, al lado de `repo_context/` (decisión de la Fase 1: cada paquete en la raíz de
su stack). Contenido en esta fase:

| Módulo              | Responsabilidad                                                                 |
| ------------------- | ------------------------------------------------------------------------------- |
| `shared/config.py`  | `DB_PATH`, `DB_BUSY_TIMEOUT_MS` y la ruta de migraciones, por variable de entorno |
| `shared/db.py`      | Conexión, PRAGMA, `write_tx()`, migraciones, `backup_to()` e `integrity()`      |
| `shared/__main__.py`| CLI interna para `docker exec`: `check`, `backup <destino>` y `migrate`         |

Ids, redacción de secretos, validación de workspace y auth **no se mueven en esta fase** (ver
decisión D2): hoy viven en `repo_context` y funcionan, y moverlos tocaría código estable sin un
consumidor nuevo. Se añaden al empezar la fase que los necesita (ids en la 3, redacción en la 4).
`pyproject.toml` añade `shared` a `packages`, sin dependencias nuevas, así que `uv.lock` no cambia
de contenido.

### 3.5 ACL de Valkey

Sin cambios en esta fase (decisión D3): cada prefijo se añade en la fase del módulo que lo usa.
Nota para entonces: Valkey no admite llaves `{a,b}` en los patrones de clave, así que serán
patrones separados (`~repoctx:ledger:v1:*`, etc.), generados por `scripts/valkey-acl.ps1` y
aplicados con `ACL LOAD` sin reiniciar.

### 3.6 Operación (`ai-context.ps1`)

| Comando   | Cambio                                                                                                    |
| --------- | --------------------------------------------------------------------------------------------------------- |
| `start`   | Crea `context_sqlite_data` si no existe                                                                   |
| `status`  | Tamaño de la base y versión de esquema                                                                    |
| `backup`  | Además del RDB: `docker exec ... python -m shared backup` (API `Connection.backup()`, coherente con escrituras en curso) en una carpeta del volumen; luego `docker cp`, `integrity_check` sobre la copia, `context.db.sha256` y versión de esquema en `info.txt` |
| `restore` | Si la carpeta tiene `context.db`: verifica el SHA-256 y el `integrity_check`, hace un backup de seguridad, detiene `context-mcp`, aparta `context.db*` como `*.pre-restore-<fecha>` (no los borra), copia la base con un contenedor temporal UID 10001 y arranca |
| `doctor`  | Volumen montado y escribible por 10001, `integrity_check` = `ok`, `journal_mode` = `wal`, migraciones al día y checksums sin cambios |

La copia temporal del backup va al volumen y no a `/tmp`, porque `/tmp` es un tmpfs y cuenta contra
`mem_limit`.

## 4. Pasos

Cada paso termina en un estado verificable. Producción solo se toca en el paso 2.8 y antes te aviso.

| Paso | Contenido                                                                  | Toca producción | Horas |
| ---- | -------------------------------------------------------------------------- | --------------- | ----- |
| 2.0  | Backup de `context` (`ai-context.ps1 backup -Target context`) y huellas de `compose.yml` y `Dockerfile` | No (solo lectura) | 1 |
| 2.1  | Experimentos E1 a E6 en un entorno aislado (sección 5)                     | No              | 6     |
| 2.2  | `shared/` (config, db, CLI) y `pyproject.toml`                             | No              | 6     |
| 2.3  | Ejecutor de migraciones y carpeta `migrations/`                            | No              | 3     |
| 2.4  | Arranque del servicio: abrir y migrar si `REPO_CONTEXT_DB_PATH` existe     | No              | 2     |
| 2.5  | Pruebas unitarias (sección 6)                                              | No              | 6     |
| 2.6  | Dockerfile (punto de montaje, `COPY shared migrations`) y `compose.yml` (volumen externo, variable) | No | 2 |
| 2.7  | `ai-context.ps1`: `start`, `status`, `backup`, `restore` y `doctor`; prueba de backup y restore contra el entorno aislado | No | 8 |
| 2.8  | Despliegue: backup, `start -Target context -Build`, `doctor`              | **Sí** (aviso previo) | 2 |
| 2.9  | Validación en producción (sección 7) y `eval` frente a la línea base       | Lectura         | 2     |
| 2.10 | Documentación (`operacion.md`, `hoja-de-ruta.md`, README) y commit          | No              | 2     |
|      | **Total**                                                                  |                 | **40** (unos 5 días) |

### Avance

| Paso      | Estado                                                                                       |
| --------- | -------------------------------------------------------------------------------------------- |
| 2.0       | Hecho: `backups\context-20261123-121646` (112,5 MB, 122.762 claves)                           |
| 2.1       | Hecho: E1 a E6 superados (sección 5)                                                         |
| 2.2 a 2.5 | Hecho: `context/shared/` (`config.py`, `db.py`, `__main__.py`), `context/migrations/README.md`, arranque en `repo_context/mcp_server.py` (`main`), `pyproject.toml` (`packages`) y `tests/unit/test_shared_db.py`; 88 pruebas en verde (63 previas y 25 nuevas) |
| 2.6       | Hecho: Dockerfile (`COPY shared migrations`, punto de montaje `app:app` 0750) y `compose.yml` (volumen externo `context_sqlite_data`, `REPO_CONTEXT_DB_PATH`) |
| 2.7       | Hecho: `ai-context.ps1` (`start` crea el volumen; `status`, `backup`, `restore` y `doctor` con SQLite; `doctor` marca FAIL un contenedor que se reinicia en bucle). Probado en un stack aislado (sección 5.1) |
| 2.8       | Hecho: backup previo `context-20261123-130057` (solo Valkey, con el aviso esperado); `start -Target context -Build` creó `context_sqlite_data` y recreó solo `context-mcp` |
| 2.9       | Hecho (ver abajo)                                                                            |
| 2.10      | Hecho: `operacion.md`, `hoja-de-ruta.md` y este documento                                   |

Validación en producción (paso 2.9, 2026-11-23):

| Criterio                         | Resultado                                                                                   |
| -------------------------------- | ------------------------------------------------------------------------------------------- |
| `doctor`                         | 0 FAIL, 1 WARN (el de los 21 namespaces, previo); SQLite montado, escribible, `integrity ok`, WAL, esquema 0 |
| Backup completo                  | `context-20261123-130323`: RDB (122.762 claves) y `context.db` con SHA-256                   |
| `restore -VerifyOnly`            | Superado sobre ese backup (RDB y `context.db`)                                               |
| Persistencia                     | SHA-256 de `context.db` igual tras `docker restart` y tras recrear el contenedor. No se insertó una fila de prueba: la base aún no tiene tablas de dominio y crear una solo para la prueba ensuciaría producción |
| Tools MCP                        | Respuestas de las 5 tools (vía HTTP con el token) idénticas antes y después del despliegue, sin campos de tiempo |
| `eval`                           | Idéntico a la línea base: principal r@1 0,56, r@5 0,72, r@10 0,80, MRR 0,628; holdout r@1 0,167, r@5 0,417, r@10 0,50, MRR 0,283 |
| Pruebas                          | 88 en verde                                                                                  |
| `uv.lock`                        | Sin cambios                                                                                  |

Observación: `context.db` se crea con modo 0644 (umask del proceso). La carpeta padre es 0750 y
solo la usa el UID 10001, así que no es accesible por otros usuarios del contenedor.

`pyproject.toml` ya declara el paquete `shared`: el Dockerfile debe copiarlo (paso 2.6) antes de
reconstruir la imagen; si no, el build falla en `uv sync`.

## 5. Experimentos (paso 2.1)

Se hacen en un proyecto Compose aparte (`context-exp`), con un volumen desechable
`context-exp_sqlite`, la imagen construida en local con la misma configuración de seguridad que
producción (`read_only`, `cap_drop: ALL`, `no-new-privileges`, UID 10001), sin puertos publicados y
sin Valkey de producción. Al terminar se eliminan el contenedor, el volumen y la imagen de prueba.

| Id | Experimento                                                                                 | Criterio de éxito                                                                     |
| -- | ------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| E1 | Volumen nuevo vacío montado en `/var/lib/ai-context`: ¿puede escribir el UID 10001?          | Crea `context.db` sin `chown` manual ni root                                          |
| E2 | Rootfs `read_only`: creación de `-wal` y `-shm` junto a la base                              | `journal_mode=wal` persistido y los dos archivos creados en el volumen                |
| E3 | `docker kill -s KILL` con una transacción abierta y con commits aún sin checkpoint          | Tras reiniciar, la transacción abierta no existe, los commits sí, `integrity_check` = `ok` |
| E4 | Escritores concurrentes: 8 hilos y 2 procesos (`docker exec`) con `BEGIN IMMEDIATE`, 1000 escrituras cada uno | 0 escrituras perdidas, 0 `database is locked` con `busy_timeout`, conteo exacto |
| E5 | `restart`, `down` y `up` (sin `-v`), y recrear el contenedor                                 | Los datos persisten en los tres casos                                                 |
| E6 | Backup en caliente durante E4 y restauración en un volumen nuevo                            | Copia con `integrity_check` = `ok`, coherente con un instante; la restauración arranca |

Si E1 falla, la alternativa es que `ai-context.ps1 start` ajuste la propiedad del volumen con un
contenedor temporal antes de arrancar. El servicio nunca correrá como root.

### Resultados (2026-11-23)

Se ejecutaron con `docker run` (contenedor `context-exp`, volúmenes `context-exp_sqlite` y
`context-exp_restore`), con una imagen derivada de `context-mcp:local` que solo añade el punto de
montaje, `--read-only`, `--tmpfs /tmp`, `--cap-drop ALL`, `no-new-privileges` y `--network none`.
Se comprobó que `/` y `/app` rechazan la escritura. Todo se eliminó al terminar; producción no se tocó.

| Id | Resultado | Detalle                                                                                                      |
| -- | --------- | ------------------------------------------------------------------------------------------------------------ |
| E1 | Superado  | El volumen nuevo hereda `uid=10001` y el modo `0750` del punto de montaje; sin `chown` manual                 |
| E2 | Superado  | `journal_mode=wal`, `synchronous=2`; `context.db-wal` y `context.db-shm` se crean en el volumen; SQLite 3.46.1 |
| E3 | Superado  | `docker kill -s KILL` con 500 commits solo en el WAL (`wal_autocheckpoint=0`) y una transacción abierta de 500 filas: tras reiniciar hay 500 commits, 0 filas de la transacción abierta e `integrity_check` = `ok` |
| E4 | Superado  | 8 hilos y 2 procesos (`docker exec`) a la vez, 10.000 escrituras con `BEGIN IMMEDIATE`: 0 errores, 0 pérdidas, unas 800 escrituras/s con `synchronous=FULL` |
| E5 | Superado  | 10.501 filas tras `restart`, `stop`/`start` y `rm -f` + `run` con el mismo volumen                           |
| E6 | Superado  | 3 backups con `Connection.backup()` durante 12.000 escrituras concurrentes: cada copia íntegra (14.039, 16.061 y 17.832 filas) y sin errores en los escritores; total final 22.501. La copia sacada con `docker cp` y restaurada en un volumen nuevo por el UID 10001 (sin root) arranca con `integrity_check` = `ok` |

Ajustes para la implementación:

- Los archivos se crean con el grupo primario de `app` (gid 999), no 10001. En el Dockerfile real
  el punto de montaje se crea después de `useradd`, con `chown app:app` y `chmod 0750`.
- Una copia que llega desde Windows queda con modo `0755`. `restore` debe aplicar `chmod 0640`
  tras copiar. Para copiar basta el UID 10001: no hace falta `--user 0`.
- La carpeta de backups dentro del volumen (`/var/lib/ai-context/backup`) funciona con el rootfs
  de solo lectura.

### 5.1 Prueba de `ai-context.ps1` en un stack aislado (2026-11-23)

Copia de `context` con proyecto `context-test`, contenedores `context-test-*`, puertos 16379 y
18848, volúmenes `context-test_*`, imagen `context-mcp-test:local`, una migración de prueba
`0001_prueba.sql` y el script con esos nombres. Se eliminó todo al terminar.

| Caso                                                   | Resultado                                                                 |
| ------------------------------------------------------ | ------------------------------------------------------------------------- |
| `start -Build`                                         | Crea el volumen, el servicio aplica la migración al arrancar; ambos healthy |
| `doctor` / `status`                                    | 0 FAIL; montaje, escritura del UID 10001, integridad, WAL y esquema 1      |
| `backup`                                               | `dump.rdb` y `context.db` con SHA-256; `info.txt` con tamaño y esquema; staging borrado |
| `restore -VerifyOnly` y sin `-Force`                   | Verifica los dos componentes; sin `-Force` no ejecuta nada                 |
| `restore -Force` (100 filas en el backup, 150 después) | Vuelve a 100 filas y al valor previo en Valkey; `context.db.pre-restore-*` conservado; modo 0640 |
| Backup con una migración que la imagen no conoce       | `restore -VerifyOnly` lo rechaza antes de tocar nada                       |
| Migración aplicada y luego alterada                    | El servicio no arranca (reinicio en bucle con mensaje claro); `doctor` da FAIL; al revertir, vuelve |
| `docker kill -s KILL` del servicio                     | Datos intactos e `integrity_check` = `ok`                                  |

## 6. Pruebas automatizadas (paso 2.5)

En `context/tests/unit/`, con `tmp_path` y sin Valkey ni red:

- PRAGMA aplicados en cada conexión (`wal`, `synchronous=2`, `foreign_keys=1`, `busy_timeout`).
- `write_tx()`: commit, rollback ante una excepción y uso de `BEGIN IMMEDIATE`.
- Migraciones: idempotentes, en orden, una migración rota no deja un estado parcial, y un checksum
  alterado bloquea el arranque.
- Dos procesos migrando a la vez aplican cada versión una sola vez.
- Escritores concurrentes (hilos y procesos) sin pérdidas.
- `backup_to()` produce una base íntegra con el mismo contenido.
- Sin `REPO_CONTEXT_DB_PATH`, importar el servidor, el shim o el CLI no crea ningún archivo.

Comando, sin tocar `pyproject.toml` para pytest:

```powershell
uv run --frozen --project context --with pytest python -m pytest context\tests -q -p no:cacheprovider
```

## 7. Criterios de aceptación

1. Los datos sobreviven a `restart`, a la recreación del contenedor y a `docker kill -s KILL`
   (E3 y E5, y una repetición de E5 en producción con una fila de prueba que después se borra).
2. `ai-context.ps1 backup -Target context` genera el RDB y `context.db` con SHA-256, e
   `integrity_check` = `ok`.
3. `ai-context.ps1 restore -Target context -From <carpeta>` restaura los dos y aparta los
   archivos anteriores sin borrarlos (probado en el entorno aislado; en producción solo con
   `-VerifyOnly`, salvo que lo autorices).
4. `doctor`: 0 FAIL, con las comprobaciones nuevas de SQLite.
5. Sin regresión: las 63 pruebas actuales pasan, más las nuevas; el `eval` da los mismos valores
   que la línea base (principal MRR 0,628, recall@5 0,72; holdout MRR 0,283, recall@5 0,417); y
   `search_context_tool`, `get_outline_tool`, `get_file_context_tool`, `get_repo_overview` y
   `reindex_tool` responden igual que antes.
6. `pyproject.toml` solo cambia en `packages`; `uv.lock` sin cambios de dependencias.

## 8. Reversión

- Código: `git revert` del commit de la fase y `ai-context.ps1 start -Target context -Build`.
- Datos: el volumen `context_sqlite_data` no tiene información de dominio en esta fase; se
  conserva salvo que autorices borrarlo. Valkey no se modifica.

## 9. Riesgos

| Riesgo                                                     | Mitigación                                                       |
| ---------------------------------------------------------- | ---------------------------------------------------------------- |
| La propiedad del volumen no se hereda (E1)                 | Ajuste previo con un contenedor temporal, sin correr como root   |
| `database is locked` bajo carga                            | `BEGIN IMMEDIATE`, `busy_timeout` y transacciones cortas (E4)    |
| Backup grande en `/tmp` agota la memoria                   | La copia temporal se hace en el volumen, no en el tmpfs          |
| El hook de Prettier de Kiro reformatea archivos editados   | Revisar `git diff` antes de cada commit                          |
| Rebuild de la imagen cambia dependencias                   | `uv sync --frozen` y `uv.lock` sin cambios                       |

## 10. Decisiones (tomadas por el usuario el 2026-11-23)

| Id | Decisión                                                   | Resultado                                                                     |
| -- | ---------------------------------------------------------- | ----------------------------------------------------------------------------- |
| D1 | Gestión del volumen de SQLite                              | `external`, creado por `ai-context.ps1 start`; `down -v` no puede borrarlo    |
| D2 | Alcance de `shared` en esta fase                           | Solo config y db; ids, redacción, workspace y auth en la fase que los use     |
| D3 | ACL de los 4 prefijos nuevos                               | En la fase de cada módulo (mínimo privilegio); en la Fase 2 no cambia la ACL  |
| D4 | `/healthz` comprueba SQLite                                | No: el arranque ya falla si la base o las migraciones fallan; `doctor` hace el resto |
| D5 | `restore` real en producción como parte de la aceptación   | No: solo `-VerifyOnly` en producción; el restore real se prueba en el entorno aislado |
