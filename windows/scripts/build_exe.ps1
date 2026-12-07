#Requires -Version 5.1
<#
.SYNOPSIS
  Build portable CryptoMiner.exe via PyInstaller on Windows 11, generate SHA-256, and run smoke test.
#>
[CmdletBinding()]
param(
    [string]$PythonExe = "python",
    [string]$SpecPath = "windows/packaging/CryptoMiner.spec",
    [string]$DistDir = "dist"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Push-Location $RepoRoot

try {
    Write-Host "==> Installing editable package with [dev,windows,packaging] extras..."
    & $PythonExe -m pip install --upgrade pip
    & $PythonExe -m pip install -e ".[dev,windows,packaging]"

    Write-Host "==> Running PyInstaller (--noconfirm --clean) on $SpecPath..."
    & $PythonExe -m PyInstaller $SpecPath --noconfirm --clean --distpath $DistDir

    $ExePath = Join-Path $DistDir "CryptoMiner.exe"
    if (-not (Test-Path $ExePath)) {
        throw "Expected binary not found at $ExePath"
    }

    Write-Host "==> Smoke-testing $ExePath --help..."
    & $ExePath --help
    if ($LASTEXITCODE -ne 0) {
        throw "Smoke test '$ExePath --help' exited with code $LASTEXITCODE"
    }

    Write-Host "==> Generating SHA-256 checksum..."
    $HashObj = Get-FileHash -Path $ExePath -Algorithm SHA256
    $ShaFile = "$ExePath.sha256"
    "$($HashObj.Hash.ToLowerInvariant())  CryptoMiner.exe" | Set-Content -Path $ShaFile -Encoding ASCII

    Write-Host "Build succeeded: $ExePath"
    Write-Host "SHA-256 ($ShaFile): $($HashObj.Hash.ToLowerInvariant())"
}
finally {
    Pop-Location
}
