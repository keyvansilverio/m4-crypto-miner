# Windows Packaging, UAC Manifest, Task Scheduler, NSSM & Firewall Reference

## 1. PyInstaller `.spec` Template (`CryptoMiner.spec`)

```python
# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hidden = (
    collect_submodules("m4miner")
    + collect_submodules("keyring.backends")
    + ["uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto"]
)

a = Analysis(
    ["../../src/m4miner/cli.py"],
    pathex=["../../src"],
    binaries=[],
    datas=[("../../src/m4miner/observability/static", "m4miner/observability/static")],
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="CryptoMiner",
    debug=False,
    strip=False,
    upx=False,
    console=True,
    uac_admin=True,
    manifest="CryptoMiner.exe.manifest",
)
```

*(Nuitka equivalent: `python -m nuitka --onefile --windows-uac-admin --output-filename=CryptoMiner.exe src/m4miner/cli.py`.)*

## 2. UAC Manifest XML (`CryptoMiner.exe.manifest`)

Required so `RyzenAdj`, `SeLockMemoryPrivilege`, and `WinRing0` (if enabled) can run:

```xml
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <assemblyIdentity version="1.0.0.0" processorArchitecture="amd64"
    name="CryptoMiner" type="win32"/>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="requireAdministrator" uiAccess="false"/>
      </requestedPrivileges>
    </security>
  </trustInfo>
</assembly>
```

## 3. Windows Task Scheduler XML (`CryptoMiner-Task.xml`)

Enforces `HighestAvailable` elevation and prevents starting or continuing on battery:

```xml
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled></LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>true</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>5</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>C:\CryptoMiner\CryptoMiner.exe</Command>
      <Arguments>run --role satellite --port 8788</Arguments>
      <WorkingDirectory>C:\CryptoMiner</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
```

Import command (elevated PowerShell):
```powershell
schtasks /Create /TN "CryptoMinerSatellite" /XML "C:\CryptoMiner\CryptoMiner-Task.xml" /F
```

## 4. NSSM Service Commands (Alternative Daemon Wrapper)

```powershell
nssm install CryptoMiner "C:\CryptoMiner\CryptoMiner.exe" "run --role satellite --port 8788"
nssm set CryptoMiner AppDirectory "C:\CryptoMiner"
nssm set CryptoMiner AppStdout "C:\CryptoMiner\logs\service-stdout.log"
nssm set CryptoMiner AppStderr "C:\CryptoMiner\logs\service-stderr.log"
nssm set CryptoMiner Start SERVICE_AUTO_START
nssm start CryptoMiner
```

## 5. LAN-Only Windows Firewall Rule (Satellite Port `8788`)

Allow inbound `GET /telemetry` (authenticated with `X-Node-Token`) **only** from
local LAN subnets and private profiles—never public interfaces:

```powershell
New-NetFirewallRule `
  -DisplayName "CryptoMiner Satellite Telemetry (LAN Only)" `
  -Direction Inbound `
  -Protocol TCP `
  -LocalPort 8788 `
  -RemoteAddress LocalSubnet `
  -Profile Private `
  -Action Allow
```

## 6. SmartScreen, Defender & Authenticode Notes

- **SmartScreen:** Unsigned PyInstaller/Nuitka binaries trigger "Windows protected
  your PC" on first run; unblock with `Unblock-File C:\CryptoMiner\CryptoMiner.exe`
  or sign with an Authenticode certificate (`signtool.exe sign /fd SHA256 ...`).
- **Microsoft Defender:** Heuristic false positives often hit `--onefile` UPX-packed
  binaries. Always set `upx=False` in `.spec` and scope a dedicated folder exclusion
  only on the mining rig (`Add-MpPreference -ExclusionPath "C:\CryptoMiner"`).
- **CI SHA Pinning:** In `.github/workflows/build-windows-exe.yml`, pin actions by
  full 40-hex commit SHA (e.g., `actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683`).
