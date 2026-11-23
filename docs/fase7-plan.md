# Fase 7: Integración con Kiro

Plan del 2026-11-23, autorizado por el usuario. Replica en Kiro lo que la Fase 8 hizo en Claude
Code. Referencias: `docs/fase8-plan.md`, `docs/hoja-de-ruta.md` (sección 5) y `docs/operacion.md`.

## 1. Objetivo

- Kiro usa memorias y ledger con las mismas reglas que Claude Code (steering).
- Contexto al iniciar el agente, reindexado al terminar y registro de comandos con efectos (hooks).
- Origen `client=kiro` en ledger y propuestas.
- La aprobación de memorias desde el chat (`memory_approve_tool`) pide confirmación también en Kiro.
- Criterio de la hoja de ruta: una memoria aprobada se recupera desde ambos clientes.

## 2. Hechos de partida (verificados el 2026-11-23, solo lectura)

| Tema                   | Estado                                                                                       |
| ---------------------- | -------------------------------------------------------------------------------------------- |
| Kiro CLI               | 3.5.0                                                                                        |
| Hooks                  | `~/.kiro/hooks/*.json`, formato `{"version": "v1", "hooks": [{"name", "description", "trigger", "matcher", "action": {"type": "command", "command"}}]}`. Existe `limpiar-formato.json` (`PostToolUse`, matcher `write`, comando con `%USERPROFILE%`, es decir, sintaxis de `cmd.exe`) |
| Eventos conocidos      | `AgentSpawn`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop` (cadenas del binario, Fase 0). `PreToolUse` puede bloquear |
| MCP                    | `~/.kiro/settings/mcp.json`: `repo-context` sin `REPO_CONTEXT_CLIENT` ni `autoApprove`        |
| Steering               | `~/.kiro/steering/`: `context-memory.md` (equivalente a la regla de Claude Code); sin memorias ni ledger |
| Agentes                | Solo `agent_config.json.example` (`allowedTools`, `toolsSettings`, tools MCP como `@servidor/tool`) |
| Restricción            | Una regla de Kiro impide a su agente escribir en `~/.kiro/settings/`; en la Fase 1 se acordó no esquivarla y dar los comandos al usuario |

**Pendiente de verificar** (no hay documentación local fiable): formato de la entrada de los hooks
(stdin, campos), nombre de la tool de shell y de las tools MCP para `matcher`, si la salida de
`AgentSpawn` entra en el contexto, el shell con el que corren y si una tool MCP sin `autoApprove`
pide confirmación por defecto.

## 3. Diseño

- **Hooks**: el mismo `repo_context.claude_hooks` con un parámetro `--client kiro`, que adapta la
  salida (texto para `AgentSpawn` en lugar del JSON de Claude Code, según E2) y usa `client=kiro`.
  Archivo `context/kiro/ai-context-hooks.json` versionado en el repo, copiado a `~/.kiro/hooks/`.
- **MCP**: añadir `REPO_CONTEXT_CLIENT=kiro` al `env` de `repo-context` en `mcp.json`.
- **Steering**: `~/.kiro/steering/ai-context-memoria-ledger.md` con el mismo contenido que la regla
  de Claude Code (versionado en `context/kiro/`).
- **Aprobación desde el chat**: `memory_approve_tool` fuera de `autoApprove`; Kiro pide permiso
  antes de ejecutarla (a verificar en E5). Riesgo: si el usuario responde "trust" en ese diálogo,
  Kiro deja de preguntar en la sesión.
- **Comandos de despliegue** (freno de D1 de la Fase 8): según D2.

## 4. Pasos

| Paso | Contenido                                                                                  | Quién            | Horas |
| ---- | ------------------------------------------------------------------------------------------ | ---------------- | ----- |
| 7.0  | Copia de `~/.kiro/settings/mcp.json`, `~/.kiro/hooks` y `~/.kiro/steering`                  | Yo (lectura)     | 0,5   |
| 7.1  | Hook de sondeo y prueba en una sesión de Kiro (E1 a E5)                                    | Yo lo preparo; tú lo instalas y usas Kiro | 2 |
| 7.2  | `--client kiro` y adaptación de salida en `claude_hooks.py`; pruebas                       | Yo               | 3     |
| 7.3  | Archivos de Kiro versionados (`context/kiro/`): hooks, steering y comando de `mcp.json`     | Yo               | 1     |
| 7.4  | Aplicar la configuración en `~/.kiro` (D1)                                                  | Según D1         | 0,5   |
| 7.5  | Aceptación en una sesión nueva de Kiro                                                      | Tú               | 1     |
| 7.6  | Documentación y commit                                                                     | Yo               | 1     |
|      | **Total**                                                                                  |                  | **9** |

## 5. Experimentos (paso 7.1)

Un hook de sondeo (como el de la Fase 8) para `AgentSpawn`, `PreToolUse` (sin matcher), `PostToolUse`
y `Stop`, que solo registra lo que recibe en un archivo. Tú abres Kiro en un repositorio registrado,
pides una búsqueda con `repo-context`, un comando `echo` y terminas el turno.

| Id | Qué se aprende                                                                               |
| -- | -------------------------------------------------------------------------------------------- |
| E1 | Formato de la entrada (stdin, campos, `cwd`) y shell en que corre el comando                 |
| E2 | Si la salida de `AgentSpawn` llega al contexto (el sondeo emite una frase que le preguntarás a Kiro) |
| E3 | Nombre de la tool de shell y forma del comando en `tool_input`                                |
| E4 | Nombre con que llegan las tools MCP (`@repo-context/...` u otro) para el `matcher`            |
| E5 | Si `memory_approve_tool` pide confirmación sin `autoApprove` (se cancela)                     |

### Resultados (2026-11-23)

Copia del paso 7.0: `~\ai-context-backups\fase7\<fecha>\` (`settings\mcp.json`, `hooks\`, `steering\`).
Sondeo instalado en `~/.kiro/hooks/ai-context-sondeo.json` y usado por el usuario en una sesión de
Kiro en `Makers.Module.MFFVP.Backend`; después se borraron el hook y su log.

| Id | Resultado | Detalle                                                                                          |
| -- | --------- | ------------------------------------------------------------------------------------------------ |
| E1 | Superado  | Los hooks corren con `cmd.exe` en la carpeta del repositorio; stdin JSON con `cwd`, `hook_event_name`, `session_id` y, en los de tools, `tool_name`, `tool_input`, `tool_response` |
| E2 | **No**    | `AgentSpawn` en `~/.kiro/hooks` no se disparó: no hay contexto dinámico al iniciar; queda el steering |
| E3 | **No**    | El usuario ejecutó `echo` desde Kiro y ni `PreToolUse` ni `PostToolUse` con matcher `*` se dispararon: no se pueden registrar comandos en el ledger desde Kiro |
| E4 | Superado  | Las tools MCP llegan como `mcp_repo_context_<tool>`; antes aparece la tool interna `tool_load` (`tool_ids: ["repo-context::<tool>"]`) |
| E5 | Superado  | Kiro pidió permiso antes de `memory_approve_tool` (el usuario aceptó; falló como se esperaba porque `mem_prueba` no existe) |
| Stop | Superado | Se dispara al terminar cada turno con `cwd` correcto                                       |

**Incidente:** el sondeo registraba los valores de las variables de entorno `KIRO_*`, entre ellas
`KIRO_API_KEY`, que quedó en `logs\kiro-sondeo\probe.log` (fuera de git, ya borrado) y en el
historial de la sesión de Claude Code que leyó el log. Se recomendó al usuario rotarla. Un sondeo
debe registrar solo los nombres de las variables.

Implementado con lo verificado:

| Pieza                    | Cambio                                                                            |
| ------------------------ | --------------------------------------------------------------------------------- |
| `claude_hooks.py`        | `--client kiro` (por defecto `claude`), que también recibe el proceso de reindexado |
| `context/kiro/ai-context-hooks.json` → `~/.kiro/hooks/ai-context.json` | Solo `Stop`: reindexado en segundo plano, registrado con `client=kiro` si cambia algo o falla |
| `context/kiro/ai-context-memoria-ledger.md` → `~/.kiro/steering/` | Las reglas de la de Claude Code, sin las partes de hooks que Kiro no tiene |
| `~/.kiro/settings/mcp.json` | `REPO_CONTEXT_CLIENT=kiro` en `repo-context` (resto sin cambios)                  |
| Pruebas                  | 252 en verde (una nueva y una ajustada)                                             |

## 6. Criterios de aceptación

1. En una sesión nueva de Kiro en un repositorio registrado aparece el contexto de IA Context.
2. `memory_search_tool` devuelve las memorias aprobadas (desde Claude Code, la terminal o el chat):
   mismo resultado en ambos clientes.
3. Proponer y aprobar desde el chat de Kiro pide confirmación y deja la memoria con `client`/`proposed_by`
   `kiro`.
4. El reindexado al terminar aparece en `logs/claude-hooks.log` para la sesión de Kiro.
5. Sin regresión en Claude Code; `doctor` 0 FAIL; pruebas en verde.

## 7. Reversión

Restaurar `~/.kiro` desde la copia del paso 7.0 y `git revert`.

## 8. Decisiones (tomadas por el usuario el 2026-11-23)

| Id | Decisión                                   | Resultado                                                                 |
| -- | ------------------------------------------ | ------------------------------------------------------------------------- |
| D1 | Quién aplica la configuración en `~/.kiro` | Claude Code, con copia previa y mostrando los cambios (sustituye el acuerdo de la Fase 1) |
| D2 | Freno a los comandos de despliegue en Kiro | Nada por ahora (documentado); un agente propio queda como opción futura   |
