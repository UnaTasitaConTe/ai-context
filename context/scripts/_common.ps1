# Utilidades compartidas por los scripts de repo-context.
$ErrorActionPreference = "Stop"

# Carpeta del proyecto Python repo-context.
$script:RepoContextProject = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

function Invoke-RepoContext {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$CliArgs)
    uv run --project $script:RepoContextProject python -m repo_context.cli @CliArgs
}

# Alias de compatibilidad con el nombre anterior.
Set-Alias -Name Invoke-FvpContext -Value Invoke-RepoContext -Scope Script
