"""Índice semántico del ESQUEMA de cada base (valkey-search + embeddings locales).

Responde "¿en qué tabla está X?" sin recorrer information_schema a mano.
Solo se indexa METADATA (esquema, tabla, columnas, tipos, PK/FK, comentarios);
nunca se leen ni se copian filas de datos.

Claves en Valkey (todas bajo el prefijo del ACL, ~pgmcp:v1:*):
  <p>:schema:<alias>:<esquema>.<tabla>:<n>   HASH  fragmento vectorizado (emb, table, schema)
  <p>:schemadoc:<alias>:<esquema>.<tabla>    JSON  ficha de la tabla (columnas, tipos, PK, FK)
  <p>:schemameta:<alias>                      JSON  estado del índice (fecha, modelo, conteos)
  <p>:idx:schema:<alias>                      índice FT (FLAT, COSINE)

Las tablas se vectorizan en varios fragmentos: uno solo con el nombre y otros
con bloques de EMBED_COLUMNS_PER_CHUNK columnas. La búsqueda toma la mejor
similitud por tabla y la combina con coincidencias léxicas en nombres de tabla
y de columna (el modelo es pequeño; los nombres son la señal más fiable).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import unicodedata
from typing import Any

import redis

from . import config, core

log = logging.getLogger("pg_cache_mcp.semantic")

_model = None
_model_used = 0.0
_model_lock = threading.Lock()
_index_lock = threading.Lock()
_bin: redis.Redis | None = None

_SAFE_ALIAS = re.compile(r"^[a-z0-9_]+$")
_TAG_ESCAPE = re.compile(r"([^A-Za-z0-9_])")

# Metadatos del catálogo: solo estructura, sin datos. Se excluyen los esquemas de sistema.
_COLUMNS_SQL = """
SELECT n.nspname AS esquema, c.relname AS tabla, c.relkind AS tipo,
       obj_description(c.oid, 'pg_class') AS comentario_tabla,
       GREATEST(c.reltuples, 0)::bigint AS filas_aprox,
       a.attname AS columna, format_type(a.atttypid, a.atttypmod) AS tipo_dato,
       NOT a.attnotnull AS nullable, col_description(c.oid, a.attnum) AS comentario_columna
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE c.relkind IN ('r', 'p', 'v', 'm')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\\_%'
  AND NOT c.relispartition
  -- Ruido: historial de migraciones de EF Core y objetos de extensiones (pg_stat_statements...).
  AND c.relname <> '__EFMigrationsHistory'
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                  AND d.objid = c.oid AND d.deptype = 'e')
ORDER BY n.nspname, c.relname, a.attnum
"""

_KEYS_SQL = """
SELECT n.nspname AS esquema, c.relname AS tabla, k.contype AS tipo,
       a.attname AS columna, fn.nspname AS ref_esquema, fc.relname AS ref_tabla,
       fa.attname AS ref_columna
