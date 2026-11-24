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
      backup  RDB de Valkey (y context.db de SQLite en context) en backups\<stack>-<fecha>\ con SHA-256
      restore restaura un backup (-From <carpeta>); -VerifyOnly solo verifica;
              la restauracion real exige -Force y hace antes un backup de seguridad
      ledger  Execution Ledger de context: sin opciones lista las operaciones que
              necesitan atencion; -State <estado> o -All para filtrar; -Operation <id>
              muestra el detalle; -Operation <id> -Resolve succeeded|failed|abandoned
              -Note "<texto>" las resuelve como persona (abandoned permite reintentar)
      memory  Memory Engine de context: sin opciones lista las propuestas pendientes;
              -Show <id> [-Version n] muestra una; -Approve <id> o -Reject <id>
              [-Version n] la decide con su firma; -Revoke <id> -Note "<motivo>"
              retira la version aprobada vigente; -Keygen [-Rotate] [-NoPassword] crea o rota la clave de aprobacion
              (-NoPassword: sin contrasena, para aprobar desde Claude Code o Kiro);
              -Stale lista las aprobadas cuya evidencia cambio en el indice
      baseline guarda la huella del despliegue de context (imagen, compose, ACL, clave
              publica montada y seguridad del contenedor); doctor avisa de cualquier
              diferencia. Ejecutelo tras cada despliegue que usted haya autorizado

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
    [ValidateSet("start", "stop", "status", "logs", "doctor", "backup", "restore", "ledger", "memory", "baseline")]
    [string]$Command,

    [ValidateSet("context", "pg", "all")]
    [string]$Target = "all",

    [switch]$Build,
    [int]$Tail = 100,
    [switch]$Follow,
    [string]$Service,
    [string]$From,
    [switch]$VerifyOnly,
    [switch]$Force,

    # ledger (Execution Ledger del stack context)
    [ValidateSet("reserved", "running", "succeeded", "failed", "unknown", "abandoned")]
    [string]$State,
    [string]$Operation,
    [ValidateSet("succeeded", "failed", "abandoned")]
    [string]$Resolve,
    [string]$Note,
    [int]$Limit = 50,
    [switch]$All,

    # memory (Memory Engine del stack context)
    [string]$Show,
    [string]$Approve,
    [string]$Reject,
    [string]$Revoke,
    [int]$Version = 0,
    [switch]$Keygen,
    [switch]$Rotate,
    [switch]$Stale,
    [switch]$NoPassword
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
        # Prefijos adicionales permitidos a AclUser (Fase 6: proyeccion del grafo).
        ExtraPrefixes = @("repoctx:graph:v1:")
        # Base SQLite del servicio (Fase 2): volumen externo y ruta dentro del contenedor.
        DataVolume  = "context_sqlite_data"
        DataDir     = "/var/lib/ai-context"
        AppImage    = "context-mcp:local"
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

function Invoke-Shared {
    # CLI interna de SQLite (python -m shared) dentro del contenedor de la app; salida JSON.
    param($Stack, [string[]]$SharedArgs)
    $r = Get-DockerOutput (@("exec", $Stack.App, "/app/.venv/bin/python", "-m", "shared") + $SharedArgs)
    $json = $null
    try { $json = ($r.Lines -join "`n") | ConvertFrom-Json } catch { }
    [pscustomobject]@{ Code = $r.Code; Json = $json; Raw = ($r.Lines -join " ") }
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
    if ($Stack.DataVolume -and (Get-DockerOutput @("volume", "inspect", $Stack.DataVolume)).Code -ne 0) {
        Invoke-Docker @("volume", "create", $Stack.DataVolume) | Out-Null
        Write-Result "OK" "volumen $($Stack.DataVolume) creado"
    }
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
                        if ($s.DataVolume) {
                            $chk = Invoke-Shared $s @("check")
                            if ($chk.Json -and $chk.Json.exists) {
                                $ver = @($chk.Json.migrations.applied | Sort-Object)[-1]
                                if ($null -eq $ver) { $ver = 0 }
                                $detail += " | sqlite=$([math]::Round($chk.Json.bytes / 1KB, 1)) KB esquema=$ver ok=$($chk.Json.ok)"
                            }
                            else { $detail += " | sqlite=sin base" }
                        }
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
    # -Safety: backup previo a un restore; si la app no corre se omite SQLite con aviso
    # (el restore aparta los archivos actuales sin borrarlos).
    param($Stack, [switch]$Safety)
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
    if ($Stack.DataVolume) { Backup-Sqlite $Stack $dest $ts -Safety:$Safety }
    $dest
}

