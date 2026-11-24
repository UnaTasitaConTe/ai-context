# baseline: huella del despliegue de context (Fase 9; Fase 10: sale de ai-context.ps1).
# start la guarda sola al quedar sano; doctor avisa de cualquier diferencia.

function Get-DeployFingerprint {
    # Huella del despliegue: lo que un agente con Docker podria cambiar sin avisar.
    param($Stack)
    $fp = [ordered]@{}
    $fp["imagen"] = ((Get-DockerOutput @("inspect", $Stack.App, "--format", "{{.Image}}")).Lines -join "").Trim()
    foreach ($f in "compose.yml", "Dockerfile", "valkey\users.acl") {
        $p = Join-Path $Stack.Dir $f
        $fp["archivo $f"] = if (Test-Path $p) { (Get-FileHash $p -Algorithm SHA256).Hash.ToLower() } else { "(no existe)" }
    }
    $pub = Join-Path $env:LOCALAPPDATA "ai-context\memory-approver.pub.json"
    $fp["clave publica montada"] = if (Test-Path $pub) { (Get-FileHash $pub -Algorithm SHA256).Hash.ToLower() } else { "(no existe)" }
    $sec = '{{.HostConfig.ReadonlyRootfs}}|{{.HostConfig.CapDrop}}|{{.HostConfig.SecurityOpt}}|{{.Config.User}}|{{.HostConfig.Privileged}}'
    $fp["seguridad del contenedor"] = ((Get-DockerOutput @("inspect", $Stack.App, "--format", $sec)).Lines -join "").Trim()
    $mounts = '{{range .Mounts}}{{.Source}}>{{.Destination}}:{{.RW}} {{end}}'
    $fp["montajes"] = ((Get-DockerOutput @("inspect", $Stack.App, "--format", $mounts)).Lines -join "").Trim()
    $fp
}

function Save-DeployBaseline {
    $s = $Stacks["context"]
    Assert-AppRunning $s
    $doc = [ordered]@{ creada = (Get-Date).ToString("s"); huella = (Get-DeployFingerprint $s) }
    $path = Join-Path $s.Dir "deploy-baseline.json"
    Write-Utf8File $path ($doc | ConvertTo-Json -Depth 5)
    Write-Result "OK" "referencia del despliegue guardada en $path"
}

function Test-DeployBaseline {
    param($Stack)
    $path = Join-Path $Stack.Dir "deploy-baseline.json"
    if (-not (Test-Path $path)) { Write-Result "INFO" "despliegue: sin referencia (.\ai-context.ps1 baseline tras un despliegue autorizado)"; return }
    $ref = Get-Content $path -Raw | ConvertFrom-Json
    $now = Get-DeployFingerprint $Stack
    $diffs = @($now.Keys | Where-Object { [string]$ref.huella.$_ -ne [string]$now[$_] })
    if ($diffs.Count -eq 0) { Write-Result "OK" "despliegue: coincide con la referencia del $($ref.creada)"; return }
    foreach ($k in $diffs) { Write-Result "WARN" "despliegue: '$k' cambio desde la referencia del $($ref.creada); si fue un cambio suyo, ejecute .\ai-context.ps1 baseline" }
}
