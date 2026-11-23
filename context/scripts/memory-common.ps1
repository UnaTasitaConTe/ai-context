# Funciones comunes de la aprobacion de memorias (Fase 4). Se carga con dot-sourcing
# desde memory-keygen.ps1, memory-approve.ps1 y ..\..\ai-context.ps1.
#
# Clave privada: CNG (Microsoft Software Key Storage Provider) en el perfil del usuario,
# no exportable y con proteccion fuerte: Windows pide su contrasena en CADA firma.
# Clave publica y nombre de la clave: %LOCALAPPDATA%\ai-context\ (se monta :ro en context-mcp).

Add-Type -AssemblyName System.Core

$script:MemKsp = [System.Security.Cryptography.CngProvider]::MicrosoftSoftwareKeyStorageProvider
$script:MemDefaultKeyDir = Join-Path $env:LOCALAPPDATA "ai-context"

function ConvertTo-MemHex {
    param([byte[]]$Bytes)
    -join ($Bytes | ForEach-Object { $_.ToString("x2") })
}

function Get-MemSha256Hex {
    param([byte[]]$Bytes)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { ConvertTo-MemHex $sha.ComputeHash($Bytes) } finally { $sha.Dispose() }
}

function Get-MemNowMs { [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() }

function New-MemNonce {
    $b = New-Object byte[] 16
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($b) } finally { $rng.Dispose() }
    ConvertTo-MemHex $b
}

function Get-MemKeyConfig {
    param([string]$KeyDir)
    $f = Join-Path $KeyDir "memory-approver.key.json"
    if (-not (Test-Path $f)) { return $null }
    Get-Content $f -Raw | ConvertFrom-Json
}

function Open-MemKey {
    param([string]$Name)
    if (-not [System.Security.Cryptography.CngKey]::Exists($Name, $script:MemKsp)) { return $null }
    [System.Security.Cryptography.CngKey]::Open($Name, $script:MemKsp)
}

function New-MemKey {
    # Windows abre un dialogo para elegir el nivel de seguridad (elegir Alto) y la contrasena.
    # -NoPassword (Fase 8): sin proteccion de UI; la confirmacion la da el dialogo de permiso
    # del cliente (Claude Code o Kiro). Cualquier proceso del usuario puede firmar con ella.
    param([string]$Name, [switch]$NoPassword)
    $p = New-Object System.Security.Cryptography.CngKeyCreationParameters
    $p.Provider = $script:MemKsp
    $p.ExportPolicy = [System.Security.Cryptography.CngExportPolicies]::None
    $p.KeyUsage = [System.Security.Cryptography.CngKeyUsages]::Signing
    if (-not $NoPassword) {
        $p.UIPolicy = New-Object System.Security.Cryptography.CngUIPolicy(
            [System.Security.Cryptography.CngUIProtectionLevels]::ForceHighProtection,
            "AI Context - aprobacion de memorias", "Firma las aprobaciones de memorias de IA Context",
            "Aprobacion de memorias", $null)
    }
    [System.Security.Cryptography.CngKey]::Create([System.Security.Cryptography.CngAlgorithm]::ECDsaP256, $Name, $p)
}

function Get-MemPublicKey {
    # BCRYPT_ECCKEY_BLOB: magic(4) | cbKey(4) | X(32) | Y(32). No pide contrasena.
    param($Key)
    $blob = $Key.Export([System.Security.Cryptography.CngKeyBlobFormat]::EccPublicBlob)
    if ($blob.Length -ne 72) { throw "Clave publica inesperada ($($blob.Length) bytes)." }
    $x = ConvertTo-MemHex $blob[8..39]
    $y = ConvertTo-MemHex $blob[40..71]
    $point = [byte[]](@(4) + $blob[8..71])
    [pscustomobject]@{ x = $x; y = $y; key_id = (Get-MemSha256Hex $point) }
}

function Invoke-MemSign {
    # Firma r||s (64 bytes) sobre los bytes UTF-8 exactos del payload. Pide la contrasena.
    param($Key, [string]$Payload)
    $e = New-Object System.Security.Cryptography.ECDsaCng($Key)
    try {
        $sig = $e.SignData([Text.Encoding]::UTF8.GetBytes($Payload), [System.Security.Cryptography.HashAlgorithmName]::SHA256)
        ConvertTo-MemHex $sig
    }
    finally { $e.Dispose() }
}

function Invoke-MemCli {
    # python -m memory_engine dentro del contenedor; devuelve Code, Json y Raw.
    param([string]$Container, [string[]]$CliArgs)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { $out = & docker exec $Container /app/.venv/bin/python -m memory_engine @CliArgs 2>$null; $code = $LASTEXITCODE }
    finally { $ErrorActionPreference = $prev }
    $json = $null
    try { $json = (@($out) -join "`n") | ConvertFrom-Json } catch { }
    [pscustomobject]@{ Code = $code; Json = $json; Raw = (@($out) -join " ") }
}

function Write-MemPublicKey {
    param([string]$KeyDir, $Pub, [string]$KeyName)
    New-Item -ItemType Directory -Force $KeyDir | Out-Null
    $enc = New-Object Text.UTF8Encoding $false
    $pubJson = [ordered]@{ alg = "ECDSA_P256"; x = $Pub.x; y = $Pub.y; key_id = $Pub.key_id } | ConvertTo-Json -Compress
    [IO.File]::WriteAllText((Join-Path $KeyDir "memory-approver.pub.json"), $pubJson, $enc)
    $cfg = [ordered]@{ key_name = $KeyName; key_id = $Pub.key_id } | ConvertTo-Json -Compress
    [IO.File]::WriteAllText((Join-Path $KeyDir "memory-approver.key.json"), $cfg, $enc)
}
