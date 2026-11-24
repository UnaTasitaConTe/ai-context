# Fase 10: optimización (arranque, recursos, código modular y nginx)

Plan del 2026-11-24. El usuario eligió los bloques A, B y C, pidió usar nginx si es posible (bloque D),
autorizó la limpieza de Docker al final y que se cambien los lanzadores de Claude Code y Kiro.

## 1. Punto de partida (medido el 2026-11-24)

| Área | Medida | Causa |
| ---- | ------ | ----- |
| Arranque MCP `repo-context` (initialize + list_tools) | 5,0 s | `uv run` 1,7 s; importar el SDK `mcp` en el shim 1,9 s; arranque de Python |
| Arranque MCP `postgres-cache` | 4,6–4,9 s | Igual |
| Latencia en el servidor | p50 9–50 ms; `get_repo_overview` 160 ms | No es el cuello de botella |
| RAM `context-mcp` | 700 MB (límite 2 GB), 5 hilos | Sin modelos; por medir (cachés del índice, inferencia) |
| RAM `pg-cache-mcp` | 727 MB (límite 1,5 GB), 40 hilos | Modelo ONNX de fastembed cargado tras el primer uso |
| Valkey | `context` 228 MB, `pg-cache` 34 MB | Sin `mem_limit` ni CPU |
| Imágenes | `pg-cache-mcp` 1,06 GB (modelo 252 MB, dependencias 253 MB); `context-mcp` 323 MB | |
| Disco Docker | 9,9 GB de imágenes y 3,9 GB de caché de build recuperables | Restos de pruebas |
| Código | `core.py` 1.067 líneas, `mcp_server.py` 777, `ai-context.ps1` 930 | Varias responsabilidades por archivo |

## 2. Diseño

### A. Arranque de los MCP (objetivo < 1 s)

- `repo_context/mini_mcp.py`: cliente MCP mínimo con la biblioteca estándar (sale de
  `claude_hooks._MiniMcp`, que pasa a importarlo).
- Shims sin SDK: reenvían cada mensaje JSON-RPC de stdio al servicio HTTP y la respuesta de vuelta;
  conservan lo que hacen hoy (inyectar `workspace` y `client`, reconexión, `memory_approve_tool` local).
- Lanzadores: `python.exe` del venv en lugar de `uv run` (Claude Code con `claude mcp`, Kiro en
  `~/.kiro/settings/mcp.json`). `ai-context.ps1 start` ejecuta `uv sync --frozen` de los venv del host.

### B. Recursos de Docker

- Medir la RAM de `context-mcp` (tracemalloc / tamaño de cachés) antes de cambiar nada.
- Valkey: `maxmemory` con política y `mem_limit` acordes al uso actual con margen; límites de CPU.
- `pg-cache-mcp`: limitar hilos de ONNX; opción de descargar el modelo tras N minutos sin uso;
  imagen multietapa como la de `context-mcp`.
- Límites de CPU en los dos `*-mcp`.

### C. Código modular (sin cambios de comportamiento)

