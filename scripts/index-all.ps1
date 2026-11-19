<#
.SYNOPSIS
    Indexa todos los proyectos registrados y habilitados en projects.json.
    Cada repositorio mantiene un índice independiente en Valkey.
.EXAMPLE
    .\index-all.ps1
.EXAMPLE
    .\index-all.ps1 -Full
#>
param([switch]$Full)
. (Join-Path $PSScriptRoot "_common.ps1")

$CliArgs = @("index-all")
if ($Full) { $CliArgs += "--full" }
Invoke-RepoContext @CliArgs
