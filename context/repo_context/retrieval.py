"""Recuperación progresiva sobre el índice (Fase 10: sale de core.py).

Nivel 1 `outline` (esqueleto de símbolos), nivel 2 `search` (fragmentos por relevancia) y
nivel 3 `file_context` (fragmentos de un archivo concreto).

Ranking de `search`: BM25 con IDF del corpus del repo, más refuerzos por ruta, por nombre
de símbolo y por frase literal; los términos que añade el glosario pesan menos y los
archivos de prueba se penalizan salvo que la consulta los pida.
"""
from __future__ import annotations

import fnmatch
import json
import math

from . import bm25, glossary
from .paths import path_hash, store
from .tokens import STOPWORDS, TEST_PENALTY, TEST_QUERY_TERMS, term_in, tokenize, tokset

_BM25_K1 = 1.5
_BM25_B = 0.75
_EMPTY = {"matched": 0, "returned": 0, "approx_tokens": 0, "results": []}


def _fnmatch_path(path, pattern):
    return fnmatch.fnmatch(path.lower(), pattern.lower())


def _query_weights(query):
    """Términos de la consulta con su peso: 1.0 los escritos; glossary.WEIGHT los del glosario."""
    query_tokens = tokenize(query)
    query_terms = [t for t in query_tokens if t not in STOPWORDS] or query_tokens
    weights = {t: 1.0 for t in query_terms}
    for extra in glossary.expand(query_terms):
        for part in tokenize(extra):
            weights.setdefault(part, glossary.WEIGHT)
    return weights, bool(TEST_QUERY_TERMS & set(query_tokens))


def _score(c, tf, dl, weights, idf, avg_len, phrase, wants_tests):
    path_toks = tokset(c["path"])
    symbol_toks = tokset(c.get("symbol") or "")
    is_section = c.get("kind") == "section"
    score = 0.0
    matched_terms = 0.0
    for term, w in weights.items():
        f = tf.get(term, 0)
        if f == 0:
            continue
        matched_terms += w
        term_idf = idf[term]
        denom = f + _BM25_K1 * (1 - _BM25_B + _BM25_B * dl / avg_len)
        score += w * term_idf * (f * (_BM25_K1 + 1)) / denom
        if term_in(path_toks, term):
            score += w * 1.5 * term_idf
        # El símbolo de una sección Markdown es su título; reforzarlo hacía
        # que la documentación desplazara al código en consultas en español
        # (medido en eval/: MRR 0.463 -> 0.590 sin este refuerzo).
        if symbol_toks and not is_section and term_in(symbol_toks, term):
            score += w * 3.0 * term_idf
    if score == 0:
        return 0.0
    # Boost por cobertura de términos (premia chunks que casan varios términos).
    score *= 1 + 0.15 * (matched_terms - 1)
    # Boost por frase literal.
    if len(phrase) >= 4 and phrase in c["text"].lower():
        score += 4.0
    # Penalización a tests para que no desplacen al código fuente. Es mayor
    # cuando la consulta no pide pruebas: los nombres de test en español
    # (EliminarBorrador_Existente_...) casan de lleno con consultas en
    # español y ocupaban el top-5.
    if c.get("is_test"):
        score *= 0.85 if wants_tests else TEST_PENALTY
    return score


