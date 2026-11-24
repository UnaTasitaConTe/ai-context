# gateway: nginx como puerta de entrada de los MCP (Fase 10, bloque D).
# No es un stack con Valkey: solo tiene un contenedor, por eso no vive en $Stacks.

function Test-GatewaySelected {
    $Target -in @("all", "gateway")
}

function Start-Gateway {
    param($Gw)
    if (-not (Test-Path (Join-Path $Gw.Dir "compose.yml")) -or -not (Test-Path (Join-Path $Gw.Dir "nginx.conf"))) {
        throw "Gateway: faltan compose.yml o nginx.conf en $($Gw.Dir)."
    }
    $i = Get-ContainerInfo $Gw.App
    if ($i -and $i.Project -ne $Gw.Project) {
        throw "El contenedor $($Gw.App) existe y pertenece al proyecto '$($i.Project)', no a '$($Gw.Project)'."
    }
    foreach ($c in @($Gw.Upstreams)) {
        $u = Get-ContainerInfo $c
        if (-not $u -or $u.State -ne "running") { throw "Gateway: $c debe estar en ejecucion (inicie antes los stacks context y pg)." }
    }
    Write-Host "== start $($Gw.Name)"
    $a = @("up", "-d", "--force-recreate")
    Invoke-Compose $Gw $a
    if (Wait-Healthy $Gw.App 60) { Write-Result "OK" "$($Gw.App) healthy" }
    else { Write-Result "FAIL" "$($Gw.App) no llego a healthy; revise: .\ai-context.ps1 logs -Target gateway" }
}

function Stop-Gateway {
    param($Gw)
    Write-Host "== stop $($Gw.Name)"
    Invoke-Compose $Gw @("stop")
}

function Get-GatewayStatusRow {
    param($Gw)
    $i = Get-ContainerInfo $Gw.App
    $detail = ""
    if ($i -and $i.State -eq "running") {
        $detail = (Get-DockerOutput @("port", $Gw.App)).Lines -join "; "
    }
    [pscustomobject]@{
        Stack      = $Gw.Name
        Contenedor = $Gw.App
        Estado     = $(if ($i) { $i.State } else { "no existe" })
        Salud      = $(if ($i) { $i.Health } else { "-" })
        Detalle    = $detail
    }
}

function Get-GatewayOverhead {
    # Media (ms) de rt - urt en los ultimos accesos registrados por nginx; $null sin muestras.
    param($Gw)
    $lines = (Get-DockerOutput @("logs", "--tail", "500", $Gw.App)).Lines
    $diffs = @()
    foreach ($l in $lines) {
        if ("$l" -match 'rt=([\d.]+) urt=([\d.]+)') { $diffs += ([double]$Matches[1] - [double]$Matches[2]) * 1000 }
    }
    if ($diffs.Count -eq 0) { return $null }
    [pscustomobject]@{ Samples = $diffs.Count; AvgMs = [math]::Round(($diffs | Measure-Object -Average).Average, 2); MaxMs = [math]::Round(($diffs | Measure-Object -Maximum).Maximum, 2) }
}

