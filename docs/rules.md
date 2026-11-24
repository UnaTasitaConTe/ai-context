# PBI / TAREA: Diseñar una arquitectura modular y organizada para IA Context

## Objetivo

Analizar y definir la reorganización arquitectónica de IA Context para que sea una solución modular, mantenible, escalable y fácil de ejecutar localmente.

La solución debe tener responsabilidades claramente separadas tanto en el código fuente como en Dockerfiles, Docker Compose, configuración, scripts y documentación.

**Principio fundamental: cada componente debe tener una responsabilidad concreta, sin mezclar funcionalidades ni concentrar toda la infraestructura en archivos monolíticos.**

## 1. Reglas obligatorias

- Inspeccionar primero la estructura y arquitectura real de `C:\REPOSITORIOS\.ai-context`.
- Reutilizar los componentes existentes cuando corresponda.
- No duplicar funcionalidades que ya estén implementadas.
- No introducir frameworks, servicios o dependencias sin justificar su necesidad.
- No crear abstracciones innecesarias.
- No convertir IA Context en un conjunto de microservicios independientes si no existe una justificación técnica.
- Mantener compatibilidad con Kiro CLI 3.5.0.
- Conservar el MCP actual y su mecanismo de conexión.
- Mantener Valkey y PostgreSQL Cache MCP según sus responsabilidades actuales.
- Mantener autenticación Bearer, validación de workspace y restricciones de seguridad.
- Separar configuración, código, datos persistentes y despliegue.
- Priorizar ejecución local mediante PowerShell y Docker Compose.
- No modificar archivos, contenedores, volúmenes, redes, imágenes ni infraestructura durante esta tarea.

## 2. Separación de responsabilidades del código

Evaluar una arquitectura modular con los siguientes dominios:

### Core / Shared
Responsabilidades:
- Configuración común.
- Contratos compartidos.
- Identificadores y modelos comunes.
- Logging.
- Seguridad.
- Validaciones transversales.

No debe contener lógica específica de Ledger, Memory o Graph.

### Repository Context
Responsabilidades:
- Registro de proyectos.
- Validación de workspace.
- Indexación incremental.
- Búsqueda léxica.
- Gestión de chunks.
- Recuperación de código fuente.

Debe conservar el funcionamiento actual del indexador.

### Execution Ledger
Responsabilidades:
- Registro de actividades.
- Idempotencia.
- Reservas y leases.
- Historial.
- Evidencias.
- Resultados.
- Reconciliación de operaciones inciertas.

No debe implementar la indexación de código ni administrar memorias.

### Memory Engine
Responsabilidades:
- Memorias globales y por proyecto.
- Propuestas.
- Versiones.
- Evidencias.
- Estados de aprobación.
- Recuperación de conocimiento.
- Redacción de secretos.

La aprobación humana debe realizarse mediante PowerShell.

### Graph Engine
Responsabilidades:
- Nodos.
- Relaciones.
- Dependencias.
- Evidencias.
- Análisis de impacto.
- Relaciones entre código, pruebas, handlers y proyectos.

No debe duplicar la indexación del Repository Context.

### Invalidation Engine
Responsabilidades:
- Detección de cambios.
- Validación de hashes.
- Invalidación de memorias.
- Invalidación de resultados.
- Invalidación de relaciones.
- Reconciliación de índices y proyecciones.

### MCP Layer
Responsabilidades:
- Exponer herramientas.
- Validar contratos.
- Autenticación.
- Autorización.
- Transporte.
- Adaptación entre los clientes MCP y los módulos internos.

Los módulos de dominio no deben depender directamente del transporte MCP.

## 3. Separación de infraestructura Docker

Analizar la infraestructura existente y proponer una estructura organizada.

No concentrar todos los servicios en un único Docker Compose.

Evaluar una estructura similar a:

```text
.ai-context/
│
├── src/
│   ├── shared/
│   ├── repo_context/
│   ├── execution_ledger/
│   ├── memory_engine/
│   ├── graph_engine/
│   ├── invalidation_engine/
│   ├── mcp/
│   └── pg_cache_mcp/
│
├── deploy/
│   ├── docker/
│   │   ├── repo-context/
│   │   │   └── Dockerfile
│   │   ├── postgres-cache/
│   │   │   └── Dockerfile
│   │   └── valkey/
│   │       ├── valkey.conf
│   │       └── users.acl
│   │
│   ├── compose/
│   │   ├── compose.infrastructure.yml
│   │   ├── compose.mcp.yml
│   │   ├── compose.development.yml
│   │   └── compose.override.example.yml
│   │
│   └── scripts/
│       ├── start.ps1
│       ├── stop.ps1
│       ├── status.ps1
│       ├── logs.ps1
│       ├── backup.ps1
│       ├── restore.ps1
│       └── doctor.ps1
│
├── config/
├── data/
├── documents/
├── migrations/
├── tests/
├── eval/
├── docs/
├── pyproject.toml
└── README.md
```

