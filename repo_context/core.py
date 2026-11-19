from __future__ import annotations
import hashlib, json, math, os, re, threading, time, unicodedata, zlib
from pathlib import Path
from datetime import datetime, timezone
from redis import Redis
from dotenv import load_dotenv
from . import config
from . import glossary
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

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
MAX_BYTES, CHUNK_LINES, OVERLAP = 500_000, 100, 10
# Límites del chunking por símbolo: un símbolo muy grande se parte en sub-bloques.
MAX_SYMBOL_LINES = 160
PREFIX = config.KEY_PREFIX
# Versión del esquema de índice. Si cambia la forma de chunkear o los metadatos
# que se persisten, subir este número fuerza una reindexación automática de los
# archivos aunque su sha256 no haya cambiado.
#   v2 -> v3: chunker por símbolo para GraphQL y redacción de secretos ampliada.
#   v3 -> v4: soporte políglota (TS/JS/Python/...) + chunker por símbolo
#             TS/JS/Python y exclusión de lockfiles/minificados.
#   v4 -> v5: chunker de Markdown por encabezado y redacción de secretos
#             ampliada (claves PEM, JWT, AWS) con menos falsos positivos.
INDEX_SCHEMA = "5"

LANG_BY_EXT = {
    ".cs": "csharp", ".csproj": "xml", ".sln": "sln",
    ".fs": "fsharp", ".fsproj": "xml", ".vb": "vbnet",
    ".ts": "typescript", ".tsx": "tsx", ".mts": "typescript", ".cts": "typescript",
    ".js": "javascript", ".jsx": "jsx", ".mjs": "javascript", ".cjs": "javascript",
    ".vue": "vue", ".svelte": "svelte", ".astro": "astro",
    ".css": "css", ".scss": "scss", ".sass": "sass", ".less": "less", ".html": "html",
    ".py": "python", ".pyi": "python", ".go": "go", ".rs": "rust",
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".scala": "scala",
    ".rb": "ruby", ".php": "php", ".swift": "swift",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp",
    ".m": "objc", ".mm": "objc", ".lua": "lua", ".dart": "dart",
    ".ex": "elixir", ".exs": "elixir", ".clj": "clojure", ".cljs": "clojure",
    ".r": "r", ".jl": "julia", ".groovy": "groovy",
    ".graphql": "graphql", ".gql": "graphql", ".sql": "sql", ".proto": "protobuf",
    ".json": "json", ".yml": "yaml", ".yaml": "yaml", ".xml": "xml", ".props": "xml",
    ".targets": "xml", ".config": "xml", ".toml": "toml", ".ini": "ini",
    ".tf": "terraform", ".tfvars": "terraform", ".dockerfile": "dockerfile",
    ".gradle": "gradle", ".cmake": "cmake", ".mk": "makefile",
    ".ps1": "powershell", ".psm1": "powershell", ".sh": "shell", ".bash": "shell",
    ".zsh": "shell", ".bat": "batch", ".cmd": "batch",
    ".md": "markdown", ".mdx": "markdown", ".rst": "rst", ".txt": "text", ".adoc": "asciidoc",
}

# Tokens muy frecuentes en C#/ruido que no aportan a la discriminación léxica.
STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "var", "new", "public",
    "private", "protected", "internal", "static", "return", "using", "namespace",
    "class", "void", "async", "await", "string", "int", "bool", "task",
    "get", "set", "value", "null", "true", "false",
    # Palabras funcionales de consultas en español (plegadas, sin tilde) e inglés:
    # no discriminan y agrandan el conjunto de candidatos sin aportar.
    "de", "del", "la", "las", "el", "los", "un", "una", "unos", "unas", "al", "lo",
    "en", "con", "por", "para", "que", "se", "su", "sus", "como", "cual", "cuales",
    "es", "son", "sobre", "entre", "desde", "hay", "esta", "este", "esto", "ese",
    "esa", "mas", "sin", "ser", "donde", "cuando", "quien", "ya", "le", "les",
    "how", "what", "where", "does", "are", "is", "of", "to", "in", "on",
}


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
    if re.match(r"^[A-Za-z]:[\\/]", s) or "\\" in s:
        from pathlib import PureWindowsPath
        return Path(str(PureWindowsPath(s)))
    return Path(root).resolve()