function Test-Gateway {
    param($Gw)
    Write-Host ""
    Write-Host "== $($Gw.Name)"
    foreach ($f in "compose.yml", "nginx.conf") {
        if (-not (Test-Path (Join-Path $Gw.Dir $f))) { Write-Result "FAIL" "falta $f en $($Gw.Dir)"; return }
    }
    $cfg = Get-DockerOutput @("compose", "-f", (Join-Path $Gw.Dir "compose.yml"), "--project-directory", $Gw.Dir, "config", "-q")
    if ($cfg.Code -eq 0) { Write-Result "OK" "compose.yml valido" } else { Write-Result "FAIL" "compose.yml no valida (docker compose config -q)" }

    $i = Get-ContainerInfo $Gw.App
    if (-not $i) { Write-Result "WARN" "gateway no iniciado (.\ai-context.ps1 start -Target gateway)"; return }
    if ($i.Project -ne $Gw.Project) { Write-Result "WARN" "$($Gw.App) pertenece al proyecto '$($i.Project)', no a '$($Gw.Project)'"; return }
    if ($i.State -eq "running" -and $i.Health -eq "healthy") { Write-Result "OK" "$($Gw.App) healthy" }
    elseif ($i.State -eq "restarting") { Write-Result "FAIL" "$($Gw.App) se reinicia en bucle; revise: .\ai-context.ps1 logs -Target gateway"; return }
    elseif ($i.State -ne "running") { Write-Result "WARN" "$($Gw.App) detenido ($($i.State))"; return }
    else { Write-Result "FAIL" "$($Gw.App) salud: $($i.Health)" }

    $ports = (Get-DockerOutput @("port", $Gw.App)).Lines | Where-Object { $_ }
    $open = $ports | Where-Object { $_ -notmatch '-> 127\.0\.0\.1:' }
    if ($open) { Write-Result "FAIL" "$($Gw.App) publica puertos fuera de loopback: $($open -join '; ')" }
    else { Write-Result "OK" "$($Gw.App) solo en loopback ($(@($ports).Count) puertos publicados)" }

    foreach ($u in @($Gw.Upstreams)) {
        $up = (Get-DockerOutput @("port", $u)).Lines | Where-Object { $_ }
        if ($up) { Write-Result "FAIL" "$u publica puertos ($($up -join '; ')): el acceso debe pasar por el gateway" }
        else { Write-Result "OK" "$u sin puertos publicados (solo por el gateway)" }
    }

    $h = (Get-DockerOutput @("inspect", $Gw.App, "--format", '{{.HostConfig.ReadonlyRootfs}}|{{.HostConfig.CapDrop}}|{{.HostConfig.SecurityOpt}}|{{.Config.User}}')).Lines[0]
    $hp = ([string]$h) -split '\|'
    if ($hp[0] -eq "true" -and $hp[1] -match "ALL" -and $hp[2] -match "no-new-privileges" -and $hp[3]) { Write-Result "OK" "$($Gw.App): read_only, cap_drop ALL, no-new-privileges, usuario $($hp[3])" }
    else { Write-Result "FAIL" "$($Gw.App): hardening incompleto ($h)" }

    foreach ($p in @($Gw.Ports)) {
        foreach ($path in "/gw-healthz", "/healthz") {
            try {
                $code = (Invoke-WebRequest "http://127.0.0.1:$p$path" -UseBasicParsing -TimeoutSec 3).StatusCode
                if ($code -eq 200) { Write-Result "OK" "$path responde 200 en $p" } else { Write-Result "FAIL" "$path devolvio $code en $p" }
            }
            catch { Write-Result "FAIL" "$path no responde en $p" }
        }
        # Sin token el MCP debe rechazar: confirma que nginx reenvia hasta el servicio.
        try {
            $null = Invoke-WebRequest "http://127.0.0.1:$p/mcp" -Method Post -Body "{}" -ContentType "application/json" -UseBasicParsing -TimeoutSec 3
            Write-Result "FAIL" "POST /mcp sin token fue aceptado en $p"
        }
        catch {
            $status = [int]($_.Exception.Response.StatusCode)
            if ($status -eq 401) { Write-Result "OK" "POST /mcp sin token rechazado (401) en $p" } else { Write-Result "WARN" "POST /mcp sin token devolvio $status en $p (se esperaba 401)" }
        }
    }

    $o = Get-GatewayOverhead $Gw
    if (-not $o) { Write-Result "INFO" "latencia: sin accesos registrados todavia" }
    else {
        $msg = "latencia anadida por nginx: media $($o.AvgMs) ms, maxima $($o.MaxMs) ms ($($o.Samples) accesos)"
        if ($o.AvgMs -lt 5) { Write-Result "OK" $msg } else { Write-Result "WARN" "$msg (criterio: menos de 5 ms)" }
    }
}
