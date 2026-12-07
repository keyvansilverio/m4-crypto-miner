#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
  Windows 11 / AOKZOE A1 Pro setup helper for CryptoMiner Satellite (ROLE=satellite).

.DESCRIPTION
  1. Prepares C:\CryptoMiner directory structure and ROLE=satellite configuration.
  2. Grants Huge Pages (SeLockMemoryPrivilege) via secedit for RandomX +20-50% uplift.
  3. Scopes Microsoft Defender folder exclusion strictly to the application directory.
  4. Provides SHA-256 verified download/checklist helpers for RyzenAdj, LibreHardwareMonitor,
     XMRig, and SRBMiner-MULTI.
  5. Documents optional NSSM service setup vs preferred Task Scheduler (Session 0 notes).
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "C:\CryptoMiner",
    [string]$TargetUser = "$env:USERDOMAIN\$env:USERNAME",
    [switch]$GrantHugePages,
    [switch]$ConfigureDefenderExclusion,
    [switch]$InstallNssmService,
    [switch]$DownloadTools
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$BinDir = Join-Path $InstallDir "bin"
$ConfigDir = Join-Path $InstallDir "config"
$LogDir = Join-Path $InstallDir "logs"

foreach ($Dir in @($InstallDir, $BinDir, $ConfigDir, $LogDir)) {
    if (-not (Test-Path $Dir)) {
        New-Item -ItemType Directory -Path $Dir -Force | Out-Null
    }
}

Write-Host "==> Configuring ROLE=satellite defaults in $InstallDir..."
[Environment]::SetEnvironmentVariable("ROLE", "satellite", "Machine")

$DestConfig = Join-Path $ConfigDir "settings.yaml"
$SrcConfig = Join-Path $RepoRoot "config\settings.aokzoe.example.yaml"
if (-not (Test-Path $DestConfig) -and (Test-Path $SrcConfig)) {
    Copy-Item -Path $SrcConfig -Destination $DestConfig
    Write-Host "Copied $SrcConfig -> $DestConfig"
}

$DestEnv = Join-Path $InstallDir ".env"
$SrcEnv = Join-Path $RepoRoot ".env.example"
if (-not (Test-Path $DestEnv) -and (Test-Path $SrcEnv)) {
    Copy-Item -Path $SrcEnv -Destination $DestEnv
    Write-Host "Copied $SrcEnv -> $DestEnv (set ROLE=satellite and NODE_TOKEN)"
}

if ($GrantHugePages) {
    Write-Host "==> Granting SeLockMemoryPrivilege (Lock Pages in Memory) to '$TargetUser'..."
    $CfgInf = Join-Path $env:TEMP "secpol_hugepages.cfg"
    $SecDb = Join-Path $env:TEMP "secpol_hugepages.sdb"
    & secedit.exe /export /cfg $CfgInf /quiet
    $Content = Get-Content -Path $CfgInf -Raw
    if ($Content -match "SeLockMemoryPrivilege\s*=") {
        if ($Content -notmatch [regex]::Escape($TargetUser)) {
            $Content = $Content -replace "(SeLockMemoryPrivilege\s*=\s*[^\r\n]+)", "`$1,$TargetUser"
        }
    }
    else {
        $Content = $Content -replace "(\[Privilege Rights\])", "`$1`r`nSeLockMemoryPrivilege = $TargetUser"
    }
    Set-Content -Path $CfgInf -Value $Content -Encoding Unicode
    & secedit.exe /configure /db $SecDb /cfg $CfgInf /areas USER_RIGHTS /quiet
    Remove-Item -Path $CfgInf, $SecDb -Force -ErrorAction SilentlyContinue
    Write-Host "SeLockMemoryPrivilege configured. Sign out/reboot Windows 11 for token refresh."
}

if ($ConfigureDefenderExclusion) {
    Write-Host "==> Adding scoped Microsoft Defender exclusion ONLY for '$InstallDir'..."
    Add-MpPreference -ExclusionPath $InstallDir
}

