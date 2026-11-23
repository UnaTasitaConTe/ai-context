# Fase 5: Invalidation Engine

Plan del 2026-11-23, autorizado por el usuario. Alcance: stack `context` (servicio `context-mcp`).
Referencias: `docs/hoja-de-ruta.md` (sección 5), `docs/rules.md` (Invalidation Engine),
`docs/fase4-plan.md` (memorias y evidencias).

## 1. Objetivo

Detectar el conocimiento desactualizado cuando cambia el código del que depende: una memoria cuya
evidencia apunta a un archivo que cambió (o desapareció) pasa a `stale`, y solo esa. Aceptación de
la hoja de ruta: cambiar un archivo invalida solo lo ligado a él, sin falsos positivos.

## 2. Hechos de partida (verificados en el código actual)

| Tema                          | Estado                                                                                      |
| ----------------------------- | ------------------------------------------------------------------------------------------- |
| Hash por archivo en el índice | `core._index_locked` guarda en `repoctx:v1:<repo_id>:file:<path_hash>` el campo `sha256` (contenido completo), además de `path`, `sig`, `indexed_at` y `chunks` |
| Claves                        | `repo_id(root)` = SHA-256 de la raíz canónica (16 hex); `path_hash(ruta relativa)` = SHA-256 de la ruta en minúsculas (24 hex) |
| Versión del índice            | `repoctx:v1:<repo_id>:index_version` sube solo si el reindexado cambió o borró archivos     |
| Quién indexa                  | El host (CLI o shim); el servicio solo lee Valkey con el usuario `repoctx` (`HGETALL`, `GET`, `MGET` permitidos) |
| Evidencias de memorias        | `{path, lines?, sha256?, note?}`, opcionales y sin ligar a un proyecto; el `sha256` lo pone el cliente si quiere |
| Memorias en producción        | 1 (la de aceptación de la Fase 4), sin evidencias                                            |

Consecuencia: el servicio puede evaluar la frescura leyendo el índice; **no hace falta enganchar
`core._index_locked`** (la hoja de ruta lo dejaba como opcional). El índice es la referencia: un
archivo editado y aún no reindexado no invalida nada hasta el siguiente reindexado.

## 3. Diseño

### 3.1 Módulo

`context/invalidation_engine/`: dominio sin dependencias de MCP ni de Valkey. Recibe un lector del
índice inyectado (`IndexReader`), que la capa del servicio implementa con `repo_context.core`
(`repo_id`, `path_hash` y `HGETALL` en pipeline). Así sirve también para las aristas de la Fase 6.

### 3.2 Ligaduras (bindings)

| Concepto   | Definición                                                                                       |
| ---------- | ------------------------------------------------------------------------------------------------ |
| Ligadura   | `(sujeto, proyecto, ruta, sha256)`. Sujeto en esta fase: una versión de memoria (`memory:<id>:<v>`) |
| Ligar      | Al proponer, el servicio busca cada `path` de la evidencia en el índice del proyecto y fija su `sha256` actual |
| Evaluar    | `fresh` si todos los `sha256` coinciden con el índice; `stale` si alguno cambió o el archivo ya no está; `unknown` si el índice del proyecto no está disponible; `unbound` si no tiene evidencias |

- La evidencia de una memoria lleva `project` (lo pone el servidor: el proyecto que propone) para
  que las memorias globales sepan contra qué índice evaluarse.
- El `sha256` ligado forma parte del contenido firmado: la persona aprueba "esto es cierto para esta
  versión de estos archivos". Revalidar una memoria `stale` es proponer y aprobar una versión nueva.
- Granularidad: archivo completo (el índice no guarda hash por rango de líneas). Cambiar una línea
  ajena al rango citado también invalida; es una limitación conocida, no un falso positivo respecto
  a la definición "lo ligado a él".

### 3.3 Persistencia (migración `0003_invalidation.sql`)

| Tabla                | Contenido                                                                                  |
| -------------------- | ------------------------------------------------------------------------------------------ |
| `binding`            | `subject`, `project`, `path`, `path_hash`, `sha256`. Se crea en la misma transacción que la propuesta |
| `freshness`          | Último estado por sujeto: `state`, `reasons` (JSON: ruta, esperado, actual), `evaluated_at`, `index_versions` |
| `invalidation_event` | Solo anexar: cambios de estado (`fresh` → `stale`, etc.) con sus motivos                    |

### 3.4 Cuándo se evalúa

- **Al leer**, siempre: `memory_search_tool` y `memory_get_tool` evalúan las ligaduras contra el
  índice actual (una lectura en pipeline por proyecto). La respuesta es correcta aunque el barrido
  no haya pasado.