Esta estructura es una propuesta de referencia. No asumir que todos los directorios deben crearse: justificar cuáles son necesarios y cuáles pueden reutilizar la organización actual.

### 3.1. Reglas para Dockerfiles

Cada Dockerfile debe tener una responsabilidad clara.

- No mezclar la construcción de aplicaciones diferentes en un Dockerfile monolítico.
- Reutilizar imágenes base cuando sea razonable.
- Evitar duplicación de dependencias.
- Mantener imágenes reproducibles.
- Utilizar multi-stage builds cuando aporte valor.
- No copiar archivos innecesarios al contexto de construcción.
- Aplicar usuario no root, filesystem de solo lectura y hardening cuando corresponda.
- No incluir secretos en imágenes ni argumentos de construcción.
- Separar configuración de ejecución de la imagen.

No crear un Dockerfile para cada módulo Python si varios módulos pertenecen al mismo proceso de ejecución.

La separación debe responder a límites reales de despliegue, no solamente a la organización del código.

### 3.2. Reglas para Docker Compose

Separar los archivos por responsabilidad:

- `compose.infrastructure.yml`: Valkey y servicios de infraestructura compartidos.
- `compose.mcp.yml`: servicios MCP que necesitan ejecutarse en contenedores.
- `compose.development.yml`: herramientas y configuraciones específicas de desarrollo.
- `compose.override.example.yml`: ejemplos de personalización local, sin secretos.

El diseño debe evitar:

- Duplicar servicios entre Compose.
- Declarar varias veces las mismas redes y volúmenes.
- Mezclar infraestructura compartida con herramientas de desarrollo.
- Crear dependencias circulares.
- Acoplar todos los servicios a un único ciclo de vida.
- Exponer puertos innecesarios.
- Levantar servicios que no son requeridos por la tarea.

Documentar qué archivos Compose se combinan y en qué orden.

## 4. Facilidad de ejecución

El usuario debe poder administrar el entorno desde PowerShell sin recordar múltiples comandos Docker.

Diseñar una interfaz sencilla:

```powershell
.\deploy\scripts\start.ps1
.\deploy\scripts\stop.ps1
.\deploy\scripts\status.ps1
.\deploy\scripts\logs.ps1
.\deploy\scripts\doctor.ps1
.\deploy\scripts\backup.ps1
.\deploy\scripts\restore.ps1
```

Evaluar también perfiles opcionales para levantar solamente lo necesario.

Ejemplos conceptuales:

```powershell
.\deploy\scripts\start.ps1 -Profile Core
.\deploy\scripts\start.ps1 -Profile Full
.\deploy\scripts\start.ps1 -Profile Development
```

Definir con precisión qué servicios inicia cada perfil.

El perfil Core debe permitir ejecutar las capacidades esenciales sin levantar herramientas opcionales.

El perfil Full debe iniciar todas las funcionalidades soportadas.

El perfil Development debe habilitar herramientas de diagnóstico y pruebas sin contaminar el entorno normal.

No implementar todavía estos comandos: primero verificar qué servicios y dependencias existen realmente.

## 5. Configuración y persistencia

Separar claramente:

- Configuración general.
- Configuración por entorno.
- Secretos.
- Datos persistentes.
- Logs.
- Backups.
- Documentación.

SQLite será el almacenamiento persistente transaccional de Ledger y Memory según el diseño aprobado.

Valkey continuará como caché, índice y mecanismo de coordinación.

No utilizar SQLite como volumen efímero de un contenedor que pueda perderse al recrearlo.

Determinar si SQLite debe residir en el host Windows o en un volumen local dedicado, evaluando concurrencia, backups, permisos y acceso desde los servicios actuales.

No almacenar secretos en `projects.json`, Markdown, imágenes Docker ni archivos versionados.

## 6. Modularidad sin sobreingeniería

Analizar si conviene:

- Mantener varios módulos Python dentro del proceso MCP existente.
- Separar algunos componentes en procesos independientes.
- Mantener un único servicio MCP que exponga herramientas de distintos dominios.
- Separar únicamente aquellos servicios que necesiten un ciclo de vida o despliegue independiente.

No convertir cada módulo en un contenedor por defecto.

Para cada separación propuesta, justificar:
1. Responsabilidad.
2. Beneficio.
3. Coste operativo.
4. Dependencias.
5. Impacto en rendimiento.
6. Complejidad de despliegue.
7. Necesidad real de aislamiento.

