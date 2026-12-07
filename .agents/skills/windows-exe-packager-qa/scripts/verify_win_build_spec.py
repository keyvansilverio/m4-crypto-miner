#!/usr/bin/env python3.12
"""Validate PyInstaller .spec, UAC manifest, Task Scheduler XML, and SHA-pinned CI.

Python 3.12+ standard library only. Supports --mock for offline validation and
real file checks via --spec, --manifest, --task-xml, --workflow, and --firewall-ps1.
"""

from __future__ import annotations

import argparse
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

SHA_PIN_RE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)@([0-9a-f]{40})\b")
ANY_USES_RE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)")

MOCK_SPEC = """# mock spec
a = Analysis(["src/m4miner/cli.py"], pathex=["src"])
exe = EXE(a.scripts, name="CryptoMiner", console=True, uac_admin=True,
          manifest="CryptoMiner.exe.manifest", upx=False)
"""

MOCK_MANIFEST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="requireAdministrator" uiAccess="false"/>
      </requestedPrivileges>
    </security>
  </trustInfo>
</assembly>
"""

MOCK_TASK_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Principals>
    <Principal id="Author">
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>true</StopIfGoingOnBatteries>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>C:\\CryptoMiner\\CryptoMiner.exe</Command>
      <Arguments>run --role satellite --port 8788</Arguments>
    </Exec>
  </Actions>
</Task>
"""

MOCK_WORKFLOW = """name: Build Windows EXE
on: [workflow_dispatch]
permissions:
  contents: read
jobs:
  build:
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683
      - uses: actions/setup-python@42375524e23c412d93fb67b49958b491fce71c38
"""

MOCK_FIREWALL_PS1 = """New-NetFirewallRule -DisplayName "CryptoMiner Satellite" `
  -Direction Inbound -Protocol TCP -LocalPort 8788 `
  -RemoteAddress LocalSubnet -Profile Private -Action Allow
"""


def validate_spec_text(text: str) -> list[str]:
    errors: list[str] = []
    if "Analysis(" not in text or "EXE(" not in text:
        errors.append("spec missing Analysis() or EXE() block")
    if "CryptoMiner" not in text:
        errors.append("spec does not target CryptoMiner binary name")
    if "uac_admin=True" not in text and "manifest=" not in text:
        errors.append("spec missing uac_admin=True or manifest= UAC configuration")
    if re.search(r"upx\s*=\s*True", text):
        errors.append("spec sets upx=True (increases Defender false positives)")
    return errors


def validate_manifest_text(text: str) -> list[str]:
    errors: list[str] = []
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return [f"manifest XML parse error: {exc}"]
    levels = [
        el.attrib.get("level")
        for el in root.iter()
        if el.tag.endswith("requestedExecutionLevel")
    ]
    if "requireAdministrator" not in levels:
        errors.append("manifest missing requestedExecutionLevel level='requireAdministrator'")
    return errors


def validate_task_xml_text(text: str) -> list[str]:
    errors: list[str] = []
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return [f"Task Scheduler XML parse error: {exc}"]

    tags = {el.tag.split("}")[-1]: (el.text or "").strip() for el in root.iter()}
    if tags.get("RunLevel") not in {"HighestAvailable", "Highest"}:
        errors.append("Task XML RunLevel must be HighestAvailable")
    if tags.get("DisallowStartIfOnBatteries", "").lower() != "true":
        errors.append("Task XML DisallowStartIfOnBatteries must be true")
    if not tags.get("Command"):
        errors.append("Task XML missing Actions/Exec/Command")
    return errors


def validate_workflow_text(text: str) -> list[str]:
    errors: list[str] = []
    if "windows-latest" not in text:
        errors.append("workflow missing windows-latest runner")
    uses_found = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        m = ANY_USES_RE.match(line)
        if not m:
            continue
        uses_found += 1
        if not SHA_PIN_RE.match(line):
            errors.append(f"workflow line {lineno}: action {m.group(1)} not pinned to 40-char SHA")
    if uses_found == 0:
        errors.append("workflow contains no GitHub Actions uses: steps")
    return errors


def validate_firewall_text(text: str) -> list[str]:
    errors: list[str] = []
    if "8788" not in text:
        errors.append("firewall script missing satellite port 8788")
    if not any(tok in text for tok in ("LocalSubnet", "192.168.", "10.0.", "172.16.")):
        errors.append("firewall script must restrict RemoteAddress to LAN/LocalSubnet")
    if "Any" in text and "RemoteAddress" in text and "LocalSubnet" not in text:
        errors.append("firewall script allows Any remote address on port 8788")
    return errors


def _read_or_mock(path_str: str | None, mock: bool, fallback: str, label: str) -> tuple[str, str]:
    if path_str:
        p = Path(path_str)
        if not p.is_file():
            raise FileNotFoundError(f"{label} file not found: {p}")
        return p.read_text(encoding="utf-8"), str(p)
    if mock:
        return fallback, "mock"
    raise FileNotFoundError(f"Missing {label} path (pass --mock or explicit file flag)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate Windows EXE packaging spec, UAC, Task XML, Firewall & CI."
    )
    parser.add_argument("--spec", help="Path to PyInstaller CryptoMiner.spec")
    parser.add_argument("--manifest", help="Path to UAC CryptoMiner.exe.manifest")
    parser.add_argument("--task-xml", help="Path to Task Scheduler XML")
    parser.add_argument("--workflow", help="Path to GitHub Actions workflow YAML")
    parser.add_argument("--firewall-ps1", help="Path to LAN firewall PowerShell script")
    parser.add_argument("--mock", action="store_true", help="Validate built-in mock artifacts")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    checks: dict[str, dict[str, Any]] = {}
    all_errors: list[str] = []

    validators = (
        ("spec", args.spec, MOCK_SPEC, validate_spec_text),
        ("manifest", args.manifest, MOCK_MANIFEST, validate_manifest_text),
        ("task_xml", args.task_xml, MOCK_TASK_XML, validate_task_xml_text),
        ("workflow", args.workflow, MOCK_WORKFLOW, validate_workflow_text),
        ("firewall", args.firewall_ps1, MOCK_FIREWALL_PS1, validate_firewall_text),
    )

    # In non-mock mode, validate only explicitly supplied files (require at least one).
    supplied_any = any(getattr(args, attr) for attr in (
        "spec", "manifest", "task_xml", "workflow", "firewall_ps1"
    ))
    if not args.mock and not supplied_any:
        err = "Provide --mock or at least one of --spec/--manifest/--task-xml/--workflow"
        print(json.dumps({"valid": False, "errors": [err]}, indent=2))
        return 1

    for name, path_val, mock_text, fn in validators:
        if not args.mock and not path_val:
            continue
        try:
            text, source = _read_or_mock(path_val, args.mock, mock_text, name)
            errs = fn(text)
        except (OSError, FileNotFoundError) as exc:
            source = path_val or "missing"
            errs = [str(exc)]
        checks[name] = {"source": source, "valid": len(errs) == 0, "errors": errs}
        all_errors.extend(errs)

    result = {
        "valid": len(all_errors) == 0,
        "mode": "mock" if args.mock else "live",
        "satellite_port": 8788,
        "checks": checks,
        "errors": all_errors,
    }
    print(json.dumps(result, indent=2))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
