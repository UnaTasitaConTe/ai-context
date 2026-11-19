<#
.SYNOPSIS
    Punto de entrada unico para operar IA Context (stacks context y pg).
.DESCRIPTION
    Stacks (cada uno es independiente: Compose, imagen, Valkey y ACL propios):
      context : Valkey + MCP repo-context           (puerto 8848, Valkey 6379)
      pg      : Valkey + MCP postgres-cache         (puerto 8849, Valkey interno)

    Comandos:
      start   levanta el stack (-Build reconstruye las imagenes) y espera a healthy
      stop    detiene el stack (no elimina contenedores ni volumenes)
      status  estado, salud, puertos y datos de Valkey
      logs    registros (-Tail N, -Follow, -Service valkey|mcp|pg-mcp)
      doctor  diagnostico de configuracion, seguridad y persistencia (solo lectura)
      backup  RDB de Valkey en backups\<stack>-<fecha>\ con SHA-256
      restore restaura un backup (-From <carpeta>); -VerifyOnly solo verifica;
              la restauracion real exige -Force y hace antes un backup de seguridad

    -Target context|pg|all (por defecto all). Orden de arranque: context, pg.
    Orden de parada: pg, context.
.EXAMPLE
    .\ai-context.ps1 start
.EXAMPLE
    .\ai-context.ps1 status
.EXAMPLE
    .\ai-context.ps1 logs -Target pg -Tail 200
.EXAMPLE
    .\ai-context.ps1 backup -Target context
.EXAMPLE
    .\ai-context.ps1 restore -Target pg -From .\backups\pg-20261119-140000 -VerifyOnly
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0, Mandatory = $true)]
    [ValidateSet("start", "stop", "status", "logs", "doctor", "backup", "restore")]
    [string]$Command,

    [ValidateSet("context", "pg", "all")]
    [string]$Target = "all",

    [switch]$Build,
    [int]$Tail = 100,
    [switch]$Follow,
    [string]$Service,
    [string]$From,
    [switch]$VerifyOnly,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$script:Fails = 0
$script:Warns = 0

$Stacks = [ordered]@{
    context = @{
        Name        = "context"
        Project     = "context"
        Dir         = Join-Path $Root "context"
        Valkey      = "context-valkey"
        App         = "context-mcp"
        Port        = 8848
        Volume      = "fvp-context_fvp_valkey_data"
        AclUser     = "repoctx"
        OwnPrefix   = "repoctx:v1:"
        OtherPrefix = "pgmcp:v1:"
        EnvKeys     = @("VALKEY_PASSWORD", "VALKEY_MCP_PASSWORD", "VALKEY_URL", "REPO_CONTEXT_AUTH_TOKEN")
        Files       = @("compose.yml", ".env", "valkey\users.acl", "projects.json")
    }
    pg      = @{
        Name        = "pg"
        Project     = "pg-cache"
        Dir         = Join-Path $Root "pg-cache"
        Valkey      = "pg-cache-valkey"
        App         = "pg-cache-mcp"
        Port        = 8849
        Volume      = "pg-cache_valkey_data"
        AclUser     = "pgmcp"
        OwnPrefix   = "pgmcp:v1:"
        OtherPrefix = "repoctx:v1:"
        EnvKeys     = @("VALKEY_PASSWORD", "VALKEY_PG_PASSWORD", "PG_MCP_AUTH_TOKEN")
        Files       = @("compose.yml", ".env", "valkey\users.acl", "pg-mcp.env")
    }
}

# --------------------------------------------------------------------------- #
# Utilidades
# --------------------------------------------------------------------------- #
function Get-Selected {
    param([switch]$Reverse)
    $keys = if ($Target -eq "all") { @($Stacks.Keys) } else { @($Target) }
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

function Assert-StackFiles {
    param($Stack)
    $missing = $Stack.Files | Where-Object { -not (Test-Path (Join-Path $Stack.Dir $_)) }
    if ($missing) {
        throw "Stack $($Stack.Name): faltan $($missing -join ', ') en $($Stack.Dir). Use scripts\valkey-acl.ps1 y los archivos .example."
    }
}

# --------------------------------------------------------------------------- #
# start / stop
# --------------------------------------------------------------------------- #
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
    $a = @("up", "-d")
    if ($Build) { $a += "--build" }
    Invoke-Compose $Stack $a
    foreach ($c in @($Stack.Valkey, $Stack.App)) {
        if (Wait-Healthy $c) { Write-Result "OK" "$c healthy" }
        else { Write-Result "FAIL" "$c no llego a healthy; revise: .\ai-context.ps1 logs -Target $($Stack.Name)" }
    }
}

