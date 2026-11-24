"""Hilos de fondo del servicio permanente (solo modo streamable-http)."""
from __future__ import annotations

import os
import threading
from pathlib import Path

from .. import config, registry
from ..bm25 import evict_idle, index_is_stale, loaded_repo_ids, warm
from ..indexer import has_index
from ..paths import repo_id
from . import engines
from .common import log

LEDGER_SWEEP_SECONDS = 30
INVALIDATION_SWEEP_SECONDS = 30
GRAPH_PRUNE_SECONDS = 6 * 3600
GRAPH_MAX_AGE_DAYS = int(os.getenv("REPO_CONTEXT_GRAPH_MAX_AGE_DAYS", "30"))


def ledger_sweeper(stop: threading.Event) -> None:
    """Expira leases vencidos: al arrancar (recuperación) y cada 30 s."""
    while not stop.is_set():
        try:
            ledger = engines.ledger()
            if ledger is not None:
                n = ledger.expire()
                if n:
                    log.info("ledger: %s leases vencidos", n)
        except Exception:
            log.exception("ledger sweeper")
        stop.wait(LEDGER_SWEEP_SECONDS)


def invalidation_sweeper(stop: threading.Event) -> None:
    """Reevalúa la frescura cuando cambia el index_version de un proyecto (cada 30 s)."""
    while not stop.is_set():
        try:
            inv = engines.invalidation()
            if inv is not None:
                out = inv.sweep()
                if out["changes"]:
                    log.info("invalidation: %s", out)
        except Exception:
            log.exception("invalidation sweeper")
        stop.wait(INVALIDATION_SWEEP_SECONDS)


def graph_pruner(stop: threading.Event) -> None:
    """Borra los grafos de proyectos deshabilitados, fuera del registro o sin consultar en
    REPO_CONTEXT_GRAPH_MAX_AGE_DAYS días (por defecto 30), al arrancar y cada 6 horas."""
    while not stop.is_set():
        try:
            g = engines.graph()
            if g is not None:
                keep = {p["id"] for p in registry.list_projects() if p.get("enabled", True)}
                removed = g.prune(keep, GRAPH_MAX_AGE_DAYS)
                if removed:
                    log.info("graph: grafos eliminados %s", removed)
        except Exception:
            log.exception("graph pruner")
        stop.wait(GRAPH_PRUNE_SECONDS)


def warm_worker(stop: threading.Event) -> None:
    """Carga los modelos BM25 al arrancar, refresca los cargados cuando cambia el índice y
    descarga los que no se consultan en REPO_CONTEXT_MODEL_IDLE_MINUTES (Fase 10)."""
    first = True
    while not stop.is_set():
        if not first and config.MODEL_IDLE_MINUTES > 0:
            try:
                gone = evict_idle(config.MODEL_IDLE_MINUTES * 60)
                if gone:
                    log.info("bm25: %s modelos descargados por inactividad", len(gone))
            except Exception:
                log.exception("bm25 evict")
        try:
            for project in registry.list_projects():
                if stop.is_set():
                    return
                if not project.get("enabled", True):
                    continue
                root = Path(project["root"])
                try:
                    if first:
                        if has_index(root):
                            info = warm(root)
                            log.info("warm %s: %s", project["id"], info)
                    elif repo_id(root) in loaded_repo_ids() and index_is_stale(root):
                        info = warm(root)
                        log.info("refresh %s: %s", project["id"], info)
                except Exception:
                    log.exception("warm falló para %s", project.get("id"))
        except Exception:
            log.exception("warm worker")
        first = False
        stop.wait(config.WARM_INTERVAL_SECONDS)


def start(target, name: str) -> None:
    threading.Thread(target=target, args=(threading.Event(),), name=name, daemon=True).start()