function Backup-Sqlite {
    param($Stack, [string]$Dest, [string]$Ts, [switch]$Safety)
    $a = Get-ContainerInfo $Stack.App
    if (-not $a -or $a.State -ne "running") {
        if ($Safety) { Write-Result "WARN" "$($Stack.App) no esta en ejecucion; el backup de seguridad no incluye SQLite."; return }
        throw "$($Stack.App) debe estar en ejecucion para el backup de SQLite."
    }
    $mounts = ((Get-DockerOutput @("inspect", $Stack.App, "--format", '{{range .Mounts}}{{.Name}}|{{.Destination}} {{end}}')).Lines -join " ")
    if ($mounts -notmatch [regex]::Escape("$($Stack.DataVolume)|$($Stack.DataDir)")) {
        # Contenedor anterior a la Fase 2 (sin volumen SQLite): no hay base que respaldar.
        Write-Result "WARN" "$($Stack.App) no monta $($Stack.DataVolume); el backup solo incluye Valkey."
        return
    }
    # La copia se prepara en el volumen (no en /tmp, que es tmpfs y cuenta contra mem_limit).
    $staging = "$($Stack.DataDir)/backup/context-$Ts.db"
    try {
        $b = Invoke-Shared $Stack @("backup", $staging)
        if ($b.Code -ne 0 -or -not $b.Json -or $b.Json.integrity -ne "ok") { throw "backup de SQLite fallo: $($b.Raw)" }
        $local = Join-Path $Dest "context.db"
        Invoke-Docker @("cp", "$($Stack.App):$staging", $local)
    }
    finally {
        $null = Get-DockerOutput @("exec", $Stack.App, "rm", "-f", $staging)
    }
    $hash = (Get-FileHash $local -Algorithm SHA256).Hash.ToLower()
    if ($hash -ne $b.Json.sha256) { throw "SHA-256 de context.db no coincide tras docker cp." }
    [IO.File]::WriteAllText((Join-Path $Dest "context.db.sha256"), "$hash  context.db`n", (New-Object Text.UTF8Encoding $false))
    [IO.File]::AppendAllText((Join-Path $Dest "info.txt"), "sqlite_bytes=$($b.Json.bytes)`nsqlite_schema=$($b.Json.schema_version)`n", (New-Object Text.UTF8Encoding $false))
    Write-Result "OK" "backup SQLite: context.db ($([math]::Round($b.Json.bytes / 1KB, 1)) KB, esquema $($b.Json.schema_version), integrity ok)"
}

