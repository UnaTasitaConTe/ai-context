"""Formateo del código que crea o modifica Kiro (hooks PostToolUse + Stop).

- `record` (PostToolUse fs_write|str_replace|fs_append): lee el JSON de stdin y
  encola `tool_input.path`. No toca el archivo a mitad de turno, para no romper
  un `str_replace` posterior del agente.
- `flush` (Stop): formatea una vez los archivos encolados de la sesión:
    1. `.cs`: `dotnet format whitespace --folder` (Roslyn; respeta .editorconfig).
    2. Todos los de texto: espacios al final de línea, saltos mixtos -> el
       dominante del archivo, líneas en blanco repetidas o junto a llaves
       (lenguajes con llaves), y exactamente un salto de línea final.
  Conserva BOM y final de línea de cada archivo. Solo actúa bajo
  REPOSITORY_ROOT, ignora bin/obj/node_modules/.git, generados y binarios.
  Nunca falla el hook: los errores van a logs/format-hook.log.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config
from .paths import EXCLUDED_DIRS, EXTENSIONS, EXTENSIONLESS_FILES

_HOME = Path(__file__).resolve().parents[1]
_QUEUE = _HOME / ".cache" / "format-queue"
_LOG = _HOME / "logs" / "format-hook.log"
_MAX_BYTES = 2_000_000
_SKIP_SUFFIXES = (".designer.cs", ".g.cs", ".g.i.cs", "modelsnapshot.cs",
                  ".min.js", ".min.css", ".map", ".lock")
_SKIP_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "uv.lock"}
_BRACE_EXTS = {".cs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".java", ".kt",
               ".go", ".rs", ".c", ".h", ".cpp", ".hpp", ".cc", ".swift", ".dart",
               ".scala", ".php", ".css", ".scss", ".less", ".json", ".graphql", ".gql"}
_MD_EXTS = {".md", ".mdx"}


def _log(event: dict) -> None:
    try:
        _LOG.parent.mkdir(parents=True, exist_ok=True)
        if _LOG.exists() and _LOG.stat().st_size > 1_000_000:
            _LOG.replace(_LOG.with_suffix(".log.1"))
        event = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **event}
        with open(_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _read_stdin() -> dict:
    try:
        raw = sys.stdin.buffer.read()
        return json.loads(raw.decode("utf-8-sig")) if raw.strip() else {}
    except (ValueError, OSError):
        return {}


def _session_file(session_id: str | None) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session_id or "") or "default"
    return _QUEUE / f"{safe}.txt"


def _eligible(path: Path) -> bool:
    try:
        path.resolve().relative_to(Path(str(config.REPOSITORY_ROOT)).resolve())
    except (ValueError, OSError):
        return False
    low = path.name.lower()
    if low in _SKIP_NAMES or low.endswith(_SKIP_SUFFIXES):
        return False
    if any(part.lower() in EXCLUDED_DIRS for part in path.parts):
        return False
    if not (path.suffix.lower() in EXTENSIONS or low in EXTENSIONLESS_FILES):
        return False
    try:
        return path.is_file() and path.stat().st_size <= _MAX_BYTES
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# .editorconfig (subconjunto: trim_trailing_whitespace, insert_final_newline,
# end_of_line; secciones [*], [*.ext] y [*.{a,b}])
# --------------------------------------------------------------------------- #
def _editorconfig_chain(path: Path) -> list[Path]:
    """`.editorconfig` desde la carpeta del archivo hacia arriba, hasta `root = true`."""
    chain = []
    for d in [path.parent, *path.parent.parents]:
        ec = d / ".editorconfig"
        if not ec.is_file():
            continue
        chain.append(ec)
        try:
            if re.search(r"(?im)^\s*root\s*=\s*true", ec.read_text(encoding="utf-8", errors="ignore")):
                break
        except OSError:
            break
    return chain


def _section_patterns(section: str) -> list[str]:
    m = re.fullmatch(r"(.*)\{([^}]*)\}(.*)", section)
    if not m:
        return [section]
    return [m.group(1) + alt + m.group(3) for alt in m.group(2).split(",")]


def _section_matches(section: str, name: str) -> bool:
    import fnmatch
    return any(fnmatch.fnmatch(name, p.lstrip("*/") if "/" in p else p) for p in _section_patterns(section))


def _editorconfig(path: Path) -> dict:
    props: dict = {}
    for ec in reversed(_editorconfig_chain(path)):  # el más cercano gana
        section = None
        try:
            lines = ec.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for line in lines:
            s = line.strip()
            if not s or s[0] in "#;":
                continue
            if s.startswith("[") and s.endswith("]"):
                section = s[1:-1]
            elif section is not None and "=" in s and _section_matches(section, path.name):
                k, v = (x.strip().lower() for x in s.split("=", 1))
                props[k] = v
    return props


# --------------------------------------------------------------------------- #
# Normalización de espacios
# --------------------------------------------------------------------------- #
def _cs_multiline(text: str, lines: list[str]) -> bool:
    if '"""' in text:
        return True
    return any('@"' in ln and ln.count('"') % 2 == 1 for ln in lines)


