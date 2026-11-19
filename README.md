# repo-context

> **Estado (Fase 1):** la operación pasó a dos stacks independientes, `context/` y
> `pg-cache/`, con un único punto de entrada: `.\ai-context.ps1` (start, stop, status,
> logs, doctor, backup, restore). Ver `docs/operacion.md`. Las instrucciones de este
> README que usan `docker-compose.yml` o los scripts de la raíz describen el stack
> anterior, que se conserva solo para reversión.

Sistema de contexto técnico multi-repositorio. Descubre, registra, indexa y
consulta los repositorios bajo la raíz central `C:\REPOSITORIOS`, almacenando
un índice independiente por repositorio en Valkey.

La configuración central (`projects.json`) es suficiente para incorporar nuevos
repositorios: **no se edita código Python al agregar un proyecto**.

## Configuración central (un solo sitio)

Toda la identidad y los parámetros de la herramienta viven en
`repo_context/config.py`. Para renombrar la herramienta, cambiar el prefijo de
datos o la raíz de repos, se edita **solo ese archivo** (o se sobrescribe por
variable de entorno). El resto del paquete, los scripts y el MCP lo consumen.

| Constante         | Env var                        | Default                   | Qué controla                                               |
| ----------------- | ------------------------------ | ------------------------- | ---------------------------------------------------------- |
| `TOOL_NAME`       | `REPO_CONTEXT_TOOL_NAME`       | `repo-context`            | Nombre del CLI                                             |
| `MCP_SERVER_NAME` | `REPO_CONTEXT_SERVER_NAME`     | `repo-repository-context` | Nombre que publica el MCP                                  |
| `KEY_PREFIX`      | `REPO_CONTEXT_PREFIX`          | `repoctx:v1`              | Prefijo de claves en Valkey (cambiarlo invalida el índice) |
| `REPOSITORY_ROOT` | `REPO_CONTEXT_REPOSITORY_ROOT` | `C:\REPOSITORIOS`         | Raíz de descubrimiento                                     |
| `PROJECTS_FILE`   | `REPO_CONTEXT_PROJECTS_FILE`   | `<tool>/projects.json`    | Registro de proyectos                                      |
| workspace activo  | `REPO_CONTEXT_ROOT`            | `.`                       | Repo que resuelve el MCP                                   |

Las env vars históricas `FVP_REPO_ROOT`, `AI_CONTEXT_REPOSITORY_ROOT` y
`AI_CONTEXT_PROJECTS_FILE` se siguen admitiendo como alias de compatibilidad.

## Arquitectura

- `repo_context/config.py` — **punto único de verdad** de nombre/prefijo/rutas.
- `repo_context/core.py` — indexación y búsqueda por repositorio (namespace por
  `repo_id`, derivado de la ruta raíz; cada repo queda aislado en Valkey).
  - **Chunking por símbolo**: los archivos `.cs` se parten por clase/método/
    record/enum y los `.graphql`/`.gql` por type/input/enum/… en lugar de
    bloques ciegos de líneas; cada chunk lleva metadatos `lang`, `kind`,
    `symbol`, `is_test`. El resto de formatos usa bloques con solapamiento.
  - **Ranking híbrido BM25** con índice invertido: puntaje BM25 (IDF +
    saturación de frecuencia) con refuerzos por coincidencia en la ruta, en el
    nombre del símbolo y por frase literal. Tokeniza partiendo identificadores
    camelCase/PascalCase (`YieldAmount` → `yield`, `amount`). Penaliza levemente
    los archivos de prueba.
  - **Modelo persistido**: el modelo BM25 se cachea en memoria y se persiste
    comprimido en Valkey por versión de índice, para un arranque en frío rápido.
  - **Versión de esquema** (`INDEX_SCHEMA`): al cambiar la forma de chunkear o
    los metadatos, el índice se reconstruye automáticamente en el siguiente
    `index` aunque el `sha256` del archivo no haya cambiado.
- `repo_context/registry.py` — descubrimiento, validación/normalización de rutas
  y administración de `projects.json`. La normalización es independiente del SO
  (mismo `repo_id` en host Windows y contenedor Linux).
