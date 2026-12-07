# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onefile specification for CryptoMiner.exe (Windows 11 Satellite)."""

from PyInstaller.utils.hooks import collect_submodules

hiddenimports = (
    collect_submodules("m4miner")
    + collect_submodules("keyring.backends")
    + [
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.loops.asyncio",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.on",
        "pydantic",
        "pydantic_settings",
        "httpx",
        "keyring",
        "keyring.backends.Windows",
        "m4miner.cluster",
        "m4miner.windows",
        "m4miner.adapters.telemetry.windows",
        "m4miner.adapters.miner.srbminer",
    ]
)

a = Analysis(
    ["../../src/m4miner/cli.py"],
    pathex=["../../src"],
    binaries=[],
    datas=[
        ("../../src/m4miner/observability/static", "m4miner/observability/static"),
    ],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "PIL.ImageTk"],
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
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    uac_admin=True,
    manifest="app.manifest",
)