function Stop-Stack {
    param($Stack)
    Write-Host "== stop $($Stack.Name)"
    Invoke-Compose $Stack @("stop")
}

# --------------------------------------------------------------------------- #
# status
# --------------------------------------------------------------------------- #
function Show-Status {
    $rows = @()
    foreach ($s in @(Get-Selected)) {
        foreach ($c in @($s.Valkey, $s.App)) {
            $i = Get-ContainerInfo $c
            $detail = ""
            if ($i -and $i.Project -ne $s.Project) { $detail = "PROYECTO '$($i.Project)' (se esperaba '$($s.Project)') | " }
            if ($i -and $i.State -eq "running") {
                $ports = (Get-DockerOutput @("port", $c)).Lines -join "; "
                $detail += if ($ports) { $ports } else { "sin puertos en el host" }
                try {
                    if ($c -eq $s.Valkey) {
                        $db = (Invoke-ValkeyCli $s "DBSIZE") -join ""
                        $aof = (Invoke-ValkeyCli $s "INFO persistence") | Where-Object { $_ -match '^aof_enabled' }
                        $detail += " | claves=$db | $("$aof".Trim())"
                    }
                    else {
                        $code = (Invoke-WebRequest "http://127.0.0.1:$($s.Port)/healthz" -UseBasicParsing -TimeoutSec 3).StatusCode
                        $detail += " | /healthz=$code"
                    }
                }
                catch { $detail += " | sin respuesta" }
            }
            $rows += [pscustomobject]@{
                Stack      = $s.Name
                Contenedor = $c
                Estado     = $(if ($i) { $i.State } else { "no existe" })
                Salud      = $(if ($i) { $i.Health } else { "-" })
                Detalle    = $detail
            }
        }
    }
    $rows | Format-Table -AutoSize -Wrap | Out-String -Width 200 | Write-Host
}

# --------------------------------------------------------------------------- #
# logs
# --------------------------------------------------------------------------- #
function Show-Logs {
    $selected = @(Get-Selected)
    if ($Follow -and $selected.Count -ne 1) { throw "-Follow requiere -Target context o pg." }
    foreach ($s in $selected) {
        $a = @("logs", "--tail", "$Tail")
        if ($Follow) { $a += "-f" }
        if ($Service) { $a += $Service }
        Invoke-Compose $s $a
    }
}

# --------------------------------------------------------------------------- #
# backup / restore
# --------------------------------------------------------------------------- #
function Backup-Stack {
    param($Stack)
    $i = Get-ContainerInfo $Stack.Valkey
    if (-not $i -or $i.State -ne "running") {
        Write-Result "WARN" "$($Stack.Valkey) no esta en ejecucion; se omite el backup de $($Stack.Name)."
        return $null
    }
    $ts = Get-Date -Format "yyyyMMdd-HHmmss"
    $dest = Join-Path (Join-Path $Root "backups") "$($Stack.Name)-$ts"

    $before = [int64](@(Invoke-ValkeyCli $Stack "LASTSAVE")[0])
    $null = Invoke-ValkeyCli $Stack "BGSAVE"
    $deadline = (Get-Date).AddSeconds(300)
    $done = $false
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 1
        $now = [int64](@(Invoke-ValkeyCli $Stack "LASTSAVE")[0])
        $p = Invoke-ValkeyCli $Stack "INFO persistence"
        if ($now -ne $before -and ($p -match '^rdb_bgsave_in_progress:0')) {
            if (-not ($p -match '^rdb_last_bgsave_status:ok')) { throw "BGSAVE termino con error en $($Stack.Valkey)." }
            $done = $true
            break
        }
    }
    if (-not $done) { throw "BGSAVE no termino en 300 s en $($Stack.Valkey)." }

    New-Item -ItemType Directory -Force $dest | Out-Null
    Invoke-Docker @("cp", "$($Stack.Valkey):/data/dump.rdb", (Join-Path $dest "dump.rdb"))
    $hash = (Get-FileHash (Join-Path $dest "dump.rdb") -Algorithm SHA256).Hash.ToLower()
    [IO.File]::WriteAllText((Join-Path $dest "dump.rdb.sha256"), "$hash  dump.rdb`n", (New-Object Text.UTF8Encoding $false))
    $keys = (Invoke-ValkeyCli $Stack "DBSIZE") -join ""
    $info = "stack=$($Stack.Name)`ncontenedor=$($Stack.Valkey)`nfecha=$ts`nclaves=$keys`n"
    [IO.File]::WriteAllText((Join-Path $dest "info.txt"), $info, (New-Object Text.UTF8Encoding $false))
    $size = [math]::Round((Get-Item (Join-Path $dest "dump.rdb")).Length / 1MB, 1)
    Write-Result "OK" "backup $($Stack.Name): $dest ($size MB, $keys claves)"
    $dest
}