- `repo_context/cli.py` — interfaz de línea de comandos.
- `repo_context/mcp_server.py` — servidor MCP (stdio o streamable-http); resuelve
  el proyecto activo según la ruta del workspace contra `projects.json`. El
  workspace puede llegar por proceso (stdio) o por llamada (parámetro
  `workspace`, usado por el shim en el modo servicio).
- `repo_context/shim.py` — shim stdio ligero que reenvía al servicio HTTP
  permanente inyectando el workspace (modo B, ver «Modos de despliegue»).
- `Dockerfile` / `docker-compose.yml` — servicio MCP permanente + Valkey.
- `scripts/*.ps1` — experiencia de usuario en PowerShell.

## Raíz y registro

- Raíz única: `C:\REPOSITORIOS` (configurable con `REPO_CONTEXT_REPOSITORY_ROOT`).
- Ubicación de la herramienta: `C:\REPOSITORIOS\.ai-context`
  (fuera de todo repositorio administrado).
- Registro central: `C:\REPOSITORIOS\.ai-context\projects.json`
  (configurable con `REPO_CONTEXT_PROJECTS_FILE`).

Reglas de ruta aplicadas: normalización de rutas de Windows, validación de que
toda ruta esté contenida en la raíz, rechazo de duplicados por mayúsculas/
separadores, y no se siguen junctions/symlinks hacia ubicaciones externas.
`C:\REPOSITORIOS` nunca se indexa como un único proyecto.

## Comandos

```powershell
# Descubrir proyectos (solo muestra)
.\scripts\discover-projects.ps1

# Registrar todos los proyectos encontrados (sin duplicar)
.\scripts\discover-projects.ps1 -Register

# Registrar uno específico (ruta validada contra C:\REPOSITORIOS)
.\scripts\register-project.ps1 -Path "C:\REPOSITORIOS\OTRO-PROYECTO"

# Indexar todos los registrados
.\scripts\index-all.ps1

# Indexar uno específico
.\scripts\index-project.ps1 -ProjectId "mffvp-backend"

# Consultar estado (todos los proyectos)
.\scripts\status.ps1
```

`-Full` fuerza una reindexación completa en `index-all` e `index-project`.

### Búsqueda y navegación (CLI)

```powershell
# Búsqueda con ranking híbrido
uv run python -m repo_context.cli search --query "TransmissionFormatReportStrategy Generate"

# Filtros: excluir tests, filtrar por tipo de símbolo, acotar por ruta
uv run python -m repo_context.cli search --query "repository" --exclude-tests --kind interface
uv run python -m repo_context.cli search --query "unit value" --path-glob "src/Modules/Reports/**"

# Esqueleto de símbolos (clase/método con ruta y línea, sin cuerpos)
uv run python -m repo_context.cli outline --path-glob "src/Modules/Reports/**"
```

Las mismas capacidades se exponen como herramientas MCP:

- `search_context_tool(query, max_results, max_chars, exclude_tests, kind, path_glob)`
- `get_outline_tool(path_glob, max_symbols=150, include_docs, offset, signatures, layout)`
- `get_file_context_tool(path, max_chars)` — chunks ordenados con metadatos.
- `get_repo_overview(include_metrics)` — estadísticas del índice del repo activo.
- `reindex_tool(full)` — reindexado incremental bajo demanda del repo activo.

## Detección automática desde Kiro

El servidor MCP recibe la ruta del workspace (`REPO_CONTEXT_ROOT`) y la resuelve
contra `projects.json`:

1. Si está fuera de `C:\REPOSITORIOS` → `out_of_scope`.
2. Si está dentro pero no registrado → `unregistered` (ofrecer registro).
3. Si coincide con un proyecto → se recupera exclusivamente su memoria.

Nunca se usa el "último proyecto activo" global como sustituto.

## Requisitos

- `uv` (gestor de Python).
- Valkey en ejecución (`docker compose up -d`, ver `docker-compose.yml` y `.env`).
- Docker (solo para el modo de servicio permanente, ver abajo).