- **Barrido** en el hilo de fondo existente: cada 30 s compara `index_version` de cada proyecto con
  la última evaluada; si cambió, reevalúa solo las ligaduras de ese proyecto y registra los cambios
  de estado en `invalidation_event`.

### 3.5 Respuesta al cliente

Las memorias devuelven `freshness` (`fresh`, `stale`, `unknown`, `unbound`) y, si es `stale`, qué
archivos cambiaron. Lo que se hace con las `stale` en la búsqueda es la decisión D1.

### 3.6 Operación

- `.\ai-context.ps1 memory -Stale`: lista las memorias aprobadas desactualizadas con sus motivos.
- `doctor`: WARN si hay memorias aprobadas `stale`.

## 4. Pasos

| Paso | Contenido                                                                     | Toca producción       | Horas |
| ---- | ----------------------------------------------------------------------------- | --------------------- | ----- |
| 5.0  | Backup y foto de las tools                                                    | No (lectura)          | 1     |
| 5.1  | Migración `0003_invalidation.sql`                                             | No                    | 2     |
| 5.2  | Paquete `invalidation_engine` (ligar, evaluar, barrer)                         | No                    | 8     |
| 5.3  | Lector del índice en el servicio y ligado al proponer (`memory_engine`)       | No                    | 5     |
| 5.4  | Frescura en `memory_search_tool` y `memory_get_tool`; barrido en el hilo de fondo | No                | 4     |
| 5.5  | `memory -Stale` y `doctor`                                                    | No                    | 3     |
| 5.6  | Pruebas unitarias                                                             | No                    | 6     |
| 5.7  | Prueba de punta a punta en un stack aislado con un repositorio de prueba (D3) | No                    | 4     |
| 5.8  | Despliegue y validación                                                       | **Sí** (aviso previo) | 2     |
| 5.9  | Documentación y commit                                                        | No                    | 1     |
|      | **Total**                                                                     |                       | **36** (unos 4,5 días) |

En el paso 5.7 tendrás que aprobar con tu firma dos memorias en el stack aislado (con una clave de
prueba, como en la Fase 4).

### Avance

| Paso      | Estado                                                                                              |
| --------- | --------------------------------------------------------------------------------------------------- |
| 5.0       | Hecho: `backups\context-20261123-141759`; tools idénticas a la foto posterior a la Fase 4            |
| 5.1 a 5.6 | Hechos: `migrations/0003_invalidation.sql`; `invalidation_engine/` (`engine.py`, `__main__.py`); `repo_context/index_reader.py`; `binder` en `memory_engine.propose`; frescura en `memory_search_tool` (`include_stale`, `stale_hidden`) y `memory_get_tool`; hilo `invalidation-sweeper`; `memory -Stale` y `doctor`; Dockerfile y `pyproject.toml`; 212 pruebas en verde (198 previas y 14 nuevas) |
| 5.7       | Hecho: prueba de punta a punta en un stack aislado con firmas reales del usuario (ver abajo)         |
| 5.8       | Hecho (ver abajo)                                                                                   |
| 5.9       | Hecho: `operacion.md`, `hoja-de-ruta.md` y este documento                                           |

Despliegue y validación en producción (paso 5.8, 2026-11-23):

| Criterio             | Resultado                                                                                       |
| -------------------- | ----------------------------------------------------------------------------------------------- |
| Backups              | Previo `context-20261123-143311` (esquema 2); posterior `context-20261123-143515` (esquema 3), verificado con `restore -VerifyOnly` |
| Despliegue           | `start -Target context -Build`: solo se recreó `context-mcp`; migración 0003 aplicada             |
| `doctor`             | 0 FAIL; `invalidation: ninguna memoria aprobada desactualizada`; solo el WARN previo de namespaces |
| No regresión         | Las 6 respuestas de la foto, idénticas; ledger con sus 3 operaciones; `eval` igual a la línea base; 212 pruebas en verde |
| Aceptación (D3)      | La memoria existente (sin evidencias) se devuelve `freshness=unbound`; `stale_hidden=0`; el barrido no encuentra proyectos con ligaduras (`projects: 0`) y no hay eventos |

Prueba en un stack aislado (paso 5.7, 2026-11-23): `context-test` (puertos 16379 y 18848), repositorio
temporal `C:\REPOSITORIOS\_prueba-fase5` (2 archivos `.cs`) registrado solo en la copia de
`projects.json` e indexado desde el host contra el Valkey aislado; clave de prueba
`ai-context-memory-approver-20261123142501`.