function Restore-Stack {
    param($Stack)
    if (-not $From) { throw "Indique -From <carpeta del backup>." }
    $src = (Resolve-Path -LiteralPath $From).Path
    $rdb = Join-Path $src "dump.rdb"
    if (-not (Test-Path $rdb)) { throw "No existe $rdb." }

    $shaFile = Join-Path $src "dump.rdb.sha256"
    if (Test-Path $shaFile) {
        $expected = ((Get-Content $shaFile -TotalCount 1) -split '\s+')[0].ToLower()
        $actual = (Get-FileHash $rdb -Algorithm SHA256).Hash.ToLower()
        if ($expected -ne $actual) { throw "SHA-256 del backup no coincide. No se restaura." }
        Write-Result "OK" "SHA-256 del backup verificado"
    }
    else { Write-Result "WARN" "El backup no tiene dump.rdb.sha256; no se puede verificar su integridad." }

    $image = Get-ValkeyImage $Stack
    $check = Get-DockerOutput @("run", "--rm", "-v", "${src}:/restore:ro", "--entrypoint", "valkey-check-rdb", $image, "/restore/dump.rdb")
    if (-not ($check.Lines -match 'RDB looks OK')) { throw "valkey-check-rdb rechazo el backup: $($check.Lines | Select-Object -Last 3)" }
    Write-Result "OK" "valkey-check-rdb: el RDB es valido"
    if ($VerifyOnly) { return }

    if (-not $Force) {
        Write-Host ""
        Write-Host "Se restauraria $src en el volumen '$($Stack.Volume)' del stack $($Stack.Name)."
        Write-Host "Pasos: backup de seguridad, detener el stack, apartar appendonlydir y dump.rdb actuales"
        Write-Host "(se renombran, no se borran), cargar el RDB, reconstruir el AOF y arrancar."
        Write-Host "Repita el comando con -Force para ejecutarlo."
        exit 2
    }

    $running = Get-ContainerInfo $Stack.Valkey
    if ($running -and $running.State -eq "running") {
        $safety = Backup-Stack $Stack
        Write-Host "Backup de seguridad: $safety"
    }
    Stop-Stack $Stack

    $ts = Get-Date -Format "yyyyMMdd-HHmmss"
    $prep = "set -e; if [ -d /data/appendonlydir ]; then mv /data/appendonlydir /data/appendonlydir.pre-restore-$ts; fi; " +
        "if [ -f /data/dump.rdb ]; then mv /data/dump.rdb /data/dump.rdb.pre-restore-$ts; fi; " +
        "cp /restore/dump.rdb /data/dump.rdb; chown valkey /data/dump.rdb"
    Invoke-Docker @("run", "--rm", "--user", "0", "-v", "$($Stack.Volume):/data", "-v", "${src}:/restore:ro", "--entrypoint", "sh", $image, "-c", $prep)

    # Con appendonly yes y sin AOF, Valkey arranca VACIO e ignora dump.rdb. Se carga
    # el RDB sin AOF, se activa AOF (reescritura desde memoria) y se apaga limpio.
    $loader = "$($Stack.Valkey)-restore"
    Invoke-Docker @("run", "-d", "--rm", "--name", $loader, "-v", "$($Stack.Volume):/data", $image,
        "valkey-server", "--appendonly", "no", "--save", '""', "--dbfilename", "dump.rdb", "--dir", "/data")
    try {
        $ready = $false
        for ($n = 0; $n -lt 150; $n++) {
            Start-Sleep -Seconds 2
            $pong = Get-DockerOutput @("exec", $loader, "valkey-cli", "PING")
            $load = Get-DockerOutput @("exec", $loader, "valkey-cli", "INFO", "persistence")
            if ($pong.Lines -contains "PONG" -and ($load.Lines -match '^loading:0')) { $ready = $true; break }
        }
        if (-not $ready) { throw "El RDB no termino de cargarse." }
        $loaded = (Get-DockerOutput @("exec", $loader, "valkey-cli", "DBSIZE")).Lines -join ""
        Write-Result "OK" "RDB cargado: $loaded claves"
        Invoke-Docker @("exec", $loader, "valkey-cli", "CONFIG", "SET", "appendonly", "yes")
        $rewritten = $false
        for ($n = 0; $n -lt 150; $n++) {
            Start-Sleep -Seconds 2
            $p = (Get-DockerOutput @("exec", $loader, "valkey-cli", "INFO", "persistence")).Lines
            if (($p -match '^aof_enabled:1') -and ($p -match '^aof_rewrite_in_progress:0') -and ($p -match '^aof_last_bgrewrite_status:ok')) { $rewritten = $true; break }
        }
        if (-not $rewritten) { throw "No termino la reconstruccion del AOF." }
        $null = Get-DockerOutput @("exec", $loader, "valkey-cli", "SHUTDOWN", "NOSAVE")
    }
    finally {
        $null = Get-DockerOutput @("rm", "-f", $loader)
    }
    Write-Result "OK" "AOF reconstruido. Los archivos previos quedaron como *.pre-restore-$ts en el volumen."
    Start-Stack $Stack
    $db = (Invoke-ValkeyCli $Stack "DBSIZE") -join ""
    Write-Result "OK" "restore $($Stack.Name) completo: $db claves"
}

