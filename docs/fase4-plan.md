# Fase 4: Memory Engine y aprobación humana

Plan del 2026-11-23, autorizado por el usuario. Alcance: stack `context` (servicio `context-mcp`) y
scripts de aprobación en el host. Referencias: `docs/hoja-de-ruta.md` (sección 5), `docs/rules.md`
(Memory Engine), `docs/fase3-plan.md` (patrones de SQLite, redacción y CLI).

## 1. Objetivo

Guardar conocimiento sobre el código (hechos, decisiones, convenciones) que solo se recupera
después de que una persona lo aprueba, con versiones, evidencias y una auditoría encadenada. La
aprobación no debe poder hacerla el agente, ni por MCP ni escribiendo en la base.

## 2. Hechos de partida (verificados el 2026-11-23)

| Tema                          | Estado                                                                                       |
| ----------------------------- | -------------------------------------------------------------------------------------------- |
| `cryptography` en la imagen   | 50.0.2, ya instalada (dependencia transitiva en `uv.lock`); sin dependencias nuevas           |
| FTS5 en la imagen             | Disponible (`CREATE VIRTUAL TABLE ... USING fts5` funciona)                                   |
| .NET en PowerShell 5.1        | .NET Framework 4.8 (release 533509); `ECDsaCng` P-256 firma (64 bytes, formato r‖s) y exporta la clave pública |
| **Usuario de Windows**        | **No pertenece a Administradores** (sin SID S-1-5-32-544). Sí pertenece a `docker-users`      |
| UAC                           | `EnableLUA=1`, `ConsentPromptBehaviorAdmin=5`, `PromptOnSecureDesktop=1`                     |
| `C:\ProgramData\ai-context`   | No existe                                                                                    |
| Ledger y SQLite               | Patrones listos: `write_tx`, migraciones con checksum, `shared.redaction`, CLI por `docker exec` |

Consecuencia: el diseño de la hoja de ruta (clave privada en `C:\ProgramData` solo para
Administradores y auto-elevación por UAC) exigiría credenciales de administrador en **cada**
aprobación. Por eso se eligió la opción B de D1: clave CNG en el perfil del usuario con protección
fuerte, sin `C:\ProgramData` ni UAC.

## 3. Modelo de amenazas

| Frente a                                                          | Protección                                                                 |
| ----------------------------------------------------------------- | -------------------------------------------------------------------------- |
| Un agente o una inyección de prompt que usa las tools MCP         | No existe ninguna tool de aprobación                                        |
| Un agente que escribe directamente en `context.db` (`docker exec`) | Cada aprobación lleva una firma ECDSA que el servicio **revalida al leer**: una fila marcada como aprobada sin firma válida no se devuelve |
| Un agente que reutiliza una firma                                 | La firma cubre `{id, versión, hash del contenido, decisión, nonce, expiración}`; el nonce es único |
| Un agente que cambia el texto tras la firma                       | El hash del contenido no coincide: la aprobación se ignora                  |
| Un agente que intenta firmar                                      | La clave privada no es exportable y cada uso abre un diálogo de Windows que pide una contraseña que solo conoce la persona (D1) |
| Un agente que borra la clave privada (no pide contraseña)         | No cubierto: impide aprobar (denegación de servicio) pero no permite falsificar; `doctor` lo detecta y se recupera con una clave nueva y reinicialización manual auditada |
| Un agente que sustituye el archivo de la clave pública por otro suyo | El servicio fija la huella de la clave la primera vez (`trusted_key` en SQLite) y rechaza otra; rotar exige una firma de la clave fijada. Cambiar la huella fijada requiere escribir en la base, que es el riesgo de Docker (D3) |
| **Un agente con acceso a Docker que cambia el despliegue**        | **No cubierto.** `docker-users` equivale a administrador de la VM: puede montar otra clave pública o modificar la imagen. Mitigación parcial en D3 |
| Malware con control total del usuario                             | No cubierto (fuera de alcance, como dice la hoja de ruta)                  |

