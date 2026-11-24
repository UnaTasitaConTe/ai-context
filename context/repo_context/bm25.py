"""Modelo de búsqueda BM25 por repositorio y su caché (Fase 10: sale de core.py).

El modelo se precomputa una vez por versión de índice, para que una búsqueda no vuelva a
recorrer todo el corpus:

  {"version": str, "chunks": [chunk], "tf": [{tok: freq}], "doc_len": [int],
   "df": {tok: n_docs}, "postings": {tok: [doc_idx]}, "avg_len": float, "n_docs": int}

Jerarquía de cachés (`load_model`): memoria del proceso -> blob comprimido en Valkey ->
reconstrucción desde los chunks. Cada nivel se invalida al cambiar `index_version`.
"""
from __future__ import annotations

import json
import threading
import time
import zlib

from redis import Redis

from . import config
from .indexer import all_chunks
from .paths import repo_id, store
from .tokens import tokenize

# Caché en memoria del modelo por repo_id (el servicio es de larga duración) y último uso
# (Fase 10: los modelos sin consultar se descargan; recargarlos del blob tarda < 1,5 s).
_CORPUS_CACHE: dict[str, dict] = {}
_LAST_USED: dict[str, float] = {}
# Si cambia la forma del modelo serializado, subir este sufijo invalida los blobs viejos.
_MODEL_BLOB_VERSION = "m2"
_MODEL_LOCKS: dict[str, threading.Lock] = {}
_MODEL_LOCKS_GUARD = threading.Lock()


def index_version(client, base):
    """Versión actual del índice (string). 0 si nunca se ha indexado."""
    return client.get(base + "index_version") or "0"


def build_model(chunks):
    """Construye el modelo BM25 precomputado a partir de los chunks.

    Tokeniza cada documento una sola vez y deriva term-frequencies, longitudes,
    document-frequencies globales y un índice invertido (postings). El IDF se
    calcula sobre el corpus completo —no sobre el subconjunto filtrado de cada
    búsqueda—, que es lo correcto para BM25 y además permite cachearlo.

    No se conservan los tokens crudos por documento: `search` solo necesita
    tf/doc_len/df/postings y `outline` solo los metadatos de `chunks`.
    """
    tf_list, doc_len = [], []
    df: dict[str, int] = {}
    postings: dict[str, list[int]] = {}
    total_len = 0

    for idx, c in enumerate(chunks):
        toks = tokenize(c["path"] + "\n" + c["text"])
        doc_len.append(len(toks))
        total_len += len(toks)
        tf: dict[str, int] = {}
        for t in toks:
            tf[t] = tf.get(t, 0) + 1
        tf_list.append(tf)
        for t in tf:  # un incremento de df/postings por término único del doc
            df[t] = df.get(t, 0) + 1
            postings.setdefault(t, []).append(idx)

    n_docs = len(chunks)
    avg_len = max(1.0, total_len / n_docs) if n_docs else 1.0
    return {
        "chunks": chunks, "tf": tf_list, "doc_len": doc_len,
        "df": df, "postings": postings, "avg_len": avg_len, "n_docs": n_docs,
    }


# --------------------------------------------------------------------------- #
# Blob persistido en Valkey
# --------------------------------------------------------------------------- #
def _model_blob_key(base, version):
    return f"{base}model:{_MODEL_BLOB_VERSION}:{version}"


def _serialize_model(model):
    payload = {
        "chunks": model["chunks"], "tf": model["tf"], "doc_len": model["doc_len"],
        "df": model["df"], "postings": model["postings"],
        "avg_len": model["avg_len"], "n_docs": model["n_docs"],
    }
    return zlib.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"), 6)


def _deserialize_model(blob):
    return json.loads(zlib.decompress(blob).decode("utf-8"))


