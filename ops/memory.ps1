# memory: Memory Engine de context y su salud en doctor (Fase 10: sale de ai-context.ps1).

function Test-MemoryKey {
    # Clave fijada = clave publica montada = clave CNG del usuario.
    param($Stack)
    $ks = Invoke-MemCli $Stack.App @("key-status")
    if ($ks.Code -ne 0 -or -not $ks.Json) { Write-Result "FAIL" "memory: key-status no responde ($($ks.Raw))"; return $false }
    $active = $ks.Json.active
    if (-not $active) { Write-Result "WARN" "memory: no hay clave de aprobacion fijada (.\ai-context.ps1 memory -Keygen)"; return $true }
    $cfg = Get-MemKeyConfig $script:MemDefaultKeyDir
    $local = $null
    if ($cfg) {
        $k = Open-MemKey $cfg.key_name
        if ($k) { try { $local = (Get-MemPublicKey $k).key_id } finally { $k.Dispose() } }
    }
    if (-not $ks.Json.file.matches_active) { Write-Result "FAIL" "memory: la clave publica montada no coincide con la fijada ($($active.key_id))" }
    elseif (-not $local) { Write-Result "FAIL" "memory: la clave privada de aprobacion no existe en este usuario (no se podra aprobar)" }
    elseif ($local -ne $active.key_id) { Write-Result "FAIL" "memory: la clave privada local ($local) no es la fijada ($($active.key_id))" }
    else { Write-Result "OK" "memory: clave de aprobacion fijada y presente ($($active.key_id.Substring(0, 16))...)" }
    $true
}

function Test-MemoryHealth {
    # doctor: clave, auditoria encadenada intacta, toda memoria aprobada con firma valida,
    # decisiones de las ultimas 24 h, memorias desactualizadas y grafos.
    param($Stack)
    . (Join-Path (Join-Path $Stack.Dir "scripts") "memory-common.ps1")
    if (-not (Test-MemoryKey $Stack)) { return }
    $au = Invoke-MemCli $Stack.App @("verify-audit")
    if ($au.Code -ne 0 -or -not $au.Json) { Write-Result "FAIL" "memory: verify-audit no responde ($($au.Raw))" }
    elseif (-not $au.Json.ok) { Write-Result "FAIL" "memory: auditoria rota en la entrada $($au.Json.broken_at)" }
    else { Write-Result "OK" "memory: auditoria encadenada intacta ($($au.Json.entries) entradas)" }
    $st = Invoke-MemCli $Stack.App @("stats")
    if ($st.Code -ne 0 -or -not $st.Json) { Write-Result "FAIL" "memory: stats no responde ($($st.Raw))" }
    elseif ($st.Json.approved_memories -ne $st.Json.approved_verified) {
        Write-Result "FAIL" "memory: $($st.Json.approved_memories - $st.Json.approved_verified) memorias marcadas como aprobadas sin firma valida"
    }
    else { Write-Result "OK" "memory: $($st.Json.approved_verified) memorias aprobadas, todas con firma valida" }
    $rc = $st.Json.recent_24h
    if ($rc) {
        $lvl = if (([int]$rc.approved + [int]$rc.revoked) -gt 0) { "WARN" } else { "OK" }
        Write-Result $lvl "memory: ultimas 24 h: $($rc.approved) aprobadas, $($rc.rejected) rechazadas, $($rc.revoked) revocadas (revise que las esperaba)"
    }
    $sl = Invoke-AppPython $Stack @("invalidation_engine", "stale")
    $stale = @($sl.Json | Where-Object { $_ })
    if ($sl.Code -ne 0 -or -not $sl.Parsed) { Write-Result "FAIL" "invalidation: no responde ($($sl.Raw))" }
    elseif ($stale.Count -gt 0) { Write-Result "WARN" "invalidation: $($stale.Count) memorias aprobadas desactualizadas (.\ai-context.ps1 memory -Stale)" }
    else { Write-Result "OK" "invalidation: ninguna memoria aprobada desactualizada" }
    $gs = Invoke-AppPython $Stack @("graph_engine", "stats")
    if ($gs.Code -ne 0) { Write-Result "FAIL" "graph: no responde ($($gs.Raw))"; return }
    $builds = @($gs.Json | Where-Object { $_ })
    $edges = ($builds | Measure-Object -Property edges -Sum).Sum
    $detail = ($builds | ForEach-Object {
        $used = if ($_.last_used_at) { Format-LedgerTime $_.last_used_at } else { "nunca" }
        "$($_.project) ($($_.edges) aristas, usado $used)" }) -join "; "
    Write-Result "INFO" "graph: $($builds.Count) grafos, $([int]$edges) aristas en total$(if ($detail) { ": $detail" })"
}

