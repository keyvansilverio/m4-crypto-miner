"""Notification backends (macOS Notification Center, Telegram, Discord) with cooldown."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess  # nosec B404
import sys
import time
from abc import ABC, abstractmethod

import httpx

logger = logging.getLogger(__name__)


class Notifier(ABC):
    """Abstract alert notification channel."""

    @abstractmethod
    async def send(self, title: str, message: str, severity: str = "info") -> None:
        """Send an alert notification."""


class MacOSNotifier(Notifier):
    """Native macOS Notification Center alert via argv-safe `osascript`."""

    _SCRIPT = (
        "on run argv\n"
        "display notification (item 1 of argv) with title (item 2 of argv)\n"
        "end run"
    )

    async def send(self, title: str, message: str, severity: str = "info") -> None:
        if sys.platform != "darwin":
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                "osascript",
                "-e",
                self._SCRIPT,
                message,
                f"[{severity.upper()}] {title}",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=5.0)
            if proc.returncode != 0:
                logger.debug("osascript notification failed: %s", stderr.decode(errors="ignore"))
        except (FileNotFoundError, OSError, TimeoutError) as exc:
            logger.debug("macOS notification error: %s", exc)


class WindowsToastNotifier(Notifier):
    """Native Windows 11 Toast notification via argv-safe PowerShell + env vars."""

    _PS_SCRIPT = (
        "$t=[System.Security.SecurityElement]::Escape($env:M4_TOAST_TITLE);"
        "$m=[System.Security.SecurityElement]::Escape($env:M4_TOAST_MSG);"
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "ContentType = WindowsRuntime] > $null;"
        "$xml=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        "$nodes=$xml.GetElementsByTagName('text');"
        "$nodes.Item(0).AppendChild($xml.CreateTextNode($t)) > $null;"
        "$nodes.Item(1).AppendChild($xml.CreateTextNode($m)) > $null;"
        "$toast=[Windows.UI.Notifications.ToastNotification]::new($xml);"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
        "'CryptoMiner').Show($toast)"
    )

    async def send(self, title: str, message: str, severity: str = "info") -> None:
        if sys.platform != "win32":
            return
        env = dict(os.environ)
        env["M4_TOAST_TITLE"] = f"[{severity.upper()}] {title}"
        env["M4_TOAST_MSG"] = message
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        try:
            proc = await asyncio.create_subprocess_exec(
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                self._PS_SCRIPT,
                env=env,
                creationflags=creationflags,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=5.0)
            if proc.returncode != 0:
                logger.debug("Windows toast failed: %s", stderr.decode(errors="ignore"))
        except (FileNotFoundError, OSError, TimeoutError) as exc:
            logger.debug("Windows toast error: %s", exc)


class TelegramNotifier(Notifier):
    """Telegram Bot API alert sender."""

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.bot_token = bot_token
        self.chat_id = chat_id
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    async def send(self, title: str, message: str, severity: str = "info") -> None:
        if not self.bot_token or not self.chat_id:
            return
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        text = f"[{severity.upper()}] {title}\n{message}"
        resp = await self._client.post(
            url,
            json={"chat_id": self.chat_id, "text": text, "disable_web_page_preview": True},
        )
        resp.raise_for_status()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class DiscordNotifier(Notifier):
    """Discord Webhook alert sender."""

    def __init__(
        self,
        webhook_url: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if webhook_url and not webhook_url.startswith("https://"):
            raise ValueError("Discord webhook_url must use HTTPS")
        self.webhook_url = webhook_url
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    async def send(self, title: str, message: str, severity: str = "info") -> None:
        if not self.webhook_url:
            return
        resp = await self._client.post(
            self.webhook_url,
            json={"content": f"**[{severity.upper()}] {title}**\n{message}"},
        )
        resp.raise_for_status()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class CompositeNotifier(Notifier):
    """Broadcasts notifications across enabled channels with per-key deduplication cooldown."""

    def __init__(
        self,
        channels: list[Notifier] | None = None,
        cooldown_seconds: float = 300.0,
    ) -> None:
        self.channels: list[Notifier] = channels or []
        self.cooldown_seconds = cooldown_seconds
        self._last_sent: dict[str, float] = {}

    async def send(
        self,
        title: str,
        message: str,
        severity: str = "info",
        dedup_key: str | None = None,
        now: float | None = None,
    ) -> None:
        ts = now if now is not None else time.monotonic()
        key = dedup_key or f"{severity}:{title}"
        last = self._last_sent.get(key)
        if last is not None and (ts - last) < self.cooldown_seconds:
            return
        self._last_sent[key] = ts

        if not self.channels:
            return

        results = await asyncio.gather(
            *(ch.send(title, message, severity=severity) for ch in self.channels),
            return_exceptions=True,
        )
        for res in results:
            if isinstance(res, Exception):
                logger.warning("Notifier delivery error: %s", res)
