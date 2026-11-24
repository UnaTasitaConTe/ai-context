# ledger: Execution Ledger de context (Fase 10: sale de ai-context.ps1).

function Show-LedgerOperation {
    param($j)
    Write-Host ("{0}  {1}  clase={2}  estado={3}  scope={4}" -f $j.id, $j.operation_type, $j.op_class, $j.state, $j.scope)
    Write-Host ("clave={0}  cliente={1}  resumen={2}" -f $j.idempotency_key, $j.client, $j.summary)
    if ($j.result) { Write-Host "resultado: $($j.result)" }
    $j.attempts | Select-Object attempt_no, fencing_token, state, holder,
        @{ n = "lease_hasta"; e = { Format-LedgerTime $_.lease_expires_at } },
        @{ n = "fin"; e = { Format-LedgerTime $_.ended_at } }, error |
        Format-Table -AutoSize | Out-String -Width 200 | Write-Host
    $j.events | Select-Object @{ n = "fecha"; e = { Format-LedgerTime $_.at } }, type, from_state, to_state, actor,
        @{ n = "detalle"; e = { if ($_.detail) { $_.detail | ConvertTo-Json -Compress } } } |
        Format-Table -AutoSize -Wrap | Out-String -Width 200 | Write-Host
}

function Invoke-Ledger {
    $s = $Stacks["context"]
    Assert-AppRunning $s
    if ($Resolve -and -not $Operation) { throw "-Resolve requiere -Operation <id>." }
    if ($Resolve -and -not $Note) { throw "-Resolve requiere -Note con la evidencia o el motivo." }
    $cli = @("execution_ledger")
    if ($Resolve) { $cli += @("resolve", $Operation, "--as", $Resolve, "--note", $Note) }
    elseif ($Operation) { $cli += @("show", $Operation) }
    else {
        $cli += @("list", "--limit", "$Limit")
        if ($State) { $cli += @("--state", $State) }
        if ($All) { $cli += "--all" }
    }
    $r = Invoke-AppPython $s $cli
    $j = $r.Json
    if ($r.Code -ne 0 -or -not $r.Parsed) {
        $msg = if ($j -and $j.message) { "$($j.code): $($j.message)" } else { $r.Raw }
        Write-Result "FAIL" "ledger: $msg"
        exit 1
    }
    if ($Resolve) { Write-Result "OK" "operacion $($j.operation_id) resuelta como $($j.state) (actor=human)"; return }
    if ($Operation) { Show-LedgerOperation $j; return }
    $rows = @($j)
    if ($rows.Count -eq 0) {
        $what = if ($State) { "en estado $State" } elseif ($All) { "registradas" } else { "que necesiten atencion" }
        Write-Result "OK" "no hay operaciones $what"
        return
    }
    $rows | Select-Object id, scope, operation_type, op_class, state, client,
        @{ n = "actualizada"; e = { Format-LedgerTime $_.updated_at } }, summary |
        Format-Table -AutoSize -Wrap | Out-String -Width 220 | Write-Host
}
