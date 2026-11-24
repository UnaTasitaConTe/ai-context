<#
.SYNOPSIS
    Punto de entrada unico para operar IA Context (stacks context y pg).
.DESCRIPTION
    Stacks (cada uno es independiente: Compose, imagen, Valkey y ACL propios):
      context : Valkey + MCP repo-context           (puerto 8848, Valkey 6379)
      pg      : Valkey + MCP postgres-cache         (puerto 8849, Valkey interno)
      gateway : nginx, unica puerta de entrada de los MCP (127.0.0.1:8848 y :8849);
                los *-mcp no publican puertos. Se inicia al final y se detiene primero.

    Comandos:
      start   levanta el stack (-Build reconstruye las imagenes), espera a healthy,
              sincroniza el venv del host y (context) guarda la referencia del despliegue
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
      baseline guarda a mano la huella del despliegue de context (imagen, compose, ACL,
              clave publica montada y seguridad del contenedor); start la guarda sola y
              doctor avisa de cualquier diferencia

    -Target context|pg|gateway|all (por defecto all). Orden de arranque: context, pg, gateway.
    Orden de parada: gateway, pg, context.

    Las funciones viven en ops\ (Fase 10): common, stack, gateway, backup, doctor, ledger, memory y baseline.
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

    [ValidateSet("context", "pg", "gateway", "all")]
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
        # Venv del host que usan el shim y los hooks (Fase 10: se lanzan sin uv run).
        HostSync    = @()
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
        HostSync    = @("--extra", "postgres")
    }
}

# nginx como unica puerta de entrada de los MCP (Fase 10). Sin Valkey ni datos: no va en $Stacks.
$Gateway = @{
    Name      = "gateway"
    Project   = "gateway"
    Dir       = Join-Path $Root "gateway"
    App       = "gateway-nginx"
    Ports     = @(8848, 8849)
    Upstreams = @("context-mcp", "pg-cache-mcp")
}

# Funciones por comando (dot-source: comparten los parametros y variables de este script).
foreach ($module in "common", "stack", "gateway", "backup", "doctor", "ledger", "memory", "baseline") {
    . (Join-Path $Root "ops\$module.ps1")
}

switch ($Command) {
    "start" {
        foreach ($s in @(Get-Selected)) { Start-Stack $s }
        if (Test-GatewaySelected) { Start-Gateway $Gateway }
    }
    "stop" {
        if (Test-GatewaySelected) { Stop-Gateway $Gateway }
        foreach ($s in @(Get-Selected -Reverse)) { Stop-Stack $s }
    }
    "status" { Show-Status }
    "logs" { Show-Logs }
    "doctor" { Invoke-Doctor }
    "backup" { foreach ($s in @(Get-Selected)) { $null = Backup-Stack $s } }
    "restore" {
        if ($Target -in @("all", "gateway")) { throw "restore requiere -Target context o pg." }
        Restore-Stack (@(Get-Selected)[0])
    }
    "ledger" { Invoke-Ledger }
    "memory" { Invoke-Memory }
    "baseline" { Save-DeployBaseline }
}