def _canonical_root(root) -> str:
    """Representación canónica de la ruta raíz, independiente del SO.

    El `repo_id` debe coincidir calcúlese donde se calcule: en el host Windows
    o en el contenedor Linux del servicio HTTP. `Path.resolve()` depende del
    SO (en Linux no entiende rutas `C:\\...` y antepone el cwd), así que para
    rutas con forma de Windows se normaliza con PureWindowsPath de forma
    determinista; el resto se resuelve con la semántica POSIX habitual.
    """
    s = str(root)
    if re.match(r"^[A-Za-z]:[\\/]", s) or "\\" in s:
        # Ruta estilo Windows: normalización determinista, sin tocar el SO.
        from pathlib import PureWindowsPath
        return str(PureWindowsPath(s))
    return str(Path(root).resolve())


def repo_id(root):
    return hashlib.sha256(_canonical_root(root).lower().encode()).hexdigest()[:16]


def store(root):
    root = Path(root)
    client = Redis.from_url(config.VALKEY_URL, decode_responses=True)
    client.ping()
    return client, f"{PREFIX}:{repo_id(root)}:"


def path_hash(path):
    return hashlib.sha256(path.lower().encode()).hexdigest()[:24]


def safe_text(text):
    """Redacta secretos comunes antes de persistir el chunk en Valkey.

    Cubre credenciales genéricas (password/secret/api-key/token), cadenas de
    conexión, y patrones típicos de .NET/Azure (AccountKey, SharedAccessKey,
    tokens Bearer y variables AZURE_*). No pretende ser exhaustivo: es una
    malla de seguridad para evitar que un secreto incrustado en un archivo
    indexable (.config/.xml/.ps1/.yml) termine en el índice en claro.
    """
    patterns = [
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
    for pattern, replacement in patterns:
        text = re.sub(pattern, replacement, text)
    return text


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


# --------------------------------------------------------------------------- #
# Tokenización y metadatos
# --------------------------------------------------------------------------- #
_TOKEN_RE = re.compile(r"[\wÁÉÍÓÚÜÑáéíóúüñ]+")
# camelCase / PascalCase -> subtokens (YieldAmount -> yield, amount)
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")


_TOKSET_CACHE: dict[str, frozenset] = {}


def _tokset(text):
    """Tokens (plegados, con subtokens camelCase) de una ruta o símbolo. Se
    cachea porque las rutas se repiten en miles de chunks."""
    hit = _TOKSET_CACHE.get(text)
    if hit is None:
        if len(_TOKSET_CACHE) > 200_000:
            _TOKSET_CACHE.clear()
        hit = _TOKSET_CACHE[text] = frozenset(tokenize(text))
    return hit


def _term_in(toks, term):
    """Coincidencia por token completo (no por subcadena: 'mo' no debe casar
    con 'Modules'), tolerando plural simple ('portfolio' ~ 'portfolios')."""
    return term in toks or (term + "s") in toks or (term.endswith("s") and term[:-1] in toks)


_TEST_QUERY_TERMS = {"test", "tests", "prueba", "pruebas", "unittest", "unittests", "mock", "spec"}
_TEST_PENALTY = float(os.getenv("REPO_CONTEXT_TEST_PENALTY", "0.6"))


def _fold(text):
    """Minúsculas sin tildes ('Validación' -> 'validacion'). Atajo para ASCII."""
    if text.isascii():
        return text.lower()
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def tokenize(text, min_len=2):
    """Tokeniza texto sin tildes y partiendo identificadores camelCase/PascalCase.

    Las tildes se pliegan para que 'validacion' y 'validación' coincidan; el
    partido camelCase se hace sobre el texto ya plegado, de modo que una palabra
    con tilde no genere fragmentos basura ('validaci')."""
    out = []
    for raw in _TOKEN_RE.findall(text):
        base = raw if raw.isascii() else "".join(
            ch for ch in unicodedata.normalize("NFD", raw) if unicodedata.category(ch) != "Mn")
        low = base.lower()
        if len(low) >= min_len:
            out.append(low)
        if base != low:  # contiene mayúsculas: posible camelCase
            for part in _CAMEL_RE.findall(base):
                p = part.lower()
                if len(p) >= min_len and p != low:
                    out.append(p)
    return out


def _is_test_path(path):
    low = path.lower()
    return (
        "/test/" in low or "/tests/" in low
        or low.endswith("tests.cs") or low.endswith("test.cs")
        or ".test." in low or ".spec." in low
    )


# Patrones de definición de símbolos para C# (y afines con llaves).
_CSHARP_SYMBOL_RE = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*)*"
    r"(?:public|private|protected|internal|static|sealed|abstract|partial|async|override|virtual|readonly|const|\s)*"
    r"(?:(?P<kind>class|interface|record|struct|enum)\s+(?P<tname>[A-Za-z_]\w*)"
    r"|(?P<rettype>[A-Za-z_][\w<>,\[\]\.\? ]*?)\s+(?P<mname>[A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*\()",
)


