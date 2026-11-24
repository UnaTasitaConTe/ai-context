# Fase 9: mejoras sobre las limitaciones conocidas

Plan del 2026-11-24. El usuario eligió resolver cuatro limitaciones de la sección 3.3 de
`docs/hoja-de-ruta.md`. Un solo despliegue al final (migración 0005).

## 1. Alcance

| Bloque | Limitación | Qué se hace |
| ------ | ---------- | ----------- |
| A | No se pueden revocar memorias (Fase 4) y la clave sin contraseña no deja rastro visible (Fase 8) | Decisión firmada `revoked`; aviso de aprobaciones y revocaciones recientes |
| B | Latencia del inicio de sesión (Fase 8) y crecimiento del grafo (Fase 6) | Una tool de estado en una llamada; limpieza de grafos sin uso |
| C | Invalidación por archivo completo (Fase 5) | Ligar la evidencia a los fragmentos citados |
| D | Riesgo de Docker (Fase 4, D3) | Detección de cambios en el despliegue respecto a una referencia |

## 2. Diseño

### A. Revocar memorias y avisos

- Migración 0005: tabla `revocation` (solo anexar, como `approval`): `memory_id`, `version`,
  `payload`, `signature`, `key_id`, `nonce`, fechas y motivo. `memory_version.state` admite `revoked`.
- La carga firmada es la de siempre con `decision = "revoked"`; solo se revoca la versión aprobada
  vigente. El servicio verifica firma, hash, nonce y caducidad como en una aprobación.
- Lectura: la versión vigente es la de la aprobación más alta con firma válida **y sin revocación
  válida**; si está revocada, la memoria no se devuelve (falla cerrado, como hasta ahora).
- Chat: `memory_approve_tool` acepta `decision="revoked"` (mismo diálogo de permiso del cliente).
  Terminal: `.\ai-context.ps1 memory -Revoke <id> -Note "<motivo>"`.
- Avisos: el inicio de sesión (Claude Code) y `doctor` informan "N aprobaciones y M revocaciones en
  las últimas 24 h", para que una firma no esperada se vea.

### B. Estado en una llamada y limpieza del grafo

- Tool `ai_context_status_tool`: proyecto, propuestas pendientes, memorias aprobadas `stale`,
  operaciones del ledger que necesitan atención, aprobaciones y revocaciones recientes y estado del
  grafo, en una sola respuesta. El hook `SessionStart` la usa y deja de hacer `docker exec`
  (objetivo: de unos 4,4 s a 1–1,5 s).
- `graph_build.last_used_at` (se actualiza en cada consulta). Cada 6 horas el servicio borra el grafo
  (SQLite y proyección en Valkey) de proyectos deshabilitados o fuera del registro, y de los que no se
  consultan desde hace 30 días (configurable). `doctor` muestra los grafos y su tamaño.

### C. Invalidación por fragmento

- Al ligar una evidencia con `lines`, el servicio guarda también el hash del texto de los fragmentos del
  índice que cubren esas líneas (`binding.chunk_hashes`).
- Evaluación: `fresh` si esos fragmentos siguen existiendo en el archivo (aunque se hayan movido);
  `stale` si alguno cambió o desapareció. Sin `lines`, sigue la regla de archivo completo.
- Las ligaduras anteriores (sin `chunk_hashes`) mantienen la regla de archivo completo.

### D. Detección de cambios en el despliegue

- `.\ai-context.ps1 baseline` (lo ejecuta el usuario): guarda una referencia con el id de la imagen de
  `context-mcp`, el SHA-256 de `compose.yml`, `Dockerfile` y `users.acl`, la huella de la clave pública
  montada y la configuración de seguridad del contenedor (montajes, usuario, `read_only`, `cap_drop`).
- `doctor` compara con la referencia y da WARN por cada diferencia, con el detalle.
- Límite honesto: detecta cambios no anunciados o accidentales; un agente con acceso a Docker y a tus
  archivos también podría rehacer la referencia. Es visibilidad, no una frontera (D3 de la Fase 4).

## 3. Pasos

