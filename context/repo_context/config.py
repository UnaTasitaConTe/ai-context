"""Configuración central de repo-context.

Punto único de verdad para la identidad y los parámetros de la herramienta.
Cualquier cambio de nombre, prefijo de datos o raíz de repos se hace AQUÍ y se
propaga al resto del paquete, a los scripts y a la configuración del MCP.

Todo es sobrescribible por variable de entorno, de modo que el mismo paquete
sirve para distintos despliegues sin editar código.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# Carga el .env de la raíz de la herramienta ANTES de leer cualquier variable,
# de modo que este módulo (que es el primero que importan los demás) vea los
# valores del entorno sin depender del orden de imports.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

# --------------------------------------------------------------------------- #
# Identidad de la herramienta
# --------------------------------------------------------------------------- #
# Nombre de marca (genérico). Deriva los nombres técnicos por defecto.
TOOL_NAME = os.getenv("REPO_CONTEXT_TOOL_NAME", "repo-context")

# Nombre que publica el servidor MCP (lo que ve el cliente).
MCP_SERVER_NAME = os.getenv("REPO_CONTEXT_SERVER_NAME", "repo-repository-context")

# --------------------------------------------------------------------------- #
# Transport del servidor MCP
# --------------------------------------------------------------------------- #
# 'stdio' (por defecto): Kiro lanza el server como subproceso.
# 'streamable-http': servicio permanente (p. ej. en Docker) al que se conecta
# un shim stdio ligero. El shim usa HTTP_URL para alcanzarlo.
TRANSPORT = os.getenv("REPO_CONTEXT_TRANSPORT", "stdio")

# Host/puerto de escucha cuando TRANSPORT == 'streamable-http'. En contenedor
# se escucha en 0.0.0.0; el puerto se publica a 127.0.0.1 en el host.
HTTP_HOST = os.getenv("REPO_CONTEXT_HTTP_HOST", "127.0.0.1")
HTTP_PORT = int(os.getenv("REPO_CONTEXT_HTTP_PORT", "8848"))

# Ruta del endpoint streamable-http (debe coincidir con la de FastMCP: /mcp).
HTTP_PATH = os.getenv("REPO_CONTEXT_HTTP_PATH", "/mcp")

# URL completa que usa el shim stdio para alcanzar el servicio permanente.
HTTP_URL = os.getenv(
    "REPO_CONTEXT_HTTP_URL",
    f"http://127.0.0.1:{HTTP_PORT}{HTTP_PATH}",
)

# --------------------------------------------------------------------------- #
# Almacén (Valkey/Redis)
# --------------------------------------------------------------------------- #
# Prefijo de todas las claves del índice en Valkey. Cambiarlo invalida el
# índice existente (obliga a reindexar), por eso se versiona aparte del nombre.
KEY_PREFIX = os.getenv("REPO_CONTEXT_PREFIX", "repoctx:v1")

VALKEY_URL = os.getenv("VALKEY_URL")

# --------------------------------------------------------------------------- #
# Seguridad del servicio HTTP
# --------------------------------------------------------------------------- #
# Token Bearer compartido entre el servicio permanente y el shim. Es OBLIGATORIO
# cuando TRANSPORT == 'streamable-http' (el servidor se niega a arrancar sin él).
AUTH_TOKEN = os.getenv("REPO_CONTEXT_AUTH_TOKEN") or None

# Hosts aceptados en la cabecera Host (protección contra DNS rebinding).
ALLOWED_HOSTS = [
    h.strip() for h in os.getenv(
        "REPO_CONTEXT_ALLOWED_HOSTS", "127.0.0.1:*,localhost:*"
    ).split(",") if h.strip()
]

# --------------------------------------------------------------------------- #
# Rendimiento del servicio permanente
# --------------------------------------------------------------------------- #
# Precarga los modelos de búsqueda al arrancar y los refresca en segundo plano
# cuando cambia la versión del índice (evita el cold-start en la consulta).
WARM_ON_START = os.getenv("REPO_CONTEXT_WARM_ON_START", "true").lower() in ("1", "true", "yes")
WARM_INTERVAL_SECONDS = int(os.getenv("REPO_CONTEXT_WARM_INTERVAL", "30"))
# Fase 10: descarga los modelos sin consultar en N minutos (unos 570 MB los 19 proyectos;
# recargar uno del blob en Valkey tarda < 1,5 s). 0 = no descargar nunca.
MODEL_IDLE_MINUTES = int(os.getenv("REPO_CONTEXT_MODEL_IDLE_MINUTES", "120"))

# --------------------------------------------------------------------------- #
# Resolución del repositorio / raíz de descubrimiento
# --------------------------------------------------------------------------- #
# Ruta del workspace activo que inyecta el cliente MCP (".": cwd del server).
# Se admite el alias histórico FVP_REPO_ROOT por compatibilidad.
def workspace_root() -> Path:
    raw = os.getenv("REPO_CONTEXT_ROOT") or os.getenv("FVP_REPO_ROOT", ".")
    return Path(raw).resolve()


# Raíz central donde viven y se descubren los repositorios.
REPOSITORY_ROOT = Path(
    os.getenv("REPO_CONTEXT_REPOSITORY_ROOT")
    or os.getenv("AI_CONTEXT_REPOSITORY_ROOT", r"C:\REPOSITORIOS")
)

# Archivo de registro de proyectos.
PROJECTS_FILE = Path(
    os.getenv("REPO_CONTEXT_PROJECTS_FILE")
    or os.getenv(
        "AI_CONTEXT_PROJECTS_FILE",
        str(Path(__file__).resolve().parents[1] / "projects.json"),
    )
)
