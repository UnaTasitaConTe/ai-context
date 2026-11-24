# Fase 6: Graph Engine

Plan del 2026-11-23, autorizado por el usuario. Alcance: stack `context`. Referencias:
`docs/hoja-de-ruta.md` (sección 5), `docs/rules.md` (Graph Engine), `docs/fase5-plan.md` (ligaduras).

## 1. Objetivo

Relaciones del código con evidencia por arista y análisis de impacto: "si cambio X, ¿qué depende de
X?". Sin duplicar la indexación del Repository Context (`docs/rules.md`): el grafo se deriva de los
fragmentos que el indexador ya guarda.

## 2. Hechos de partida (verificados el 2026-11-23)

| Tema                    | Estado                                                                                       |
| ----------------------- | -------------------------------------------------------------------------------------------- |
| Fragmentos              | `core.make_chunks` guarda en Valkey por fragmento: `path`, `start_line`, `end_line`, `text`, `lang`, `kind` (`class`, `interface`, `record`, `struct`, `enum`, `method`, `block`...), `symbol`, `is_test` |
| Detección de símbolos   | Por expresiones regulares (`_CSHARP_SYMBOL_RE`), no por AST: es la limitación conocida de la hoja de ruta |
| Repositorios            | Proyectos .NET; `makers-module-mffvp-backend` tiene unos 5.000 archivos `.cs`               |
| Patrón de la arquitectura | GraphQL → MediatR → Handler → Repository; handlers como `ICommandHandler<TCommand>` e `IQueryHandler<TQuery, TResponse>` (sobre `IRequestHandler<,>`) |
| Servicio                | Lee Valkey (`repoctx:v1:*`) y ya detecta cambios por `index_version` (Fase 5)              |

## 3. Diseño

### 3.1 Nodos y aristas (C#)

| Elemento   | Origen                                                                                       |
| ---------- | -------------------------------------------------------------------------------------------- |
| Nodo `file` | Cada archivo `.cs` del índice                                                               |
| Nodo `type` | `class`, `interface`, `record`, `struct`, `enum` con su `namespace` (línea `namespace X`)   |
| `declares` | archivo → tipo                                                                                |
| `inherits` / `implements` | lista base de la declaración (`class A : B, IC`); `I` + mayúscula se trata como interfaz |
| `handles`  | handler → comando o consulta, por `ICommandHandler<T>`, `IQueryHandler<T, R>` e `IRequestHandler<T, R>` |
| `uses`     | un tipo nombra a otro tipo conocido en su cuerpo (constructor, campos, `new X(`, genéricos)   |
| `tests`    | tipo de un archivo de pruebas → tipo que usa (o `XTests` → `X`)                               |

Cada arista guarda su evidencia: ruta, línea y `sha256` del archivo en el índice, y una confianza:
`high` si el nombre se resuelve a un único tipo por `namespace` o `using`; `low` si es ambiguo, y
entonces se une a todos los candidatos.

### 3.2 Construcción y almacenamiento

- Migración `0004_graph.sql`: `graph_node`, `graph_edge` y `graph_build` (`project`, `index_version`,
  conteos, duración).
- Construcción en el servicio a partir de los fragmentos de Valkey; reemplazo atómico del grafo de un
  proyecto en una transacción. El grafo es derivado: se reconstruye, no se edita.
- Cuándo: según D2.

### 3.3 Tools MCP

| Tool                   | Uso                                                                                       |
| ---------------------- | ----------------------------------------------------------------------------------------- |
| `graph_impact_tool`    | `symbol` o `path`; `depth` (1 a 4); devuelve lo que depende de él (aristas inversas) con la evidencia de cada arista |
| `graph_neighbors_tool` | Aristas entrantes y salientes de un tipo, filtradas por tipo de arista                    |
| `graph_status_tool`    | Estado del grafo del proyecto: `index_version` del grafo, conteos y si está desactualizado |

Las respuestas dicen explícitamente que el grafo es aproximado (regex, sin compilador).

## 4. Pasos