| Paso | Contenido | Horas |
| ---- | --------- | ----- |
| 9.0 | Backup y foto de las tools | 1 |
| 9.1 | A: migración 0005, `revoked` en motor, CLI, shim, script de aprobación y `ai-context.ps1`; avisos | 8 |
| 9.2 | B: `ai_context_status_tool`, hook `SessionStart`, `last_used_at` y limpieza del grafo | 6 |
| 9.3 | C: `chunk_hashes` en ligado y evaluación | 6 |
| 9.4 | D: `baseline` y comparación en `doctor` | 4 |
| 9.5 | Pruebas unitarias | 6 |
| 9.6 | Despliegue y validación (aviso previo) | 2 |
| 9.7 | Documentación y commit | 1 |
| | **Total** | **34** (unos 4 días) |

Sin stack aislado (preferencia por pruebas rápidas): pruebas unitarias y validación en producción. La
revocación se prueba en producción revocando la memoria de aceptación de la Fase 4 (lo pedirá el
usuario desde el chat), que deja de aparecer.

### Avance y resultados (2026-11-24)

| Paso | Estado |
| ---- | ------ |
| 9.0 | Hecho: `backups\context-20261123-225834` y foto de las tools |
| 9.1 a 9.5 | Hechos: `migrations/0005_mejoras.sql`; revocación en `memory_engine` (tabla `revocation`, `_revoked`, `recent`, `approved_current`); `-Revoke` en `memory-approve.ps1`, `ai-context.ps1` y `memory_approve_tool`; `ai_context_status_tool`; `last_used_at`, `prune` y hilo `graph-pruner`; `graph_engine/__main__.py`; `chunk_hashes` en `invalidation_engine` y `ValkeyIndexReader.chunks`; `baseline` y comparación en `doctor`; 281 pruebas en verde (270 previas y 11 nuevas) |
| 9.6 | Hecho (ver abajo) |
| 9.7 | Hecho: `operacion.md`, `hoja-de-ruta.md` y este documento |

| Criterio | Resultado |
| -------- | --------- |
| 1. Revocar desde el chat | El usuario revocó "Prueba de aceptación de la Fase 4" desde Claude Code (diálogo de permiso): versión `revoked`, fuera de la búsqueda; auditoría intacta (9 entradas); una revocación escrita en la base sin firma válida no surte efecto (prueba unitaria) |
| 2. Inicio de sesión < 2 s con avisos | 1,4–1,6 s (antes 4,4 s); muestra las aprobaciones y revocaciones de 24 h |
| 3. Limpieza del grafo | Probada en unidad (proyecto fuera del registro y sin uso en 30 días, SQLite y proyección); en producción el grafo de `makers-module-mffvp-backend` se conserva y `doctor` muestra su uso |
| 4. Invalidación por fragmento | Probada en unidad (cambio fuera del fragmento citado: `fresh`; fragmento movido: `fresh`; fragmento cambiado: `stale` con `chunks_changed`) |
| 5. `baseline` | El usuario la generó; `doctor`: "coincide con la referencia". **No probado en vivo** el caso de una diferencia (exigiría cambiar `compose.yml` o la imagen de producción) |
| 6. No regresión | Las 6 respuestas de la foto, idénticas; grafo 25/25 en los tres tipos de casos; `doctor` 0 FAIL; backup con esquema 5 verificado |

Cambios respecto al diseño:

- `memory_version.state` no admite `revoked` por CHECK (reconstruir la tabla chocaba con sus claves
  foráneas): se añadió `revoked_at` y el estado `revoked` se calcula al leer.
- La tool de estado no bastó para bajar la latencia: tarda 35 ms en el servidor, pero importar el SDK
  `mcp` costaba casi 2 s por hook. Los hooks usan ahora un cliente MCP mínimo con la biblioteca
  estándar (`claude_hooks._MiniMcp`); también bajó el aviso previo a `git push` de 3,6 s a 1,6 s.
- El formateador de los hooks reformateó `0005_mejoras.sql` con pgFormatter (solo estilo; SQLite lo
  acepta). Pasará igual con las migraciones futuras.

## 4. Criterios de aceptación

1. Revocar una memoria desde el chat la saca de las búsquedas; la revocación queda firmada y auditada;
   una revocación sin firma válida no surte efecto.
2. El inicio de sesión de Claude Code tarda menos de 2 s y muestra las aprobaciones recientes.
3. Un grafo de un proyecto deshabilitado o sin uso se elimina de SQLite y Valkey; `doctor` lo refleja.
4. Cambiar una línea fuera de los fragmentos citados no invalida la memoria; cambiar el fragmento citado sí.
5. Tras `baseline`, un cambio en `compose.yml` o en la imagen aparece como WARN en `doctor`.
6. Sin regresión: tools, `eval`, `doctor` 0 FAIL, pruebas en verde.
