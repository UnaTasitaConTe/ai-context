# start, stop, status y logs de los stacks (Fase 10: sale de ai-context.ps1).

function Start-Stack {
    param($Stack)
    Assert-StackFiles $Stack
    foreach ($c in @($Stack.Valkey, $Stack.App)) {
        $i = Get-ContainerInfo $c
        if ($i -and $i.Project -ne $Stack.Project) {
            throw "El contenedor $c existe y pertenece al proyecto '$($i.Project)', no a '$($Stack.Project)'. Retire el stack anterior sin borrar volumenes antes de iniciar este."
        }
    }
    Write-Host "== start $($Stack.Name)"
    if ($Stack.DataVolume -and (Get-DockerOutput @("volume", "inspect", $Stack.DataVolume)).Code -ne 0) {
        Invoke-Docker @("volume", "create", $Stack.DataVolume) | Out-Null
        Write-Result "OK" "volumen $($Stack.DataVolume) creado"
    }
    $a = @("up", "-d")
    if ($Build) { $a += "--build" }
    Invoke-Compose $Stack $a
    $healthy = $true
    foreach ($c in @($Stack.Valkey, $Stack.App)) {
        if (Wait-Healthy $c) { Write-Result "OK" "$c healthy" }
        else { $healthy = $false; Write-Result "FAIL" "$c no llego a healthy; revise: .\ai-context.ps1 logs -Target $($Stack.Name)" }
    }
    Sync-HostVenv $Stack
    # Un despliegue hecho con este script es el autorizado: se actualiza la referencia.
    # Los cambios por fuera (docker compose/run directos, compose.yml editado) siguen dando WARN en doctor.
    if ($healthy -and $Stack.Name -eq "context") { Save-DeployBaseline }
}

function Sync-HostVenv {
    # Los clientes lanzan el shim con el python del venv (sin uv run, Fase 10): se mantiene al dia aqui.
    param($Stack)
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { Write-Result "WARN" "uv no esta en el PATH: venv del host sin sincronizar"; return }
    $out = & uv sync --frozen --quiet --project $Stack.Dir @($Stack.HostSync) 2>&1
    if ($LASTEXITCODE -eq 0) { Write-Result "OK" "venv del host sincronizado ($($Stack.Dir)\.venv)" }
    else { Write-Result "WARN" "uv sync fallo en $($Stack.Dir): $(($out | Select-Object -First 2) -join ' ')" }
}

function Stop-Stack {
    param($Stack)
    Write-Host "== stop $($Stack.Name)"
    Invoke-Compose $Stack @("stop")
}

function Get-StatusDetail {
    # Puertos y datos de un contenedor en ejecucion (Valkey: claves y AOF; app: /healthz y SQLite).
    param($Stack, [string]$Container)
    $ports = (Get-DockerOutput @("port", $Container)).Lines -join "; "
    $detail = if ($ports) { $ports } else { "sin puertos en el host" }
    try {
        if ($Container -eq $Stack.Valkey) {
            $db = (Invoke-ValkeyCli $Stack "DBSIZE") -join ""
            $aof = (Invoke-ValkeyCli $Stack "INFO persistence") | Where-Object { $_ -match '^aof_enabled' }
            return $detail + " | claves=$db | $("$aof".Trim())"
        }
        $code = (Invoke-WebRequest "http://127.0.0.1:$($Stack.Port)/healthz" -UseBasicParsing -TimeoutSec 3).StatusCode
        $detail += " | /healthz=$code"
        if ($Stack.DataVolume) {
            $chk = Invoke-Shared $Stack @("check")
            if ($chk.Json -and $chk.Json.exists) {
                $ver = @($chk.Json.migrations.applied | Sort-Object)[-1]
                if ($null -eq $ver) { $ver = 0 }
                $detail += " | sqlite=$([math]::Round($chk.Json.bytes / 1KB, 1)) KB esquema=$ver ok=$($chk.Json.ok)"
            }
            else { $detail += " | sqlite=sin base" }
        }
        $detail
    }
    catch { $detail + " | sin respuesta" }
}

function Show-Status {
    $rows = @()
    foreach ($s in @(Get-Selected)) {
        foreach ($c in @($s.Valkey, $s.App)) {
            $i = Get-ContainerInfo $c
            $detail = ""
            if ($i -and $i.Project -ne $s.Project) { $detail = "PROYECTO '$($i.Project)' (se esperaba '$($s.Project)') | " }
            if ($i -and $i.State -eq "running") { $detail += Get-StatusDetail $s $c }
            $rows += [pscustomobject]@{
                Stack      = $s.Name
                Contenedor = $c
                Estado     = $(if ($i) { $i.State } else { "no existe" })
                Salud      = $(if ($i) { $i.Health } else { "-" })
                Detalle    = $detail
            }
        }
    }
    if (Test-GatewaySelected) { $rows += Get-GatewayStatusRow $Gateway }
    $rows | Format-Table -AutoSize -Wrap | Out-String -Width 200 | Write-Host
}

function Show-Logs {
    $selected = @(Get-Selected)
    if ($Target -eq "gateway") { $selected = @($Gateway) }
    if ($Follow -and $selected.Count -ne 1) { throw "-Follow requiere -Target context, pg o gateway." }
    foreach ($s in $selected) {
        $a = @("logs", "--tail", "$Tail")
        if ($Follow) { $a += "-f" }
        if ($Service) { $a += $Service }
        Invoke-Compose $s $a
    }
}
