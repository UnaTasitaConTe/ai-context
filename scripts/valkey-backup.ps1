<#
.SYNOPSIS
    Respalda los datos de Valkey (RDB) antes de cambios de configuracion.
.DESCRIPTION
    Ejecuta BGSAVE, espera a que termine y copia dump.rdb a
    backups\valkey-<fecha>\. No borra ni modifica datos. La contrasena se lee de
    .env y no aparece en la linea de comandos.
.EXAMPLE
    .\valkey-backup.ps1
#>
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$dest = Join-Path $root ("backups\valkey-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
New-Item -ItemType Directory -Force $dest | Out-Null

$py = @'
import time
from redis import Redis
# BGSAVE es administrativo: se usa el usuario default (VALKEY_PASSWORD), no el
# usuario del MCP (VALKEY_URL puede apuntar a `repoctx`, sin ese permiso).
from repo_context import config  # noqa: F401  (carga .env)
import os
r = Redis(host="127.0.0.1", port=6379, password=os.environ["VALKEY_PASSWORD"])
before = r.lastsave()
r.bgsave()
for _ in range(120):
    if r.lastsave() != before and not r.info("persistence").get("rdb_bgsave_in_progress"):
        break
    time.sleep(1)
else:
    raise SystemExit("BGSAVE no termino a tiempo")
print("BGSAVE ok; keys =", r.dbsize())
'@
$py | uv run --project $root python -
if ($LASTEXITCODE -ne 0) { throw "BGSAVE fallo" }
docker cp repo-context-valkey:/data/dump.rdb (Join-Path $dest "dump.rdb")
if ($LASTEXITCODE -ne 0) { throw "docker cp fallo" }
Get-Item (Join-Path $dest "dump.rdb") | Select-Object FullName, Length
