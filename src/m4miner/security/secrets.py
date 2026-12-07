"""macOS Keychain / Windows Credential Manager integration, .env fallback, and log redaction."""

from __future__ import annotations

import importlib
import logging
import os
import re
import subprocess  # nosec B404
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.IGNORECASE),
    re.compile(r"(X-MBX-APIKEY:\s*)[A-Za-z0-9]{8,}", re.IGNORECASE),
    re.compile(r"(X-Node-Token:\s*)[^\s'\";,]{6,}", re.IGNORECASE),
    re.compile(r"(bot)\d{6,}:[A-Za-z0-9_\-]{20,}"),
    re.compile(r"(https://discord(?:app)?\.com/api/webhooks/\d+/)[A-Za-z0-9_\-]+"),
    re.compile(
        r"((?:api[_-]?key|api[_-]?secret|secret|token|password)\s*[=:]\s*)"
        r"['\"]?[^\s'\";,]{6,}['\"]?",
        re.IGNORECASE,
    ),
)

KEYCHAIN_SERVICE = "m4-crypto-miner"


def _parse_dotenv(path: Path) -> dict[str, str]:
    """Parse key=value lines from a .env file without executing shell code."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


class SecretRedactingFilter(logging.Filter):
    """Logging filter that masks registered secrets and token-shaped patterns."""

    REDACTED = "***REDACTED***"

    def __init__(self, secrets: set[str] | None = None) -> None:
        super().__init__()
        self._secrets: set[str] = {s for s in (secrets or set()) if s and len(s) >= 4}

    def add_secret(self, secret: str | None) -> None:
        """Register an additional literal secret value to redact from logs."""
        if secret and len(secret) >= 4:
            self._secrets.add(secret)

    def redact(self, text: str) -> str:
        """Return text with all registered secrets and known token formats masked."""
        masked = text
        for secret in sorted(self._secrets, key=len, reverse=True):
            masked = masked.replace(secret, self.REDACTED)
        for pattern in _TOKEN_PATTERNS:
            masked = pattern.sub(rf"\1{self.REDACTED}", masked)
        return masked

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self.redact(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: self.redact(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    self.redact(arg) if isinstance(arg, str) else arg
                    for arg in record.args
                )
        return True


class SecretManager:
    """Resolve secrets from macOS Keychain first, then environment, then .env file."""

    def __init__(
        self,
        service_name: str = KEYCHAIN_SERVICE,
        env_file: str | Path = ".env",
        redacting_filter: SecretRedactingFilter | None = None,
    ) -> None:
        self.service_name = service_name
        self.env_file = Path(env_file)
        self._dotenv_cache: dict[str, str] | None = None
        self.redacting_filter = redacting_filter

    def _get_dotenv(self) -> dict[str, str]:
        if self._dotenv_cache is None:
            self._dotenv_cache = _parse_dotenv(self.env_file)
        return self._dotenv_cache

    def get_keychain(self, key: str) -> str | None:
        """Retrieve a secret from macOS Keychain using argv-safe subprocess.run."""
        if sys.platform != "darwin":
            return None
        try:
            cmd = [  # noqa: S607
                "security",
                "find-generic-password",
                "-s",
                self.service_name,
                "-a",
                key,
                "-w",
            ]
            proc = subprocess.run(  # nosec B603 B607  # noqa: S603
                cmd,
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return None

        if proc.returncode != 0:
            return None
        value = proc.stdout.strip()
        if value and self.redacting_filter is not None:
            self.redacting_filter.add_secret(value)
        return value or None

    def set_keychain(self, key: str, value: str) -> None:
        """Store or update a secret in macOS Keychain using argv-safe subprocess.run."""
        if sys.platform != "darwin":
            raise RuntimeError("macOS Keychain is only supported on Darwin")
        if not key or not value:
            raise ValueError("Both key and value must be non-empty")

        cmd = [  # noqa: S607
            "security",
            "add-generic-password",
            "-U",
            "-s",
            self.service_name,
            "-a",
            key,
            "-w",
            value,
        ]
        proc = subprocess.run(  # nosec B603 B607  # noqa: S603
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if proc.returncode != 0:
            err = proc.stderr.strip() or f"exit code {proc.returncode}"
            raise RuntimeError(f"Failed to store key {key!r} in macOS Keychain: {err}")
        if self.redacting_filter is not None:
            self.redacting_filter.add_secret(value)

    def _load_keyring(self) -> Any | None:
        try:
            return importlib.import_module("keyring")
        except ImportError:
            return None

    def get_windows_credential(self, key: str) -> str | None:
        """Retrieve a secret from Windows Credential Manager via optional keyring."""
        if sys.platform != "win32":
            return None
        kr = self._load_keyring()
        if kr is None:
            logger.debug("keyring not installed; skipping Windows Credential Manager lookup")
            return None
        try:
            value = kr.get_password(self.service_name, key)
        except Exception as exc:
            # Session 0 / headless services lack interactive DPAPI user vault access
            logger.debug("Windows Credential Manager lookup failed for %s: %s", key, exc)
            return None
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned:
                if self.redacting_filter is not None:
                    self.redacting_filter.add_secret(cleaned)
                return cleaned
        return None

    def set_windows_credential(self, key: str, value: str) -> None:
        """Store or update a secret in Windows Credential Manager via optional keyring."""
        if sys.platform != "win32":
            raise RuntimeError("Windows Credential Manager is only supported on win32")
        if not key or not value:
            raise ValueError("Both key and value must be non-empty")
        kr = self._load_keyring()
        if kr is None:
            raise RuntimeError("keyring package is required for Windows Credential Manager")
        try:
            kr.set_password(self.service_name, key, value)
        except Exception as exc:
            raise RuntimeError(
                f"Failed to store key {key!r} in Windows Credential Manager: {exc}"
            ) from exc
        if self.redacting_filter is not None:
            self.redacting_filter.add_secret(value)

    def get(self, key: str, default: str | None = None) -> str | None:
        """Look up a secret in Keychain / WinCred, then process env, then .env fallback."""
        kc_val = self.get_keychain(key)
        if kc_val is not None:
            return kc_val

        win_val = self.get_windows_credential(key)
        if win_val is not None:
            return win_val

        env_val = os.environ.get(key)
        if env_val:
            if self.redacting_filter is not None:
                self.redacting_filter.add_secret(env_val)
            return env_val

        dotenv_val = self._get_dotenv().get(key)
        if dotenv_val:
            if self.redacting_filter is not None:
                self.redacting_filter.add_secret(dotenv_val)
            return dotenv_val

        return default


def install_log_redaction(
    logger: logging.Logger | None = None,
    secrets: set[str] | None = None,
) -> SecretRedactingFilter:
    """Attach a SecretRedactingFilter to the target (or root) logger and its handlers."""
    target = logger or logging.getLogger()
    filt = SecretRedactingFilter(secrets=secrets)
    target.addFilter(filt)
    for handler in target.handlers:
        handler.addFilter(filt)
    return filt