def _csharp_symbol(line):
    """Devuelve (kind, name) si la línea define un símbolo C#, o None."""
    m = _CSHARP_SYMBOL_RE.match(line)
    if not m:
        return None
    if m.group("tname"):
        return (m.group("kind"), m.group("tname"))
    name = m.group("mname")
    if name in ("if", "for", "foreach", "while", "switch", "catch", "using", "lock", "return"):
        return None
    return ("method", name)


def _split_block(lines, start, end):
    """Parte un rango de líneas en sub-bloques de tamaño acotado."""
    blocks = []
    i = start
    while i < end:
        j = min(i + MAX_SYMBOL_LINES, end)
        blocks.append((i, j))
        if j == end:
            break
        i = j - OVERLAP
    return blocks


def _chunk_ranges_csharp(lines):
    """Devuelve rangos [(start,end,kind,symbol), ...] por símbolo para C#.

    Las líneas anteriores al primer símbolo (usings, namespace) forman un
    chunk 'file-header'. Cada clase/método se emite como una unidad; los
    símbolos muy grandes se subdividen conservando el nombre del símbolo.
    """
    marks = []  # (line_index, kind, name)
    for idx, line in enumerate(lines):
        sym = _csharp_symbol(line)
        if sym:
            marks.append((idx, sym[0], sym[1]))
    if not marks:
        return None  # sin símbolos reconocibles -> fallback por bloques

    ranges = []
    first = marks[0][0]
    if first > 0:
        ranges.append((0, first, "header", None))
    for pos, (line_idx, kind, name) in enumerate(marks):
        end = marks[pos + 1][0] if pos + 1 < len(marks) else len(lines)
        for s, e in _split_block(lines, line_idx, end):
            ranges.append((s, e, kind, name))
    return ranges


# Definiciones de símbolos de nivel superior para TS/JS (y afines con llaves).
# Cubre: class/interface/enum/type, function (incl. export/async), y
# const/let/var asignados a una función o arrow function (patrón muy común en
# React/Node). No es un parser: es un reconocedor léxico barato y robusto.
_TSJS_SYMBOL_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?"
    r"(?:(?P<kind>class|interface|enum|namespace|module)\s+(?P<tname>[A-Za-z_$][\w$]*)"
    r"|type\s+(?P<alias>[A-Za-z_$][\w$]*)\s*="
    r"|(?:async\s+)?function\s*\*?\s*(?P<fname>[A-Za-z_$][\w$]*)\s*[<(]"
    r"|(?:const|let|var)\s+(?P<vname>[A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:function|\([^)]*\)\s*(?::[^=]+)?=>|[A-Za-z_$][\w$]*\s*=>|<))"
)


def _tsjs_symbol(line):
    """Devuelve (kind, name) si la línea define un símbolo TS/JS, o None."""
    m = _TSJS_SYMBOL_RE.match(line)
    if not m:
        return None
    if m.group("tname"):
        return (m.group("kind"), m.group("tname"))
    if m.group("alias"):
        return ("type", m.group("alias"))
    if m.group("fname"):
        return ("function", m.group("fname"))
    if m.group("vname"):
        return ("function", m.group("vname"))
    return None