| Paso | Contenido                                                                     | Toca producción       | Horas |
| ---- | ----------------------------------------------------------------------------- | --------------------- | ----- |
| 6.0  | Backup y foto de las tools                                                    | No (lectura)          | 1     |
| 6.1  | Extractor C# (namespaces, usings, tipos, lista base, handlers, referencias)   | No                    | 12    |
| 6.2  | Resolución de nombres y confianza                                             | No                    | 6     |
| 6.3  | Migración `0004_graph.sql`, construcción y reconstrucción                     | No                    | 6     |
| 6.4  | Tools MCP                                                                     | No                    | 5     |
| 6.5  | Pruebas unitarias con fragmentos C# de muestra                                | No                    | 10    |
| 6.6  | Casos conocidos de `makers-module-mffvp-backend` (`eval/graph-cases.json`) y medición de precisión | Lectura | 6 |
| 6.7  | Despliegue y validación                                                       | **Sí** (aviso previo) | 3     |
| 6.8  | Documentación y commit                                                        | No                    | 2     |
|      | **Total**                                                                     |                       | **51** (unos 6,5 días) |

Sin stack aislado: la lógica se prueba con fragmentos de muestra y la precisión sobre el repositorio
real en modo lectura (preferencia del usuario por pruebas rápidas).

### Avance

