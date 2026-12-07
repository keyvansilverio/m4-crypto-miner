"""Tests for Pydantic configuration limits, delisted coin blocks, Keychain, and log redaction."""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from m4miner.config import (
    AppSettings,
    ExchangeConfig,
    MinerConfig,
    OciPushConfig,
    PoolConfig,
    ScheduleWindow,
    ThermalConfig,
    load_settings,
)
from m4miner.security.secrets import (
    KEYCHAIN_SERVICE,
    SecretManager,
    SecretRedactingFilter,
    install_log_redaction,
)


def test_miner_threads_bounds() -> None:
    assert MinerConfig(threads=1).threads == 1
    assert MinerConfig(threads=32).threads == 32

    with pytest.raises(ValidationError):
        MinerConfig(threads=0)
    with pytest.raises(ValidationError):
        MinerConfig(threads=33)


def test_miner_http_host_must_be_loopback() -> None:
    assert MinerConfig(http_host="127.0.0.1").http_host == "127.0.0.1"
    assert MinerConfig(http_host="localhost").http_host == "localhost"
    with pytest.raises(ValidationError):
        MinerConfig(http_host="0.0.0.0")  # noqa: S104


def test_thermal_hysteresis_order_validation() -> None:
    cfg = ThermalConfig(resume_temp_c=70.0, max_temp_c=82.0, critical_temp_c=90.0)
    assert cfg.resume_temp_c < cfg.max_temp_c < cfg.critical_temp_c

    with pytest.raises(ValidationError):
        ThermalConfig(resume_temp_c=85.0, max_temp_c=82.0, critical_temp_c=90.0)

    with pytest.raises(ValidationError):
        ThermalConfig(resume_temp_c=70.0, max_temp_c=92.0, critical_temp_c=90.0)


def test_throttled_threads_cannot_exceed_miner_threads() -> None:
    with pytest.raises(ValidationError):
        AppSettings(
            miner=MinerConfig(threads=2),
            thermal=ThermalConfig(throttled_threads=4),
        )


def test_binance_delisted_xmr_rejected() -> None:
    with pytest.raises(ValidationError, match="delisted on Binance"):
        AppSettings(
            pool=PoolConfig(provider="unmineable", coin="XMR", network="XMR", address="44tLjmXr"),
            exchange=ExchangeConfig(enabled=True, destination="binance"),
        )


def test_xmr_allowed_for_self_custody_and_ltc_allowed_for_binance() -> None:
    self_custody = AppSettings(
        pool=PoolConfig(provider="moneroocean", coin="XMR", network="XMR", address="44tLjmXr"),
        exchange=ExchangeConfig(enabled=True, destination="self_custody"),
    )
    assert self_custody.pool.coin == "XMR"

    binance_ltc = AppSettings(
        pool=PoolConfig(provider="unmineable", coin="LTC", network="LTC", address="ltc1qtestaddr"),
        exchange=ExchangeConfig(enabled=True, destination="binance"),
    )
    assert binance_ltc.pool.coin == "LTC"


def test_preflight_network_address_regex_and_m4_defaults() -> None:
    defaults = AppSettings()
    assert defaults.miner.threads == 6
    assert defaults.miner.max_threads_hint == 75
    assert defaults.pool.coin == "SOL"
    assert defaults.pool.network == "SOL"
    assert defaults.exchange.require_read_only is True

    # Valid SOL Base58 & referral code normalization
    sol_cfg = PoolConfig(
        provider="unmineable",
        coin="SOL",
        network="SOL",
        address="7xKp4n2mQwR9tYv8zLp3cVb6nMk2jHg4fDs8aPq1wXyZ",
        referral_code="#ref-m4-01",
    )
    assert sol_cfg.referral_code == "ref-m4-01"

    # Invalid SOL Base58 (contains '0' / too short)
    with pytest.raises(ValidationError, match="Solana Base58"):
        PoolConfig(provider="unmineable", coin="SOL", network="SOL", address="0xinvalidsol")

    # Valid EVM 0x for BSC and MATIC
    bsc_cfg = PoolConfig(
        provider="unmineable",
        coin="USDT",
        network="BSC",
        address="0x1234567890abcdef1234567890abcdef12345678",
    )
    assert bsc_cfg.network == "BSC"
    matic_cfg = PoolConfig(
        provider="unmineable",
        coin="USDT",
        network="MATIC",
        address="0xabcdefabcdefabcdefabcdefabcdefabcdefabcd",
    )
    assert matic_cfg.network == "MATIC"

    # Invalid EVM address
    with pytest.raises(ValidationError, match="EVM 0x"):
        PoolConfig(provider="unmineable", coin="USDT", network="BSC", address="not-an-evm-addr")


