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

    -Confirmed (Fase 8): lo usa memory_approve_tool del shim cuando el usuario ya confirmo en
    el dialogo de permiso de Claude Code o Kiro. No muestra ni pregunta nada; exige que
    -ExpectTitleB64 (titulo en base64 UTF-8) coincida con el titulo de la propuesta y
    escribe el resultado como JSON en una sola linea.
#>
param(
    [Parameter(Mandatory = $true)][string]$MemoryId,
    [int]$Version = 0,
    [switch]$Reject,
    [string]$Container = "context-mcp",
    [string]$KeyDir,
    [switch]$Confirmed,
    [string]$ExpectTitleB64,
    # Fase 9: revocar la version aprobada vigente; -Note (o -NoteB64 desde el shim) es el motivo.
    [switch]$Revoke,
    [string]$Note,
    [string]$NoteB64
)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "memory-common.ps1")
if (-not $KeyDir) { $KeyDir = $script:MemDefaultKeyDir }
if ($Reject -and $Revoke) { throw "Use -Reject o -Revoke, no ambos." }
$decision = if ($Revoke) { "revoked" } elseif ($Reject) { "rejected" } else { "approved" }
$verb = if ($Revoke) { "REVOCAR" } elseif ($Reject) { "RECHAZAR" } else { "APROBAR" }
if ($NoteB64) { $Note = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($NoteB64)) }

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
    $expectedState = if ($Revoke) { "approved" } else { "proposed" }
    if ($p.state -ne $expectedState) {
        if ($Revoke) { throw "La version $($p.version) esta en '$($p.state)'; solo se revoca la version aprobada vigente." }
        throw "La version $($p.version) esta en '$($p.state)'; solo se deciden propuestas."
    }
    $hash = Get-MemSha256Hex ([Text.Encoding]::UTF8.GetBytes([string]$p.canonical))
    if ($hash -ne $p.content_hash -or -not $p.hash_ok) { throw "El hash del contenido no coincide. No se firma." }
    if ($p.active_key_id -ne $pub.key_id) { throw "La clave fijada en el servicio ($($p.active_key_id)) no es la suya ($($pub.key_id)). No se firma." }

    # Se muestra lo que se firma, decodificado del propio texto canonico.
    $c = [string]$p.canonical | ConvertFrom-Json
    if ($Confirmed) {
        if (-not $ExpectTitleB64) { throw "-Confirmed requiere -ExpectTitleB64." }
        $expected = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($ExpectTitleB64))
        if ($expected -cne [string]$c.title) { throw "El titulo confirmado no coincide con el de la propuesta. No se firma." }
    }
    else {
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
    }

    $now = Get-MemNowMs
    $fields = [ordered]@{
        v = 1; decision = $decision; memory_id = $MemoryId; version = [int]$p.version
        content_hash = $hash; nonce = (New-MemNonce); issued_at = $now; expires_at = $now + 15 * 60 * 1000
        key_id = $pub.key_id
    }
    if ($Revoke -and $Note) { $fields["reason"] = $Note }
    $payload = $fields | ConvertTo-Json -Compress
    if (-not $Confirmed) { Write-Host "Windows pedira la contrasena de la clave si esta protegida." }
    $sig = Invoke-MemSign $key $payload
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($payload))
    $r = Invoke-MemCli $Container @("apply-decision", "--payload-b64", $b64, "--signature", $sig)
    if ($r.Code -ne 0 -or $r.Json.status -ne "ok") { throw "El servicio rechazo la decision: $($r.Raw)" }
    if ($Confirmed) {
        [Console]::Out.WriteLine((@{ status = "ok"; memory_id = $MemoryId; version = [int]$r.Json.version; state = [string]$r.Json.state } | ConvertTo-Json -Compress))
    }
    else { Write-Host "[OK  ] memoria $MemoryId version $($r.Json.version): $($r.Json.state)" -ForegroundColor Green }
}
finally { $key.Dispose() }