function Invoke-VerifiedToolCheck {
    param(
        [string]$Name,
        [string]$ExpectedPath,
        [string]$SourceUrl,
        [string]$ExpectedSha256 = ""
    )
    if (Test-Path $ExpectedPath) {
        $Actual = (Get-FileHash -Path $ExpectedPath -Algorithm SHA256).Hash.ToLowerInvariant()
        Write-Host "[OK] $Name present at $ExpectedPath (SHA256: $Actual)"
        if ($ExpectedSha256 -and ($Actual -ne $ExpectedSha256.ToLowerInvariant())) {
            throw "$Name SHA-256 mismatch! Expected $ExpectedSha256, got $Actual"
        }
    }
    else {
        Write-Host "[MISSING] $Name -> place verified binary at $ExpectedPath"
        Write-Host "          Official release: $SourceUrl"
        if ($DownloadTools -and $ExpectedSha256) {
            $TmpZip = Join-Path $env:TEMP "$Name.download"
            Invoke-WebRequest -Uri $SourceUrl -OutFile $TmpZip -UseBasicParsing
            $DlHash = (Get-FileHash -Path $TmpZip -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($DlHash -ne $ExpectedSha256.ToLowerInvariant()) {
                Remove-Item $TmpZip -Force
                throw "Downloaded $Name failed SHA-256 verification!"
            }
            Write-Host "Downloaded & verified $Name to $TmpZip (extract into $BinDir)."
        }
    }
}

Write-Host "==> Hardware & Miner Binary Checklist (bin/):"
Invoke-VerifiedToolCheck -Name "RyzenAdj" `
    -ExpectedPath (Join-Path $BinDir "ryzenadj.exe") `
    -SourceUrl "https://github.com/FlyGoat/RyzenAdj/releases"
Invoke-VerifiedToolCheck -Name "LibreHardwareMonitor" `
    -ExpectedPath (Join-Path $BinDir "LibreHardwareMonitor.exe") `
    -SourceUrl "https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases"
Invoke-VerifiedToolCheck -Name "XMRig" `
    -ExpectedPath (Join-Path $BinDir "xmrig.exe") `
    -SourceUrl "https://github.com/xmrig/xmrig/releases"
Invoke-VerifiedToolCheck -Name "SRBMiner-MULTI" `
    -ExpectedPath (Join-Path $BinDir "SRBMiner-MULTI.exe") `
    -SourceUrl "https://github.com/doktor83/SRBMiner-MULTI/releases"

if ($InstallNssmService) {
    <#
      Session 0 vs Task Scheduler Limitations:
      - Windows Services (NSSM) execute in Session 0 as LocalSystem/service account.
      - Session 0 CANNOT access the interactive user's DPAPI Windows Credential Manager vault
        (keyring) and CANNOT send WM_SYSCOMMAND SC_MONITORPOWER to turn off the handheld screen.
      - Therefore, Task Scheduler (InteractiveToken + HighestAvailable + AC-only triggers) is the
        RECOMMENDED persistence mechanism on AOKZOE A1 Pro. Use NSSM only for headless setups
        where NODE_TOKEN is supplied via restricted ACL .env (icacls) instead of user Credential Manager.
    #>
    $NssmCmd = Get-Command nssm.exe -ErrorAction SilentlyContinue
    if (-not $NssmCmd) {
        Write-Warning "nssm.exe not found in PATH; install NSSM or use install_task_scheduler.ps1."
    }
    else {
        $ExePath = Join-Path $InstallDir "CryptoMiner.exe"
        & nssm.exe install CryptoMiner $ExePath "run --config `"$DestConfig`" --port 8788"
        & nssm.exe set CryptoMiner AppDirectory $InstallDir
        & nssm.exe set CryptoMiner AppEnvironmentExtra "ROLE=satellite"
        & nssm.exe set CryptoMiner AppStdout (Join-Path $LogDir "service-stdout.log")
        & nssm.exe set CryptoMiner AppStderr (Join-Path $LogDir "service-stderr.log")
        & nssm.exe set CryptoMiner Start SERVICE_AUTO_START
        Write-Host "NSSM service 'CryptoMiner' configured (Session 0: use .env ACL for NODE_TOKEN)."
    }
}

Write-Host "==> Setup checklist complete. Next steps:"
Write-Host "  1. Store NODE_TOKEN in Credential Manager or restricted $DestEnv"
Write-Host "  2. Run: .\windows\scripts\install_task_scheduler.ps1 -InstallDir `"$InstallDir`""
Write-Host "  3. Validate: $InstallDir\CryptoMiner.exe preflight-windows --config `"$DestConfig`""