## Modos de despliegue

Hay dos formas de usar el MCP. El transport se elige con
`REPO_CONTEXT_TRANSPORT` (`stdio` por defecto, `streamable-http` para el
servicio permanente).

### Modo A — stdio directo (simple)

Kiro lanza el server como subproceso por sesión. Todo el trabajo (incluido
cargar el modelo BM25) ocurre en ese proceso. Registra en
`~/.kiro/settings/mcp.json`:

```json
{
  "mcpServers": {
    "repo-context": {
      "command": "uv",
      "args": [
        "run",
        "--project",
        "C:\\REPOSITORIOS\\.ai-context",
        "python",
        "-m",
        "repo_context.mcp_server"
      ],
      "env": { "REPO_CONTEXT_ROOT": ".", "PYTHONUNBUFFERED": "1" },
      "disabled": false
    }
  }
}
```

`REPO_CONTEXT_ROOT: "."` resuelve al workspace activo (cwd del servidor), que se
coteja con `projects.json`. No se duplica esta configuración en cada repo.

### Modo B — servicio permanente en Docker + shim stdio (recomendado)

El servidor MCP corre como **contenedor permanente** (transport
`streamable-http`), junto a Valkey, con el modelo BM25 caliente entre sesiones.
Kiro no habla HTTP directamente: lanza un **shim stdio ligero** que arranca en
~1,5 s (no carga el modelo), detecta el workspace por su cwd y reenvía cada
llamada al servicio permanente inyectando `workspace=<cwd>`.

```
Kiro ──stdio──▶ shim (repo_context.shim) ──HTTP──▶ repo-context-mcp (Docker)
                 ligero, inyecta workspace            modelo caliente
                                                            │
                                                            ▼
                                                   repo-context-valkey (Docker)
```

**Por qué el shim:** un servicio HTTP permanente no recibe el cwd del workspace
(a diferencia de stdio). El shim resuelve eso y permite que un único servicio
atienda cualquier repositorio. Además, el arranque por sesión es casi
instantáneo porque el trabajo pesado ya está caliente en el contenedor.

**Reparto de responsabilidades:**

- El **servicio HTTP** sirve búsquedas (`search`, `outline`, `file_context`,
  `stats`), que leen **solo de Valkey**: no necesita el filesystem de los repos.
- La **indexación** (`index`) la hacen los hooks del host (`uv run ... cli
index`), que leen el código con rutas reales de Windows y escriben en Valkey.
  Por eso el contenedor no monta `C:\REPOSITORIOS`.
- El `repo_id` (namespace por repo en Valkey) es determinista e independiente
  del SO: host Windows y contenedor Linux calculan el mismo hash para la misma
  ruta lógica, de modo que el índice casa en ambos lados sin reindexar.

**Levantar el servicio** (desde `C:\REPOSITORIOS\.ai-context`):

```powershell
# Primera vez / tras cambiar código del server
docker compose -p fvp-context up -d --build

# Uso normal
docker compose -p fvp-context up -d
docker compose -p fvp-context down       # detener
docker compose -p fvp-context logs -f mcp
```

> Nota: se usa `-p fvp-context` como nombre de proyecto de compose para
> reutilizar el volumen de datos de Valkey existente
> (`fvp-context_fvp_valkey_data`). Cambiarlo crearía un volumen vacío.

**Registrar el shim en Kiro** (`~/.kiro/settings/mcp.json`):

```json
{
  "mcpServers": {
    "repo-context": {
      "command": "uv",
      "args": [
        "run",
        "--project",
        "C:\\REPOSITORIOS\\.ai-context",
        "python",
        "-m",
        "repo_context.shim"
      ],
      "env": { "REPO_CONTEXT_ROOT": ".", "PYTHONUNBUFFERED": "1" },
      "disabled": false
    }
  }
}
```

**Parámetros del servicio** (todos con default, sobrescribibles por entorno):

