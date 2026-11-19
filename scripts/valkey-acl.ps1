<#
.SYNOPSIS
    Genera el ACL de minimo privilegio de Valkey para el MCP.
.DESCRIPTION
    - Asegura VALKEY_MCP_PASSWORD en .env (lo genera si falta; nunca se imprime).
    - Genera valkey/users.acl con SOLO hashes SHA-256 (sin contrasenas en claro):
        * default : conserva la contrasena actual (VALKEY_PASSWORD) y todos los
                    permisos, para healthcheck, administracion y reversion.
        * repoctx : usuario del MCP. Solo las claves "<prefijo>:*", sin canales
                    pub/sub y solo los comandos que usa repo_context.
    docker-compose.yml monta el archivo (--aclfile). Tras regenerarlo hay que
    recrear Valkey: docker compose -p fvp-context up -d --force-recreate valkey
    (ver README, seccion "ACL de Valkey").
#>
param([string]$Prefix = "repoctx:v1")
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$envFile = Join-Path $root ".env"

function Get-EnvValue([string]$name) {
    $m = Select-String -Path $envFile -Pattern "^$name=(.*)$" | Select-Object -First 1
    if ($m) { $m.Matches[0].Groups[1].Value } else { $null }
}
function Get-Sha256Hex([string]$text) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($text)) | ForEach-Object { $_.ToString("x2") }) }
    finally { $sha.Dispose() }
}

$defaultPw = Get-EnvValue "VALKEY_PASSWORD"
if (-not $defaultPw) { throw "VALKEY_PASSWORD no esta definido en .env" }

$mcpPw = Get-EnvValue "VALKEY_MCP_PASSWORD"
if (-not $mcpPw) {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $mcpPw = -join ($bytes | ForEach-Object { $_.ToString("x2") })
    $raw = Get-Content $envFile -Raw
    if (-not $raw.EndsWith("`n")) { $raw += "`n" }
    $raw += "VALKEY_MCP_PASSWORD=$mcpPw`n"
    [IO.File]::WriteAllText($envFile, $raw, (New-Object Text.UTF8Encoding $false))
    Write-Host "VALKEY_MCP_PASSWORD generado y guardado en .env (no se muestra)."
}

# Comandos que usa repo_context (inventario del codigo): PING GET SET DEL MGET
# SMEMBERS SCARD SADD SREM HSET HGETALL INCRBY EVAL SCAN, MULTI/EXEC (pipelines
# transaccionales) y CLIENT SETINFO (lo envia redis-py al conectar).
# pg_cache_mcp (indice semantico del esquema) agrega los de valkey-search:
# FT.CREATE FT.SEARCH FT.DROPINDEX FT.INFO FT._LIST.
$commands = @(
    "+ping", "+get", "+set", "+del", "+mget", "+smembers", "+scard", "+sadd",
    "+srem", "+hset", "+hgetall", "+incr", "+incrby", "+eval", "+scan",
    "+multi", "+exec", "+discard", "+client|setinfo",
    "+ft.create", "+ft.search", "+ft.dropindex", "+ft.info", "+ft._list"
) -join " "

$dir = Join-Path $root "valkey"
New-Item -ItemType Directory -Force $dir | Out-Null
$lines = @(
    "user default on #$(Get-Sha256Hex $defaultPw) ~* &* +@all",
    "user repoctx on #$(Get-Sha256Hex $mcpPw) ~${Prefix}:* ~pgmcp:v1:* resetchannels -@all $commands"
)
[IO.File]::WriteAllText((Join-Path $dir "users.acl"), (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))
Write-Host "Generado valkey/users.acl (solo hashes). Usuarios: default, repoctx."
