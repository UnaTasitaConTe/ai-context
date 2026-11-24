"""Qué archivos se indexan y cómo se identifica un repositorio (Fase 10: sale de core.py).

- Extensiones y exclusiones del índice (`eligible`, `iter_files`).
- Identidad estable del repo entre Windows (host) y Linux (contenedor): `root_path`,
  `canonical_root`, `repo_id`; y del archivo: `path_hash`.
- Conexión a Valkey con el prefijo del repo: `store`.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from redis import Redis

from . import config

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

PREFIX = config.KEY_PREFIX

# Extensiones indexables. El MCP es políglota: cubre backend .NET, frontend
# web (TS/JS/Vue/Svelte), lenguajes de scripting/propósito general (Python, Go,
# Rust, Java, Kotlin, Ruby, PHP, etc.) y formatos de config/documentación.
# Se puede ampliar sin tocar código vía REPO_CONTEXT_EXTRA_EXTENSIONS (ver abajo).
_BASE_EXTENSIONS = {
    # .NET / backend
    ".cs", ".csproj", ".sln", ".fs", ".fsproj", ".vb",
    # Web / frontend
    ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts",
    ".vue", ".svelte", ".astro", ".css", ".scss", ".sass", ".less", ".html",
    # Lenguajes de propósito general
    ".py", ".pyi", ".go", ".rs", ".java", ".kt", ".kts", ".scala",
    ".rb", ".php", ".swift", ".c", ".h", ".cpp", ".cc", ".hpp", ".m", ".mm",
    ".lua", ".dart", ".ex", ".exs", ".clj", ".cljs", ".r", ".jl", ".groovy",
    # Esquemas / consultas
    ".graphql", ".gql", ".sql", ".proto",
    # Config / infra / build
    ".json", ".yml", ".yaml", ".xml", ".props", ".targets", ".config",
    ".toml", ".ini", ".env.example", ".tf", ".tfvars", ".dockerfile",
    ".gradle", ".cmake", ".mk", ".bazel", ".bzl",
    # Scripting
    ".ps1", ".psm1", ".sh", ".bash", ".zsh", ".bat", ".cmd",
    # Documentación
    ".md", ".mdx", ".rst", ".txt", ".adoc",
}


def _extra_extensions() -> set[str]:
    """Extensiones adicionales configurables por entorno, sin tocar código.

    REPO_CONTEXT_EXTRA_EXTENSIONS: lista separada por comas (p. ej.
    ".razor,.cshtml"). Se normaliza a minúsculas con punto inicial.
    """
    raw = os.getenv("REPO_CONTEXT_EXTRA_EXTENSIONS", "")
    out = set()
    for part in raw.replace(";", ",").split(","):
        e = part.strip().lower()
        if not e:
            continue
        if not e.startswith("."):
            e = "." + e
        out.add(e)
    return out


EXTENSIONS = _BASE_EXTENSIONS | _extra_extensions()

# Nombres de archivo sin extensión (o con extensión no distintiva) que igual
# queremos indexar por su relevancia estructural.
EXTENSIONLESS_FILES = {
    "dockerfile", "makefile", "jenkinsfile", "vagrantfile", "procfile",
    "gemfile", "rakefile", "cmakelists.txt",
}

EXCLUDED_DIRS = {".git", ".vs", ".idea", "bin", "obj", "node_modules", "packages", "testresults", "coverage", "dist", "publish", ".venv", "__pycache__", ".next", ".nuxt", ".svelte-kit", ".turbo", ".cache", "out", "build", "target", "vendor", ".terraform", ".pytest_cache", ".mypy_cache", ".gradle"}
EXCLUDED_FILES = {".env", ".env.local", ".env.production", "secrets.json", "credentials.json"}
# Archivos ruidosos/generados que no aportan contexto semántico: lockfiles,
# bundles minificados, sourcemaps. Se excluyen por nombre exacto o por sufijo.
EXCLUDED_FILENAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "npm-shrinkwrap.json",
    "composer.lock", "poetry.lock", "cargo.lock", "gemfile.lock", "go.sum",
    "uv.lock", "pipfile.lock",
}
EXCLUDED_SUFFIXES = (".min.js", ".min.css", ".map", ".bundle.js", ".lock")

_WINDOWS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _is_windows_path(s: str) -> bool:
    return bool(_WINDOWS_PATH_RE.match(s)) or "\\" in s


def root_path(root="."):
    """Devuelve un Path navegable para la raíz del repo, estable entre SO.

    `Path.resolve()` depende del SO: en Linux no entiende rutas `C:\\...` y
    les antepone el cwd del proceso (p. ej. `/app/C:\\REPOSITORIOS\\...`), lo
    que corrompe el `repo_id` derivado y hace apuntar a un namespace vacío en
    Valkey. Para rutas con forma de Windows se conserva la forma canónica
    (PureWindowsPath, determinista y sin tocar el SO) y se reconstruye un Path
    del SO a partir de ella sin resolver contra el filesystem; en el host
    Windows eso es un WindowsPath navegable con la ruta correcta. El resto de
    rutas usa la resolución POSIX habitual.
    """
    s = str(root)
    if _is_windows_path(s):
        from pathlib import PureWindowsPath
        return Path(str(PureWindowsPath(s)))
    return Path(root).resolve()


def canonical_root(root) -> str:
    """Representación canónica de la ruta raíz, independiente del SO.

    El `repo_id` debe coincidir calcúlese donde se calcule: en el host Windows
    o en el contenedor Linux del servicio HTTP. Para rutas con forma de Windows
    se normaliza con PureWindowsPath de forma determinista; el resto se resuelve
    con la semántica POSIX habitual.
    """
    s = str(root)
    if _is_windows_path(s):
        from pathlib import PureWindowsPath
        return str(PureWindowsPath(s))
    return str(Path(root).resolve())


def repo_id(root):
    return hashlib.sha256(canonical_root(root).lower().encode()).hexdigest()[:16]


def store(root):
    """Cliente de Valkey y prefijo de claves del repo (`<PREFIX>:<repo_id>:`)."""
    client = Redis.from_url(config.VALKEY_URL, decode_responses=True)
    client.ping()
    return client, f"{PREFIX}:{repo_id(Path(root))}:"


def path_hash(path):
    return hashlib.sha256(path.lower().encode()).hexdigest()[:24]


def eligible(path, root):
    rel = path.relative_to(root)
    name_low = path.name.lower()
    if name_low in EXCLUDED_FILES:
        return False
    if name_low in EXCLUDED_FILENAMES:
        return False
    if name_low.endswith(EXCLUDED_SUFFIXES):
        return False
    if any(part.lower() in EXCLUDED_DIRS for part in rel.parts):
        return False
    if name_low.startswith("appsettings") and path.suffix.lower() == ".json":
        return False
    # Archivos sin extensión distintiva pero estructuralmente relevantes.
    if name_low in EXTENSIONLESS_FILES:
        return True
    return path.suffix.lower() in EXTENSIONS


def iter_files(root):
    """Recorre `root` podando los directorios excluidos (bin, obj, .git,
    node_modules...) en vez de descender a ellos y filtrar después. En el
    backend MFFVP el 80 % de los archivos del árbol estaban en esos
    directorios. No sigue symlinks/junctions a directorios."""
    for dirpath, dirnames, filenames in os.walk(str(root), topdown=True, followlinks=False):
        dirnames[:] = [d for d in dirnames if d.lower() not in EXCLUDED_DIRS]
        base_dir = Path(dirpath)
        for name in filenames:
            yield base_dir / name