def test_schedule_and_https_url_validation() -> None:
    with pytest.raises(ValidationError):
        ScheduleWindow(start="25:00", end="06:00")
    with pytest.raises(ValidationError):
        ExchangeConfig(base_url="http://api.binance.com")
    with pytest.raises(ValidationError):
        OciPushConfig(enabled=True, url="http://control.example.com")


def test_load_settings_from_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(
        "\n".join(
            [
                "profile:",
                "  name: test-m4",
                "  dry_run: true",
                "miner:",
                "  threads: 4",
                "pool:",
                "  provider: unmineable",
                "  coin: LTC",
                "  network: LTC",
                "  address: ltc1qvalidtestaddress",
                "  payout_threshold: 0.002",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("APP_ENV", "production")
    loaded = load_settings(config_path=cfg_path)
    assert loaded.profile.name == "test-m4"
    assert loaded.profile.dry_run is True
    assert loaded.app_env == "production"
    assert loaded.pool.payout_threshold == 0.002


def test_keychain_get_and_set_mocked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    redactor = SecretRedactingFilter()
    env_file = tmp_path / ".env"
    env_file.write_text("FALLBACK_KEY=from_dotenv_secret_val\n", encoding="utf-8")
    manager = SecretManager(env_file=env_file, redacting_filter=redactor)

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> MagicMock:
        calls.append(cmd)
        if "find-generic-password" in cmd:
            if "BINANCE_API_KEY" in cmd:
                return MagicMock(returncode=0, stdout="kc_binance_key_123456\n", stderr="")
            return MagicMock(returncode=44, stdout="", stderr="item not found")
        if "add-generic-password" in cmd:
            return MagicMock(returncode=0, stdout="", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)

    # Keychain hit
    val = manager.get("BINANCE_API_KEY")
    assert val == "kc_binance_key_123456"
    assert calls[0][:3] == ["security", "find-generic-password", "-s"]
    assert KEYCHAIN_SERVICE in calls[0]

    # Env precedence over .env
    monkeypatch.setenv("FALLBACK_KEY", "from_env_secret_val")
    assert manager.get("FALLBACK_KEY") == "from_env_secret_val"

    # .env fallback when not in Keychain or env
    monkeypatch.delenv("FALLBACK_KEY")
    assert manager.get("FALLBACK_KEY") == "from_dotenv_secret_val"

    # Keychain set
    manager.set_keychain("CONTROL_PLANE_TOKEN", "super_secret_token_value")
    assert any("add-generic-password" in c for c in calls)
    assert redactor.redact("token is kc_binance_key_123456") == "token is ***REDACTED***"


def test_keychain_errors_and_non_darwin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    manager = SecretManager(env_file=tmp_path / ".env")
    assert manager.get_keychain("ANY_KEY") is None
    with pytest.raises(RuntimeError, match="only supported on Darwin"):
        manager.set_keychain("ANY_KEY", "value123")


def test_secret_redacting_log_filter() -> None:
    logger = logging.getLogger("m4miner.test.redaction")
    logger.handlers.clear()
    logger.propagate = False
    records: list[str] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(self.format(record))

    handler = _ListHandler()
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)

    secret_val = "MySuperSecretKey987654"  # noqa: S105
    filt = install_log_redaction(logger, secrets={secret_val})

    logger.info("Using secret %s", secret_val)
    logger.info("Header Authorization: Bearer abcdef1234567890")
    logger.info("Header X-MBX-APIKEY: ZZZYYYXXX111222333")
    logger.info("Telegram https://api.telegram.org/bot1234567:ABCDEFGHIJKLMNOPQRSTUV/sendMessage")
    logger.info("Discord https://discord.com/api/webhooks/123456789/secret_webhook_token_abc")
    logger.info("Inline api_secret=my_inline_secret_value")
    logger.info("Dict arg %(tok)s", {"tok": secret_val})

    assert filt.REDACTED in records[0]
    assert secret_val not in records[0]
    assert "abcdef1234567890" not in records[1]
    assert "ZZZYYYXXX111222333" not in records[2]
    assert "ABCDEFGHIJKLMNOPQRSTUV" not in records[3]
    assert "secret_webhook_token_abc" not in records[4]
    assert "my_inline_secret_value" not in records[5]
    assert secret_val not in records[6]