| Env var                  | Default                     | Qué controla                               |
| ------------------------ | --------------------------- | ------------------------------------------ |
| `REPO_CONTEXT_TRANSPORT` | `stdio`                     | `streamable-http` activa el modo servicio  |
| `REPO_CONTEXT_HTTP_HOST` | `127.0.0.1`                 | Host de escucha (en contenedor: `0.0.0.0`) |
| `REPO_CONTEXT_HTTP_PORT` | `8848`                      | Puerto del servicio                        |
| `REPO_CONTEXT_HTTP_PATH` | `/mcp`                      | Ruta del endpoint streamable-http          |
| `REPO_CONTEXT_HTTP_URL`  | `http://127.0.0.1:8848/mcp` | URL que usa el shim                        |

Los contenedores usan `restart: unless-stopped`, por lo que el servicio
permanece disponible tras reinicios de Docker o de la máquina.

## Seguridad

- **Autenticación.** El servicio HTTP exige `Authorization: Bearer <token>` en
  todo el tráfico salvo `GET /healthz` (solo responde `ok`). El token vive en
  `.env` como `REPO_CONTEXT_AUTH_TOKEN` (mínimo 24 caracteres); el servicio **se
  niega a arrancar** sin él y el shim lo lee del mismo `.env`. Para rotarlo:
  generar uno nuevo, actualizar `.env` y ejecutar
  `docker compose -p fvp-context up -d mcp` (el shim lo recoge en la siguiente sesión de Kiro).
- **DNS rebinding.** Se validan `Host`/`Origin` (por defecto solo loopback;
  `REPO_CONTEXT_ALLOWED_HOSTS` para ampliarlo).
- **Entradas acotadas.** `query` ≤ 500 caracteres, `max_results` ≤ 20,
  `max_chars` ≤ 30.000, `max_symbols` ≤ 500; los errores internos devuelven un
  mensaje genérico (el detalle va al log del servidor).
- **CLI con guarda.** `index/status/clear/search/outline/bench/eval --root`
  solo operan sobre proyectos registrados y habilitados (los hooks usan
  `--root .`); una carpeta fuera de `C:\REPOSITORIOS` o no registrada no se
  indexa. Un subdirectorio de un proyecto registrado se resuelve a la raíz del proyecto.
- **Contenedor.** Usuario no root, FS de solo lectura, `cap_drop: ALL`,
  `no-new-privileges`, límite de memoria de 2 GB y healthcheck.
- **Redacción de secretos al indexar.** Además de password/secret/token/
  connection strings: claves privadas PEM, JWT y access keys de AWS. Los valores
  que son llamadas (`token = GetToken()`) ya no se redactan.
- **ACL de Valkey (activo).** Valkey arranca con `--aclfile` y `valkey/users.acl`,
  generado por `scripts/valkey-acl.ps1` (solo hashes SHA-256, ignorado por git).
  - `repoctx` (MCP, CLI y hooks): claves `repoctx:v1:*`, sin pub/sub y solo
    `PING GET SET DEL MGET SMEMBERS SCARD SADD SREM HSET HGETALL INCR INCRBY EVAL SCAN MULTI EXEC DISCARD CLIENT|SETINFO`
    (inventario del código). Lo usan `VALKEY_URL` en `.env` (host) y el contenedor `mcp`.
  - `default`: conserva `VALKEY_PASSWORD` y todos los permisos; solo para el
    healthcheck, administración (`scripts/valkey-backup.ps1`) y reversión.
  - Rechazados para `repoctx`: `FLUSHALL`, `CONFIG`, `KEYS`, `ACL`, `PUBLISH`, `SAVE`,
    `SHUTDOWN`, claves fuera del prefijo (también desde `EVAL`); sin credenciales no hay acceso.
  - Si el código empieza a usar un comando nuevo, añadirlo en `scripts/valkey-acl.ps1`,
    regenerar y recrear Valkey (`ACL LOG` con el usuario `default` muestra lo denegado).
  - Reversión: en `docker-compose.yml` volver a `--requirepass ${VALKEY_PASSWORD}`
    (sin `--aclfile`) y `VALKEY_URL` del `mcp` a `redis://:${VALKEY_PASSWORD}@valkey:6379/0`;
    en `.env`, `VALKEY_URL=redis://:<VALKEY_PASSWORD>@127.0.0.1:6379/0`; luego
    `docker compose -p fvp-context up -d`. Respaldo de datos: `.\scripts\valkey-backup.ps1`.
