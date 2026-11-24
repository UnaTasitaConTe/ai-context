"""Piezas comunes de las tools: límites, validación, proyecto activo y métricas."""
from __future__ import annotations

import functools
import json
import logging
import time
from pathlib import Path

from .. import config, metrics, registry

log = logging.getLogger("repo_context.server")

# Workspace por defecto (modo stdio clásico): se inyecta vía REPO_CONTEXT_ROOT
# (".": el cwd del servidor es la raíz del workspace). En modo HTTP permanente
# el workspace llega por llamada (parámetro `workspace`), porque un mismo
# servidor sirve a varios repos. Se admite el alias histórico FVP_REPO_ROOT.
DEFAULT_WORKSPACE = config.workspace_root()

# Límites de entrada (defensa en profundidad frente a argumentos abusivos).
MAX_QUERY_CHARS = 500
MAX_ARG_CHARS = 300
MAX_RESULTS = 20
MAX_RESPONSE_CHARS = 30_000


def clamp(value, lo, hi):
    try:
        return max(lo, min(int(value), hi))
    except (TypeError, ValueError):
        return lo


def bad_arg(message):
    return {"status": "invalid_argument", "message": message}


def check_str(name, value, limit=MAX_ARG_CHARS):
    """Devuelve un mensaje de error si `value` es una cadena demasiado larga."""
    if value is not None and (not isinstance(value, str) or len(value) > limit):
        return f"'{name}' debe ser texto de hasta {limit} caracteres."
    return None


def instrumented(tool_name):
    """Mide latencia y tamaño de respuesta, y convierte excepciones internas en
    una respuesta de error genérica (sin filtrar trazas ni rutas internas)."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            t0 = time.perf_counter()
            ok, result = True, None
            try:
                result = fn(*args, **kwargs)
                ok = not (isinstance(result, dict) and result.get("status") == "error")
            except Exception:
                log.exception("Fallo en %s", tool_name)
                ok = False
                result = {"status": "error",
                          "message": "Error interno del servicio de contexto. "
                                     "Revise los logs del servidor."}
            ms = (time.perf_counter() - t0) * 1000
            try:
                chars = len(json.dumps(result, ensure_ascii=False, default=str))
            except Exception:
                chars = 0
            project = result.get("project") if isinstance(result, dict) else None
            metrics.record(tool_name, ms, chars, ok, project if isinstance(project, str) else None)
            return result
        return wrapper
    return deco


def active_project(workspace: str | None = None):
    """Resuelve el proyecto del workspace indicado contra el registro central.

    `workspace` permite que un servidor HTTP permanente atienda cualquier repo
    (lo envía el cliente/shim en cada llamada). Si no se pasa, se usa el
    workspace por defecto del proceso (modo stdio).

    Devuelve (root, info). Nunca recurre a un 'último proyecto' global: si el
    workspace no está dentro de la raíz o no está registrado, no se usa memoria.
    """
    ws = registry.normalize(workspace) if workspace else DEFAULT_WORKSPACE
    if not registry.is_within_root(ws):
        return None, {
            "status": "out_of_scope",
            "message": (
                f"El workspace {ws} está fuera de la raíz configurada "
                f"{registry.normalize(registry.REPOSITORY_ROOT)}."
            ),
        }
    project = registry.find_for_workspace(ws)
    if not project:
        return None, {
            "status": "unregistered",
            "message": (
                f"El workspace {ws} está dentro de la raíz pero no está "
                "registrado en projects.json. Regístrelo con register-project.ps1."
            ),
        }
    if not project.get("enabled", True):
        return None, {"status": "disabled",
                      "message": f"El proyecto {project['id']} está deshabilitado."}
    return Path(project["root"]), {"status": "active", "project": project}


def resolve(workspace, checks):
    """Valida `checks` [(nombre, valor, límite)] en orden y resuelve el proyecto.

    Devuelve (root, project_id, None) o (None, None, respuesta de error)."""
    for name, value, limit in checks:
        err = check_str(name, value, limit)
        if err:
            return None, None, bad_arg(err)
    root, info = active_project(workspace)
    if root is None:
        return None, None, info
    return root, info["project"]["id"], None


def unavailable(project, what):
    return {"project": project, "status": "unavailable",
            "message": f"{what} solo está disponible en el servicio permanente."}
