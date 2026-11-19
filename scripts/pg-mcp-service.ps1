<#
.SYNOPSIS
    Servicio permanente (en caliente) del MCP postgres-cache, en el HOST.
.DESCRIPTION
    Corre en el host (no en Docker) porque el tunel a PostgreSQL escucha solo en
    127.0.0.1 del host. Escucha en 127.0.0.1:8849 (streamable-http, token Bearer).
    Acciones:
      start            arranca en segundo plano (oculto) y espera /healthz
      stop             lo detiene
      status           estado y salud
      install-autostart  tarea programada al iniciar sesion (usuario actual, sin admin)
      remove-autostart   quita la tarea
#>
param([Parameter(Position = 0)][ValidateSet("start", "stop", "status", "install-autostart", "remove-autostart")][string]$Action = "status")
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$envFile = Join-Path $root ".env"
$taskName = "ai-context-pg-mcp"
$logDir = Join-Path $root "logs"
$pidFile = Join-Path $root ".cache\pg-mcp.pid"

function Get-EnvValue([string]$name) {
    $m = Select-String -Path $envFile -Pattern "^$name=(.*)$" | Select-Object -First 1
    if ($m) { $m.Matches[0].Groups[1].Value } else { $null }
}
function Ensure-Token {
    if (-not (Get-EnvValue "PG_MCP_AUTH_TOKEN")) {
        $bytes = New-Object byte[] 32
        [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        $tok = -join ($bytes | ForEach-Object { $_.ToString("x2") })
        $raw = Get-Content $envFile -Raw
        if (-not $raw.EndsWith("`n")) { $raw += "`n" }
        $raw += "PG_MCP_AUTH_TOKEN=$tok`n"
        [IO.File]::WriteAllText($envFile, $raw, (New-Object Text.UTF8Encoding $false))
        Write-Host "PG_MCP_AUTH_TOKEN generado y guardado en .env (no se muestra)."
    }
}
function Test-Health {
    $port = (Get-EnvValue "PG_MCP_HTTP_PORT"); if (-not $port) { $port = 8849 }
    try { (Invoke-WebRequest "http://127.0.0.1:$port/healthz" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200 } catch { $false }
}
function Get-ServicePid {
    if (Test-Path $pidFile) {
        $p = [int](Get-Content $pidFile)
        if (Get-Process -Id $p -ErrorAction SilentlyContinue) { return $p }
    }
    $null
}

switch ($Action) {
    "start" {
        if (Test-Health) { Write-Host "Ya esta en ejecucion."; return }
        Ensure-Token
        New-Item -ItemType Directory -Force $logDir, (Split-Path $pidFile) | Out-Null
        $env:PG_MCP_TRANSPORT = "streamable-http"
        $p = Start-Process -FilePath "uv" -WindowStyle Hidden -PassThru -WorkingDirectory $root `
            -ArgumentList @("run", "--extra", "postgres", "python", "-m", "pg_cache_mcp.server") `
            -RedirectStandardError (Join-Path $logDir "pg-mcp.log") -RedirectStandardOutput (Join-Path $logDir "pg-mcp.out.log")
        $p.Id | Set-Content $pidFile
        1..30 | ForEach-Object { if (-not (Test-Health)) { Start-Sleep -Milliseconds 500 } }
        if (Test-Health) { Write-Host "OK: postgres-cache en caliente (pid $($p.Id))." } else { throw "No respondio /healthz; revise logs\pg-mcp.log" }
    }
    "stop" {
        $p = Get-ServicePid
        if ($p) {
            # uv lanza python como hijo: se detiene el arbol completo.
            & taskkill /PID $p /T /F | Out-Null
            Remove-Item $pidFile -ErrorAction SilentlyContinue
            Write-Host "Detenido."
        } else { Write-Host "No estaba en ejecucion (segun pid file)." }
    }
    "status" {
        Write-Host ("Salud: " + $(if (Test-Health) { "OK" } else { "caido" }) + " | pid: " + $(if (Get-ServicePid) { Get-ServicePid } else { "-" }))
    }
    "install-autostart" {
        Ensure-Token
        $act = New-ScheduledTaskAction -Execute "powershell.exe" -WorkingDirectory $root `
            -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSCommandPath`" start"
        $trg = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
        Register-ScheduledTask -TaskName $taskName -Action $act -Trigger $trg -Force `
            -Description "Inicia el MCP postgres-cache (ai-context) al iniciar sesion" | Out-Null
        Write-Host "Tarea '$taskName' registrada (al iniciar sesion)."
    }
    "remove-autostart" {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "Tarea eliminada."
    }
}