def _chunk_ranges_tsjs(lines):
    """Rangos [(start,end,kind,symbol)] por símbolo para TS/JS. Las líneas
    previas al primer símbolo (imports) forman un chunk 'header'."""
    marks = []
    for idx, line in enumerate(lines):
        sym = _tsjs_symbol(line)
        if sym:
            marks.append((idx, sym[0], sym[1]))
    if not marks:
        return None

    ranges = []
    first = marks[0][0]
    if first > 0:
        ranges.append((0, first, "header", None))
    for pos, (line_idx, kind, name) in enumerate(marks):
        end = marks[pos + 1][0] if pos + 1 < len(marks) else len(lines)
        for s, e in _split_block(lines, line_idx, end):
            ranges.append((s, e, kind, name))
    return ranges


# Definiciones de nivel superior y de primer nivel de indentación para Python:
# class/def (incl. async def). Se reconoce a 0 o 4 espacios de indentación para
# capturar métodos de clase como símbolos propios sin un parser completo.
_PY_SYMBOL_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?:async\s+)?(?P<kind>class|def)\s+(?P<name>[A-Za-z_]\w*)"
)


def _py_symbol(line):
    m = _PY_SYMBOL_RE.match(line)
    if not m:
        return None
    indent = len(m.group("indent").replace("\t", "    "))
    # Solo nivel superior o primer nivel de anidación (métodos), para no
    # fragmentar en exceso con closures profundas.
    if indent > 4:
        return None
    if m.group("kind") == "class":
        return ("class", m.group("name"))
    # def a nivel de módulo -> function; def indentado (en clase) -> method.
    return ("function" if indent == 0 else "method", m.group("name"))


def _chunk_ranges_python(lines):
    """Rangos [(start,end,kind,symbol)] por símbolo para Python. Las líneas
    previas al primer símbolo (imports, constantes de módulo) forman 'header'."""
    marks = []
    for idx, line in enumerate(lines):
        sym = _py_symbol(line)
        if sym:
            marks.append((idx, sym[0], sym[1]))
    if not marks:
        return None

    ranges = []
    first = marks[0][0]
    if first > 0:
        ranges.append((0, first, "header", None))
    for pos, (line_idx, kind, name) in enumerate(marks):
        end = marks[pos + 1][0] if pos + 1 < len(marks) else len(lines)
        for s, e in _split_block(lines, line_idx, end):
            ranges.append((s, e, kind, name))
    return ranges


# Extensiones que usan cada chunker por símbolo.
_TSJS_EXTS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"}
_PY_EXTS = {".py", ".pyi"}


# Definiciones de nivel superior en SDL de GraphQL.
_GRAPHQL_SYMBOL_RE = re.compile(
    r"^\s*(?:extend\s+)?(?P<kind>type|input|interface|enum|union|scalar|schema)\s+(?P<name>[A-Za-z_]\w*)"
)


def _chunk_ranges_graphql(lines):
    """Rangos [(start,end,kind,symbol)] por definición de nivel superior en
    GraphQL SDL (type/input/interface/enum/union/scalar/schema). Las líneas
    previas a la primera definición forman un chunk 'header'."""
    marks = []
    for idx, line in enumerate(lines):
        m = _GRAPHQL_SYMBOL_RE.match(line)
        if m:
            marks.append((idx, m.group("kind"), m.group("name")))
    if not marks:
        return None

    ranges = []
    first = marks[0][0]
    if first > 0:
        ranges.append((0, first, "header", None))
    for pos, (line_idx, kind, name) in enumerate(marks):
        end = marks[pos + 1][0] if pos + 1 < len(marks) else len(lines)
        for s, e in _split_block(lines, line_idx, end):
            ranges.append((s, e, kind, name))
    return ranges


