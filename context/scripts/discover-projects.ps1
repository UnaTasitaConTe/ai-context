<#
.SYNOPSIS
    Descubre repositorios válidos dentro de C:\REPOSITORIOS.
.DESCRIPTION
    Sin parámetros muestra los proyectos encontrados. Con -Register los
    registra en projects.json sin duplicar los existentes.
.EXAMPLE
    .\discover-projects.ps1
.EXAMPLE
    .\discover-projects.ps1 -Register
#>
param([switch]$Register)
. (Join-Path $PSScriptRoot "_common.ps1")

if ($Register) {
    Invoke-RepoContext register-discovered
}
else {
    Invoke-RepoContext discover
}