Las memorias aprobadas se devuelven como datos, marcadas como tales, nunca como instrucciones.

## 4. Diseño

### 4.1 Módulos

| Ubicación                                   | Responsabilidad                                                       |
| ------------------------------------------- | --------------------------------------------------------------------- |
| `context/memory_engine/`                    | Dominio: memorias, versiones, propuestas, verificación de firmas, búsqueda FTS5, auditoría. No importa `mcp` |
| `context/memory_engine/__main__.py`         | CLI para `docker exec`: `show`, `pending`, `apply-decision`, `verify-audit` |
| `context/migrations/0002_memory_engine.sql` | Tablas, FTS5, índices y triggers                                      |
| `context/repo_context/mcp_server.py`        | Tools `memory_*` (sin aprobación)                                     |
| `context/scripts/memory-keygen.ps1`         | Crea la clave de firma (una vez) y publica la clave pública            |
| `context/scripts/memory-approve.ps1`        | Muestra una propuesta, pide confirmación, firma y la entrega           |
| `ai-context.ps1`                            | `memory` (pendientes, detalle, aprobar/rechazar) y comprobaciones en `doctor` |

### 4.2 Modelo de datos (migración 0002)

| Tabla             | Contenido                                                                                      |
| ----------------- | ---------------------------------------------------------------------------------------------- |
| `memory`          | `id`, `scope` (`project:<id>` o `global`, ver D4), `kind` (`fact`, `decision`, `convention`, `gotcha`), `current_version`, `state`, fechas |
| `memory_version`  | `memory_id`, `version`, `title`, `body`, `tags`, `evidence` (JSON: rutas, líneas y sha256 del índice), `content_hash`, `state` (`proposed`, `approved`, `rejected`, `superseded`), `proposed_by`, fechas. `UNIQUE (memory_id, version)` |
| `approval`        | `memory_id`, `version`, `decision`, `payload` (JSON canónico firmado), `signature`, `key_id`, `nonce` `UNIQUE`, `signed_at`, `expires_at`, `received_at` |
| `memory_fts`      | FTS5 sobre `title`, `body` y `tags`, **solo con versiones aprobadas vigentes**                  |
| `trusted_key`     | `key_id`, `public_key`, `pinned_at`, `rotated_from`, `active`                                   |
| `audit`           | `id`, `at`, `actor`, `action`, `entry` JSON, `prev_hash`, `hash` = SHA-256(`prev_hash` + `entry`). Solo anexar (triggers) |

- `content_hash`: SHA-256 del JSON canónico `{title, body, tags, evidence, kind, scope}` ya redactado.
- Proponer una versión nueva de una memoria aprobada crea `version + 1` en `proposed`; al
  aprobarla, la anterior pasa a `superseded` y `memory_fts` se actualiza en la misma transacción.

### 4.3 Firma y verificación

- Carga firmada: JSON canónico `{memory_id, version, content_hash, decision, nonce, issued_at,
expires_at, key_id}`. `expires_at` limita el tiempo para entregarla (15 min por defecto).
- PowerShell firma con `ECDsaCng` (P-256, SHA-256, formato r‖s); Python lo convierte a DER y
  verifica con `cryptography`.
- Clave privada: CNG, proveedor `Microsoft Software Key Storage Provider`, en el perfil del usuario,
  `ExportPolicy=None` y `UIPolicy=ForceHighProtection` (Windows pide la contraseña de la clave en
  cada firma). La crea una vez `memory-keygen.ps1`, que la persona ejecuta en su terminal.
- Clave pública: `%LOCALAPPDATA%\ai-context\memory-approver.pub.json` (`x`, `y`, `key_id` =
  SHA-256 de la clave), montada de solo lectura en el contenedor.