def _chunk_ranges_markdown(lines):
    """Rangos [(start,end,kind,symbol)] por sección (encabezado `#`..`######`)
    en Markdown. Ignora encabezados dentro de bloques de código cercados. El
    texto previo al primer encabezado forma un chunk 'header'."""
    marks = []
    in_fence = False
    for idx, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _MD_HEADING_RE.match(line)
        if m:
            marks.append((idx, "section", m.group(2)[:120]))
    if not marks:
        return None

    ranges = []
    first = marks[0][0]
    if first > 0:
        ranges.append((0, first, "header", None))
    for pos, (line_idx, kind, name) in enumerate(marks):
        end = marks[pos + 1][0] if pos + 1 < len(marks) else len(lines)
        for s, e in _split_block(lines, line_idx, end):
            ranges.append((s, e, kind, name))
    return ranges


_MD_EXTS = {".md", ".mdx"}
_MD_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")


def make_chunks(path, text):
    """Genera chunks con metadatos. Usa partición por símbolo para C#,
    GraphQL, TS/JS y Python; por encabezado para Markdown; bloques con
    solapamiento para el resto."""
    suffix = Path(path).suffix.lower()
    lang = LANG_BY_EXT.get(suffix, "text")
    is_test = _is_test_path(path)
    lines = text.splitlines()
    result = []

    if suffix == ".cs":
        ranges = _chunk_ranges_csharp(lines)
    elif suffix in (".graphql", ".gql"):
        ranges = _chunk_ranges_graphql(lines)
    elif suffix in _TSJS_EXTS:
        ranges = _chunk_ranges_tsjs(lines)
    elif suffix in _PY_EXTS:
        ranges = _chunk_ranges_python(lines)
    elif suffix in _MD_EXTS:
        ranges = _chunk_ranges_markdown(lines)
    else:
        ranges = None
    if ranges is None:
        ranges = []
        start = 0
        while start < len(lines):
            end = min(start + CHUNK_LINES, len(lines))
            ranges.append((start, end, "block", None))
            if end == len(lines):
                break
            start = end - OVERLAP

    for start, end, kind, symbol in ranges:
        body = "\n".join(lines[start:end]).strip()
        if not body:
            continue
        cid = hashlib.sha256(f"{path}:{start}:{body}".encode()).hexdigest()[:32]
        result.append({
            "id": cid,
            "path": path,
            "start_line": start + 1,
            "end_line": end,
            "text": body,
            "lang": lang,
            "kind": kind,
            "symbol": symbol,
            "is_test": is_test,
        })
    return result


# --------------------------------------------------------------------------- #
# Indexación
# --------------------------------------------------------------------------- #
# Lock de indexación por repositorio. Evita que dos procesos (p. ej. un hook de
# guardado y un index-all manual) escriban el índice del mismo repo a la vez.
# --------------------------------------------------------------------------- #
_LOCK_TTL = 600  # segundos; se libera solo al terminar o al expirar.


class IndexLockedError(RuntimeError):
    """El índice del repo ya está siendo actualizado por otro proceso."""


class RootUnavailableError(RuntimeError):
    """La raíz del repo no es accesible desde este proceso (p. ej. el servicio
    en Docker, que no monta los repositorios). Indexar ahí vería 0 archivos y
    borraría el índice entero."""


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


