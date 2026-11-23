<#
.SYNOPSIS
    Aprueba o rechaza una propuesta de memoria con la firma del usuario (Fase 4).
.DESCRIPTION
    1. Pide al servicio el texto canonico exacto de la propuesta y su hash.
    2. Comprueba el hash aqui y muestra el contenido que se va a firmar.
    3. Pide escribir el id de la memoria para confirmar.
    4. Firma con la clave CNG (Windows pide su contrasena) y entrega la decision.
    El servicio vuelve a verificar firma, hash, nonce y caducidad.
.EXAMPLE
    .\memory-approve.ps1 -MemoryId mem_0123...
.EXAMPLE
    .\memory-approve.ps1 -MemoryId mem_0123... -Version 2 -Reject
#>
param(
    [Parameter(Mandatory = $true)][string]$MemoryId,
    [int]$Version = 0,
    [switch]$Reject,
    [string]$Container = "context-mcp",
    [string]$KeyDir
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "memory-common.ps1")
if (-not $KeyDir) { $KeyDir = $script:MemDefaultKeyDir }
$decision = if ($Reject) { "rejected" } else { "approved" }
$verb = if ($Reject) { "RECHAZAR" } else { "APROBAR" }

$cfg = Get-MemKeyConfig $KeyDir
if (-not $cfg) { throw "No hay clave de aprobacion en $KeyDir. Ejecute memory-keygen.ps1." }
$key = Open-MemKey $cfg.key_name
if (-not $key) { throw "La clave $($cfg.key_name) no existe en el almacen CNG. Cree otra con memory-keygen.ps1." }
try {
    $pub = Get-MemPublicKey $key
    $showArgs = @("show", $MemoryId)
    if ($Version -gt 0) { $showArgs += @("--version", "$Version") }
    $s = Invoke-MemCli $Container $showArgs
    if ($s.Code -ne 0 -or -not $s.Json) { throw "No se pudo leer la propuesta: $($s.Raw)" }
    $p = $s.Json
    if ($p.state -ne "proposed") { throw "La version $($p.version) esta en '$($p.state)'; solo se deciden propuestas." }
    $hash = Get-MemSha256Hex ([Text.Encoding]::UTF8.GetBytes([string]$p.canonical))
    if ($hash -ne $p.content_hash -or -not $p.hash_ok) { throw "El hash del contenido no coincide. No se firma." }
    if ($p.active_key_id -ne $pub.key_id) { throw "La clave fijada en el servicio ($($p.active_key_id)) no es la suya ($($pub.key_id)). No se firma." }

    # Se muestra lo que se firma, decodificado del propio texto canonico.
    $c = [string]$p.canonical | ConvertFrom-Json
    Write-Host ""
    Write-Host "=== Propuesta de memoria ===" -ForegroundColor Cyan
    Write-Host "id:        $MemoryId  (version $($p.version))"
    Write-Host "alcance:   $($c.scope)"
    Write-Host "tipo:      $($c.kind)"
    Write-Host "propuesta: $($p.proposed_by)  $([DateTimeOffset]::FromUnixTimeMilliseconds([int64]$p.proposed_at).LocalDateTime)"
    Write-Host "titulo:    $($c.title)"
    Write-Host "etiquetas: $(@($c.tags) -join ', ')"
    Write-Host "--- cuerpo ---"
    Write-Host $c.body
    Write-Host "--- evidencias ---"
    foreach ($e in @($c.evidence)) { if ($e) { Write-Host ("- {0} {1} {2} {3}" -f $e.path, $e.lines, $e.sha256, $e.note) } }
    Write-Host "hash:      $hash"
    Write-Host ""
    $typed = Read-Host "Escriba el id de la memoria para $verb (vacio para cancelar)"
    if ($typed -ne $MemoryId) { Write-Host "Cancelado: no se firmo nada."; exit 2 }

    $now = Get-MemNowMs
    $payload = [ordered]@{
        v = 1; decision = $decision; memory_id = $MemoryId; version = [int]$p.version
        content_hash = $hash; nonce = (New-MemNonce); issued_at = $now; expires_at = $now + 15 * 60 * 1000
        key_id = $pub.key_id
    } | ConvertTo-Json -Compress
    Write-Host "Windows pedira la contrasena de la clave de aprobacion."
    $sig = Invoke-MemSign $key $payload
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($payload))
    $r = Invoke-MemCli $Container @("apply-decision", "--payload-b64", $b64, "--signature", $sig)
    if ($r.Code -ne 0 -or $r.Json.status -ne "ok") { throw "El servicio rechazo la decision: $($r.Raw)" }
    Write-Host "[OK  ] memoria $MemoryId version $($r.Json.version): $($r.Json.state)" -ForegroundColor Green
}
finally { $key.Dispose() }
