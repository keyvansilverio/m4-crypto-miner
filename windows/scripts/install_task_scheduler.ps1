#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
  Register CryptoMinerTask.xml in Windows Task Scheduler and apply LAN-only TCP 8788 firewall rule.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "C:\CryptoMiner",
    [string]$ExePath = "C:\CryptoMiner\CryptoMiner.exe",
    [string]$ConfigPath = "C:\CryptoMiner\config\settings.yaml",
    [string]$TaskName = "CryptoMinerSatellite",
    [string]$TaskUser = "$env:USERDOMAIN\$env:USERNAME",
    [int]$SatellitePort = 8788
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$TemplateXml = Join-Path $RepoRoot "windows\packaging\CryptoMinerTask.xml"
$FirewallScript = Join-Path $PSScriptRoot "firewall_satellite.ps1"

if (-not (Test-Path $TemplateXml)) {
    throw "Task XML template not found: $TemplateXml"
}

Write-Host "==> Setting machine-level ROLE=satellite environment variable..."
[Environment]::SetEnvironmentVariable("ROLE", "satellite", "Machine")

Write-Host "==> Rendering Task Scheduler XML for user '$TaskUser' and binary '$ExePath'..."
[xml]$XmlDoc = Get-Content -Path $TemplateXml -Raw -Encoding UTF8
$XmlDoc.Task.Principals.Principal.UserId = $TaskUser
$XmlDoc.Task.Actions.Exec.Command = $ExePath
$XmlDoc.Task.Actions.Exec.Arguments = "run --config `"$ConfigPath`" --port $SatellitePort"
$XmlDoc.Task.Actions.Exec.WorkingDirectory = $InstallDir

$RenderedXml = Join-Path $env:TEMP "CryptoMinerTask.rendered.xml"
$XmlDoc.Save($RenderedXml)

try {
    Write-Host "==> Registering scheduled task '$TaskName'..."
    & schtasks.exe /Create /TN $TaskName /XML $RenderedXml /F
    if ($LASTEXITCODE -ne 0) {
        throw "schtasks /Create failed with exit code $LASTEXITCODE"
    }
}
finally {
    if (Test-Path $RenderedXml) {
        Remove-Item -Path $RenderedXml -Force
    }
}

Write-Host "==> Applying Satellite LAN firewall rule..."
& $FirewallScript -Port $SatellitePort

Write-Host "Task '$TaskName' registered (RunLevel: HighestAvailable, AC-only, ROLE=satellite)."
