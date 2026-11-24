# Utilidades comunes de ai-context.ps1 (Fase 10). Se cargan con dot-source desde el script
# principal: usan sus parametros ($Target, ...) y variables ($Root, $Stacks, $script:Fails).

function Get-Selected {
    param([switch]$Reverse)
    # `gateway` no es un stack con Valkey: lo tratan las funciones de ops\gateway.ps1.
    $keys = if ($Target -eq "all") { @($Stacks.Keys) } elseif ($Target -eq "gateway") { @() } else { @($Target) }
    if ($Reverse) { [array]::Reverse($keys) }
    foreach ($k in $keys) { $Stacks[$k] }
}

function Write-Result {
    param([string]$Level, [string]$Message)
    $color = switch ($Level) { "OK" { "Green" } "WARN" { "Yellow" } "FAIL" { "Red" } default { "Gray" } }
    Write-Host ("[{0,-4}] {1}" -f $Level, $Message) -ForegroundColor $color
    if ($Level -eq "FAIL") { $script:Fails++ } elseif ($Level -eq "WARN") { $script:Warns++ }
}

function Invoke-Docker {
    param([string[]]$DockerArgs)
    # docker/compose escriben progreso por stderr: con "Stop" y una redireccion 2>&1
    # del llamador, PowerShell 5.1 lo convertiria en error terminante. Solo cuenta el codigo de salida.
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & docker @DockerArgs }
    finally { $ErrorActionPreference = $prev }
    if ($LASTEXITCODE -ne 0) { throw "docker $($DockerArgs -join ' ') fallo con codigo $LASTEXITCODE." }
}

function Get-DockerOutput {
    param([string[]]$DockerArgs)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { $out = & docker @DockerArgs 2>$null; $code = $LASTEXITCODE }
    finally { $ErrorActionPreference = $prev }
    [pscustomobject]@{ Code = $code; Lines = @($out) }
}

function Invoke-Compose {
    param($Stack, [string[]]$ComposeArgs)
    $base = @("compose", "-f", (Join-Path $Stack.Dir "compose.yml"), "--project-directory", $Stack.Dir)
    Invoke-Docker ($base + $ComposeArgs)
}

function Invoke-ValkeyCli {
    param($Stack, [string]$CliArgs)
    $cmd = 'valkey-cli --no-auth-warning -a "$VALKEY_PASSWORD" ' + $CliArgs
    $r = Get-DockerOutput @("exec", $Stack.Valkey, "sh", "-c", $cmd)
    if ($r.Code -ne 0) { throw "valkey-cli '$CliArgs' fallo en $($Stack.Valkey)." }
    $r.Lines
}

function Get-ContainerInfo {
    param([string]$Name)
    $fmt = '{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}|{{.Config.Labels}}'
    $r = Get-DockerOutput @("inspect", $Name, "--format", $fmt)
    if ($r.Code -ne 0 -or -not $r.Lines) { return $null }
    $p = ([string]$r.Lines[0]) -split '\|', 3
    $project = ""
    if ($p[2] -match 'com\.docker\.compose\.project:([^\s\]]+)') { $project = $matches[1] }
    [pscustomobject]@{ State = $p[0]; Health = $p[1]; Project = $project }
}

function Assert-AppRunning {
    param($Stack)
    $a = Get-ContainerInfo $Stack.App
    if (-not $a -or $a.State -ne "running") { throw "$($Stack.App) debe estar en ejecucion." }
}

function Wait-Healthy {
    param([string]$Name, [int]$TimeoutSec = 180)
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        $i = Get-ContainerInfo $Name
        if ($i -and $i.Health -eq "healthy") { return $true }
        Start-Sleep -Seconds 2
    }
    return $false
}

function Get-EnvNames {
    param([string]$Path)
    $map = @{}
    foreach ($l in Get-Content $Path) {
        if ($l -match '^\s*([A-Z0-9_]+)=(.*)$') { $map[$matches[1]] = $matches[2] }
    }
    $map
}

function Get-ValkeyImage {
    param($Stack)
    $m = Select-String -Path (Join-Path $Stack.Dir "compose.yml") -Pattern '^\s*image:\s*(valkey/\S+)' | Select-Object -First 1
    if (-not $m) { throw "No se encontro la imagen de Valkey en $($Stack.Dir)\compose.yml." }
    $m.Matches[0].Groups[1].Value
}

function Invoke-Shared {
    # CLI interna de SQLite (python -m shared) dentro del contenedor de la app; salida JSON.
    param($Stack, [string[]]$SharedArgs)
    $r = Get-DockerOutput (@("exec", $Stack.App, "/app/.venv/bin/python", "-m", "shared") + $SharedArgs)
    $json = $null
    try { $json = ($r.Lines -join "`n") | ConvertFrom-Json } catch { }
    [pscustomobject]@{ Code = $r.Code; Json = $json; Raw = ($r.Lines -join " ") }
}

function Invoke-AppPython {
    # python -m <modulo> dentro del contenedor de la app; Parsed indica si la salida es JSON.
    param($Stack, [string[]]$PyArgs)
    $r = Get-DockerOutput (@("exec", $Stack.App, "/app/.venv/bin/python", "-m") + $PyArgs)
    $json = $null
    $parsed = $false
    # Una lista vacia ([]) es una respuesta valida: se usa Parsed, no -not Json.
    try { $json = ($r.Lines -join "`n") | ConvertFrom-Json; $parsed = $true } catch { }
    [pscustomobject]@{ Code = $r.Code; Json = $json; Parsed = $parsed; Raw = ($r.Lines -join " ") }
}

function Invoke-AppImageRun {
    # Contenedor temporal de la imagen de la app, con el mismo hardening y sin red.
    param($Stack, [string[]]$RunArgs)
    $base = @("run", "--rm", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--network", "none")
    Get-DockerOutput ($base + $RunArgs)
}

function Assert-StackFiles {
    param($Stack)
    $missing = $Stack.Files | Where-Object { -not (Test-Path (Join-Path $Stack.Dir $_)) }
    if ($missing) {
        throw "Stack $($Stack.Name): faltan $($missing -join ', ') en $($Stack.Dir). Use scripts\valkey-acl.ps1 y los archivos .example."
    }
}

function Format-LedgerTime {
    param($Ms)
    if ($null -eq $Ms) { return "" }
    [DateTimeOffset]::FromUnixTimeMilliseconds([int64]$Ms).LocalDateTime.ToString("yyyy-MM-dd HH:mm:ss")
}

function Write-Utf8File {
    param([string]$Path, [string]$Text, [switch]$Append)
    $enc = New-Object Text.UTF8Encoding $false
    if ($Append) { [IO.File]::AppendAllText($Path, $Text, $enc) } else { [IO.File]::WriteAllText($Path, $Text, $enc) }
}
