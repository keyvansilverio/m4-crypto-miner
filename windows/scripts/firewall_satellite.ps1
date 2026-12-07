#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
  Configure Windows Defender Firewall rule for CryptoMiner Satellite telemetry (TCP 8788, LAN-only).
#>
[CmdletBinding()]
param(
    [int]$Port = 8788,
    [string]$RuleName = "CryptoMiner Satellite Telemetry (LAN Only)"
)

$ErrorActionPreference = "Stop"

$Existing = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
if ($Existing) {
    Write-Host "==> Removing existing firewall rule '$RuleName'..."
    $Existing | Remove-NetFirewallRule
}

Write-Host "==> Creating LAN-only Private-profile firewall rule on TCP $Port..."
New-NetFirewallRule `
    -DisplayName $RuleName `
    -Description "Allow Hub (mac_mini_m4) to poll CryptoMiner Satellite /telemetry over local subnet only." `
    -Direction Inbound `
    -Protocol TCP `
    -LocalPort $Port `
    -RemoteAddress LocalSubnet `
    -Profile Private `
    -Action Allow | Out-Null

Get-NetFirewallRule -DisplayName $RuleName | Format-Table DisplayName, Enabled, Direction, Profile, Action
