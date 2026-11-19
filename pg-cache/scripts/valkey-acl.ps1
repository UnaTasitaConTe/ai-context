<#
.SYNOPSIS
    Genera el ACL de minimo privilegio del Valkey del stack pg-cache.
.DESCRIPTION
    - Asegura VALKEY_PASSWORD y VALKEY_PG_PASSWORD en .env (los genera si faltan;
      nunca se imprimen).
    - Genera valkey/users.acl con SOLO hashes SHA-256 (sin contrasenas en claro):
        * default : todos los permisos (healthcheck, administracion, backup).
        * pgmcp   : usuario del MCP. Solo las claves "<prefijo>:*", sin canales
                    pub/sub y solo los comandos que usa pg_cache_mcp (cache
                    GET/SET/DEL/SCAN/INCR e indice semantico FT.*).
    compose.yml monta el archivo (--aclfile).
#>
param([string]$Prefix = "pgmcp:v1")
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$envFile = Join-Path $root ".env"
if (-not (Test-Path $envFile)) { New-Item -ItemType File $envFile | Out-Null }

function Get-EnvValue([string]$name) {
    $m = Select-String -Path $envFile -Pattern "^$name=(.*)$" | Select-Object -First 1
    if ($m) { $m.Matches[0].Groups[1].Value } else { $null }
}
function Get-Sha256Hex([string]$text) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($text)) | ForEach-Object { $_.ToString("x2") }) }
    finally { $sha.Dispose() }
}
function Ensure-Secret([string]$name) {
    $value = Get-EnvValue $name
    if ($value) { return $value }
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $value = -join ($bytes | ForEach-Object { $_.ToString("x2") })
    $raw = Get-Content $envFile -Raw
    if ($raw -and -not $raw.EndsWith("`n")) { $raw += "`n" }
    $raw += "$name=$value`n"
    [IO.File]::WriteAllText($envFile, $raw, (New-Object Text.UTF8Encoding $false))
    Write-Host "$name generado y guardado en .env (no se muestra)."
    return $value
}

$defaultPw = Ensure-Secret "VALKEY_PASSWORD"
$pgPw = Ensure-Secret "VALKEY_PG_PASSWORD"

# Comandos que usa pg_cache_mcp: PING GET SET DEL MGET SCAN INCR/INCRBY (redis-py envia
# INCR como INCRBY) HSET, CLIENT SETINFO (lo envia redis-py al conectar) y los de
# valkey-search: FT.CREATE FT.SEARCH FT.DROPINDEX FT.INFO FT._LIST.
$commands = @(
    "+ping", "+get", "+set", "+del", "+mget", "+scan", "+incr", "+incrby", "+hset",
    "+client|setinfo",
    "+ft.create", "+ft.search", "+ft.dropindex", "+ft.info", "+ft._list"
) -join " "

$dir = Join-Path $root "valkey"
New-Item -ItemType Directory -Force $dir | Out-Null
$lines = @(
    "user default on #$(Get-Sha256Hex $defaultPw) ~* &* +@all",
    "user pgmcp on #$(Get-Sha256Hex $pgPw) ~${Prefix}:* resetchannels -@all $commands"
)
[IO.File]::WriteAllText((Join-Path $dir "users.acl"), (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))
Write-Host "Generado valkey/users.acl (solo hashes). Usuarios: default, pgmcp."
