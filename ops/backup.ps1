# backup y restore de Valkey y de SQLite (Fase 10: sale de ai-context.ps1).

function Wait-BgSave {
    param($Stack)
    $before = [int64](@(Invoke-ValkeyCli $Stack "LASTSAVE")[0])
    $null = Invoke-ValkeyCli $Stack "BGSAVE"
    $deadline = (Get-Date).AddSeconds(300)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 1
        $now = [int64](@(Invoke-ValkeyCli $Stack "LASTSAVE")[0])
        $p = Invoke-ValkeyCli $Stack "INFO persistence"
        if ($now -ne $before -and ($p -match '^rdb_bgsave_in_progress:0')) {
            if (-not ($p -match '^rdb_last_bgsave_status:ok')) { throw "BGSAVE termino con error en $($Stack.Valkey)." }
            return
        }
    }
    throw "BGSAVE no termino en 300 s en $($Stack.Valkey)."
}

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
    Wait-BgSave $Stack

    New-Item -ItemType Directory -Force $dest | Out-Null
    $rdb = Join-Path $dest "dump.rdb"
    Invoke-Docker @("cp", "$($Stack.Valkey):/data/dump.rdb", $rdb)
    $hash = (Get-FileHash $rdb -Algorithm SHA256).Hash.ToLower()
    Write-Utf8File (Join-Path $dest "dump.rdb.sha256") "$hash  dump.rdb`n"
    $keys = (Invoke-ValkeyCli $Stack "DBSIZE") -join ""
    Write-Utf8File (Join-Path $dest "info.txt") "stack=$($Stack.Name)`ncontenedor=$($Stack.Valkey)`nfecha=$ts`nclaves=$keys`n"
    $size = [math]::Round((Get-Item $rdb).Length / 1MB, 1)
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
    Write-Utf8File (Join-Path $Dest "context.db.sha256") "$hash  context.db`n"
    Write-Utf8File (Join-Path $Dest "info.txt") "sqlite_bytes=$($b.Json.bytes)`nsqlite_schema=$($b.Json.schema_version)`n" -Append
    Write-Result "OK" "backup SQLite: context.db ($([math]::Round($b.Json.bytes / 1KB, 1)) KB, esquema $($b.Json.schema_version), integrity ok)"
}

function Test-FileSha {
    # Compara <archivo> con <archivo>.sha256 si existe; sin .sha256 solo avisa.
    param([string]$Path, [string]$Label)
    $shaFile = "$Path.sha256"
    if (-not (Test-Path $shaFile)) { Write-Result "WARN" "El backup no tiene $(Split-Path $shaFile -Leaf); no se puede verificar su integridad."; return }
    $expected = ((Get-Content $shaFile -TotalCount 1) -split '\s+')[0].ToLower()
    if ($expected -ne (Get-FileHash $Path -Algorithm SHA256).Hash.ToLower()) { throw "SHA-256 $Label no coincide. No se restaura." }
    Write-Result "OK" "SHA-256 $Label verificado"
}

function Test-SqliteBackup {
    # Verifica context.db de un backup sin modificarlo: SHA-256, integrity_check y que la
    # imagen actual conozca todas sus migraciones (si no, el servicio no arrancaria).
    param($Stack, [string]$Src)
    Test-FileSha (Join-Path $Src "context.db") "de context.db"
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

function Restore-ValkeyVolume {
    # Aparta appendonlydir y dump.rdb actuales (sin borrarlos), carga el RDB y reconstruye el AOF.
    # Con appendonly yes y sin AOF, Valkey arranca VACIO e ignora dump.rdb: por eso se carga
    # el RDB sin AOF, se activa AOF (reescritura desde memoria) y se apaga limpio.
    param($Stack, [string]$Src, [string]$Image, [string]$Ts)
    $prep = "set -e; if [ -d /data/appendonlydir ]; then mv /data/appendonlydir /data/appendonlydir.pre-restore-$Ts; fi; " +
        "if [ -f /data/dump.rdb ]; then mv /data/dump.rdb /data/dump.rdb.pre-restore-$Ts; fi; " +
        "cp /restore/dump.rdb /data/dump.rdb; chown valkey /data/dump.rdb"
    Invoke-Docker @("run", "--rm", "--user", "0", "-v", "$($Stack.Volume):/data", "-v", "${Src}:/restore:ro", "--entrypoint", "sh", $Image, "-c", $prep)

    $loader = "$($Stack.Valkey)-restore"
    Invoke-Docker @("run", "-d", "--rm", "--name", $loader, "-v", "$($Stack.Volume):/data", $Image,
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
    Write-Result "OK" "AOF reconstruido. Los archivos previos quedaron como *.pre-restore-$Ts en el volumen."
}

function Restore-SqliteVolume {
    # Lo hace el UID de la imagen (10001), sin root. La copia llega de Windows con modo 0755.
    param($Stack, [string]$Src, [string]$Ts)
    $d = $Stack.DataDir
    $copy = "set -e; for f in context.db context.db-wal context.db-shm; do if [ -e $d/`$f ]; then mv $d/`$f $d/`$f.pre-restore-$Ts; fi; done; " +
        "cp /restore/context.db $d/context.db; chmod 0640 $d/context.db"
    $r = Invoke-AppImageRun $Stack @("-v", "$($Stack.DataVolume):$d", "-v", "${Src}:/restore:ro", "--entrypoint", "sh", $Stack.AppImage, "-c", $copy)
    if ($r.Code -ne 0) { throw "No se pudo copiar context.db al volumen $($Stack.DataVolume)." }
    Write-Result "OK" "context.db restaurado. Los archivos previos quedaron como context.db*.pre-restore-$Ts en el volumen."
}

function Restore-Stack {
    param($Stack)
    if (-not $From) { throw "Indique -From <carpeta del backup>." }
    $src = (Resolve-Path -LiteralPath $From).Path
    $rdb = Join-Path $src "dump.rdb"
    if (-not (Test-Path $rdb)) { throw "No existe $rdb." }
    Test-FileSha $rdb "del backup"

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
    Restore-ValkeyVolume $Stack $src $image $ts
    if ($hasDb) { Restore-SqliteVolume $Stack $src $ts }
    Start-Stack $Stack
    $db = (Invoke-ValkeyCli $Stack "DBSIZE") -join ""
    Write-Result "OK" "restore $($Stack.Name) completo: $db claves"
}