def _js_multiline(text: str, lines: list[str]) -> bool:
    return any(ln.count("`") % 2 == 1 for ln in lines)


def _py_multiline(text: str, lines: list[str]) -> bool:
    return '"""' in text or "'''" in text


_LITERAL_GUARDS = {
    ".cs": _cs_multiline,
    **dict.fromkeys((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"), _js_multiline),
    **dict.fromkeys((".py", ".pyi"), _py_multiline),
}


def _has_multiline_literal(ext: str, lines: list[str]) -> bool:
    """Heurística conservadora: si puede haber literales multilínea, no se tocan
    espacios ni líneas en blanco internas (podrían ser parte del literal)."""
    guard = _LITERAL_GUARDS.get(ext)
    return guard("\n".join(lines), lines) if guard else False


def _detect_eol(text: str, ec: dict) -> str:
    if ec.get("end_of_line") in ("lf", "crlf"):
        return "\n" if ec["end_of_line"] == "lf" else "\r\n"
    return "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"


def _trim_trailing(lines: list[str], ext: str) -> list[str]:
    out = []
    for i, ln in enumerate(lines):
        stripped = ln.rstrip(" \t")
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        # Markdown: dos o más espacios al final seguidos de texto son un
        # salto de línea duro; se conservan (normalizados a dos).
        hard_break = ext in _MD_EXTS and stripped and nxt and ln.endswith("  ")
        out.append(stripped + "  " if hard_break else stripped)
    return out


def _tidy_braces(lines: list[str]) -> list[str]:
    out = []
    for ln in lines:
        blank = not ln.strip()
        if blank and out and not out[-1].strip():
            continue                      # colapsa líneas en blanco repetidas
        if blank and out and out[-1].strip() in ("{", "[", "("):
            continue                      # sin blanco tras llave de apertura
        if ln.strip() and re.fullmatch(r"[}\])]+[;,)]*", ln.strip()):
            while out and not out[-1].strip():
                out.pop()                 # sin blanco antes de llave de cierre
        out.append(ln)
    return out


def normalize(text: str, ext: str, ec: dict, roslyn_done: bool) -> str:
    eol = _detect_eol(text, ec)
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    guarded = _has_multiline_literal(ext, lines)

    if ec.get("trim_trailing_whitespace", "true") != "false" and not guarded and not roslyn_done:
        lines = _trim_trailing(lines, ext)
    if ext in _BRACE_EXTS and not guarded:
        lines = _tidy_braces(lines)

    while lines and not lines[-1].strip():
        lines.pop()                           # líneas en blanco al final
    body = eol.join(lines)
    if ec.get("insert_final_newline", "true") != "false" and body:
        body += eol
    return body


def _rewrite(path: Path, roslyn_done: bool) -> str | None:
    raw = path.read_bytes()
    if b"\x00" in raw[:8192]:
        return None                           # binario
    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw[3 if bom else 0:].decode("utf-8")
    except UnicodeDecodeError:
        return None                           # otra codificación: no se arriesga
    new = normalize(text, path.suffix.lower(), _editorconfig(path), roslyn_done)
    if new == text:
        return None
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + new.encode("utf-8"))
    return "whitespace"


def _dotnet_format(files: list[Path]) -> set[Path]:
    """Ejecuta dotnet format whitespace una vez por carpeta común."""
    if not files or not shutil.which("dotnet"):
        return set()
    done: set[Path] = set()
    folder = Path(os.path.commonpath([str(f.parent) for f in files]))
    cmd = ["dotnet", "format", "whitespace", str(folder), "--folder",
           "--include", *[str(f) for f in files]]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=90,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0:
            done.update(files)
        else:
            _log({"event": "dotnet_format_error", "code": r.returncode,
                  "stderr": r.stderr.decode("utf-8", "replace")[-300:]})
    except (OSError, subprocess.TimeoutExpired) as exc:
        _log({"event": "dotnet_format_error", "error": type(exc).__name__})
    return done


def format_files(paths: list[Path]) -> list[dict]:
    files = [p for p in dict.fromkeys(paths) if _eligible(p)]
    roslyn = _dotnet_format([f for f in files if f.suffix.lower() == ".cs"])
    report = []
    for f in files:
        actions = ["dotnet-format"] if f in roslyn else []
        try:
            act = _rewrite(f, f in roslyn)
            if act:
                actions.append(act)
        except OSError as exc:
            actions.append(f"error:{type(exc).__name__}")
        report.append({"file": str(f), "actions": actions})
    return report


# --------------------------------------------------------------------------- #
# Entradas del hook
# --------------------------------------------------------------------------- #
def cmd_record() -> None:
    payload = _read_stdin()
    tool_input = payload.get("tool_input") or {}
    raw = tool_input.get("path") if isinstance(tool_input, dict) else None
    if not isinstance(raw, str) or not raw:
        return
    path = Path(raw)
    if not path.is_absolute():
        path = Path(payload.get("cwd") or os.getcwd()) / path
    _QUEUE.mkdir(parents=True, exist_ok=True)
    with open(_session_file(payload.get("session_id")), "a", encoding="utf-8") as fh:
        fh.write(str(path) + "\n")


def cmd_flush() -> None:
    payload = _read_stdin()
    t0 = time.perf_counter()
    queue = _session_file(payload.get("session_id"))
    work = queue.with_suffix(f".{os.getpid()}.work")
    try:
        queue.replace(work)                   # toma atómica de la cola
    except OSError:
        return
    try:
        paths = [Path(p) for p in work.read_text(encoding="utf-8").splitlines() if p.strip()]
    finally:
        work.unlink(missing_ok=True)
    report = format_files(paths)
    changed = [r for r in report if r["actions"]]
    _log({"event": "flush", "session": (payload.get("session_id") or "")[:12],
          "queued": len(set(paths)), "eligible": len(report), "changed": changed,
          "ms": round((time.perf_counter() - t0) * 1000)})
    # Limpieza de colas huérfanas (> 7 días).
    for old in _QUEUE.glob("*.txt"):
        try:
            if time.time() - old.stat().st_mtime > 7 * 86400:
                old.unlink()
        except OSError:
            pass


def cmd_files() -> None:
    """Uso manual: formatear las rutas dadas."""
    for r in format_files([Path(p).resolve() for p in sys.argv[2:]]):
        print(json.dumps(r, ensure_ascii=False))


_COMMANDS = {"record": cmd_record, "flush": cmd_flush, "files": cmd_files}


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        command = _COMMANDS.get(mode)
        if command:
            command()
    except Exception as exc:                  # el hook nunca debe fallar
        _log({"event": "error", "mode": mode, "error": repr(exc)[:300]})
    sys.exit(0)


if __name__ == "__main__":
    main()