- **Reindexado solo desde el host.** El servicio en Docker no monta los repos:
  `reindex_tool` llamado por el shim se ejecuta en el host; si llega al servicio
  directamente responde `unavailable` y conserva el índice. Además, un recorrido
  que no ve ningún archivo con un índice no vacío se rechaza (no borra nada).
- **Hook único.** `~/.kiro/hooks/repo-context-reindex-stop.json` (trigger `Stop`)
  reindexa al final de cada turno (~2 s sin cambios, sin escrituras). El hook
  `PostFileSave` se eliminó por repetir el mismo proceso.

## Rendimiento y observabilidad

- **Indexación incremental.** El recorrido poda `bin/obj/.git/node_modules...`
  (antes se descendía a ellos) y compara primero tamaño+mtime (`sig`) antes de
  leer/hashear. `index` ya no llama a `stats()`. En el backend MFFVP: ~26 s → ~2 s
  sin cambios.
- **Precalentamiento.** El servicio carga los modelos al arrancar
  (`REPO_CONTEXT_WARM_ON_START`) y los refresca cada
  `REPO_CONTEXT_WARM_INTERVAL` s (30) cuando cambia `index_version`, de modo que
  la primera búsqueda tras un reindexado no paga la reconstrucción (~7–11 s).
- **Blobs de modelo.** Al persistir uno nuevo se borran los de versiones anteriores.
- **Markdown por sección.** `.md`/`.mdx` se parten por encabezado
  (`kind=section`, `symbol`=título). El outline las omite salvo `include_docs=true`.
  `INDEX_SCHEMA` = 5: el primer `index` de cada repo hace reindexado completo.
- **Métricas.** Cada llamada emite una línea JSON (`event=tool_call`, `ms`,
  `approx_tokens`) en `docker compose -p fvp-context logs mcp`;
  `get_repo_overview(include_metrics=true)` devuelve p50/p95/máx y tokens medios por herramienta.
- **Medición.**

```powershell
# Arranque frío del modelo + latencia caliente por consulta
uv run python -m repo_context.cli bench --root . --query "administradores" --query "portfolio repository"

# Calidad de recuperación (recall@1/@5/@10, MRR, desglose por categoría).
# Casos: [{"query":"...","expected_paths":["subcadena/de/ruta"],"category":"..."}]
# (también se acepta el formato original "expect_path": "subcadena").
# Banco del backend FVP: eval/makers-module-mffvp-backend.json (25 casos).
uv run python -m repo_context.cli eval --root C:\REPOSITORIOS\FVP-AZURE\Makers.Module.MFFVP.Backend --file eval\makers-module-mffvp-backend.json
```

- **Recuperación progresiva.** Nivel 1 `get_outline_tool` (acotar siempre con
  `path_glob`; `layout=grouped` por defecto, `signatures`, paginación con
  `offset`/`next_offset`) → nivel 2 `search_context_tool` → nivel 3
  `get_file_context_tool`. En el backend MFFVP (20.390 símbolos) el formato
  agrupado ocupa ~36 % del plano con 150 símbolos (10.222 vs 28.130 caracteres);
  `layout=flat` conserva la forma original.
- **Ranking.** Los títulos de sección Markdown ya no refuerzan por símbolo: con
  el refuerzo, la documentación desplazaba al código en consultas en español
  (MRR 0,463 → 0,590 en el banco de 25 casos).
