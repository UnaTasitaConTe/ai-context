<#
.SYNOPSIS
    Crea (o rota) la clave de aprobacion de memorias y la fija en context-mcp (Fase 4).
.DESCRIPTION
    Ejecutelo usted, en su terminal. Windows abrira un dialogo: elija el nivel de
    seguridad Alto y defina una contrasena. Esa contrasena se pedira en CADA aprobacion
    y no debe escribirse nunca en un dialogo que usted no haya provocado.

    Sin -Rotate: crea la clave, publica la clave publica en %LOCALAPPDATA%\ai-context\
    y pide al servicio que la fije (solo si no hay ninguna fijada). Compruebe que la
    huella mostrada coincide: si el servicio ya tenia otra clave fijada, se detiene.

    -Rotate: crea una clave nueva y la entrega firmada por la actual (se piden las dos
    contrasenas). Si el servicio la acepta, borra la clave anterior.

    -NoPassword (Fase 8): la clave nueva no pide contrasena; las aprobaciones se confirman
    en el dialogo de permiso de Claude Code o Kiro (memory_approve_tool del shim).
#>
param(
    [switch]$Rotate,
    [switch]$NoPassword,
    [string]$Container = "context-mcp",
    [string]$KeyDir
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "memory-common.ps1")
if (-not $KeyDir) { $KeyDir = $script:MemDefaultKeyDir }

$cfg = Get-MemKeyConfig $KeyDir
$old = if ($cfg) { Open-MemKey $cfg.key_name } else { $null }
if ($Rotate -and -not $old) { throw "No hay una clave actual que rotar en $KeyDir." }
if (-not $Rotate -and $old) { throw "Ya existe la clave $($cfg.key_name) (huella $($cfg.key_id)). Use -Rotate para cambiarla." }

$name = "ai-context-memory-approver-" + (Get-Date -Format "yyyyMMddHHmmss")
if ($NoPassword) { Write-Host "Creando la clave $name SIN contrasena." }
else { Write-Host "Creando la clave $name. Elija el nivel de seguridad ALTO y defina una contrasena." }
$new = New-MemKey $name -NoPassword:$NoPassword
try {
    $pub = Get-MemPublicKey $new
    if ($Rotate) {
        $oldPub = Get-MemPublicKey $old
        $now = Get-MemNowMs
        $payload = [ordered]@{
            v = 1; action = "rotate_key"; new_key = [ordered]@{ x = $pub.x; y = $pub.y }
            nonce = (New-MemNonce); issued_at = $now; expires_at = $now + 15 * 60 * 1000; key_id = $oldPub.key_id
        } | ConvertTo-Json -Compress
        Write-Host "Firmando la rotacion con la clave ACTUAL ($($oldPub.key_id)). Escriba su contrasena actual."
        $sig = Invoke-MemSign $old $payload
        $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($payload))
        $r = Invoke-MemCli $Container @("rotate-key", "--payload-b64", $b64, "--signature", $sig)
        if ($r.Code -ne 0 -or $r.Json.status -ne "rotated" -or $r.Json.key_id -ne $pub.key_id) {
            throw "El servicio rechazo la rotacion: $($r.Raw)"
        }
        Write-MemPublicKey $KeyDir $pub $name
        $old.Delete()
        $old = $null
        Write-Host "[OK  ] clave rotada: $($oldPub.key_id) -> $($pub.key_id). La clave anterior se borro."
    }
    else {
        Write-MemPublicKey $KeyDir $pub $name
        $r = Invoke-MemCli $Container @("pin-key")
        if ($r.Code -ne 0 -or $r.Json.key_id -ne $pub.key_id) {
            throw "El servicio no fijo esta clave: $($r.Raw). Si ya habia otra fijada, NO es la suya: revise antes de seguir."
        }
        Write-Host "[OK  ] clave creada y fijada. Huella: $($pub.key_id)"
    }
    $new.Dispose()
    $new = $null
}
finally {
    if ($new) {
        # Algo fallo antes de quedar en uso: se borra la clave nueva y, si era la primera,
        # los archivos publicados (en una rotacion fallida se conservan los de la anterior).
        try { $new.Delete() } catch { }
        if (-not $Rotate) {
            foreach ($f in "memory-approver.pub.json", "memory-approver.key.json") {
                $path = Join-Path $KeyDir $f
                if (Test-Path $path) { Remove-Item -LiteralPath $path -Force }
            }
        }
    }
    if ($old) { $old.Dispose() }
}