## 7. Análisis de la arquitectura actual

Inspeccionar especialmente:

- `repo_context/core.py`
- `repo_context/registry.py`
- `repo_context/shim.py`
- `repo_context/mcp_server.py`
- `pg_cache_mcp/`
- `pyproject.toml`
- Dockerfiles existentes.
- Docker Compose existente.
- Configuración Valkey.
- ACL.
- Scripts PowerShell.
- Configuración de Kiro MCP.

Identificar dependencias cruzadas, responsabilidades mezcladas, código duplicado y puntos de acoplamiento.

No cambiar el contrato actual de herramientas MCP sin identificar primero los consumidores y sus dependencias.

## 8. Seguridad y compatibilidad

Conservar y validar:

- Autenticación Bearer.
- Protección DNS rebinding.
- Binding de puertos a loopback cuando corresponda.
- Restricciones de workspace.
- ACL Valkey.
- `read_only`.
- `cap_drop`.
- `no-new-privileges`.
- Usuario no root.
- Persistencia AOF/RDB.
- Backups y restauración.

No ampliar permisos ACL de forma indiscriminada.

No utilizar `+@all`.

No modificar ni eliminar volúmenes, namespaces o contenedores existentes.

## 9. Entregables requeridos

Presentar los resultados en este orden:

### A. Arquitectura actual
- Estructura real.
- Responsabilidades actuales.
- Dependencias.
- Problemas de organización.
- Componentes que deben conservarse.

### B. Arquitectura objetivo
- Diagrama de módulos.
- Límites de responsabilidad.
- Dependencias permitidas.
- Procesos que se ejecutarán.
- Componentes que compartirán infraestructura.

### C. Diseño Docker
- Estructura de Dockerfiles.
- Estructura de Compose.
- Redes.
- Volúmenes.
- Perfiles.
- Dependencias entre servicios.
- Orden de arranque y apagado.

### D. Experiencia de ejecución
- Comandos PowerShell.
- Perfiles.
- Validación de configuración.
- Health checks.
- Logs.
- Backup y restore.
- Diagnóstico.

### E. Matriz de cambios
Para cada archivo indicar:

- Archivo actual.
- Acción propuesta: conservar, ampliar, dividir, mover, reemplazar o crear.
- Motivo.
- Dependencias.
- Riesgo.
- Prioridad.

### F. Plan de implementación
Separar:
1. Reorganización del código.
2. Reorganización Docker.
3. Configuración.
4. Persistencia.
5. Seguridad.
6. Pruebas.
7. Documentación.

### G. Criterios de aceptación
Demostrar que la arquitectura propuesta:
- Es fácil de ejecutar.
- Tiene responsabilidades claras.
- Evita duplicación.
- Permite levantar servicios selectivamente.
- Mantiene compatibilidad.
- Puede restaurarse después de un fallo.
- No requiere conocer internamente todos los Dockerfiles o Compose para utilizarla.

## 10. Restricciones de esta tarea

**MODO EXCLUSIVO DE ANÁLISIS Y DISEÑO.**

- No modificar archivos.
- No crear directorios.
- No crear Dockerfiles.
- No crear Docker Compose.
- No ejecutar migraciones.
- No construir imágenes.
- No iniciar ni detener contenedores.
- No cambiar ACL.
- No modificar volúmenes.
- No modificar configuración de Kiro.
- No instalar paquetes.
- No ejecutar operaciones destructivas.

Separar claramente:

- HECHOS CONFIRMADOS.
- PROBLEMAS DETECTADOS.
- PROPUESTAS DE ARQUITECTURA.
- DECISIONES PENDIENTES.

No inventar archivos, servicios, comandos ni capacidades.

## Resultado esperado

Una arquitectura de IA Context organizada por responsabilidades, fácil de mantener y fácil de poner en marcha desde PowerShell.

**La experiencia deseada es: un comando para iniciar, uno para detener, uno para consultar el estado y perfiles para ejecutar únicamente los componentes necesarios.**

La infraestructura debe ser modular internamente, pero sencilla para quien la utiliza.

No buscamos más Dockerfiles ni más contenedores por sí mismos. Buscamos límites claros, bajo acoplamiento, simplicidad operativa y facilidad de evolución.

## Estado de implementación (Fase 10)

Este documento es el PBI de diseño original (modo análisis). Lo implementado, con sus cambios respecto a él, está en `docs/fase10-plan.md`. Sobre la experiencia de ejecución: `.\ai-context.ps1 start|stop|status` con `-Target context|pg|gateway|all` hace de perfil; `gateway` (nginx) es la única puerta de los MCP en `127.0.0.1:8848` y `:8849`, y las funciones de cada comando viven en `ops\`.