def _persist_model(client, base, version, model):
    """Guarda el modelo serializado en Valkey para evitar reconstruirlo en el
    arranque del server. Se escribe como bytes crudos (clave aparte), por lo
    que requiere un cliente sin decode_responses; si falla, se ignora: el
    modelo seguirá reconstruyéndose en memoria."""
    try:
        raw_client = Redis.from_url(config.VALKEY_URL, decode_responses=False)
        key = _model_blob_key(base, version)
        raw_client.set(key, _serialize_model(model), ex=7 * 24 * 3600)
        # Elimina los blobs de versiones anteriores del mismo repo (cada uno
        # pesa ~10 MB en el backend y de otro modo viven 7 días).
        keep = key.encode() if isinstance(key, str) else key
        stale = [k for k in raw_client.scan_iter(match=(base + "model:*").encode(), count=200)
                 if k != keep]
        if stale:
            raw_client.delete(*stale)
    except Exception:
        pass


def _load_persisted_model(base, version):
    try:
        raw_client = Redis.from_url(config.VALKEY_URL, decode_responses=False)
        blob = raw_client.get(_model_blob_key(base, version))
        if blob:
            return _deserialize_model(blob)
    except Exception:
        pass
    return None


# --------------------------------------------------------------------------- #
# Caché en memoria
# --------------------------------------------------------------------------- #
def _rid_lock(rid):
    with _MODEL_LOCKS_GUARD:
        lock = _MODEL_LOCKS.get(rid)
        if lock is None:
            lock = _MODEL_LOCKS[rid] = threading.Lock()
        return lock


def load_model(root):
    """Modelo BM25 del repo: memoria -> blob en Valkey -> reconstrucción (y persistencia)."""
    client, base = store(root)
    rid = repo_id(root)
    version = index_version(client, base)
    _LAST_USED[rid] = time.monotonic()

    cached = _CORPUS_CACHE.get(rid)
    if cached and cached["version"] == version:
        return cached

    # Un solo hilo reconstruye por repo; los demás esperan y reutilizan.
    with _rid_lock(rid):
        cached = _CORPUS_CACHE.get(rid)
        if cached and cached["version"] == version:
            return cached

        persisted = _load_persisted_model(base, version)
        if persisted is not None:
            persisted["version"] = version
            _CORPUS_CACHE[rid] = persisted
            return persisted

        model = build_model(all_chunks(root))
        model["version"] = version
        _CORPUS_CACHE[rid] = model
        _persist_model(client, base, version, model)
        return model


def warm(root):
    """Carga (o refresca si cambió la versión) el modelo de búsqueda del repo.

    Pensado para el servicio permanente: se invoca al arrancar y de forma
    periódica para que la primera consulta tras un reindexado no pague la
    reconstrucción del modelo (~11 s en el backend MFFVP)."""
    t0 = time.perf_counter()
    model = load_model(root)
    return {"repo_id": repo_id(root), "version": model["version"],
            "chunks": model["n_docs"],
            "seconds": round(time.perf_counter() - t0, 2)}


def loaded_repo_ids():
    return list(_CORPUS_CACHE.keys())


def clear_cache():
    _CORPUS_CACHE.clear()


def _release_memory():
    """Devuelve al sistema la memoria liberada (glibc retiene los arenas si no se pide)."""
    import ctypes
    import gc
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except OSError:  # fuera de Linux/glibc (p. ej. el host Windows)
        pass


def evict_idle(max_idle_s, now=None):
    """Descarga los modelos sin consultar en `max_idle_s` segundos; devuelve sus repo_id.
    Una búsqueda en curso conserva su referencia; la siguiente recarga el modelo."""
    now = time.monotonic() if now is None else now
    gone = []
    for rid in list(_CORPUS_CACHE):
        with _rid_lock(rid):
            if now - _LAST_USED.get(rid, 0.0) >= max_idle_s and _CORPUS_CACHE.pop(rid, None) is not None:
                gone.append(rid)
    if gone:
        _release_memory()
    return gone


def index_is_stale(root):
    """True si el modelo en memoria no corresponde a la versión actual."""
    client, base = store(root)
    cached = _CORPUS_CACHE.get(repo_id(root))
    return cached is None or cached["version"] != index_version(client, base)
