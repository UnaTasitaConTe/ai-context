"""Registro centralizado y descubrimiento de proyectos bajo C:\\REPOSITORIOS.

Este módulo administra `projects.json`: descubre repositorios válidos dentro de
la raíz central, valida y normaliza rutas de Windows, y evita duplicados.

El código fuente de cada repositorio siempre es la fuente de verdad; este
registro solo describe qué repositorios existen y cómo indexarlos.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import unquote

from dotenv import load_dotenv

from . import config

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

# Raíz única de descubrimiento y administración y archivo de registro: ambos
# provienen de la configuración central (repo_context.config).
REPOSITORY_ROOT = config.REPOSITORY_ROOT
PROJECTS_FILE = config.PROJECTS_FILE

# Marcadores que identifican una carpeta como proyecto/solución reconocible.
SOLUTION_SUFFIXES = {".sln", ".slnx"}
PROJECT_SUFFIXES = {
    ".csproj",
    ".fsproj",
    ".vbproj",
    ".esproj",
}
# Otras tecnologías reconocibles por archivo marcador en la raíz del repo.
MARKER_FILES = {
    "package.json",
    "pyproject.toml",
    "setup.py",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "cargo.toml",
    "requirements.txt",
}
# Carpetas que nunca deben recorrerse ni registrarse como proyecto.
EXCLUDED_DIRS = {
    ".git",
    ".vs",
    ".idea",
    ".vscode",
    "bin",
    "obj",
    "node_modules",
    "packages",
    "dist",
    "publish",
    ".venv",
    "venv",
    "__pycache__",
    "testresults",
    "coverage",
}


# --------------------------------------------------------------------------- #
# Normalización y validación de rutas
# --------------------------------------------------------------------------- #
def _is_windows_style(path) -> bool:
    s = str(path)
    return bool(re.match(r"^[A-Za-z]:[\\/]", s)) or "\\" in s


def normalize(path):
    """Normaliza una ruta a forma canónica, independiente del SO.

    Las rutas con forma de Windows se normalizan con PureWindowsPath de forma
    determinista (para que el servicio HTTP en Linux resuelva igual que el host
    Windows). El resto usa la resolución POSIX habitual contra el filesystem.
    """
    if _is_windows_style(path):
        from pathlib import PureWindowsPath
        return PureWindowsPath(str(path))
    return Path(os.path.normpath(Path(path).expanduser())).resolve()


def path_key(path) -> str:
    """Clave canónica para detectar duplicados (case/separator-insensitive)."""
    return str(normalize(path)).lower()


def is_within_root(path, root: Path | None = None) -> bool:
    """Indica si `path` está contenida dentro de la raíz central."""
    root = normalize(root or REPOSITORY_ROOT)
    candidate = normalize(path)
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return candidate == root


def is_reparse_point(path: Path) -> bool:
    """Detecta symlinks/junctions para no seguir enlaces hacia afuera."""
    try:
        return path.is_symlink() or bool(
            os.stat(path, follow_symlinks=False).st_file_attributes
            & 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
        )
    except (OSError, AttributeError):
        try:
            return path.is_symlink()
        except OSError:
            return False


def validate_path(path, root: Path | None = None) -> Path:
    """Valida que `path` exista y esté dentro de la raíz; devuelve la ruta
    normalizada o lanza ValueError con un mensaje claro."""
    root = normalize(root or REPOSITORY_ROOT)
    candidate = normalize(path)
    if os.name == "nt":
        # En el host Windows, PureWindowsPath no tiene exists()/iterdir(): se usa una ruta real
        # (misma cadena, sin resolver contra el filesystem).
        candidate = Path(str(candidate))
    if not candidate.exists():
        raise ValueError(f"La ruta no existe: {candidate}")
    if not candidate.is_dir():
        raise ValueError(f"La ruta no es un directorio: {candidate}")
    if not is_within_root(candidate, root):
        raise ValueError(
            f"La ruta {candidate} está fuera de la raíz configurada {root}."
        )
    return candidate


# --------------------------------------------------------------------------- #
# Reconocimiento de proyectos
# --------------------------------------------------------------------------- #
def _dir_markers(path: Path) -> dict:
    """Clasifica los marcadores de proyecto directos de una carpeta."""
    has_git = (path / ".git").exists()
    solutions, projects, markers = [], [], []
    try:
        for entry in path.iterdir():
            if entry.is_dir():
                continue
            suffix = entry.suffix.lower()
            name = entry.name.lower()
            if suffix in SOLUTION_SUFFIXES:
                solutions.append(entry.name)
            elif suffix in PROJECT_SUFFIXES:
                projects.append(entry.name)
            elif name in MARKER_FILES:
                markers.append(entry.name)
    except OSError:
        pass
    return {
        "git": has_git,
        "solutions": sorted(solutions),
        "projects": sorted(projects),
        "markers": sorted(markers),
    }


def _is_project_root(markers: dict) -> bool:
    return bool(
        markers["git"]
        or markers["solutions"]
        or markers["projects"]
        or markers["markers"]
    )


def _detect_tech(markers: dict) -> str:
    if markers["solutions"] or markers["projects"]:
        return "dotnet"
    for marker in markers["markers"]:
        low = marker.lower()
        if low == "package.json":
            return "node"
        if low in ("pyproject.toml", "setup.py", "requirements.txt"):
            return "python"
        if low == "go.mod":
            return "go"
        if low in ("pom.xml", "build.gradle"):
            return "java"
        if low == "cargo.toml":
            return "rust"
    if markers["git"]:
        return "git"
    return "unknown"


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "project"


def _make_id(root: Path, existing: set[str]) -> str:
    base = _slugify(root.name)
    candidate = base
    counter = 2
    while candidate in existing:
        candidate = f"{base}-{counter}"
        counter += 1
    return candidate


def discover(root: Path | None = None) -> list[dict]:
    """Recorre la raíz central y devuelve los proyectos candidatos.

    No desciende dentro de una carpeta ya reconocida como raíz de proyecto,
    de modo que las subcarpetas de una solución no se registran por separado.
    """
    root = normalize(root or REPOSITORY_ROOT)
    found: list[dict] = []
    used_ids: set[str] = set()

    def walk(current: Path, depth: int) -> None:
        if depth > 6:
            return
        markers = _dir_markers(current)
        if current != root and _is_project_root(markers):
            project_id = _make_id(current, used_ids)
            used_ids.add(project_id)
            found.append(
                {
                    "id": project_id,
                    "name": unquote(current.name),
                    "root": str(current),
                    "tech": _detect_tech(markers),
                    "git": markers["git"],
                    "solutions": markers["solutions"],
                    "projects": markers["projects"],
                    "enabled": True,
                }
            )
            return  # no descender: evita registrar subproyectos internos
        try:
            children = sorted(
                child for child in current.iterdir() if child.is_dir()
            )
        except OSError:
            return
        for child in children:
            if child.name.startswith("."):
                continue  # carpetas ocultas (incluye la propia herramienta .ai-context)
            if child.name.lower() in EXCLUDED_DIRS:
                continue
            if is_reparse_point(child) and not is_within_root(child, root):
                continue  # no seguir junctions hacia afuera
            walk(child, depth + 1)

    walk(root, 0)
    return found


# --------------------------------------------------------------------------- #
# Lectura/escritura del registro central
# --------------------------------------------------------------------------- #
def _empty_registry() -> dict:
    return {"repository_root": str(normalize(REPOSITORY_ROOT)), "projects": []}


def load_registry() -> dict:
    if not PROJECTS_FILE.exists():
        return _empty_registry()
    try:
        data = json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return _empty_registry()
    data.setdefault("repository_root", str(normalize(REPOSITORY_ROOT)))
    data.setdefault("projects", [])
    return data


def save_registry(registry: dict) -> None:
    PROJECTS_FILE.write_text(
        json.dumps(registry, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def list_projects() -> list[dict]:
    return load_registry()["projects"]


def find_by_path(path) -> dict | None:
    """Busca el proyecto cuya raíz coincide con la ruta dada."""
    target = path_key(path)
    for project in list_projects():
        if path_key(project["root"]) == target:
            return project
    return None


def find_for_workspace(workspace) -> dict | None:
    """Encuentra el proyecto que contiene (o es) la ruta del workspace.

    Prefiere la coincidencia exacta; si no, el registro cuya raíz sea el
    ancestro más específico del workspace. No usa un 'último proyecto' global.
    """
    workspace_norm = normalize(workspace)
    exact = find_by_path(workspace_norm)
    if exact:
        return exact
    best: dict | None = None
    best_len = -1
    for project in list_projects():
        proot = normalize(project["root"])
        try:
            workspace_norm.relative_to(proot)
        except ValueError:
            continue
        depth = len(proot.parts)
        if depth > best_len:
            best, best_len = project, depth
    return best


def register(path, name: str | None = None, root: Path | None = None) -> dict:
    """Registra un proyecto individual validando su ruta. Idempotente."""
    repository_root = normalize(root or REPOSITORY_ROOT)
    project_root = validate_path(path, repository_root)
    registry = load_registry()
    existing = find_by_path(project_root)
    if existing:
        return {"status": "exists", "project": existing}
    markers = _dir_markers(project_root)
    used_ids = {p["id"] for p in registry["projects"]}
    project = {
        "id": _make_id(project_root, used_ids),
        "name": name or unquote(project_root.name),
        "root": str(project_root),
        "tech": _detect_tech(markers),
        "git": markers["git"],
        "solutions": markers["solutions"],
        "projects": markers["projects"],
        "enabled": True,
    }
    registry["projects"].append(project)
    save_registry(registry)
    return {"status": "registered", "project": project}


def register_discovered(root: Path | None = None) -> dict:
    """Descubre y registra todos los proyectos válidos sin duplicar."""
    registry = load_registry()
    known = {path_key(p["root"]) for p in registry["projects"]}
    used_ids = {p["id"] for p in registry["projects"]}
    added = []
    for candidate in discover(root):
        if path_key(candidate["root"]) in known:
            continue
        candidate = dict(candidate)
        candidate["id"] = _make_id(Path(candidate["root"]), used_ids)
        used_ids.add(candidate["id"])
        known.add(path_key(candidate["root"]))
        registry["projects"].append(candidate)
        added.append(candidate)
    if added:
        save_registry(registry)
    return {
        "registered": len(added),
        "total": len(registry["projects"]),
        "added": added,
    }