- **Consultas en español.** El tokenizador pliega tildes (`validación` = `validacion`)
  e ignora palabras funcionales (de, la, un, cómo…). `repo_context/glossary.json`
  (123 raíces, derivadas de los símbolos más frecuentes del índice y de la
  documentación) añade los términos de código equivalentes:
  `actualizar un administrador` → `+update +administrator`. Raíces de menos de 5
  letras solo casan con la palabra exacta o su plural. Las coincidencias en ruta y
  símbolo son por token completo. Los tests pesan 0,6 salvo que la consulta pida
  pruebas.
  - Ajustes: `REPO_CONTEXT_GLOSSARY=false` (desactiva),
    `REPO_CONTEXT_GLOSSARY_WEIGHT` (1.0), `REPO_CONTEXT_GLOSSARY_FILE` (glosario
    adicional por equipo; mismo formato), `REPO_CONTEXT_TEST_PENALTY` (0.6).
  - Validación: banco (25 casos) y holdout independiente
    (`eval/makers-module-mffvp-backend-holdout.json`, 12 casos escritos antes de
    fijar los parámetros) para detectar sobreajuste.

## MCP `postgres-cache` (PostgreSQL de solo lectura + caché Valkey)

Paquete `pg_cache_mcp/`. Solo ejecuta `SELECT`/`WITH` (CTE, JOIN y subconsultas
permitidos); bloquea DML/DDL/DCL, comentarios, funciones y catálogos de sistema
peligrosos, y abre la transacción en `READ ONLY`. Resultados cacheados en Valkey
con la clave `pgmcp:v1:sql:<alias>:<hash>`.

- **Bases**: una línea por base en `pg-mcp.env` (ver `pg-mcp.env.example`):
  `PG_MCP_DSN_<alias>=postgresql://...`. Se relee en cada llamada: agregar o
  quitar una base no exige reiniciar ni tocar `mcp.json`. Cada tool acepta
  `database=<alias>`.
- **En caliente (Docker, recomendado)**: servicio `pg-mcp` de `docker-compose.yml`
  (`127.0.0.1:8849`, streamable-http, token `PG_MCP_AUTH_TOKEN` de `.env`). Los
  túneles del host en `127.0.0.1` se alcanzan por `host.docker.internal`: el DSN
  se reescribe solo (`PG_MCP_REWRITE_LOOPBACK_TO`). Kiro usa el shim stdio
  `python -m pg_cache_mcp.shim`.

```powershell
docker compose -p fvp-context up -d --build pg-mcp
docker logs -f pg-cache-mcp
```

- **Alternativas**: stdio por sesión (`python -m pg_cache_mcp.server`) o servicio
  en el host sin Docker (`scripts\pg-mcp-service.ps1 start|stop|status`).

### Índice semántico del esquema (`pg_find_tables`)

Responde «¿en qué tabla está X?» por significado. Solo indexa **estructura**
(esquema, tabla, columnas, tipos, PK, FK y comentarios); nunca lee filas.

- `pg_find_tables(question, database, top_k, schema)`: tablas candidatas con
  columnas, tipos, PK, FK y filas estimadas. Si la base no tiene índice, lo
  construye la primera vez.
- `pg_index_schema(database)`: reconstruye el índice cuando cambian tablas o
  columnas (~8 s para `fvp`: 105 tablas, 221 fragmentos).
- Embeddings **locales** (`fastembed`, modelo
  `paraphrase-multilingual-MiniLM-L12-v2`, 384 dimensiones): ningún dato sale
  de la máquina. En Docker el modelo va dentro de la imagen (etapa `pg-mcp`,
  `HF_HUB_OFFLINE=1`). En el host, extra `semantic` y caché en `.cache/fastembed`.
- Ranking híbrido: similitud coseno en `valkey-search` (índice FLAT) más
  coincidencia léxica en nombres de tabla, esquema y columna. Cada tabla genera
  un fragmento solo con su nombre y otros con bloques de 25 columnas.
- Se excluyen `__EFMigrationsHistory`, los objetos de extensiones y las
  particiones.
- Claves: `pgmcp:v1:schema:<alias>:*` (vectores), `pgmcp:v1:schemadoc:<alias>:*`
  (fichas), `pgmcp:v1:schemameta:<alias>` e índice `pgmcp:v1:idx:schema:<alias>`.
  El ACL de `repoctx` incluye `FT.CREATE/SEARCH/DROPINDEX/INFO/_LIST`
  (`scripts/valkey-acl.ps1`; aplicar con `ACL LOAD`, sin reiniciar Valkey).