| Caso                                                         | Resultado                                                                 |
| ------------------------------------------------------------ | ------------------------------------------------------------------------- |
| Ligar al proponer                                            | A (`src\Afiliados\...`, escrita con `\`) y B quedaron con `project=prueba-fase5`, la ruta del índice y su `sha256`, dentro del contenido firmado |
| Ruta fuera del índice                                        | `evidence_not_indexed`                                                    |
| Tras aprobar las dos (usuario)                               | Ambas `fresh` en `memory_search_tool`                                     |
| Cambio en `CalculoPension.cs` y reindexado                    | Solo B `stale` y oculta (`stale_hidden=1`); A sigue `fresh`; con `include_stale` B aparece con el archivo, el hash ligado y el actual; `memory -Stale` y `doctor` (WARN) la reportan |
| Archivo restaurado y reindexado                              | B vuelve a `fresh`                                                        |
| Cambio definitivo y versión 2 de B aprobada (usuario)        | v2 `fresh` con el texto nuevo; `memory -Stale` vacío; `doctor` 0 FAIL      |
| `restart` y `docker kill -s KILL`                            | Mismo resultado de búsqueda; auditoría intacta (7 entradas)               |
| Producción                                                   | `context-valkey` sin cambios (122.762 claves)                             |
| Limpieza                                                     | Stack, volúmenes, imagen, repositorio temporal, carpeta y clave CNG de prueba borrados |

Observación: el barrido es periódico (30 s), así que un cambio que se deshace antes del siguiente
barrido no queda en `invalidation_event` (aquí no se registró el `stale → fresh → stale` intermedio
de B, hecho en pocos segundos). Las respuestas de lectura sí fueron correctas en todo momento, porque
evalúan contra el índice actual.

Ajustes de implementación:

- `binding` no guarda `path_hash`: guarda la ruta tal como la tiene el índice, y el lector la
  resuelve con `core.path_hash`. La comparación de rutas no distingue mayúsculas ni separadores.
- La evidencia admite `sha256` del cliente solo como comprobación: si no coincide con el índice,
  `evidence_outdated`. El cliente no puede fijar `project` (campo no admitido); lo pone el servidor.
- Las respuestas de `memory_search_tool` incluyen `stale_hidden` (cuántas se ocultaron por `stale`).
- `ValkeyIndexReader` no tiene prueba unitaria (requiere Valkey); se prueba de punta a punta en 5.7.

## 5. Pruebas automatizadas

- Ligar: el servidor fija el `sha256` del índice; ruta inexistente en el índice según D2; ruta
  normalizada (`\` y `/`, mayúsculas).
- Evaluar: `fresh`; `stale` por cambio y por borrado; `unknown` sin índice; `unbound` sin evidencias.
- **Sin falsos positivos:** dos memorias ligadas a archivos distintos; cambiar uno marca solo la suya.
- Una memoria con varias evidencias pasa a `stale` si cambia cualquiera.
- Barrido: solo reevalúa los proyectos cuyo `index_version` cambió; registra un evento por cambio de estado.
- La memoria global se evalúa contra el proyecto de su evidencia.
- Búsqueda y get según D1; versión nueva aprobada con ligaduras nuevas vuelve a `fresh`.
- `invalidation_event` es solo anexar.

## 6. Criterios de aceptación

1. Cambiar un archivo y reindexar invalida solo las memorias ligadas a él (stack aislado, D3).
2. Volver a dejar el archivo como estaba y reindexar devuelve la memoria a `fresh`.
3. Una versión nueva aprobada con evidencias actualizadas queda `fresh`.
4. Sin regresión: tools, ledger y memorias actuales iguales; `eval` igual; `doctor` 0 FAIL; pruebas
   en verde; `uv.lock` sin cambios.

## 7. Reversión

Igual que en las fases anteriores: con la migración 0003 aplicada, la imagen anterior no arranca;
se restaura el `context.db` del backup del paso 5.0.

## 8. Decisiones (tomadas por el usuario el 2026-11-23)

| Id | Decisión                                   | Resultado                                                                          |
| -- | ------------------------------------------ | ---------------------------------------------------------------------------------- |
| D1 | Memorias `stale` en la búsqueda            | Excluidas por defecto; `include_stale=true` las devuelve marcadas con los archivos que cambiaron |
| D2 | Evidencia sobre una ruta fuera del índice  | Se rechaza la propuesta (`evidence_not_indexed`)                                    |
| D3 | Prueba de punta a punta                    | Solo en un stack aislado con un repositorio temporal `C:\REPOSITORIOS\_prueba-fase5`, borrado al terminar; en producción, no regresión y la memoria existente `unbound` |
| D4 | Ligar resultados del ledger a archivos     | Cuando haya un consumidor; las ligaduras quedan genéricas (`subject`) para añadirlo |