# --------------------------------------------------------------------------- #
# doctor (solo lectura)
# --------------------------------------------------------------------------- #
function Invoke-Doctor {
    $d = Get-DockerOutput @("info", "--format", "{{.ServerVersion}}")
    if ($d.Code -eq 0) { Write-Result "OK" "Docker activo (servidor $($d.Lines[0]))" }
    else { Write-Result "FAIL" "Docker no responde"; return }

    $free = [math]::Round((Get-PSDrive -Name ($Root.Substring(0, 1))).Free / 1GB, 0)
    if ($free -ge 10) { Write-Result "OK" "Espacio libre en disco: $free GB" } else { Write-Result "WARN" "Poco espacio libre: $free GB" }

    foreach ($s in @(Get-Selected)) {
        Write-Host ""
        Write-Host "== $($s.Name)"
        $missing = $s.Files | Where-Object { -not (Test-Path (Join-Path $s.Dir $_)) }
        if ($missing) { Write-Result "FAIL" "faltan archivos: $($missing -join ', ')"; continue }
        Write-Result "OK" "archivos del stack presentes"

        $envMap = Get-EnvNames (Join-Path $s.Dir ".env")
        foreach ($k in $s.EnvKeys) {
            if (-not $envMap.ContainsKey($k) -or -not $envMap[$k] -or $envMap[$k] -like "REPLACE_WITH*") {
                Write-Result "FAIL" ".env: falta o es placeholder: $k"
            }
        }
        $tokenKey = $s.EnvKeys | Where-Object { $_ -like "*AUTH_TOKEN" }
        if ($tokenKey -and $envMap[$tokenKey] -and $envMap[$tokenKey].Length -lt 24) { Write-Result "FAIL" "$tokenKey tiene menos de 24 caracteres" }

        $acl = Get-Content (Join-Path $s.Dir "valkey\users.acl")
        $plain = $acl | Where-Object { $_ -match '\s>' }
        if ($plain) { Write-Result "FAIL" "users.acl contiene contrasenas en claro" } else { Write-Result "OK" "users.acl solo contiene hashes" }
        $broad = $acl | Where-Object { $_ -match '^user (?!default )' -and $_ -match '\+@all' }
        if ($broad) { Write-Result "FAIL" "un usuario que no es default tiene +@all" }

        $cfg = Get-DockerOutput @("compose", "-f", (Join-Path $s.Dir "compose.yml"), "--project-directory", $s.Dir, "config", "-q")
        if ($cfg.Code -eq 0) { Write-Result "OK" "compose.yml valido" } else { Write-Result "FAIL" "compose.yml no valida (docker compose config -q)" }

        $iv = Get-ContainerInfo $s.Valkey
        $ia = Get-ContainerInfo $s.App
        if (-not $iv -or -not $ia) { Write-Result "WARN" "stack no iniciado (.\ai-context.ps1 start -Target $($s.Name))"; continue }
        $foreign = @(@($s.Valkey, $iv), @($s.App, $ia)) | Where-Object { $_[1].Project -ne $s.Project }
        if ($foreign) {
            foreach ($f in $foreign) { Write-Result "WARN" "$($f[0]) pertenece al proyecto '$($f[1].Project)', no a '$($s.Project)' (stack anterior); se omiten las demas comprobaciones" }
            continue
        }
        foreach ($pair in @(@($s.Valkey, $iv), @($s.App, $ia))) {
            if ($pair[1].State -eq "running" -and $pair[1].Health -eq "healthy") { Write-Result "OK" "$($pair[0]) healthy" }
            elseif ($pair[1].State -ne "running") { Write-Result "WARN" "$($pair[0]) detenido ($($pair[1].State))" }
            else { Write-Result "FAIL" "$($pair[0]) salud: $($pair[1].Health)" }
        }
        if ($iv.State -ne "running" -or $ia.State -ne "running") { continue }

        foreach ($c in @($s.Valkey, $s.App)) {
            $ports = (Get-DockerOutput @("port", $c)).Lines | Where-Object { $_ }
            $open = $ports | Where-Object { $_ -notmatch '-> 127\.0\.0\.1:' }
            if ($open) { Write-Result "FAIL" "$c publica puertos fuera de loopback: $($open -join '; ')" }
            else { Write-Result "OK" "$c solo en loopback ($(@($ports).Count) puertos publicados)" }
        }
        if ($s.Name -eq "pg") {
            $vp = (Get-DockerOutput @("port", $s.Valkey)).Lines | Where-Object { $_ }
            if ($vp) { Write-Result "FAIL" "el Valkey de pg no debe publicar puertos" }
        }

        $h = (Get-DockerOutput @("inspect", $s.App, "--format", '{{.HostConfig.ReadonlyRootfs}}|{{.HostConfig.CapDrop}}|{{.HostConfig.SecurityOpt}}|{{.Config.User}}')).Lines[0]
        $hp = ([string]$h) -split '\|'
        $uid = ((Get-DockerOutput @("exec", $s.App, "id", "-u")).Lines -join "").Trim()
        if ($hp[0] -eq "true" -and $hp[1] -match "ALL" -and $hp[2] -match "no-new-privileges" -and $uid -eq "10001") { Write-Result "OK" "$($s.App): read_only, cap_drop ALL, no-new-privileges, UID 10001" }
        else { Write-Result "FAIL" "$($s.App): hardening incompleto ($h, uid=$uid)" }

        try {
            $code = (Invoke-WebRequest "http://127.0.0.1:$($s.Port)/healthz" -UseBasicParsing -TimeoutSec 3).StatusCode
            if ($code -eq 200) { Write-Result "OK" "/healthz responde 200 en $($s.Port)" } else { Write-Result "FAIL" "/healthz devolvio $code" }
        }
        catch { Write-Result "FAIL" "/healthz no responde en $($s.Port)" }

        $p = Invoke-ValkeyCli $s "INFO persistence"
        if ($p -match '^aof_enabled:1') { Write-Result "OK" "AOF activo" } else { Write-Result "FAIL" "AOF inactivo" }
        if ($p -match '^aof_last_write_status:ok') { Write-Result "OK" "ultima escritura AOF correcta" } else { Write-Result "FAIL" "ultima escritura AOF con error" }
        if ($p -match '^rdb_last_bgsave_status:ok') { Write-Result "OK" "ultimo BGSAVE correcto" } else { Write-Result "WARN" "ultimo BGSAVE con error" }

        $own = (Invoke-ValkeyCli $s "ACL DRYRUN $($s.AclUser) SET $($s.OwnPrefix)doctor 1") -join ""
        if ($own -eq "OK") { Write-Result "OK" "ACL: $($s.AclUser) puede usar $($s.OwnPrefix)*" } else { Write-Result "FAIL" "ACL: $($s.AclUser) no puede usar $($s.OwnPrefix)*" }
        foreach ($probe in @("SET $($s.OtherPrefix)doctor 1", "FLUSHALL", "CONFIG GET save", "KEYS '*'")) {
            $r = (Invoke-ValkeyCli $s "ACL DRYRUN $($s.AclUser) $probe") -join ""
            if ($r -eq "OK") { Write-Result "FAIL" "ACL: $($s.AclUser) NO deberia poder ejecutar '$probe'" }
        }
        Write-Result "INFO" "ACL: comprobadas denegaciones de otro stack, FLUSHALL, CONFIG y KEYS"

        if ($s.Name -eq "context") {
            $reg = Get-Content (Join-Path $s.Dir "projects.json") -Raw | ConvertFrom-Json
            $enabled = @($reg.projects | Where-Object { $_.enabled }).Count
            $nsCount = ((Invoke-ValkeyCli $s '--scan --pattern "repoctx:v1:*:schema"') | Where-Object { $_ }).Count
            if ($nsCount -eq $enabled) { Write-Result "OK" "namespaces en Valkey ($nsCount) coinciden con proyectos habilitados" }
            else { Write-Result "WARN" "namespaces en Valkey: $nsCount, proyectos habilitados: $enabled (puede haber namespaces huerfanos)" }
        }
    }

    Write-Host ""
    $mcpJson = Join-Path $env:USERPROFILE ".kiro\settings\mcp.json"
    if (Test-Path $mcpJson) {
        $cfg = Get-Content $mcpJson -Raw | ConvertFrom-Json
        foreach ($srv in $cfg.mcpServers.PSObject.Properties) {
            $a = @($srv.Value.args)
            $ix = [array]::IndexOf($a, "--project")
            if ($ix -ge 0 -and $ix + 1 -lt $a.Count) {
                $proj = $a[$ix + 1]
                $known = @($Stacks.Values | ForEach-Object { $_.Dir })
                if ($known -contains $proj) { Write-Result "OK" "Kiro MCP '$($srv.Name)' usa $proj" }
                else { Write-Result "WARN" "Kiro MCP '$($srv.Name)' usa $proj (no es context\ ni pg-cache\ de $Root)" }
            }
        }
    }
    foreach ($old in @("repo-context-valkey", "repo-context-mcp")) {
        if (Get-ContainerInfo $old) { Write-Result "WARN" "existe el contenedor del stack anterior: $old" }
    }

    Write-Host ""
    Write-Host ("Resumen: {0} FAIL, {1} WARN" -f $script:Fails, $script:Warns)
    if ($script:Fails -gt 0) { exit 1 }
}

# --------------------------------------------------------------------------- #
# Despacho
# --------------------------------------------------------------------------- #
switch ($Command) {
    "start" { foreach ($s in @(Get-Selected)) { Start-Stack $s } }
    "stop" { foreach ($s in @(Get-Selected -Reverse)) { Stop-Stack $s } }
    "status" { Show-Status }
    "logs" { Show-Logs }
    "doctor" { Invoke-Doctor }
    "backup" { foreach ($s in @(Get-Selected)) { $null = Backup-Stack $s } }
    "restore" {
        if ($Target -eq "all") { throw "restore requiere -Target context o pg." }
        Restore-Stack (@(Get-Selected)[0])
    }
}