def _index_locked(client, base, root, full):
    schema_key = base + "schema"
    stored_schema = client.get(schema_key)
    # Si cambió el esquema de chunking/metadatos, forzar reindexado completo.
    if stored_schema != INDEX_SCHEMA:
        full = True

    # Precarga de metadatos de todos los archivos en un solo pipeline, para no
    # hacer un HGETALL por archivo (miles de round-trips secuenciales). En el
    # caso incremental sin cambios esto es lo que domina el tiempo total.
    known_phs = list(client.smembers(base + "files"))
    old_meta: dict[str, dict] = {}
    if known_phs:
        pipe = client.pipeline(transaction=False)
        for ph in known_phs:
            pipe.hgetall(base + "file:" + ph)
        for ph, meta in zip(known_phs, pipe.execute()):
            old_meta[ph] = meta

    seen, indexed, unchanged, skipped = set(), 0, 0, 0
    total_chunks = 0
    for path in _iter_files(root):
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
            file_key = base + "file:" + ph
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
                client.hset(file_key, "sig", sig)  # actualiza la firma
                continue
            text = safe_text(raw.decode("utf-8-sig", errors="replace"))
            chunks = make_chunks(relative, text)
            old_ids = json.loads(old.get("chunks", "[]")) if old else []
            pipe = client.pipeline()
            for chunk_id in old_ids:
                pipe.delete(base + "chunk:" + chunk_id)
            for chunk in chunks:
                pipe.set(base + "chunk:" + chunk["id"], json.dumps(chunk, ensure_ascii=False))
            pipe.hset(file_key, mapping={
                "path": relative,
                "sha256": digest,
                "sig": sig,
                "indexed_at": datetime.now(timezone.utc).isoformat(),
                "chunks": json.dumps([c["id"] for c in chunks]),
            })
            pipe.sadd(base + "files", ph)
            pipe.execute()
            indexed += 1
            total_chunks += len(chunks)
        except OSError:
            skipped += 1

    removed = 0
    # Salvaguarda: si el recorrido no vio nada pero el índice tenía archivos, es
    # casi seguro un problema de acceso (unidad desmontada, permisos), no un
    # repo vaciado. No se borra el índice.
    if not seen and len(known_phs) > 0:
        raise RootUnavailableError(
            f"El recorrido de {root} no encontró archivos elegibles pero el índice "
            f"tiene {len(known_phs)}; no se elimina nada. Use `clear` si es intencional."
        )
    for ph in known_phs:
        if ph not in seen:
            meta = old_meta.get(ph, {})
            pipe = client.pipeline()
            for chunk_id in json.loads(meta.get("chunks", "[]")):
                pipe.delete(base + "chunk:" + chunk_id)
            pipe.delete(base + "file:" + ph)
            pipe.srem(base + "files", ph)
            pipe.execute()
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


def _iter_files(root):
    """Recorre `root` podando los directorios excluidos (bin, obj, .git,
    node_modules...) en vez de descender a ellos y filtrar después. En el
    backend MFFVP el 80 % de los archivos del árbol estaban en esos
    directorios. No sigue symlinks/junctions a directorios."""
    for dirpath, dirnames, filenames in os.walk(str(root), topdown=True, followlinks=False):
        dirnames[:] = [d for d in dirnames if d.lower() not in EXCLUDED_DIRS]
        base_dir = Path(dirpath)
        for name in filenames:
            yield base_dir / name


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
    """Carga todos los chunks del índice en 2 round-trips a Valkey.

    Antes se hacía un HGETALL por archivo y un GET por chunk de forma
    secuencial (decenas de miles de round-trips). Ahora se agrupan los
    HGETALL en un pipeline y los chunks se leen con un único MGET.
    """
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


# --------------------------------------------------------------------------- #
# Búsqueda (ranking BM25-like híbrido con señales de símbolo/ruta/frase)
# --------------------------------------------------------------------------- #
# Parámetros BM25.
_BM25_K1 = 1.5
_BM25_B = 0.75


def _fnmatch_path(path, pattern):
    import fnmatch
    return fnmatch.fnmatch(path.lower(), pattern.lower())


# Caché en memoria del modelo de búsqueda por repo. El servidor MCP es un
# proceso de larga duración (stdio), así que estas estructuras sobreviven
# entre llamadas y se reconstruyen solo cuando cambia la versión del índice.
#
# Cada entrada es un "modelo BM25" precomputado una sola vez por versión de
# índice, de modo que una búsqueda no vuelve a recorrer todo el corpus:
#   _CORPUS_CACHE[repo_id] = {
#       "version": <str>,
#       "chunks":  [chunk, ...],           # metadatos de cada doc
#       "tf":      [{tok: freq}, ...],     # term-frequency por doc
#       "doc_len": [int, ...],             # longitud en tokens por doc
#       "df":      {tok: n_docs_con_tok},  # document frequency global
#       "postings":{tok: [doc_idx, ...]},  # índice invertido término -> docs
#       "avg_len": float,                  # longitud media de documento
#       "n_docs":  int,
#   }
_CORPUS_CACHE: dict[str, dict] = {}