| Paso      | Estado                                                                                              |
| --------- | --------------------------------------------------------------------------------------------------- |
| 6.0       | Hecho: `backups\context-20261123-154454`; foto de las tools                                         |
| 6.1 a 6.5b | Hechos: `graph_engine/` (`extract.py` C#/TS/GraphQL, `build.py`, `engine.py`), `migrations/0004_graph.sql`, `repo_context/graph_source.py` (fuente y proyección en Valkey), 3 tools `graph_*`, ACL (`valkey-acl.ps1` con `-ExtraPatterns`) y comprobación en `doctor`; `tests/unit/test_graph_engine.py`; 269 pruebas en verde (252 previas y 17 nuevas) |
| 6.6       | Hecho: `eval/graph_eval.py` y `eval/graph-cases.json` (ver abajo)                                    |
| 6.7       | Hecho (ver abajo)                                                                                   |
| 6.8       | Hecho: `operacion.md`, `hoja-de-ruta.md` y este documento                                           |

Despliegue y validación en producción (paso 6.7, 2026-11-23):

| Criterio                       | Resultado                                                                                     |
| ------------------------------ | --------------------------------------------------------------------------------------------- |
| Backups                        | Previo `context-20261123-155650` (esquema 3); `users.acl` previo en `~\ai-context-backups\users.acl.pre-fase6`; posterior `context-20261123-223713` (esquema 4), verificado con `restore -VerifyOnly` |
| ACL                            | `valkey-acl.ps1` regeneró `users.acl` con `~repoctx:graph:v1:*` (sin comandos nuevos); `ACL LOAD` sin reiniciar Valkey; `ACL DRYRUN` y `doctor` confirman el acceso |
| Despliegue                     | `start -Target context -Build` dos veces (la segunda con la corrección de prioridad de aristas); solo se recreó `context-mcp`; migración 0004 aplicada |
| Construcción desde Valkey      | `makers-module-mffvp-backend`: 5.020 archivos, 10.564 nodos, 32.889 aristas en 5,1 s (frente a 32.902 desde el disco: la diferencia sale de reconstruir el texto desde los fragmentos) |
| Impacto de un comando conocido | `UpsertTrustOpFromClosingCommand`: su handler (`handles`, línea 15), su test (`tests`), el consumer y el event handler que lo envían (`uses`) y, a distancia 2, `OperationsModule`; fuente `valkey`, ruta y línea por arista |
| Casos conocidos contra el servicio | `handles` 25/25, `implements` 25/25, `inherits` 25/25 (`graph_neighbors_tool`)        |
| No regresión                   | Las 6 respuestas de la foto, idénticas; `doctor` 0 FAIL (solo el WARN previo de namespaces); 270 pruebas en verde |
| Tamaño                         | `context.db` pasó de 192 KB a 34 MB con el grafo de un proyecto; Valkey, unas 5.500 claves más de proyección |

Corrección durante la validación: el análisis de impacto mostraba la primera arista leída cuando un
dependiente llegaba por varias (el handler aparecía por `uses` en lugar de `handles`). Ahora elige la
más específica (`handles` > `implements` > `inherits` > `resolves` > `imports` > `tests` > `uses`) y, a
igualdad, la de confianza alta; hay una prueba que lo fija.

Medición sobre `makers-module-mffvp-backend` (leyendo los archivos del disco, 2026-11-23):

| Métrica                         | Resultado                                                         |
| ------------------------------- | ----------------------------------------------------------------- |
| Tamaño                          | 5.020 archivos, 10.564 nodos, 32.902 aristas                      |
| Aristas por tipo                | `uses` 18.035, `tests` 6.831, `declares` 5.732, `implements` 1.629, `handles` 440, `inherits` 235 |
| Tiempo de extracción y montaje  | 3,7 s (sin contar la lectura de disco; en el servicio el texto llega de Valkey) |
| Casos conocidos (75, reglas independientes del extractor) | `handles` 25/25, `implements` 25/25, `inherits` 25/25, todos `high`: recall 100 % |
| `uses` de confianza `low`       | 15,7 % (nombres de tipo ambiguos sin `using` que los desambigüe)  |

Ajustes durante la implementación:

- Las pruebas detectaron que el extractor C# no reconocía un tipo declarado en la misma línea que otra
  sentencia (`namespace N; public class P {}`) y que GraphQL solo leía el primer campo cuando varios
  van en una línea; ambos corregidos.
- Las líneas de evidencia son aproximadas cuando el fragmento del índice empieza con líneas en blanco
  (el indexador las recorta).
- Sin hilo de reconstrucción: el grafo se reconstruye en la siguiente consulta tras un cambio de
  `index_version` (D2).

## 5. Criterios de aceptación

1. Para un comando conocido, `graph_impact_tool` devuelve su handler (`handles`) y quien lo envía
   (`uses`), con ruta y línea de cada arista.
2. Precisión en `eval/graph-cases.json` (relaciones verificadas a mano): al menos el 90 % de las aristas
   `handles`, `inherits` e `implements` esperadas aparecen; se informa la tasa de aristas `uses` de baja
   confianza.
3. El grafo se reconstruye cuando cambia `index_version` y `graph_status_tool` lo refleja.
4. Sin regresión: tools actuales, ledger, memorias, `eval` de búsqueda, `doctor` 0 FAIL, pruebas en verde.

## 6. Reversión

Como en las fases anteriores: con la migración 0004 aplicada, la imagen anterior no arranca; se
restaura el `context.db` del backup del paso 6.0. El grafo es derivado y no contiene datos únicos.

## 7. Decisiones (tomadas por el usuario el 2026-11-23)

| Id | Decisión          | Resultado                                                                                     |
| -- | ----------------- | --------------------------------------------------------------------------------------------- |
| D1 | Almacenamiento    | SQLite (fuente de verdad) **y proyección en Valkey** con prefijo `repoctx:graph:v1:*`: adyacencias por nodo para el análisis de impacto; se reconstruye junto con el grafo. La ACL de `repoctx` añade solo ese patrón de claves, sin comandos nuevos (`valkey-acl.ps1`, `ACL LOAD`) |
| D2 | Cuándo            | Bajo demanda: la primera consulta de un proyecto y de nuevo cuando cambia su `index_version`   |
| D3 | Lenguajes         | **C#, TypeScript y GraphQL**                                                                   |
| D4 | Granularidad      | Archivos y tipos                                                                               |

Ampliación por D1 y D3:

- **TypeScript/JavaScript** (`kind` del indexador: clases, interfaces, funciones exportadas): aristas
  `imports` archivo → archivo (`import ... from './x'`, rutas relativas resueltas), `inherits` e
  `implements` (`extends`, `implements`) y `uses` por nombre de tipo importado.
- **GraphQL** (`.graphql`, `.gql`): nodos `type`, `input`, `enum`, `interface`; aristas `uses` entre
  tipos por los campos; operaciones (`query`, `mutation`) con `uses` a los campos raíz.
- **Enlace GraphQL → C#** (`resolves`, confianza `low`): campo raíz de `Query`/`Mutation` → método o
  tipo C# con el mismo nombre normalizado (por ejemplo, `getAfiliados` → `GetAfiliados`).
- **Proyección en Valkey**: `repoctx:graph:v1:<proyecto>:<build>:in:<nodo>` y `...:out:<nodo>`
  (conjuntos de aristas) y un puntero `repoctx:graph:v1:<proyecto>:current`; los builds anteriores se
  borran con `SCAN` y `DEL`. Si Valkey no responde, las consultas usan SQLite.

| Paso extra | Contenido                                       | Horas |
| ---------- | ----------------------------------------------- | ----- |
| 6.1b       | Extractores TypeScript y GraphQL y enlace `resolves` | 16 |
| 6.3b       | Proyección en Valkey, ACL y `doctor`            | 6     |
| 6.5b       | Pruebas de los extractores y la proyección      | 6     |
|            | **Total de la fase con D1 y D3**                | **79** (unos 10 días) |
