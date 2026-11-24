# doctor: diagnostico de solo lectura (Fase 10: sale de ai-context.ps1).
# Cada Test-* escribe sus lineas con Write-Result; las que devuelven $false cortan el
# resto de comprobaciones de ese stack.

function Test-StackConfig {
    # Archivos, .env, users.acl y compose.yml.
    param($s)
    $missing = $s.Files | Where-Object { -not (Test-Path (Join-Path $s.Dir $_)) }
    if ($missing) { Write-Result "FAIL" "faltan archivos: $($missing -join ', ')"; return $false }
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
    $true
}

function Test-StackContainers {
    # Existencia, proyecto Compose y salud; $true solo si los dos contenedores corren.
    param($s)
    $iv = Get-ContainerInfo $s.Valkey
    $ia = Get-ContainerInfo $s.App
    if (-not $iv -or -not $ia) { Write-Result "WARN" "stack no iniciado (.\ai-context.ps1 start -Target $($s.Name))"; return $false }
    $foreign = @(@($s.Valkey, $iv), @($s.App, $ia)) | Where-Object { $_[1].Project -ne $s.Project }
    if ($foreign) {
        foreach ($f in $foreign) { Write-Result "WARN" "$($f[0]) pertenece al proyecto '$($f[1].Project)', no a '$($s.Project)' (stack anterior); se omiten las demas comprobaciones" }
        return $false
    }
    foreach ($pair in @(@($s.Valkey, $iv), @($s.App, $ia))) {
        if ($pair[1].State -eq "running" -and $pair[1].Health -eq "healthy") { Write-Result "OK" "$($pair[0]) healthy" }
        elseif ($pair[1].State -eq "restarting") { Write-Result "FAIL" "$($pair[0]) se reinicia en bucle; revise: .\ai-context.ps1 logs -Target $($s.Name)" }
        elseif ($pair[1].State -ne "running") { Write-Result "WARN" "$($pair[0]) detenido ($($pair[1].State))" }
        else { Write-Result "FAIL" "$($pair[0]) salud: $($pair[1].Health)" }
    }
    $iv.State -eq "running" -and $ia.State -eq "running"
}

function Test-StackHardening {
    # Puertos solo en loopback y hardening de la app; devuelve el UID de la app.
    param($s)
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
    $uid
}