- Fijación: la primera vez que el servicio carga una clave pública guarda su `key_id` en
  `trusted_key`. Si después el archivo montado tiene otra huella, la ignora y `doctor` da FAIL. La
  rotación (`memory-keygen.ps1 -Rotate`) entrega la clave nueva firmada por la fijada; si la clave
  fijada se pierde, la reinicialización es manual y queda en la auditoría.
- Sin clave pública válida el servicio arranca, las búsquedas no devuelven nada aprobado y `doctor`
  da FAIL.
- **Revalidación al leer:** cada resultado aprobado se verifica (firma, hash y que no haya una
  versión posterior aprobada). El resultado se cachea en memoria por `(fila, hash)`.
- Entrega: `docker exec context-mcp python -m memory_engine apply-decision` recibe la carga y la
  firma. No se abre ninguna ruta HTTP nueva; el servicio verifica igual venga de donde venga.

### 4.4 Tools MCP

| Tool                     | Uso                                                                                             |
| ------------------------ | ----------------------------------------------------------------------------------------------- |
| `memory_propose_tool`    | `title`, `body`, `kind`, `tags`, `evidence`, `memory_id` (para una versión nueva). Redacta, guarda en `proposed` y devuelve el id para que la persona lo apruebe |
| `memory_search_tool`     | FTS5 sobre memorias **aprobadas y verificadas** del proyecto (y globales según D4); marca la respuesta como datos |
| `memory_get_tool`        | Una memoria: versión aprobada vigente, y estado de las propuestas pendientes                    |
| `memory_proposals_tool`  | Propuestas del proyecto y su estado (sin aparecer en búsquedas)                                 |

No hay tool de aprobación ni de rechazo.

### 4.5 Flujo de aprobación

```text
agente ──memory_propose_tool──► context-mcp (proposed)
persona: .\ai-context.ps1 memory               lista pendientes
persona: .\ai-context.ps1 memory -Approve <id> [-Version n] | -Reject <id>
   └─ memory-approve.ps1: lee la propuesta (docker exec show), la muestra completa,
      calcula el hash localmente, pide escribir el id para confirmar,
      firma con la clave protegida (D1) y entrega con apply-decision
context-mcp: verifica firma, hash, nonce y expiración → approved/rejected + auditoría
```

## 5. Pasos

| Paso | Contenido                                                                         | Toca producción | Horas |
| ---- | --------------------------------------------------------------------------------- | --------------- | ----- |
| 4.0  | Backup y foto de las tools                                                        | No (lectura)    | 1     |
| 4.1  | Experimentos (sección 6)                                                          | No              | 4     |
| 4.2  | Migración `0002_memory_engine.sql`                                                | No              | 3     |
| 4.3  | Paquete `memory_engine` (dominio, firmas, FTS5, auditoría)                        | No              | 14    |
| 4.4  | Tools MCP                                                                         | No              | 4     |
| 4.5  | `memory-keygen.ps1`, `memory-approve.ps1` y comando `memory` / `doctor`           | No              | 8     |
| 4.6  | Pruebas unitarias                                                                 | No              | 10    |
| 4.7  | Prueba en stack aislado                                                           | No              | 3     |
| 4.8  | Creación de la clave real (la ejecuta el usuario) y despliegue                    | **Sí**          | 2     |
| 4.9  | Validación y aceptación en producción                                             | Sí (lectura y memorias de prueba) | 2 |
| 4.10 | Documentación y commit                                                            | No              | 2     |
|      | **Total**                                                                         |                 | **53** (unos 7 días) |

### Avance

