"""Modelo de embeddings local (fastembed/ONNX): carga perezosa y descarga por inactividad."""
from __future__ import annotations

import logging
import threading
import time

from . import config

log = logging.getLogger("pg_cache_mcp.embeddings")

_model = None
_model_used = 0.0
_model_lock = threading.Lock()


class SemanticUnavailable(RuntimeError):
    """Falta fastembed o valkey-search."""


def model():
    """Carga perezosa del modelo de embeddings local (se descarga tras un tiempo sin uso)."""
    global _model, _model_used
    m = _model
    if m is None:
        with _model_lock:
            if _model is None:
                try:
                    from fastembed import TextEmbedding
                except ImportError as exc:
                    raise SemanticUnavailable(
                        "fastembed no está instalado (uv sync --extra semantic).") from exc
                t0 = time.perf_counter()
                _model = TextEmbedding(config.EMBED_MODEL, cache_dir=config.EMBED_CACHE,
                                       threads=config.EMBED_THREADS or None)
                log.info("Modelo %s cargado en %.1fs", config.EMBED_MODEL, time.perf_counter() - t0)
            m = _model
    _model_used = time.monotonic()
    return m


def _release_memory() -> None:
    """Devuelve al sistema la memoria liberada (glibc no lo hace solo con objetos grandes)."""
    import ctypes
    import gc
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except OSError:  # fuera de Linux/glibc (p. ej. el host Windows)
        pass


def unload_idle(max_idle_s: float, now: float | None = None) -> bool:
    """Descarga el modelo si lleva más de `max_idle_s` sin usarse. Una llamada en curso
    conserva su referencia; la siguiente lo recarga."""
    global _model
    now = time.monotonic() if now is None else now
    with _model_lock:
        if _model is None or now - _model_used < max_idle_s:
            return False
        _model = None
    _release_memory()
    log.info("Modelo %s descargado tras %.0f min sin uso", config.EMBED_MODEL, max_idle_s / 60)
    return True


def idle_unloader(stop: threading.Event | None = None) -> None:
    """Hilo del servicio permanente: revisa cada minuto si el modelo está ocioso."""
    stop = stop or threading.Event()
    while not stop.wait(60):
        try:
            unload_idle(config.EMBED_IDLE_MINUTES * 60)
        except Exception:  # noqa: BLE001
            log.exception("idle_unloader")


def embed(texts: list[str]) -> list[bytes]:
    import numpy as np
    vecs = list(model().embed(texts, batch_size=32))
    return [np.asarray(v, dtype=np.float32).tobytes() for v in vecs]


def warm() -> None:
    """Precarga el modelo (hilo de arranque del servicio permanente)."""
    try:
        model()
        embed(["calentamiento"])
    except Exception:
        log.exception("No se pudo precargar el modelo de embeddings")