function Test-StackSqlite {
    # Volumen, permisos, integridad y migraciones; si la base esta bien, ledger, memorias,
    # invalidacion, grafo y referencia del despliegue.
    param($s, [string]$Uid)
    $mounts = ((Get-DockerOutput @("inspect", $s.App, "--format", '{{range .Mounts}}{{.Name}}|{{.Destination}}|{{.RW}} {{end}}')).Lines -join " ")
    if ($mounts -match [regex]::Escape("$($s.DataVolume)|$($s.DataDir)|true")) { Write-Result "OK" "SQLite: volumen $($s.DataVolume) montado en $($s.DataDir)" }
    else { Write-Result "FAIL" "SQLite: $($s.DataVolume) no esta montado en $($s.DataDir) (recree con .\ai-context.ps1 start -Target $($s.Name) -Build)" }
    if ((Get-DockerOutput @("exec", $s.App, "test", "-w", $s.DataDir)).Code -eq 0) { Write-Result "OK" "SQLite: $($s.DataDir) escribible por UID $Uid" }
    else { Write-Result "FAIL" "SQLite: $($s.DataDir) no es escribible por UID $Uid" }
    $chk = Invoke-Shared $s @("check")
    $j = $chk.Json
    if ($chk.Code -eq 0 -and $j -and $j.ok) {
        $ver = @($j.migrations.applied | Sort-Object)[-1]
        if ($null -eq $ver) { $ver = 0 }
        Write-Result "OK" "SQLite: integrity ok, journal_mode $($j.journal_mode), esquema $ver, $([math]::Round($j.bytes / 1KB, 1)) KB"
        $lg = Invoke-AppPython $s @("execution_ledger", "attention")
        if ($lg.Code -ne 0 -or -not $lg.Json) { Write-Result "FAIL" "ledger: no responde ($($lg.Raw))" }
        elseif ([int]$lg.Json.attention -gt 0) { Write-Result "WARN" "ledger: $($lg.Json.attention) operaciones necesitan atencion (.\ai-context.ps1 ledger)" }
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

function Test-StackService {
    # /healthz, persistencia de Valkey, ACL y (context) namespaces frente al registro.
    param($s)
    try {
        $code = (Invoke-WebRequest "http://127.0.0.1:$($s.Port)/healthz" -UseBasicParsing -TimeoutSec 3).StatusCode
        if ($code -eq 200) { Write-Result "OK" "/healthz responde 200 en $($s.Port)" } else { Write-Result "FAIL" "/healthz devolvio $code" }
    }
    catch { Write-Result "FAIL" "/healthz no responde en $($s.Port)" }

    $p = Invoke-ValkeyCli $s "INFO persistence"
    if ($p -match '^aof_enabled:1') { Write-Result "OK" "AOF activo" } else { Write-Result "FAIL" "AOF inactivo" }
    if ($p -match '^aof_last_write_status:ok') { Write-Result "OK" "ultima escritura AOF correcta" } else { Write-Result "FAIL" "ultima escritura AOF con error" }
    if ($p -match '^rdb_last_bgsave_status:ok') { Write-Result "OK" "ultimo BGSAVE correcto" } else { Write-Result "WARN" "ultimo BGSAVE con error" }

    # Fase 10: Valkey tiene maxmemory sin desalojo; al llenarse, las escrituras fallan.
    $mem = Invoke-ValkeyCli $s "INFO memory"
    $used = [int64](($mem | Where-Object { $_ -match '^used_memory:' }) -replace '^used_memory:', '').Trim()
    $max = [int64](($mem | Where-Object { $_ -match '^maxmemory:' }) -replace '^maxmemory:', '').Trim()
    if ($max -le 0) { Write-Result "WARN" "Valkey sin maxmemory (recree con .\ai-context.ps1 start -Target $($s.Name))" }
    else {
        $pct = [math]::Round(100 * $used / $max)
        $msg = "Valkey usa $([math]::Round($used / 1MB)) MB de $([math]::Round($max / 1MB)) MB ($pct %)"
        if ($pct -ge 80) { Write-Result "WARN" "$msg; suba maxmemory y mem_limit en compose.yml" } else { Write-Result "OK" $msg }
    }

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

function Test-Clients {
    # Los MCP de Kiro apuntan a context\ o pg-cache\ de esta raiz; sin contenedores del stack anterior.
    $mcpJson = Join-Path $env:USERPROFILE ".kiro\settings\mcp.json"
    if (Test-Path $mcpJson) {
        $cfg = Get-Content $mcpJson -Raw | ConvertFrom-Json
        $known = @($Stacks.Values | ForEach-Object { $_.Dir })
        foreach ($srv in $cfg.mcpServers.PSObject.Properties) {
            $a = @($srv.Value.args)
            $ix = [array]::IndexOf($a, "--project")
            $proj = $null
            if ($ix -ge 0 -and $ix + 1 -lt $a.Count) { $proj = $a[$ix + 1] }
            elseif ([string]$srv.Value.command -match '^(.+)\\\.venv\\Scripts\\python\.exe$') { $proj = $Matches[1] }
            if (-not $proj) { continue }
            if ($known -contains $proj) { Write-Result "OK" "Kiro MCP '$($srv.Name)' usa $proj" }
            else { Write-Result "WARN" "Kiro MCP '$($srv.Name)' usa $proj (no es context\ ni pg-cache\ de $Root)" }
        }
    }
    foreach ($old in @("repo-context-valkey", "repo-context-mcp")) {
        if (Get-ContainerInfo $old) { Write-Result "WARN" "existe el contenedor del stack anterior: $old" }
    }
}

function Invoke-Doctor {
    $d = Get-DockerOutput @("info", "--format", "{{.ServerVersion}}")
    if ($d.Code -eq 0) { Write-Result "OK" "Docker activo (servidor $($d.Lines[0]))" }
    else { Write-Result "FAIL" "Docker no responde"; return }

    $free = [math]::Round((Get-PSDrive -Name ($Root.Substring(0, 1))).Free / 1GB, 0)
    if ($free -ge 10) { Write-Result "OK" "Espacio libre en disco: $free GB" } else { Write-Result "WARN" "Poco espacio libre: $free GB" }

    foreach ($s in @(Get-Selected)) {
        Write-Host ""
        Write-Host "== $($s.Name)"
        if (-not (Test-StackConfig $s)) { continue }
        if (-not (Test-StackContainers $s)) { continue }
        $uid = Test-StackHardening $s
        if ($s.DataVolume) { Test-StackSqlite $s $uid }
        Test-StackService $s
    }

    if (Test-GatewaySelected) { Test-Gateway $Gateway }

    Write-Host ""
    Test-Clients

    Write-Host ""
    Write-Host ("Resumen: {0} FAIL, {1} WARN" -f $script:Fails, $script:Warns)
    if ($script:Fails -gt 0) { exit 1 }
}