FROM pg_constraint k
JOIN pg_class c ON c.oid = k.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
CROSS JOIN LATERAL unnest(k.conkey) WITH ORDINALITY AS u(attnum, ord)
JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = u.attnum
LEFT JOIN pg_class fc ON fc.oid = k.confrelid
LEFT JOIN pg_namespace fn ON fn.oid = fc.relnamespace
LEFT JOIN pg_attribute fa ON fa.attrelid = k.confrelid AND fa.attnum = k.confkey[u.ord]
WHERE k.contype IN ('p', 'f')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
ORDER BY n.nspname, c.relname, k.conname, u.ord
"""


class SemanticUnavailable(RuntimeError):
    """Falta fastembed o valkey-search."""


# --------------------------------------------------------------------------- #
# Infraestructura
# --------------------------------------------------------------------------- #
def _valkey_bin() -> redis.Redis:
    """Cliente binario (los vectores son bytes; el cliente de core decodifica texto)."""
    global _bin
    if _bin is None:
        if not config.VALKEY_URL:
            raise SemanticUnavailable("Valkey no configurado.")
        _bin = redis.Redis.from_url(config.VALKEY_URL, decode_responses=False,
                                    socket_connect_timeout=2, socket_timeout=30)
    return _bin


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


def _embed(texts: list[str]) -> list[bytes]:
    import numpy as np
    vecs = list(model().embed(texts, batch_size=32))
    return [np.asarray(v, dtype=np.float32).tobytes() for v in vecs]


def _keys(alias: str) -> dict[str, str]:
    if not _SAFE_ALIAS.match(alias):
        raise core.QueryRejected(f"Alias inválido: {alias!r}")
    p = config.KEY_PREFIX
    return {"index": f"{p}:idx:schema:{alias}", "chunk": f"{p}:schema:{alias}:",
            "doc": f"{p}:schemadoc:{alias}:", "meta": f"{p}:schemameta:{alias}"}


# --------------------------------------------------------------------------- #
# Texto que se vectoriza
# --------------------------------------------------------------------------- #
def _humanize(name: str) -> str:
    """'valoracion_portafolio' -> 'valoracion portafolio'; 'codNegocioSFC' -> 'cod negocio sfc'."""
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return re.sub(r"[_\W]+", " ", s).strip().lower()


def _fold(text: str) -> str:
    """Minúsculas sin tildes, para el refuerzo léxico."""
    nfkd = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _chunks(doc: dict[str, Any]) -> list[str]:
    """Fragmento 0: solo el nombre (y comentario), para que el nombre no se diluya
    entre decenas de columnas. Siguientes: nombre + bloque de columnas + relaciones."""
    head = f"tabla {_humanize(doc['schema'])} {_humanize(doc['table'])}"
    if doc.get("comment"):
        head += f". {doc['comment']}"
    refs = sorted({_humanize(f["ref_table"]) for f in doc["foreign_keys"]})
    tail = f". relacionada con: {', '.join(refs)}" if refs else ""
    cols = [_humanize(c["name"]) + (f" ({c['comment']})" if c.get("comment") else "")
            for c in doc["columns"]]
    n = max(1, config.EMBED_COLUMNS_PER_CHUNK)
    groups = [cols[i:i + n] for i in range(0, len(cols), n)]
    return [f"{_humanize(doc['table'])}. {head}"] + \
        [f"{head}. columnas: {', '.join(g)}{tail}" for g in groups]


# --------------------------------------------------------------------------- #
# Construcción del índice
# --------------------------------------------------------------------------- #
def _read_catalog(dsn: str) -> list[dict[str, Any]]:
    cols = core._query_postgres(dsn, _COLUMNS_SQL, None, 200_000)["rows"]
    keys = core._query_postgres(dsn, _KEYS_SQL, None, 200_000)["rows"]
    kinds = {"r": "tabla", "p": "tabla particionada", "v": "vista", "m": "vista materializada"}
    docs: dict[str, dict[str, Any]] = {}
    for r in cols:
        fq = f"{r['esquema']}.{r['tabla']}"
        d = docs.setdefault(fq, {
            "table": r["tabla"], "schema": r["esquema"], "fq": fq,
            "kind": kinds.get(r["tipo"], r["tipo"]), "comment": r["comentario_tabla"],
            "rows_estimate": r["filas_aprox"], "columns": [], "primary_key": [],
            "foreign_keys": []})
        d["columns"].append({"name": r["columna"], "type": r["tipo_dato"],
                             "nullable": r["nullable"],
                             **({"comment": r["comentario_columna"]} if r["comentario_columna"] else {})})
    for k in keys:
        d = docs.get(f"{k['esquema']}.{k['tabla']}")
        if not d:
            continue
        if k["tipo"] == "p":
            d["primary_key"].append(k["columna"])
        elif k["ref_tabla"]:
            d["foreign_keys"].append({"column": k["columna"],
                                      "ref_table": f"{k['ref_esquema']}.{k['ref_tabla']}",
                                      "ref_column": k["ref_columna"]})
    return list(docs.values())


def _drop(v: redis.Redis, keys: dict[str, str]) -> None:
    try:
        v.execute_command("FT.DROPINDEX", keys["index"])
    except redis.ResponseError:
        pass  # no existía
    for pattern in (keys["chunk"] + "*", keys["doc"] + "*"):
        batch = list(v.scan_iter(match=pattern, count=1000))
        for i in range(0, len(batch), 500):
            v.delete(*batch[i:i + 500])


def build_index(database: str | None = None) -> dict[str, Any]:
    """(Re)construye el índice del esquema de una base. Solo lee el catálogo."""
    alias, dsn = core.resolve_db(database)
    keys = _keys(alias)
    if not _index_lock.acquire(blocking=False):
        return {"status": "locked", "database": alias,
                "message": "Ya hay una indexación en curso; reintente en unos segundos."}
    try:
        t0 = time.perf_counter()
        docs = _read_catalog(dsn)
        texts, owners = [], []
        for d in docs:
            for i, t in enumerate(_chunks(d)):
                texts.append(t)
                owners.append((d, i))
        t1 = time.perf_counter()
        vectors = _embed(texts) if texts else []
        t2 = time.perf_counter()

        v = _valkey_bin()
        _drop(v, keys)
        v.execute_command(
            "FT.CREATE", keys["index"], "ON", "HASH", "PREFIX", "1", keys["chunk"],
            "SCHEMA", "emb", "VECTOR", "FLAT", "6", "TYPE", "FLOAT32",
            "DIM", str(config.EMBED_DIM), "DISTANCE_METRIC", "COSINE",
            "schema", "TAG")
        pipe = v.pipeline(transaction=False)
        for (d, i), vec in zip(owners, vectors):
            pipe.hset(f"{keys['chunk']}{d['fq']}:{i}",
                      mapping={"emb": vec, "table": d["fq"], "schema": d["schema"]})
        for d in docs:
            pipe.set(keys["doc"] + d["fq"], json.dumps(d, ensure_ascii=False, default=str))
        meta = {"indexed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "model": config.EMBED_MODEL,
                "tables": len(docs), "chunks": len(texts),
                "schemas": sorted({d["schema"] for d in docs})}
        pipe.set(keys["meta"], json.dumps(meta, ensure_ascii=False))
        pipe.execute()
        return {"status": "ok", "database": alias, **meta,
                "timing_ms": {"catalog": round((t1 - t0) * 1000),
                              "embeddings": round((t2 - t1) * 1000),
                              "valkey": round((time.perf_counter() - t2) * 1000)}}
    finally:
        _index_lock.release()


def index_info(database: str | None = None) -> dict[str, Any] | None:
    alias, _ = core.resolve_db(database)
    raw = _valkey_bin().get(_keys(alias)["meta"])
    return json.loads(raw) if raw else None


# --------------------------------------------------------------------------- #
# Búsqueda híbrida: similitud vectorial (valkey-search) + coincidencia léxica
# --------------------------------------------------------------------------- #
# Pesos del refuerzo léxico. El modelo es pequeño: los nombres de tabla y de
# columna son la señal más fiable, así que se suman a la similitud coseno.
_W_TABLE_NAME = 0.20
_W_SCHEMA_NAME = 0.05
_W_COLUMN_NAME = 0.10
# Máximo de fragmentos que se puntúan (el esquema completo cabe de sobra).
_MAX_KNN = 2000

# Fichas de tabla en memoria por alias, invalidadas cuando cambia `indexed_at`.
_docs_cache: dict[str, tuple[str, dict[str, dict[str, Any]]]] = {}


def _tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"\w+", _fold(text)) if len(w) >= 4]


def _match(words: list[str], names: set[str]) -> float:
    """Fracción de palabras de la pregunta presentes en `names` por raíz común:
    'retiros' casa con 'retiro', 'fideicomiso' con 'fideicomisos' y
    'auditoria' con 'audit' (el nombre, de >=4 letras, es prefijo de la palabra)."""
    if not words:
        return 0.0
    return sum(1 for w in words
               if any(n.startswith(w[:6]) or (len(n) >= 4 and w.startswith(n)) for n in names)
               ) / len(words)


def _load_docs(alias: str, keys: dict[str, str], meta: dict[str, Any]) -> dict[str, dict[str, Any]]:
    cached = _docs_cache.get(alias)
    if cached and cached[0] == meta["indexed_at"]:
        return cached[1]
    v = _valkey_bin()
    names = [k.decode() for k in v.scan_iter(match=keys["doc"] + "*", count=1000)]
    docs = {}
    for i in range(0, len(names), 500):
        for raw in v.mget(names[i:i + 500]):
            if raw:
                d = json.loads(raw)
                d["_name_tokens"] = set(_fold(_humanize(d["table"])).split())
                d["_schema_tokens"] = set(_fold(_humanize(d["schema"])).split())
                d["_col_tokens"] = {t for c in d["columns"] for t in _fold(_humanize(c["name"])).split()}
                docs[d["fq"]] = d
    _docs_cache[alias] = (meta["indexed_at"], docs)
    return docs


def find_tables(question: str, database: str | None = None, top_k: int = 5,
                schema: str | None = None) -> dict[str, Any]:
    if not isinstance(question, str) or not question.strip():
        raise core.QueryRejected("'question' no puede estar vacía.")
    if len(question) > 500:
        raise core.QueryRejected("'question' excede 500 caracteres.")
    alias, _ = core.resolve_db(database)
    keys = _keys(alias)
    top_k = max(1, min(int(top_k), 20))

    built = None
    meta = index_info(alias)
    if meta is None:  # primera vez: se construye solo
        built = build_index(alias)
        if built.get("status") != "ok":
            return built
        meta = index_info(alias)

    flt = "*"
    if schema:
        flt = "(@schema:{" + _TAG_ESCAPE.sub(r"\\\1", schema) + "})"
    k = min(int(meta.get("chunks") or _MAX_KNN), _MAX_KNN)
    t0 = time.perf_counter()
    qvec = _embed([question])[0]
    raw = _valkey_bin().execute_command(
        "FT.SEARCH", keys["index"], f"{flt}=>[KNN {k} @emb $vec AS dist]",
        "PARAMS", "2", "vec", qvec, "RETURN", "2", "table", "dist",
        "LIMIT", "0", str(k), "DIALECT", "2")
    best: dict[str, float] = {}
    for i in range(1, len(raw), 2):
        f = dict(zip(raw[i + 1][::2], raw[i + 1][1::2]))
        table = f[b"table"].decode()
        best[table] = max(best.get(table, -1.0), 1.0 - float(f[b"dist"]))

    docs = _load_docs(alias, keys, meta)
    words = _tokens(question)
    results = []
    for table, sim in best.items():
        doc = docs.get(table)
        if not doc:
            continue
        boost = (_W_TABLE_NAME * _match(words, doc["_name_tokens"])
                 + _W_SCHEMA_NAME * _match(words, doc["_schema_tokens"])
                 + _W_COLUMN_NAME * _match(words, doc["_col_tokens"]))
        results.append({
            "table": table,
            "score": round(sim + boost, 4),
            "similarity": round(sim, 4), "kind": doc["kind"],
            "rows_estimate": doc["rows_estimate"], "comment": doc.get("comment"),
            "primary_key": doc["primary_key"], "foreign_keys": doc["foreign_keys"],
            "columns": [f"{c['name']} {c['type']}{'' if c['nullable'] else ' NOT NULL'}"
                        for c in doc["columns"]],
        })
    results.sort(key=lambda r: r["score"], reverse=True)
    out = {"status": "ok", "database": alias, "indexed_at": meta["indexed_at"],
           "results": results[:top_k], "search_ms": round((time.perf_counter() - t0) * 1000)}
    if built:
        out["index_built"] = {k2: built[k2] for k2 in ("tables", "chunks", "timing_ms")}
    return out


def warm() -> None:
    """Precarga el modelo (hilo de arranque del servicio permanente)."""
    try:
        model()
        _embed(["calentamiento"])
    except Exception:
        log.exception("No se pudo precargar el modelo de embeddings")
