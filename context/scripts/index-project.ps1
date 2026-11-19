<#
.SYNOPSIS
    Indexa un único proyecto registrado por su identificador.
.EXAMPLE
    .\index-project.ps1 -ProjectId "mffvp-backend"
.EXAMPLE
    .\index-project.ps1 -ProjectId "mffvp-backend" -Full
#>
param(
    [Parameter(Mandatory = $true)][string]$ProjectId,
    [switch]$Full
)
. (Join-Path $PSScriptRoot "_common.ps1")

$CliArgs = @("index-project", "--project-id", $ProjectId)
if ($Full) { $CliArgs += "--full" }
Invoke-RepoContext @CliArgs