function Show-StaleMemories {
    param($Stack)
    $r = Invoke-AppPython $Stack @("invalidation_engine", "stale")
    if ($r.Code -ne 0) { Write-Result "FAIL" "memory -Stale: $($r.Raw)"; exit 1 }
    $rows = @($r.Json | Where-Object { $_ })
    if ($rows.Count -eq 0) { Write-Result "OK" "ninguna memoria aprobada esta desactualizada"; return }
    foreach ($m in $rows) {
        Write-Host ("{0}  v{1}  {2}  {3}" -f $m.memory_id, $m.version, $m.scope, $m.title) -ForegroundColor Yellow
        foreach ($x in @($m.reasons)) {
            $now = if ($x.actual) { $x.actual.Substring(0, 12) + "..." } else { "(ya no esta en el indice)" }
            Write-Host ("    {0}:{1}  ligado {2}...  ahora {3}" -f $x.project, $x.path, $x.expected.Substring(0, 12), $now)
        }
    }
    Write-Host "Para revalidar: proponer una version nueva (memory_propose_tool con memory_id) y aprobarla."
}

function Show-Memory {
    param($Stack)
    $cli = @("show", $Show)
    if ($Version -gt 0) { $cli += @("--version", "$Version") }
    $r = Invoke-MemCli $Stack.App $cli
    if ($r.Code -ne 0 -or -not $r.Json) { Write-Result "FAIL" "memory: $($r.Raw)"; exit 1 }
    $c = [string]$r.Json.canonical | ConvertFrom-Json
    Write-Host ("{0}  version {1}  estado={2}  alcance={3}  tipo={4}" -f $Show, $r.Json.version, $r.Json.state, $c.scope, $c.kind)
    Write-Host "titulo: $($c.title)"
    Write-Host "etiquetas: $(@($c.tags) -join ', ')"
    Write-Host $c.body
    foreach ($e in @($c.evidence)) { if ($e) { Write-Host ("- {0} {1} {2} {3}" -f $e.path, $e.lines, $e.sha256, $e.note) } }
}

function Show-PendingMemories {
    param($Stack)
    $r = Invoke-MemCli $Stack.App @("pending", "--limit", "$Limit")
    if ($r.Code -ne 0) { Write-Result "FAIL" "memory: $($r.Raw)"; exit 1 }
    # "[]" llega como $null desde ConvertFrom-Json en PowerShell 5.1.
    $rows = @($r.Json | Where-Object { $_ })
    if ($rows.Count -eq 0) { Write-Result "OK" "no hay propuestas de memoria pendientes"; return }
    $rows | Select-Object memory_id, version, scope, kind, title, proposed_by,
        @{ n = "propuesta"; e = { Format-LedgerTime $_.proposed_at } } |
        Format-Table -AutoSize -Wrap | Out-String -Width 220 | Write-Host
}

function Invoke-Memory {
    $s = $Stacks["context"]
    Assert-AppRunning $s
    $scripts = Join-Path $s.Dir "scripts"
    if ($Keygen) {
        & (Join-Path $scripts "memory-keygen.ps1") -Container $s.App -Rotate:$Rotate -NoPassword:$NoPassword
        return
    }
    if ($Revoke) {
        if ($Approve -or $Reject) { throw "Use -Revoke solo." }
        & (Join-Path $scripts "memory-approve.ps1") -MemoryId $Revoke -Version $Version -Revoke -Note $Note -Container $s.App
        return
    }
    if ($Approve -or $Reject) {
        if ($Approve -and $Reject) { throw "Use -Approve o -Reject, no ambos." }
        $id = if ($Approve) { $Approve } else { $Reject }
        & (Join-Path $scripts "memory-approve.ps1") -MemoryId $id -Version $Version -Reject:([bool]$Reject) -Container $s.App
        return
    }
    . (Join-Path $scripts "memory-common.ps1")
    if ($Stale) { Show-StaleMemories $s }
    elseif ($Show) { Show-Memory $s }
    else { Show-PendingMemories $s }
}
