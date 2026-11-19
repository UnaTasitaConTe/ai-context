<#
.SYNOPSIS
    Registra un proyecto específico, validando que esté dentro de C:\REPOSITORIOS.
.EXAMPLE
    .\register-project.ps1 -Path "C:\REPOSITORIOS\OTRO-PROYECTO"
.EXAMPLE
    .\register-project.ps1 -Path "C:\REPOSITORIOS\OTRO-PROYECTO" -Name "Otro Backend"
#>
param(
    [Parameter(Mandatory = $true)][string]$Path,
    [string]$Name
)
. (Join-Path $PSScriptRoot "_common.ps1")

$CliArgs = @("register", "--path", $Path)
if ($Name) { $CliArgs += @("--name", $Name) }
Invoke-RepoContext @CliArgs