def search(root, query, max_results=5, max_chars=10000,
           exclude_tests=False, kind=None, path_glob=None):
    """Busca fragmentos relevantes.

    Filtros opcionales:
      - exclude_tests: descarta chunks de archivos de prueba,
      - kind: 'class' | 'interface' | 'record' | 'struct' | 'enum' | 'method' ...,
      - path_glob: patrón estilo glob sobre la ruta (p. ej. 'src/Modules/Reports/**').
    """
    weights, wants_tests = _query_weights(query)
    phrase = query.strip().lower()

    model = bm25.load_model(root)
    chunks = model["chunks"]
    if not chunks:
        return {"query": query, **_EMPTY}
    tf_list, doc_len, df, postings = model["tf"], model["doc_len"], model["df"], model["postings"]
    avg_len, n_docs = model["avg_len"], model["n_docs"]

    # IDF precomputado por término de la query (una sola vez, no por documento).
    idf = {term: math.log(1 + (n_docs - df.get(term, 0) + 0.5) / (df.get(term, 0) + 0.5))
           for term in weights}

    def _passes(c):
        if exclude_tests and c.get("is_test"):
            return False
        if kind and (c.get("kind") or "").lower() != kind.lower():
            return False
        if path_glob and not _fnmatch_path(c.get("path", ""), path_glob):
            return False
        return True

    # Índice invertido: solo se visitan los documentos que contienen al menos
    # un término de la query, en vez de recorrer todo el corpus en cada búsqueda.
    candidates = set()
    for term in weights:
        candidates.update(postings.get(term, ()))
    if not candidates:
        return {"query": query, **_EMPTY}

    ranked = []
    for i in candidates:
        c = chunks[i]
        if not _passes(c) or not doc_len[i]:
            continue
        score = _score(c, tf_list[i], doc_len[i], weights, idf, avg_len, phrase, wants_tests)
        if score:
            ranked.append((score, c))

    ranked.sort(key=lambda item: (-item[0], item[1]["path"], item[1]["start_line"]))
    results, used = [], 0
    for score, chunk in ranked[:max(1, min(max_results, 20))]:
        remaining = max_chars - used
        if remaining < 250:
            break
        item = {
            "id": chunk["id"], "path": chunk["path"],
            "start_line": chunk["start_line"], "end_line": chunk["end_line"],
            "lang": chunk.get("lang"), "kind": chunk.get("kind"),
            "symbol": chunk.get("symbol"), "is_test": chunk.get("is_test", False),
            "score": round(score, 3),
            "text": chunk["text"],
        }
        if len(item["text"]) > remaining:
            item["text"] = item["text"][:remaining] + "\n[truncado]"
        results.append(item)
        used += len(item["text"])
    return {"query": query, "matched": len(ranked), "returned": len(results),
            "approx_tokens": used // 4, "results": results}


def _signature(text, limit=120):
    """Primera línea de declaración del chunk (sin atributos ni comentarios)."""
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith(("[", "//", "///", "#")):
            return s[:limit]
    return ""


def outline(root=".", path_glob=None, max_symbols=150, include_docs=False,
            offset=0, signatures=False, layout="grouped"):
    """Devuelve el esqueleto de símbolos del repo, sin cuerpos.

    Ordena por ruta/línea antes de paginar (`offset`, `max_symbols`), de modo que
    el resultado no dependa del orden de inserción en el índice. Las secciones de
    Markdown solo se incluyen con `include_docs=True`; `signatures=True` añade la
    línea de declaración.

    `layout='grouped'` (por defecto) agrupa por archivo y evita repetir la ruta
    y los nombres de campo en cada símbolo (~31 % del tamaño de 'flat', medido
    en el backend MFFVP). `layout='flat'` conserva la forma original.
    """
    max_symbols = max(1, min(int(max_symbols), 500))
    offset = max(0, int(offset))
    symbols = []
    for c in bm25.load_model(root)["chunks"]:
        if not c.get("symbol"):
            continue
        if c.get("kind") == "section" and not include_docs:
            continue
        if path_glob and not _fnmatch_path(c.get("path", ""), path_glob):
            continue
        item = {
            "path": c["path"], "line": c["start_line"],
            "kind": c.get("kind"), "symbol": c.get("symbol"),
        }
        if signatures:
            item["signature"] = _signature(c["text"])
        symbols.append(item)
    symbols.sort(key=lambda s: (s["path"], s["line"]))
    total = len(symbols)
    page = symbols[offset:offset + max_symbols]
    truncated = offset + len(page) < total
    out = {"count": len(page), "total": total, "truncated": truncated}
    if truncated:
        out["next_offset"] = offset + len(page)
    if layout == "flat":
        out["symbols"] = page
        return out
    files: dict[str, list[str]] = {}
    for s in page:
        row = f'{s["line"]} {s["kind"]} {s["symbol"]}'
        if signatures:
            row += f' | {s["signature"]}'
        files.setdefault(s["path"], []).append(row)
    out["files"] = files
    return out


def file_context(root, path, max_chars=8000):
    """Recupera los chunks indexados de un archivo concreto.

    Resuelve el archivo por su `path_hash` determinista (ruta relativa en
    minúsculas) para ir directo a su metadato, en vez de escanear todo el
    índice. Los chunks se leen con un único MGET.
    """
    client, base = store(root)
    normalized = path.replace("\\", "/").lstrip("./")
    meta = client.hgetall(base + "file:" + path_hash(normalized))
    if not meta:
        return {"path": path, "approx_tokens": 0, "chunks": []}

    chunk_ids = json.loads(meta.get("chunks", "[]"))
    if not chunk_ids:
        return {"path": path, "approx_tokens": 0, "chunks": []}
    raws = client.mget([base + "chunk:" + cid for cid in chunk_ids])
    loaded = [json.loads(raw) for raw in raws if raw]
    loaded.sort(key=lambda c: c.get("start_line", 0))

    output, used = [], 0
    for chunk in loaded:
        remaining = max_chars - used
        if remaining <= 0:
            break
        text = chunk["text"][:remaining]
        output.append({
            "path": chunk["path"], "start_line": chunk.get("start_line"),
            "end_line": chunk.get("end_line"), "kind": chunk.get("kind"),
            "symbol": chunk.get("symbol"), "text": text,
        })
        used += len(text)
    return {"path": path, "approx_tokens": used // 4, "chunks": output}