| Paso      | Estado                                                                                              |
| --------- | --------------------------------------------------------------------------------------------------- |
| 4.0 y 4.1 | Hechos (sección 6)                                                                                  |
| 4.2 a 4.6 | Hechos: `migrations/0002_memory_engine.sql`; `memory_engine/` (`engine.py`, `signing.py`, `__main__.py`); 4 tools `memory_*` en `mcp_server.py`; `scripts/memory-common.ps1`, `memory-keygen.ps1` y `memory-approve.ps1`; comando `memory` y comprobaciones de `doctor` en `ai-context.ps1`; Dockerfile, `compose.yml` y `pyproject.toml`; 198 pruebas en verde (159 previas y 39 nuevas) |
| 4.7       | Hecho: prueba de punta a punta en un stack aislado con firma real del usuario (ver abajo)            |
| 4.8 y 4.9 | Hechos (ver abajo)                                                                                  |
| 4.10      | Hecho: `operacion.md`, `hoja-de-ruta.md`, `fase3-plan.md` y este documento                         |

Despliegue y validación en producción (pasos 4.8 y 4.9, 2026-11-23):

| Criterio                         | Resultado                                                                                   |
| -------------------------------- | ------------------------------------------------------------------------------------------- |
| Backups                          | Previo `context-20261123-140805` (esquema 1); posterior `context-20261123-140956` (esquema 2), verificado con `restore -VerifyOnly` |
| Despliegue                       | `start -Target context -Build`: solo se recreó `context-mcp`; migración 0002 aplicada; `%LOCALAPPDATA%\ai-context` montada `:ro` |
| No regresión                     | Las 6 respuestas de la foto, idénticas; el ledger conserva sus operaciones; `eval` igual a la línea base; 198 pruebas en verde |
| Clave real                       | Creada por el usuario con `ai-context.ps1 memory -Keygen`; huella `cfe002ee…fad83` fijada; `doctor` confirma montada = fijada = CNG |
| Pendiente no aparece             | `mem_963ee0072a714115a828c357c30782d0` propuesta por MCP: 0 resultados en `memory_search_tool` |
| Aprobada aparece                 | Tras `ai-context.ps1 memory -Approve` (firma del usuario): versión 1 `approved`, devuelta por la búsqueda |
| Firma revalidada                 | `stats`: 1 aprobada y 1 verificada; auditoría encadenada intacta (3 entradas: `pin_key`, `propose`, `approved`) |
| Persistencia                     | Tras `docker restart`: la memoria sigue visible y la cabeza de la auditoría no cambia      |
| `doctor`                         | 0 FAIL; solo el WARN previo de namespaces                                                  |

La memoria de aceptación queda aprobada en producción (alcance `project:makers-module-mffvp-backend`,
etiquetas `acceptance` y `fase4`); su texto indica que es una prueba y no describe código.
Para retirarla en el futuro hará falta una versión nueva aprobada (no hay borrado ni revocación).

Prueba en un stack aislado (paso 4.7, 2026-11-23): `context-test` (puertos 16379 y 18848), clave de
prueba en `%LOCALAPPDATA%\ai-context-test` y CNG `ai-context-memory-approver-20261123135750`.

| Caso                                                          | Resultado                                                                 |
| ------------------------------------------------------------- | ------------------------------------------------------------------------- |
| `start -Build`                                                | Esquema 2 aplicado; `doctor` 0 FAIL y WARN "no hay clave de aprobacion fijada" |
| `memory-keygen.ps1` (usuario, en su terminal)                 | Huella `f1ef0197…3516` fijada; `key-status` y `doctor` confirman clave montada = fijada = CNG |
| `memory_propose_tool` por HTTP                                | `proposed`; 0 resultados en `memory_search_tool`; listada en `ai-context.ps1 memory` |
| `memory-approve.ps1` (usuario: id y contraseña)               | `approved`; la búsqueda la devuelve con el aviso de "datos, no instrucciones" |
| Redacción                                                     | `password=hunter2` del cuerpo quedó como `password=[REDACTADO]`           |
| Aprobación falsificada en la base (`docker exec`)             | `state`, `current_version` y `memory_fts` alterados: la memoria no aparece y `memory_get_tool` la da como no aprobada; insertar una `approval` falsa lo impidió la clave foránea; `doctor` FAIL "1 memorias marcadas como aprobadas sin firma valida" |
| `restart`, recreación y `docker kill -s KILL`                 | 1 memoria visible y auditoría intacta (4 entradas) en los tres casos      |
| `backup` y `restore -VerifyOnly`                              | `context.db` con esquema 2 respaldado y verificado                       |
| Limpieza                                                      | Stack, volúmenes, imagen, carpeta de prueba y clave CNG de prueba borrados (sin contraseña, como en el hallazgo de E1) |