def _index_version(client, base):
    """Versión actual del índice (string). 0 si nunca se ha indexado."""
    return client.get(base + "index_version") or "0"


def _build_model(chunks):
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


# Clave y versión del blob de modelo persistido. Si cambia la forma del modelo
# serializado, subir este sufijo invalida los blobs viejos automáticamente.
_MODEL_BLOB_VERSION = "m2"


def _model_blob_key(base, index_version):
    return f"{base}model:{_MODEL_BLOB_VERSION}:{index_version}"


def _serialize_model(model):
    payload = {
        "chunks": model["chunks"], "tf": model["tf"], "doc_len": model["doc_len"],
        "df": model["df"], "postings": model["postings"],
        "avg_len": model["avg_len"], "n_docs": model["n_docs"],
    }
    return zlib.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"), 6)


def _deserialize_model(blob):
    return json.loads(zlib.decompress(blob).decode("utf-8"))


def _persist_model(client, base, index_version, model):
    """Guarda el modelo serializado en Valkey para evitar reconstruirlo en el
    arranque del server. Se escribe como bytes crudos (clave aparte), por lo
    que requiere un cliente sin decode_responses; si falla, se ignora: el
    modelo seguirá reconstruyéndose en memoria."""
    try:
        raw_client = Redis.from_url(config.VALKEY_URL, decode_responses=False)
        key = _model_blob_key(base, index_version)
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


def _load_persisted_model(base, index_version):
    try:
        raw_client = Redis.from_url(config.VALKEY_URL, decode_responses=False)
        blob = raw_client.get(_model_blob_key(base, index_version))
        if blob:
            return _deserialize_model(blob)
    except Exception:
        pass
    return None


def _load_model(root):
    """Devuelve el modelo BM25 del repo con una jerarquía de cachés:

      1. Caché en memoria del proceso (más rápida; sobrevive entre llamadas).
      2. Blob persistido en Valkey para la versión de índice actual (evita
         recomputar el corpus en el arranque en frío del server).
      3. Reconstrucción desde los chunks + persistencia para la próxima vez.

    Cada nivel se invalida automáticamente cuando cambia `index_version`.
    """
    client, base = store(root)
    rid = repo_id(root)
    version = _index_version(client, base)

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

        model = _build_model(all_chunks(root))
        model["version"] = version
        _CORPUS_CACHE[rid] = model
        _persist_model(client, base, version, model)
        return model


_MODEL_LOCKS: dict[str, threading.Lock] = {}
_MODEL_LOCKS_GUARD = threading.Lock()


def _rid_lock(rid):
    with _MODEL_LOCKS_GUARD:
        lock = _MODEL_LOCKS.get(rid)
        if lock is None:
            lock = _MODEL_LOCKS[rid] = threading.Lock()
        return lock


def warm(root):
    """Carga (o refresca si cambió la versión) el modelo de búsqueda del repo.

    Pensado para el servicio permanente: se invoca al arrancar y de forma
    periódica para que la primera consulta tras un reindexado no pague la
    reconstrucción del modelo (~11 s en el backend MFFVP)."""
    t0 = time.perf_counter()
    model = _load_model(root)
    return {"repo_id": repo_id(root), "version": model["version"],
            "chunks": model["n_docs"],
            "seconds": round(time.perf_counter() - t0, 2)}


def loaded_repo_ids():
    return list(_CORPUS_CACHE.keys())


def index_is_stale(root):
    """True si el modelo en memoria no corresponde a la versión actual."""
    client, base = store(root)
    cached = _CORPUS_CACHE.get(repo_id(root))
    return cached is None or cached["version"] != _index_version(client, base)


def has_index(root):
    client, base = store(root)
    return client.scard(base + "files") > 0