function Test-SqliteBackup {
    # Verifica context.db de un backup sin modificarlo: SHA-256, integrity_check y que la
    # imagen actual conozca todas sus migraciones (si no, el servicio no arrancaria).
    param($Stack, [string]$Src)
    $db = Join-Path $Src "context.db"
    $shaFile = Join-Path $Src "context.db.sha256"
    if (Test-Path $shaFile) {
        $expected = ((Get-Content $shaFile -TotalCount 1) -split '\s+')[0].ToLower()
        if ($expected -ne (Get-FileHash $db -Algorithm SHA256).Hash.ToLower()) { throw "SHA-256 de context.db no coincide. No se restaura." }
        Write-Result "OK" "SHA-256 de context.db verificado"
    }
    else { Write-Result "WARN" "El backup no tiene context.db.sha256; no se puede verificar su integridad." }
    $py = "import json,sqlite3; from shared import db; " +
        "c=sqlite3.connect('file:/restore/context.db?mode=ro&immutable=1', uri=True); " +
        "chk=[r[0] for r in c.execute('PRAGMA integrity_check')]; " +
        "t=c.execute('SELECT 1 FROM sqlite_master WHERE name=?', ('schema_migrations',)).fetchone(); " +
        "ap={r[0] for r in c.execute('SELECT version FROM schema_migrations')} if t else set(); " +
        "print(json.dumps({'integrity': chk[:5], 'applied': sorted(ap), 'unknown': sorted(ap - {m.version for m in db.discover()})}))"
    $r = Invoke-AppImageRun $Stack @("-v", "${Src}:/restore:ro", "--entrypoint", "/app/.venv/bin/python", $Stack.AppImage, "-c", $py)
    $j = $null
    try { $j = ($r.Lines -join "`n") | ConvertFrom-Json } catch { }
    if ($r.Code -ne 0 -or -not $j) { throw "No se pudo verificar context.db con $($Stack.AppImage)." }
    if ((@($j.integrity) -join "") -ne "ok") { throw "context.db no supera integrity_check: $($j.integrity -join '; ')" }
    if (@($j.unknown).Count -gt 0) { throw "context.db tiene migraciones que $($Stack.AppImage) no conoce: $($j.unknown -join ', ')" }
    Write-Result "OK" "context.db: integrity ok, migraciones aplicadas: $(@($j.applied).Count)"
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
    $hasDb = [bool]$Stack.DataVolume -and (Test-Path (Join-Path $src "context.db"))
    if ($hasDb) { Test-SqliteBackup $Stack $src }
    elseif ($Stack.DataVolume) { Write-Result "WARN" "El backup no incluye context.db; SQLite no se restaura." }
    if ($VerifyOnly) { return }

    if (-not $Force) {
        Write-Host ""
        Write-Host "Se restauraria $src en el volumen '$($Stack.Volume)' del stack $($Stack.Name)."
        Write-Host "Pasos: backup de seguridad, detener el stack, apartar appendonlydir y dump.rdb actuales"
        Write-Host "(se renombran, no se borran), cargar el RDB, reconstruir el AOF y arrancar."
        if ($hasDb) { Write-Host "Tambien se restaura context.db en '$($Stack.DataVolume)'; context.db* actuales se renombran como *.pre-restore-<fecha>." }
        Write-Host "Repita el comando con -Force para ejecutarlo."
        exit 2
    }

    $running = Get-ContainerInfo $Stack.Valkey
    if ($running -and $running.State -eq "running") {
        $safety = Backup-Stack $Stack -Safety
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
    if ($hasDb) {
        # Lo hace el UID de la imagen (10001), sin root. La copia llega de Windows con modo 0755.
        $d = $Stack.DataDir
        $copy = "set -e; for f in context.db context.db-wal context.db-shm; do if [ -e $d/`$f ]; then mv $d/`$f $d/`$f.pre-restore-$ts; fi; done; " +
            "cp /restore/context.db $d/context.db; chmod 0640 $d/context.db"
        $r = Invoke-AppImageRun $Stack @("-v", "$($Stack.DataVolume):$d", "-v", "${src}:/restore:ro", "--entrypoint", "sh", $Stack.AppImage, "-c", $copy)
        if ($r.Code -ne 0) { throw "No se pudo copiar context.db al volumen $($Stack.DataVolume)." }
        Write-Result "OK" "context.db restaurado. Los archivos previos quedaron como context.db*.pre-restore-$ts en el volumen."
    }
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
            elseif ($pair[1].State -eq "restarting") { Write-Result "FAIL" "$($pair[0]) se reinicia en bucle; revise: .\ai-context.ps1 logs -Target $($s.Name)" }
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

        if ($s.DataVolume) {
            $mounts = ((Get-DockerOutput @("inspect", $s.App, "--format", '{{range .Mounts}}{{.Name}}|{{.Destination}}|{{.RW}} {{end}}')).Lines -join " ")
            if ($mounts -match [regex]::Escape("$($s.DataVolume)|$($s.DataDir)|true")) { Write-Result "OK" "SQLite: volumen $($s.DataVolume) montado en $($s.DataDir)" }
            else { Write-Result "FAIL" "SQLite: $($s.DataVolume) no esta montado en $($s.DataDir) (recree con .\ai-context.ps1 start -Target $($s.Name) -Build)" }
            if ((Get-DockerOutput @("exec", $s.App, "test", "-w", $s.DataDir)).Code -eq 0) { Write-Result "OK" "SQLite: $($s.DataDir) escribible por UID $uid" }
            else { Write-Result "FAIL" "SQLite: $($s.DataDir) no es escribible por UID $uid" }
            $chk = Invoke-Shared $s @("check")
            $j = $chk.Json
            if ($chk.Code -eq 0 -and $j -and $j.ok) {
                $ver = @($j.migrations.applied | Sort-Object)[-1]
                if ($null -eq $ver) { $ver = 0 }
                Write-Result "OK" "SQLite: integrity ok, journal_mode $($j.journal_mode), esquema $ver, $([math]::Round($j.bytes / 1KB, 1)) KB"
                $lg = Get-DockerOutput @("exec", $s.App, "/app/.venv/bin/python", "-m", "execution_ledger", "attention")
                $lj = $null
                try { $lj = ($lg.Lines -join "`n") | ConvertFrom-Json } catch { }
                if ($lg.Code -ne 0 -or -not $lj) { Write-Result "FAIL" "ledger: no responde ($($lg.Lines -join ' '))" }
                elseif ([int]$lj.attention -gt 0) { Write-Result "WARN" "ledger: $($lj.attention) operaciones necesitan atencion (.\ai-context.ps1 ledger)" }
                else { Write-Result "OK" "ledger: ninguna operacion necesita atencion" }
                Test-MemoryHealth $s
                Test-DeployBaseline $s
            }
            elseif ($j -and $j.error) { Write-Result "FAIL" "SQLite: $($j.error)" }
            elseif ($j -and -not $j.exists) { Write-Result "FAIL" "SQLite: no existe $($j.path)" }
            elseif ($j) {
                $m = $j.migrations
                Write-Result "FAIL" ("SQLite: integrity={0} journal_mode={1} pendientes=[{2}] alteradas=[{3}] desconocidas=[{4}]" -f ($j.integrity -join ';'), $j.journal_mode, ($m.pending -join ','), ($m.mismatched -join ','), ($m.unknown -join ','))
            }
            else { Write-Result "FAIL" "SQLite: python -m shared check no respondio ($($chk.Raw))" }
        }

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
        foreach ($extra in @($s.ExtraPrefixes | Where-Object { $_ })) {
            $ok = (Invoke-ValkeyCli $s "ACL DRYRUN $($s.AclUser) SADD $($extra)doctor x") -join ""
            if ($ok -eq "OK") { Write-Result "OK" "ACL: $($s.AclUser) puede usar $($extra)*" }
            else { Write-Result "FAIL" "ACL: $($s.AclUser) no puede usar $($extra)* (regenere con scripts\valkey-acl.ps1 y ACL LOAD)" }
        }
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
# ledger (Execution Ledger de context)
# --------------------------------------------------------------------------- #
function Format-LedgerTime {
    param($Ms)
    if ($null -eq $Ms) { return "" }
    [DateTimeOffset]::FromUnixTimeMilliseconds([int64]$Ms).LocalDateTime.ToString("yyyy-MM-dd HH:mm:ss")
}

function Invoke-Ledger {
    $s = $Stacks["context"]
    $a = Get-ContainerInfo $s.App
    if (-not $a -or $a.State -ne "running") { throw "$($s.App) debe estar en ejecucion." }
    if ($Resolve -and -not $Operation) { throw "-Resolve requiere -Operation <id>." }
    if ($Resolve -and -not $Note) { throw "-Resolve requiere -Note con la evidencia o el motivo." }
    $cli = @("exec", $s.App, "/app/.venv/bin/python", "-m", "execution_ledger")
    if ($Resolve) { $cli += @("resolve", $Operation, "--as", $Resolve, "--note", $Note) }
    elseif ($Operation) { $cli += @("show", $Operation) }
    else {
        $cli += @("list", "--limit", "$Limit")
        if ($State) { $cli += @("--state", $State) }
        if ($All) { $cli += "--all" }
    }
    $r = Get-DockerOutput $cli
    $j = $null
    $parsed = $false
    # Una lista vacia ([]) es una respuesta valida: no se usa -not $j.
    try { $j = ($r.Lines -join "`n") | ConvertFrom-Json; $parsed = $true } catch { }
    if ($r.Code -ne 0 -or -not $parsed) {
        $msg = if ($j -and $j.message) { "$($j.code): $($j.message)" } else { $r.Lines -join " " }
        Write-Result "FAIL" "ledger: $msg"
        exit 1
    }
    if ($Resolve) { Write-Result "OK" "operacion $($j.operation_id) resuelta como $($j.state) (actor=human)"; return }
    if ($Operation) {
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
        return
    }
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

# --------------------------------------------------------------------------- #
# baseline (huella del despliegue de context, Fase 9)
# --------------------------------------------------------------------------- #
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
    $a = Get-ContainerInfo $s.App
    if (-not $a -or $a.State -ne "running") { throw "$($s.App) debe estar en ejecucion." }
    $fp = Get-DeployFingerprint $s
    $doc = [ordered]@{ creada = (Get-Date).ToString("s"); huella = $fp }
    $path = Join-Path $s.Dir "deploy-baseline.json"
    [IO.File]::WriteAllText($path, ($doc | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding $false))
    Write-Result "OK" "referencia del despliegue guardada en $path"
}

function Test-DeployBaseline {
    param($Stack)
    $path = Join-Path $Stack.Dir "deploy-baseline.json"
    if (-not (Test-Path $path)) { Write-Result "INFO" "despliegue: sin referencia (.\ai-context.ps1 baseline tras un despliegue autorizado)"; return }
    $ref = Get-Content $path -Raw | ConvertFrom-Json
    $now = Get-DeployFingerprint $Stack
    $diffs = @()
    foreach ($k in $now.Keys) {
        $old = $ref.huella.$k
        if ([string]$old -ne [string]$now[$k]) { $diffs += $k }
    }
    if ($diffs.Count -eq 0) { Write-Result "OK" "despliegue: coincide con la referencia del $($ref.creada)" }
    else {
        foreach ($k in $diffs) { Write-Result "WARN" "despliegue: '$k' cambio desde la referencia del $($ref.creada); si fue un cambio suyo, ejecute .\ai-context.ps1 baseline" }
    }
}

# --------------------------------------------------------------------------- #
# memory (Memory Engine de context)
# --------------------------------------------------------------------------- #
function Test-MemoryHealth {
    # doctor: clave fijada = clave publica montada = clave CNG del usuario; auditoria
    # encadenada intacta; toda memoria aprobada tiene una firma valida.
    param($Stack)
    . (Join-Path (Join-Path $Stack.Dir "scripts") "memory-common.ps1")
    $ks = Invoke-MemCli $Stack.App @("key-status")
    if ($ks.Code -ne 0 -or -not $ks.Json) { Write-Result "FAIL" "memory: key-status no responde ($($ks.Raw))"; return }
    $active = $ks.Json.active
    if (-not $active) {
        Write-Result "WARN" "memory: no hay clave de aprobacion fijada (.\ai-context.ps1 memory -Keygen)"
    }
    else {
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
    }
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
    $sl = Get-DockerOutput @("exec", $Stack.App, "/app/.venv/bin/python", "-m", "invalidation_engine", "stale")
    $sj = $null
    $parsed = $false
    try { $sj = ($sl.Lines -join "`n") | ConvertFrom-Json; $parsed = $true } catch { }
    $stale = @($sj | Where-Object { $_ })
    if ($sl.Code -ne 0 -or -not $parsed) { Write-Result "FAIL" "invalidation: no responde ($($sl.Lines -join ' '))" }
    elseif ($stale.Count -gt 0) { Write-Result "WARN" "invalidation: $($stale.Count) memorias aprobadas desactualizadas (.\ai-context.ps1 memory -Stale)" }
    else { Write-Result "OK" "invalidation: ninguna memoria aprobada desactualizada" }
    $gs = Get-DockerOutput @("exec", $Stack.App, "/app/.venv/bin/python", "-m", "graph_engine", "stats")
    $gj = $null
    try { $gj = ($gs.Lines -join "`n") | ConvertFrom-Json } catch { }
    if ($gs.Code -ne 0) { Write-Result "FAIL" "graph: no responde ($($gs.Lines -join ' '))" }
    else {
        $builds = @($gj | Where-Object { $_ })
        $edges = ($builds | Measure-Object -Property edges -Sum).Sum
        $detail = ($builds | ForEach-Object {
            $used = if ($_.last_used_at) { Format-LedgerTime $_.last_used_at } else { "nunca" }
            "$($_.project) ($($_.edges) aristas, usado $used)" }) -join "; "
        Write-Result "INFO" "graph: $($builds.Count) grafos, $([int]$edges) aristas en total$(if ($detail) { ": $detail" })"
    }
}

function Invoke-Memory {
    $s = $Stacks["context"]
    $a = Get-ContainerInfo $s.App
    if (-not $a -or $a.State -ne "running") { throw "$($s.App) debe estar en ejecucion." }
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
    if ($Stale) {
        $r = Get-DockerOutput @("exec", $s.App, "/app/.venv/bin/python", "-m", "invalidation_engine", "stale")
        $j = $null
        try { $j = ($r.Lines -join "`n") | ConvertFrom-Json } catch { }
        if ($r.Code -ne 0) { Write-Result "FAIL" "memory -Stale: $($r.Lines -join ' ')"; exit 1 }
        $rows = @($j | Where-Object { $_ })
        if ($rows.Count -eq 0) { Write-Result "OK" "ninguna memoria aprobada esta desactualizada"; return }
        foreach ($m in $rows) {
            Write-Host ("{0}  v{1}  {2}  {3}" -f $m.memory_id, $m.version, $m.scope, $m.title) -ForegroundColor Yellow
            foreach ($x in @($m.reasons)) {
                $now = if ($x.actual) { $x.actual.Substring(0, 12) + "..." } else { "(ya no esta en el indice)" }
                Write-Host ("    {0}:{1}  ligado {2}...  ahora {3}" -f $x.project, $x.path, $x.expected.Substring(0, 12), $now)
            }
        }
        Write-Host "Para revalidar: proponer una version nueva (memory_propose_tool con memory_id) y aprobarla."
        return
    }
    if ($Show) {
        $cli = @("show", $Show)
        if ($Version -gt 0) { $cli += @("--version", "$Version") }
        $r = Invoke-MemCli $s.App $cli
        if ($r.Code -ne 0 -or -not $r.Json) { Write-Result "FAIL" "memory: $($r.Raw)"; exit 1 }
        $c = [string]$r.Json.canonical | ConvertFrom-Json
        Write-Host ("{0}  version {1}  estado={2}  alcance={3}  tipo={4}" -f $Show, $r.Json.version, $r.Json.state, $c.scope, $c.kind)
        Write-Host "titulo: $($c.title)"
        Write-Host "etiquetas: $(@($c.tags) -join ', ')"
        Write-Host $c.body
        foreach ($e in @($c.evidence)) { if ($e) { Write-Host ("- {0} {1} {2} {3}" -f $e.path, $e.lines, $e.sha256, $e.note) } }
        return
    }
    $r = Invoke-MemCli $s.App @("pending", "--limit", "$Limit")
    if ($r.Code -ne 0) { Write-Result "FAIL" "memory: $($r.Raw)"; exit 1 }
    # "[]" llega como $null desde ConvertFrom-Json en PowerShell 5.1.
    $rows = @($r.Json | Where-Object { $_ })
    if ($rows.Count -eq 0) { Write-Result "OK" "no hay propuestas de memoria pendientes"; return }
    $rows | Select-Object memory_id, version, scope, kind, title, proposed_by,
        @{ n = "propuesta"; e = { Format-LedgerTime $_.proposed_at } } |
        Format-Table -AutoSize -Wrap | Out-String -Width 220 | Write-Host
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
    "ledger" { Invoke-Ledger }
    "memory" { Invoke-Memory }
    "baseline" { Save-DeployBaseline }
}
