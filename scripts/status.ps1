<#
.SYNOPSIS
    Muestra el estado del índice. Sin parámetros, reporta todos los proyectos
    registrados. Con -Root reporta el estado de un repositorio individual.
.EXAMPLE
    .\status.ps1
.EXAMPLE
    .\status.ps1 -Root "C:\REPOSITORIOS\FVP-AZURE\Makers.Module.MFFVP.Backend"
#>
param([string]$Root)
. (Join-Path $PSScriptRoot "_common.ps1")

if ($Root) {
    Invoke-RepoContext status --root $Root
}
else {
    Invoke-RepoContext status-all
}