def search(root, query, max_results=5, max_chars=10000,
           exclude_tests=False, kind=None, path_glob=None):
    """Busca fragmentos relevantes.

    Ranking híbrido:
      - BM25 sobre tokens de la query (con IDF por corpus del repo),
      - boost si el token aparece en la ruta,
      - boost fuerte si el token coincide con el nombre de símbolo del chunk,
      - boost si la frase literal de la query aparece en el cuerpo.

    Filtros opcionales:
      - exclude_tests: descarta chunks de archivos de prueba,
      - kind: 'class' | 'interface' | 'record' | 'struct' | 'enum' | 'method' ...,
      - path_glob: patrón estilo glob sobre la ruta (p. ej. 'src/Modules/Reports/**').
    """
    query_tokens = tokenize(query)
    query_terms = [t for t in query_tokens if t not in STOPWORDS] or query_tokens
    # Peso por término: los escritos por el usuario pesan 1.0; los que añade el
    # glosario español->código, menos (para que no desplacen lo que se pidió).
    weights = {t: 1.0 for t in query_terms}
    for extra in glossary.expand(query_terms):
        for part in tokenize(extra):
            weights.setdefault(part, glossary.WEIGHT)
    query_terms = list(weights)
    wants_tests = bool(_TEST_QUERY_TERMS & set(query_tokens))
    phrase = query.strip().lower()

    model = _load_model(root)
    chunks = model["chunks"]
    if not chunks:
        return {"query": query, "matched": 0, "returned": 0,
                "approx_tokens": 0, "results": []}

    tf_list = model["tf"]
    doc_len = model["doc_len"]
    df = model["df"]
    postings = model["postings"]
    avg_len = model["avg_len"]
    n_docs = model["n_docs"]

    # IDF precomputado por término de la query (una sola vez, no por documento).
    idf = {
        term: math.log(1 + (n_docs - df.get(term, 0) + 0.5) / (df.get(term, 0) + 0.5))
        for term in set(query_terms)
    }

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
    for term in query_terms:
        candidates.update(postings.get(term, ()))
    if not candidates:
        return {"query": query, "matched": 0, "returned": 0,
                "approx_tokens": 0, "results": []}

    ranked = []
    for i in candidates:
        c = chunks[i]
        if not _passes(c):
            continue
        tf = tf_list[i]
        dl = doc_len[i]
        if not dl:
            continue
        path_toks = _tokset(c["path"])
        symbol_toks = _tokset(c.get("symbol") or "")
        is_section = c.get("kind") == "section"
        score = 0.0
        matched_terms = 0.0
        for term in query_terms:
            f = tf.get(term, 0)
            if f == 0:
                continue
            w = weights[term]
            matched_terms += w
            term_idf = idf[term]
            denom = f + _BM25_K1 * (1 - _BM25_B + _BM25_B * dl / avg_len)
            score += w * term_idf * (f * (_BM25_K1 + 1)) / denom
            if _term_in(path_toks, term):
                score += w * 1.5 * term_idf
            # El símbolo de una sección Markdown es su título; reforzarlo hacía
            # que la documentación desplazara al código en consultas en español
            # (medido en eval/: MRR 0.463 -> 0.590 sin este refuerzo).
            if symbol_toks and not is_section and _term_in(symbol_toks, term):
                score += w * 3.0 * term_idf

        if score == 0:
            continue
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
            score *= 0.85 if wants_tests else _TEST_PENALTY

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

    Es el nivel 1 de la recuperación progresiva (descubrimiento); el nivel 2 es
    `search` y el nivel 3 `file_context`. Ordena por ruta/línea antes de paginar
    (`offset`, `max_symbols`), de modo que el resultado no dependa del orden de
    inserción en el índice. Las secciones de Markdown solo se incluyen con
    `include_docs=True`; `signatures=True` añade la línea de declaración.

    `layout='grouped'` (por defecto) agrupa por archivo y evita repetir la ruta
    y los nombres de campo en cada símbolo (~31 % del tamaño de 'flat', medido
    en el backend MFFVP). `layout='flat'` conserva la forma original.
    """
    max_symbols = max(1, min(int(max_symbols), 500))
    offset = max(0, int(offset))
    symbols = []
    chunks = _load_model(root)["chunks"]
    for c in chunks:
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
    ph = path_hash(normalized)
    meta = client.hgetall(base + "file:" + ph)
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