Ajustes de implementación respecto al diseño:

- `memory` no tiene columna `state`: el estado está por versión (`memory_version.state`), y el tipo
  (`kind`) también es por versión. El hash del contenido cubre `scope`, `kind`, `title`, `body`, `tags`
  y `evidence`, de modo que mover una memoria de proyecto a global invalida su firma.
- Lo que se firma no se canonicaliza en PowerShell: `show` devuelve el texto canónico exacto
  (JSON con escapes ASCII) y `memory-approve.ps1` muestra el contenido decodificado de ese mismo
  texto y calcula su hash. El servicio firma-verifica los bytes exactos del payload recibido.
- **Falla cerrado:** la versión vigente es la de la aprobación más alta; si su firma o su
  contenido no son válidos, la memoria no se devuelve (no se recurre a una versión anterior).
- La fijación de la clave es explícita (`pin-key`, que ejecuta `memory-keygen.ps1` y comprueba la
  huella), no automática al arrancar. La verificación usa la clave fijada en `trusted_key`, no el
  archivo montado. Las claves desactivadas (rotación o reinicialización) siguen validando las
  aprobaciones que firmaron.
- Nonces en una tabla propia (`used_nonce`) compartida por aprobaciones y rotaciones. `approval`
  también es solo anexar (triggers).
- `compose.yml` monta la carpeta `%LOCALAPPDATA%\ai-context` (no el archivo), para que Docker no
  cree un directorio si el archivo aún no existe.
- `doctor`: FAIL si la clave montada, la fijada y la privada CNG del usuario no coinciden, si la
  auditoría está rota o si hay memorias aprobadas sin firma válida; WARN si aún no hay clave.
- El código `obsolete` es defensivo: en la práctica no se alcanza, porque aprobar una versión pasa
  las propuestas anteriores a `superseded`.

## 6. Experimentos (paso 4.1)

| Id | Experimento                                                                                  | Criterio de éxito                                                    |
| -- | -------------------------------------------------------------------------------------------- | -------------------------------------------------------------------- |
| E1 | Clave CNG no exportable con protección fuerte (D1 opción B) en una clave de prueba            | Cada firma muestra el diálogo de Windows y exige la contraseña; `Export` falla |
| E2 | Firma r‖s de PowerShell verificada en Python dentro del contenedor                           | `verify` acepta la firma y rechaza un byte alterado                  |
| E3 | Bind mount de solo lectura de un archivo del host (fuera del repo) en `context-mcp` de prueba | Visible y no escribible dentro del contenedor                        |
| E4 | Firma lanzada desde un proceso no interactivo (como lo haría un agente)                       | No firma sin la intervención de la persona                           |
| E5 | FTS5 con tokenizador `unicode61 remove_diacritics 2` sobre texto en español                   | "validacion" encuentra "validación"                                   |

E1 y E4 requieren que el usuario esté delante (diálogo de Windows). El resto, no.

### Resultados (2026-11-23)

Backup del paso 4.0: `backups\context-20261123-134221`; tools idénticas a la foto posterior a la Fase 3.