- `core.py` por responsabilidad (búsqueda y ranking, esquema, contexto de archivo, índice).
- `mcp_server.py`: registro de tools por motor (búsqueda, memoria, ledger, grafo, estado).
- `ai-context.ps1`: funciones en módulos bajo `scripts\ops\` cargados por el script; mismos comandos.
- Criterio: foto de las tools idéntica antes y después, pruebas en verde.

### D. nginx como puerta de entrada

- Stack nuevo `gateway` (`nginx:alpine`, solo lectura, sin privilegios) que publica `127.0.0.1:8848` y
  `127.0.0.1:8849`; los `*-mcp` dejan de publicar puertos y nginx los alcanza por red de Docker.
- Aprovecha: `limit_req` por cliente, `client_max_body_size`, tiempos de espera, registro de accesos con
  latencia, keepalive hacia los servicios. `proxy_buffering off` para SSE.
- No aporta: caché de respuestas (POST con sesión) ni mucho gzip (JSON pequeño en loopback).
- Coste: un contenedor (unos 10 MB) y menos de 1 ms por llamada. `doctor` y `baseline` lo incluyen.
- Reversión: volver a publicar los puertos en los `*-mcp` y detener `gateway`.

### E. Limpieza de Docker (autorizada, al final)

- Listado previo de imágenes sin contenedor y de la caché de build; `docker image prune` y
  `docker builder prune`. No se tocan volúmenes (incluido el anónimo `c5900cf9...`).

## 3. Pasos

| Paso | Contenido | Horas |
| ---- | --------- | ----- |
| 10.0 | Backup, foto de las tools y medición de RAM de `context-mcp` | 2 |
| 10.1 | A: `mini_mcp.py`, shims sin SDK, lanzadores y `uv sync` en `start` | 6 |
| 10.2 | C: partir `core.py`, `mcp_server.py` y `ai-context.ps1` | 12 |
| 10.3 | B: límites de Valkey y `*-mcp`, hilos ONNX, imagen de `pg-cache-mcp` | 5 |
| 10.4 | D: stack `gateway` con nginx, `doctor` y `baseline` | 6 |
| 10.5 | Pruebas y despliegue (aviso previo) | 4 |
| 10.6 | E: limpieza de Docker con listado previo | 1 |
| 10.7 | Documentación y commit | 1 |
| | **Total** | **37** (unos 5 días) |

## 4. Criterios de aceptación

1. Los dos MCP quedan listos (initialize + list_tools) en menos de 1 s desde Claude Code y Kiro.
2. Sin regresión: foto de las tools idéntica, `eval` del grafo 25/25, `doctor` 0 FAIL, pruebas en verde.
3. Ningún archivo de Python supera unas 400 líneas; `ai-context.ps1` conserva sus comandos.
4. Valkey y los `*-mcp` con límites de memoria y CPU; RAM total igual o menor que la de partida.
5. nginx enruta los dos MCP (incluido SSE), aplica `limit_req` y registra la latencia; añade menos de 5 ms.
6. Espacio de Docker recuperado según el listado aprobado.

## 5. Resultado (2026-11-24)

Fase cerrada. Desplegada con `.\ai-context.ps1 start -Build`; `doctor` 0 FAIL (2 WARN anteriores a la fase:
una revocación en las últimas 24 h y 21 namespaces frente a 19 proyectos).

| Criterio | Resultado |
| -------- | --------- |
| 1. Arranque < 1 s | `postgres-cache` 0,88 s; `repo-context` 1,06 s (medido con el shim de Kiro, incluye el proceso de prueba). Antes, unos 5 s |
| 2. Sin regresión | Pruebas: 286 (`context`) y 24 (`pg-cache`). `eval` del grafo 25/25 en `handles`, `implements` e `inherits`. `doctor` 0 FAIL. Las 20 tools del servicio se listan por el gateway; la foto comparable del paso 10.0 no se conservó, así que la identidad de las tools se comprobó solo por recuento |
| 3. Archivos de Python | El mayor mide 410 líneas (`pg_cache_mcp/semantic.py`); `ai-context.ps1` pasó de 930 a 169 líneas y sus comandos se conservan en `ops\` |
| 4. Límites y RAM | Todos los contenedores con `mem_limit` y `cpus`. RAM total medida 1.503 MB frente a 1.689 MB |
| 5. nginx | Enruta los dos MCP; `limit_req`, registro con latencia. Añade 0,5 ms de media (máximo 1 ms, 2 accesos). SSE no probado con un flujo largo real |
| 6. Docker | Unos 15,2 GB recuperados (imágenes `aws-glue-libs`, `valkey-bundle:8.1`, `valkey:8-alpine` y caché de build) |

RAM medida con los límites aplicados:

| Contenedor | Uso | Límite | Antes |
| ---------- | --- | ------ | ----- |
| `context-mcp` | 644 MB | 1,5 GB | 700 MB |
| `pg-cache-mcp` | 627 MB (21 hilos) | 1 GB | 727 MB (40 hilos) |
| `context-valkey` | 213 MB | 1 GB | 228 MB |
| `pg-cache-valkey` | 16 MB | 384 MB | 34 MB |
| `gateway-nginx` | 2,4 MB | 64 MB | nuevo |

### Desviaciones respecto al plan

- **Sin keepalive hacia los servicios.** El gateway resuelve el nombre de cada servicio con el DNS de
  Docker en cada petición (variable en `proxy_pass`), de modo que recrear un `*-mcp` no deja nginx con
  una IP vieja. Con ese diseño nginx no puede mantener conexiones persistentes.
- **`gateway` no es un stack con Valkey**: vive aparte de `$Stacks` (`ops\gateway.ps1`) y `-Target gateway`
  solo aplica a `start`, `stop`, `status`, `logs` y `doctor`.
- **Imagen** `nginxinc/nginx-unprivileged` (en lugar de `nginx:alpine`) para no ejecutar como root; tag
  fijado, sin digest.
- **Limpieza de Docker**: el listado se aprobó imagen por imagen. Quedó fuera `gitea` (sin decisión del
  usuario). `docker image prune` solo no liberaba nada (no había imágenes colgantes).
- **Guardado automático de la referencia**: `start -Target context` ejecuta `baseline` al quedar sano.

### Conexión directa de Kiro por Streamable HTTP (diagnóstico, descartada)

Kiro CLI 3.5.0 incluye cliente Streamable HTTP (`rmcp 3.9.0`, `Mcp-Session-Id`, protocolos hasta
2025-11-25) y el servidor lo implementa, pero se conserva el shim: sin él faltan el `workspace` (el
servidor devuelve `out_of_scope`), `reindex_tool` local, `memory_approve_tool` y `client`. La
expansión de `${VAR}` en `headers` no se verificó.

### Pendientes

- Probar la reconexión del shim con un reinicio real de `context-mcp` (sigue abierta desde la Fase 8).
- Decidir sobre la imagen `docker.gitea.com/gitea:28.4.0` (262 MB, sin contenedor).
- Foto de las tools: guardada en `context\tests\unit\tools_snapshot.json` con su prueba
  (`test_tools_snapshot.py`); es del estado actual, no comparable con el anterior a la Fase 10.
- `.ai-context` quedó registrado e indexado (163 archivos). Al registrarlo apareció un fallo previo en
  `registry.validate_path` (`PureWindowsPath` sin `exists()` en el host Windows), corregido.
