// Formateador para hooks de agentes (Claude Code, Kiro u otros), independiente de sus carpetas.
//
// Uso: el hook del cliente ejecuta `node <ruta>/formatear.js` y le pasa por stdin el JSON del
// evento de herramienta; el archivo sale de `tool_input.file_path` (Claude Code) o de
// `tool_input.path` / `path` (Kiro). Nunca hace fallar el hook: si falta una herramienta o el
// formateo falla, lo informa por stderr y termina con código 0.
//
// Variables de entorno opcionales:
//   FORMATEAR_OMITIR  extensiones a no formatear, separadas por comas. Por defecto
//                     ".md,.json,.yml,.yaml": documentación y configuración no se reformatean
//                     enteras por editar una línea. Vacía (FORMATEAR_OMITIR=) formatea todo.
//   PRETTIER          comando de Prettier (por defecto `prettier`)
//   CSHARPIER         ruta de csharpier.exe (por defecto %USERPROFILE%\.dotnet\tools\csharpier.exe)
//   PERL              ruta de perl.exe (por defecto la de Git for Windows)
//   PG_FORMAT_DIR     carpeta de pgFormatter (por defecto vendor/pgFormatter-5.6 junto a este archivo)
const fs = require("fs");
const path = require("path");
const { execFileSync, execSync } = require("child_process");

const PERL = process.env.PERL || "C:\\Program Files\\Git\\usr\\bin\\perl.exe";
const PG_FORMAT_DIR =
  process.env.PG_FORMAT_DIR ||
  path.join(__dirname, "vendor", "pgFormatter-5.6");
const CSHARPIER =
  process.env.CSHARPIER ||
  path.join(process.env.USERPROFILE || "", ".dotnet", "tools", "csharpier.exe");
const PRETTIER = process.env.PRETTIER || "prettier";
const OMITIR = new Set(
  (process.env.FORMATEAR_OMITIR ?? ".md,.json,.yml,.yaml")
    .split(",")
    .map((e) => e.trim().toLowerCase())
    .filter(Boolean),
);

function formatPrettier(file) {
  execSync(`${PRETTIER} --write "${file}"`, {
    stdio: ["ignore", "ignore", "inherit"],
  });
}

function formatSql(file) {
  const pgFormat = path.join(PG_FORMAT_DIR, "pg_format");
  if (!fs.existsSync(PERL) || !fs.existsSync(pgFormat)) {
    throw new Error(`pgFormatter no disponible (${PERL}, ${pgFormat})`);
  }
  execFileSync(
    PERL,
    [
      "-I",
      path.join(PG_FORMAT_DIR, "lib"),
      pgFormat,
      "-s",
      "4",
      "-u",
      "2",
      "--type-case",
      "2",
      "--keep-newline",
      "--no-extra-line",
      "-i",
      file,
    ],
    { stdio: ["ignore", "ignore", "inherit"] },
  );
}

function formatCSharp(file) {
  if (!fs.existsSync(CSHARPIER)) {
    throw new Error(`CSharpier no disponible (${CSHARPIER})`);
  }
  execFileSync(CSHARPIER, ["format", file], {
    stdio: ["ignore", "ignore", "inherit"],
  });
}

const formatters = {
  ".js": formatPrettier,
  ".ts": formatPrettier,
  ".jsx": formatPrettier,
  ".tsx": formatPrettier,
  ".html": formatPrettier,
  ".css": formatPrettier,
  ".json": formatPrettier,
  ".md": formatPrettier,
  ".yml": formatPrettier,
  ".yaml": formatPrettier,
  ".sql": formatSql,
  ".cs": formatCSharp,
};

let input = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => (input += chunk));
process.stdin.on("end", () => {
  try {
    const data = JSON.parse(input || "{}");
    const toolInput = data.tool_input || {};
    const file = toolInput.file_path || toolInput.path || data.path;
    if (!file || !fs.existsSync(file)) return;
    const ext = path.extname(file).toLowerCase();
    const format = formatters[ext];
    if (format && !OMITIR.has(ext)) format(file);
  } catch (e) {
    console.error(`formatear: ${e.message}`);
  }
  process.exitCode = 0;
});