| Id | Resultado | Detalle                                                                                        |
| -- | --------- | ---------------------------------------------------------------------------------------------- |
| E1 | Superado  | El usuario creó en su terminal la clave de prueba `ai-context-memory-approver-PRUEBA` (KSP de software, ECDSA_P256, de usuario) con `ExportPolicy=None` y `UIPolicy=ForceHighProtection`. Exportar la privada: "No se admite la operación solicitada"; la pública sí se exporta (72 bytes) |
| E2 | Superado  | Firma de `ECDsaCng` (r‖s, 64 bytes) sobre UTF-8 con tildes y ñ, verificada en el contenedor tras convertirla a DER; un byte alterado se rechaza |
| E3 | Superado  | Archivo de `%LOCALAPPDATA%` montado `:ro`: legible por el UID 10001 y escritura rechazada (`Read-only file system`) |
| E4 | Superado  | La firma lanzada desde la sesión del agente abrió el diálogo de Windows; sin la contraseña terminó en "Acceso denegado" (14 s) |
| E5 | Superado  | FTS5 `unicode61 remove_diacritics 2`: "validacion", "cedula", "pension" y "MIGRACION" encuentran el texto con tildes; el prefijo `aport*` funciona |

Hallazgo: **borrar la clave no pide la contraseña**. Un agente no puede firmar, pero sí podría borrar la
clave (denegación de servicio, no falsificación). Como no es exportable, no admite copia de
seguridad: si se pierde, hace falta una clave nueva y una reinicialización manual de la huella
fijada, que queda en la auditoría. `doctor` comprobará que la clave existe.

## 7. Pruebas automatizadas

- Una memoria `proposed` o `rejected` no aparece en `memory_search_tool`; una `approved` sí.
- Una fila puesta en `approved` directamente en SQLite, sin firma válida, no se devuelve.
- Firma alterada, contenido alterado, nonce repetido, aprobación caducada y clave distinta: rechazadas.
- Versión nueva aprobada: la anterior pasa a `superseded` y desaparece de la búsqueda.
- Redacción de secretos en título, cuerpo, etiquetas y evidencias antes de guardar.
- Auditoría: la cadena se verifica; modificar o borrar una entrada se rechaza (triggers); una cadena
  manipulada se detecta con `verify-audit`.
- FTS5 en español, con y sin tildes.
- Tools: validación de argumentos, scope por workspace, ausencia de tool de aprobación.

Las firmas de las pruebas usan claves generadas en la propia prueba con `cryptography`.

## 8. Criterios de aceptación

1. Una memoria pendiente no aparece en las búsquedas; tras aprobarla, sí.
2. Los secretos se redactan antes de persistir.
3. La aprobación es imposible por MCP, y una aprobación escrita directamente en la base sin firma
   válida no se devuelve.
4. Una memoria aprobada desde la terminal se recupera por `memory_search_tool` (Claude Code y Kiro
   comparten el servicio; la prueba entre clientes es de la Fase 8).
5. Sin regresión: tools actuales y del ledger iguales, `eval` igual, `doctor` 0 FAIL, pruebas en
   verde, `uv.lock` sin cambios.

## 9. Reversión

Igual que en la Fase 3: con la migración 0002 aplicada, la imagen anterior no arranca. Se restaura
el `context.db` del backup del paso 4.0. La clave de firma y su carpeta se pueden borrar sin efecto
en el resto del sistema.

## 10. Decisiones (tomadas por el usuario el 2026-11-23)

| Id | Decisión                         | Resultado                                                                                 |
| -- | -------------------------------- | ----------------------------------------------------------------------------------------- |
| D1 | Protección de la clave privada   | B: clave CNG no exportable en el perfil del usuario con protección fuerte (contraseña en cada firma); sin administrador ni UAC |
| D2 | Entrega de la aprobación         | `docker exec context-mcp python -m memory_engine apply-decision`; sin ruta HTTP nueva     |
| D3 | Riesgo residual de Docker        | Se acepta y documenta; las reglas que impiden a los agentes cambiar el despliegue llegan en las Fases 7 y 8 |
| D4 | Alcance de las memorias          | `project:<id>` y `global`; la búsqueda devuelve las del proyecto y las globales           |
