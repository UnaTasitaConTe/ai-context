"""Índice del repositorio en Valkey (Fase 10: sale de core.py).

Claves bajo `<PREFIX>:<repo_id>:`:
  files            set de path_hash indexados
  file:<ph>        hash: path, sha256, sig (tamaño:mtime), indexed_at, chunks (ids JSON)
  chunk:<id>       JSON del chunk
  schema           INDEX_SCHEMA con el que se indexó
  index_version    contador que sube solo si hubo cambios (invalida el modelo BM25)
  lock             lock de indexación por repo

El indexado es incremental (firma barata tamaño+mtime y luego sha256) y redacta secretos
(`safe_text`) antes de persistir.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from .chunking import make_chunks
from .paths import eligible, iter_files, path_hash, repo_id, root_path, store

MAX_BYTES = 500_000
# Versión del esquema de índice. Si cambia la forma de chunkear o los metadatos
# que se persisten, subir este número fuerza una reindexación automática de los
# archivos aunque su sha256 no haya cambiado.
#   v2 -> v3: chunker por símbolo para GraphQL y redacción de secretos ampliada.
#   v3 -> v4: soporte políglota (TS/JS/Python/...) + chunker por símbolo
#             TS/JS/Python y exclusión de lockfiles/minificados.
#   v4 -> v5: chunker de Markdown por encabezado y redacción de secretos
#             ampliada (claves PEM, JWT, AWS) con menos falsos positivos.
INDEX_SCHEMA = "5"
_LOCK_TTL = 600  # segundos; se libera solo al terminar o al expirar.


class IndexLockedError(RuntimeError):
    """El índice del repo ya está siendo actualizado por otro proceso."""


class RootUnavailableError(RuntimeError):
    """La raíz del repo no es accesible desde este proceso (p. ej. el servicio
    en Docker, que no monta los repositorios). Indexar ahí vería 0 archivos y
    borraría el índice entero."""


# --------------------------------------------------------------------------- #
# Redacción de secretos
# --------------------------------------------------------------------------- #
_SECRET_PATTERNS = [
    # Bloques de clave privada PEM completos.
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----", "[REDACTED PRIVATE KEY]"),
    # JWT (tres segmentos base64url) y access key id de AWS.
    (r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", "[REDACTED JWT]"),
    (r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", "[REDACTED AWS KEY]"),
    # Claves genéricas: password, client_secret, api_key, access_token, secret, token...
    # El valor sin comillas no se redacta si es una llamada (`GetToken()`),
    # para no destruir código legítimo (falso positivo).
    (r"(?i)(password|passwd|pwd|client[_-]?secret|secret|api[_-]?key|access[_-]?token|auth[_-]?token|token)(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|(?![\w.]*\()[^\s,;]+)", r"\1\2[REDACTED]"),
    # Cadenas de conexión completas.
    (r"(?i)(connectionstring\s*=\s*)[^;\r\n]+", r"\1[REDACTED]"),
    # Azure Storage / Service Bus: AccountKey=..., SharedAccessKey=...
    (r"(?i)(AccountKey|SharedAccessKey|SharedAccessSignature)(\s*=\s*)([^;\s\"']+)", r"\1\2[REDACTED]"),
    # Tokens Bearer en encabezados.
    (r"(?i)(Bearer\s+)[A-Za-z0-9\-\._~\+/]+=*", r"\1[REDACTED]"),
    # Variables de entorno AZURE_*/*_SECRET/*_KEY con valor asignado.
    (r"(?i)((?:AZURE_[A-Z0-9_]*|[A-Z0-9_]*(?:SECRET|APIKEY|PASSWORD))\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|(?![\w.]*\()[^\s,;]+)", r"\1[REDACTED]"),
]


def safe_text(text):
    """Redacta secretos comunes antes de persistir el chunk en Valkey.

    Cubre credenciales genéricas (password/secret/api-key/token), cadenas de
    conexión, y patrones típicos de .NET/Azure (AccountKey, SharedAccessKey,
    tokens Bearer y variables AZURE_*). No pretende ser exhaustivo: es una
    malla de seguridad para evitar que un secreto incrustado en un archivo
    indexable (.config/.xml/.ps1/.yml) termine en el índice en claro.
    """
    for pattern, replacement in _SECRET_PATTERNS:
        text = re.sub(pattern, replacement, text)
    return text


# --------------------------------------------------------------------------- #
# Lock de indexación por repositorio. Evita que dos procesos (p. ej. un hook de
# guardado y un index-all manual) escriban el índice del mismo repo a la vez.
# --------------------------------------------------------------------------- #
def _acquire_lock(client, base):
    token = hashlib.sha256(os.urandom(16)).hexdigest()[:16]
    if client.set(base + "lock", token, nx=True, ex=_LOCK_TTL):
        return token
    return None


def _release_lock(client, base, token):
    # Libera solo si el token sigue siendo el nuestro (evita soltar un lock ajeno).
    lua = (
        "if redis.call('get', KEYS[1]) == ARGV[1] "
        "then return redis.call('del', KEYS[1]) else return 0 end"
    )
    try:
        client.eval(lua, 1, base + "lock", token)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Indexado
# --------------------------------------------------------------------------- #
def index(root=".", full=False):
    root = root_path(root)
    if not root.is_dir():
        raise RootUnavailableError(
            f"La raíz {root} no es accesible desde este proceso; no se indexa "
            "(el índice existente se conserva). Indexe desde el host con el CLI o el hook."
        )
    client, base = store(root)
    token = _acquire_lock(client, base)
    if token is None:
        raise IndexLockedError(
            f"El índice de {root} ya está siendo actualizado por otro proceso."
        )
    try:
        return _index_locked(client, base, root, full)
    finally:
        _release_lock(client, base, token)


def _load_file_metas(client, base):
    """Metadatos de todos los archivos en un solo pipeline (no un HGETALL por archivo)."""
    known_phs = list(client.smembers(base + "files"))
    old_meta: dict[str, dict] = {}
    if known_phs:
        pipe = client.pipeline(transaction=False)
        for ph in known_phs:
            pipe.hgetall(base + "file:" + ph)
        for ph, meta in zip(known_phs, pipe.execute()):
            old_meta[ph] = meta
    return known_phs, old_meta


def _write_file(client, base, ph, relative, digest, sig, chunks, old):
    old_ids = json.loads(old.get("chunks", "[]")) if old else []
    pipe = client.pipeline()
    for chunk_id in old_ids:
        pipe.delete(base + "chunk:" + chunk_id)
    for chunk in chunks:
        pipe.set(base + "chunk:" + chunk["id"], json.dumps(chunk, ensure_ascii=False))
    pipe.hset(base + "file:" + ph, mapping={
        "path": relative,
        "sha256": digest,
        "sig": sig,
        "indexed_at": datetime.now(timezone.utc).isoformat(),
        "chunks": json.dumps([c["id"] for c in chunks]),
    })
    pipe.sadd(base + "files", ph)
    pipe.execute()


def _remove_file(client, base, ph, meta):
    pipe = client.pipeline()
    for chunk_id in json.loads(meta.get("chunks", "[]")):
        pipe.delete(base + "chunk:" + chunk_id)
    pipe.delete(base + "file:" + ph)
    pipe.srem(base + "files", ph)
    pipe.execute()


def _index_locked(client, base, root, full):
    schema_key = base + "schema"
    # Si cambió el esquema de chunking/metadatos, forzar reindexado completo.
    if client.get(schema_key) != INDEX_SCHEMA:
        full = True
    known_phs, old_meta = _load_file_metas(client, base)

    seen, indexed, unchanged, skipped = set(), 0, 0, 0
    total_chunks = 0
    for path in iter_files(root):
        if not eligible(path, root):
            continue
        try:
            st = path.stat()
            if st.st_size > MAX_BYTES:
                skipped += 1
                continue
            relative = path.relative_to(root).as_posix()
            ph = path_hash(relative)
            seen.add(ph)
            old = old_meta.get(ph)
            # Firma barata (tamaño + mtime): si coincide con la almacenada no
            # se lee ni se hashea el archivo.
            sig = f"{st.st_size}:{st.st_mtime_ns}"
            if not full and old and old.get("sha256") and old.get("sig") == sig:
                unchanged += 1
                total_chunks += _count_chunks(old)
                continue
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if not full and old and old.get("sha256") == digest:
                unchanged += 1
                total_chunks += _count_chunks(old)
                client.hset(base + "file:" + ph, "sig", sig)  # actualiza la firma
                continue
            chunks = make_chunks(relative, safe_text(raw.decode("utf-8-sig", errors="replace")))
            _write_file(client, base, ph, relative, digest, sig, chunks, old)
            indexed += 1
            total_chunks += len(chunks)
        except OSError:
            skipped += 1

    # Salvaguarda: si el recorrido no vio nada pero el índice tenía archivos, es
    # casi seguro un problema de acceso (unidad desmontada, permisos), no un
    # repo vaciado. No se borra el índice.
    if not seen and len(known_phs) > 0:
        raise RootUnavailableError(
            f"El recorrido de {root} no encontró archivos elegibles pero el índice "
            f"tiene {len(known_phs)}; no se elimina nada. Use `clear` si es intencional."
        )
    removed = 0
    for ph in known_phs:
        if ph not in seen:
            _remove_file(client, base, ph, old_meta.get(ph, {}))
            removed += 1

    client.set(schema_key, INDEX_SCHEMA)
    # Marca de versión del índice: solo se incrementa si hubo cambios reales.
    # Incrementarla sin cambios invalidaría la caché del modelo y el blob
    # persistido, forzando un cold-start innecesario en la siguiente búsqueda.
    if indexed or removed:
        client.incr(base + "index_version")
    # Conteos derivados del propio recorrido: evita llamar a stats(), que hacía
    # un HGETALL secuencial por archivo (~13 s en 5.000 archivos).
    return {"root": str(root), "repo_id": repo_id(root), "schema": INDEX_SCHEMA,
            "indexed": indexed, "unchanged": unchanged, "removed": removed,
            "skipped": skipped, "files": len(seen), "chunks": total_chunks}


def _count_chunks(meta):
    try:
        return len(json.loads(meta.get("chunks", "[]")))
    except (ValueError, TypeError):
        return 0


# --------------------------------------------------------------------------- #
# Lectura y mantenimiento
# --------------------------------------------------------------------------- #
def stats(root="."):
    client, base = store(root)
    files = list(client.smembers(base + "files"))
    chunks, extensions = 0, {}
    if files:
        pipe = client.pipeline(transaction=False)
        for ph in files:
            pipe.hgetall(base + "file:" + ph)
        for meta in pipe.execute():
            chunks += _count_chunks(meta)
            ext = Path(meta.get("path", "")).suffix.lower() or "[none]"
            extensions[ext] = extensions.get(ext, 0) + 1
    return {"files": len(files), "chunks": chunks, "extensions": extensions,
            "schema": client.get(base + "schema")}


def all_chunks(root="."):
    """Carga todos los chunks del índice en 2 round-trips a Valkey: los HGETALL
    en un pipeline y los chunks con MGET por lotes."""
    client, base = store(root)
    phs = list(client.smembers(base + "files"))
    if not phs:
        return []
    pipe = client.pipeline(transaction=False)
    for ph in phs:
        pipe.hgetall(base + "file:" + ph)
    metas = pipe.execute()
    chunk_keys = [
        base + "chunk:" + chunk_id
        for meta in metas
        for chunk_id in json.loads(meta.get("chunks", "[]"))
    ]
    if not chunk_keys:
        return []
    result = []
    # MGET en lotes para no construir una respuesta gigante de una sola vez.
    batch = 5000
    for start in range(0, len(chunk_keys), batch):
        for raw in client.mget(chunk_keys[start:start + batch]):
            if raw:
                result.append(json.loads(raw))
    return result


def has_index(root):
    client, base = store(root)
    return client.scard(base + "files") > 0


def clear(root="."):
    client, base = store(root)
    cursor = 0
    while True:
        cursor, keys = client.scan(cursor=cursor, match=base + "*", count=500)
        if keys:
            client.delete(*keys)
        if cursor == 0:
            break
    # Invalidar la caché de búsqueda tras limpiar el índice.
    client.incr(base + "index_version")
    return {"cleared": True, "repo_id": repo_id(root)}
