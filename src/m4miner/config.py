"""Strict Pydantic v2 configuration models and YAML/env loader for M4 Crypto Miner."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Coins delisted from Binance (notably XMR in Feb 2024) that must never be
# configured as direct Binance deposit targets.
BINANCE_DELISTED_COINS: frozenset[str] = frozenset({"XMR"})

_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_SOLANA_ADDR_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
_EVM_ADDR_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
_REF_CODE_RE = re.compile(r"^[A-Za-z0-9-]{4,32}$")

_SOL_NETWORKS: frozenset[str] = frozenset({"SOL", "SOLANA"})
_EVM_NETWORKS: frozenset[str] = frozenset(
    {"BSC", "BEP20", "MATIC", "POLYGON", "ETH", "ERC20", "ARBITRUM", "OPTIMISM"}
)


class ProfileConfig(BaseModel):
    """Execution profile metadata."""

    name: str = "mac-mini-m4-balanced"
    dry_run: bool = False


class MinerConfig(BaseModel):
    """Local miner process configuration (XMRig / SRBMiner multi-platform)."""

    engine: Literal["xmrig", "srbminer", "simulated"] = "xmrig"
    binary_path: str = "/opt/homebrew/bin/xmrig"
    threads: int = Field(default=6, ge=1, le=32)
    max_threads_hint: int | None = Field(default=75, ge=10, le=100)
    algorithm: str = "rx/0"
    donate_level: int = Field(default=1, ge=0, le=5)
    http_host: str = "127.0.0.1"
    http_port: int = Field(default=18088, ge=1024, le=65535)
    worker_name: str = "mac_mini_m4"
    no_msr: bool = False
    cpu_affinity: str | None = None
    extra_args: list[str] = Field(default_factory=list)

    @field_validator("worker_name")
    @classmethod
    def _validate_worker_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("worker_name must not be empty")
        return cleaned

    @field_validator("http_host")
    @classmethod
    def _validate_local_http_host(cls, value: str) -> str:
        if value not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Miner HTTP API must bind only to loopback (127.0.0.1/localhost/::1)")
        return value


class ThermalConfig(BaseModel):
    """Thermal and power hysteresis thresholds for Apple Silicon M4."""

    poll_interval_seconds: float = Field(default=5.0, ge=1.0, le=300.0)
    max_temp_c: float = Field(default=82.0, gt=30.0, le=105.0)
    critical_temp_c: float = Field(default=90.0, gt=35.0, le=110.0)
    resume_temp_c: float = Field(default=72.0, gt=20.0, le=95.0)
    max_power_watts: float = Field(default=35.0, ge=5.0, le=100.0)
    throttled_threads: int = Field(default=4, ge=1, le=32)
    cooldown_seconds: float = Field(default=60.0, ge=5.0, le=3600.0)

    @model_validator(mode="after")
    def _validate_temperature_order(self) -> ThermalConfig:
        if not (self.resume_temp_c < self.max_temp_c < self.critical_temp_c):
            raise ValueError(
                "Thermal thresholds must satisfy resume_temp_c < max_temp_c < critical_temp_c "
                f"(got {self.resume_temp_c}, {self.max_temp_c}, {self.critical_temp_c})"
            )
        return self


class ScheduleWindow(BaseModel):
    """Daily mining time window in HH:MM 24h local time."""

    start: str = "00:00"
    end: str = "23:59"

    @field_validator("start", "end")
    @classmethod
    def _validate_hhmm(cls, value: str) -> str:
        if not _TIME_RE.match(value):
            raise ValueError(f"Schedule time must be HH:MM (24h), got {value!r}")
        return value


class ScheduleConfig(BaseModel):
    """Time-window and host-load awareness settings."""

    enabled: bool = False
    windows: list[ScheduleWindow] = Field(default_factory=lambda: [ScheduleWindow()])
    pause_on_high_system_load: bool = True
    max_system_load_1m: float = Field(default=10.0, ge=1.0, le=64.0)


class PoolConfig(BaseModel):
    """Mining pool and payout configuration."""

    provider: Literal["unmineable", "zergpool", "moneroocean", "2miners"] = "unmineable"
    url: str = "stratum+ssl://rx.unmineable.com:443"
    coin: str = "SOL"
    network: str = "SOL"
    address: str = "11111111111111111111111111111111"
    memo: str | None = None
    referral_code: str | None = None
    password: str | None = None
    payout_threshold: float = Field(default=0.05, gt=0.0)
    tls: bool = True
    poll_interval_seconds: float = Field(default=120.0, ge=15.0, le=3600.0)

    @field_validator("coin", "network")
    @classmethod
    def _normalize_upper(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("Coin and network must not be empty")
        return cleaned

    @field_validator("address")
    @classmethod
    def _validate_address(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Pool payout address must not be empty")
        return cleaned

    @field_validator("referral_code")
    @classmethod
    def _validate_referral_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lstrip("#")
        if not cleaned:
            return None
        if not _REF_CODE_RE.match(cleaned):
            raise ValueError(
                f"Invalid referral_code {value!r}: expected 4-32 alphanumeric/hyphen chars"
            )
        return cleaned

    @model_validator(mode="after")
    def _validate_address_format_for_network(self) -> PoolConfig:
        net = self.network.upper()
        if net in _SOL_NETWORKS and not _SOLANA_ADDR_RE.match(self.address):
            raise ValueError(
                f"Invalid Solana Base58 address format for network {net}: {self.address!r}"
            )
        if net in _EVM_NETWORKS and not _EVM_ADDR_RE.match(self.address):
            raise ValueError(
                f"Invalid EVM 0x address format for network {net}: {self.address!r}"
            )
        return self


class ExchangeConfig(BaseModel):
    """Exchange deposit validation and reconciliation configuration."""

    enabled: bool = True
    destination: Literal["binance", "self_custody"] = "binance"
    base_url: str = "https://api.binance.com"
    require_withdrawals_disabled: bool = True
    require_read_only: bool = True
    reconcile_interval_seconds: float = Field(default=300.0, ge=30.0, le=86400.0)

    @field_validator("base_url")
    @classmethod
    def _validate_https(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("Exchange base_url must use HTTPS")
        return value.rstrip("/")


class WatchdogConfig(BaseModel):
    """Miner process supervision and share-rejection watchdog configuration."""

    max_reject_ratio: float = Field(default=0.20, gt=0.0, le=1.0)
    min_shares_for_ratio: int = Field(default=10, ge=1, le=1000)
    restart_backoff_initial_seconds: float = Field(default=5.0, ge=1.0, le=300.0)
    restart_backoff_max_seconds: float = Field(default=300.0, ge=5.0, le=3600.0)
    max_consecutive_failures: int = Field(default=10, ge=1, le=100)


class LedgerConfig(BaseModel):
    """SQLite audit ledger path configuration."""

    db_path: str = "data/m4miner.db"


class DashboardConfig(BaseModel):
    """Dashboard / control-plane HTTP server configuration."""

    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)


class OciPushConfig(BaseModel):
    """Optional HTTPS telemetry push to an OCI Always Free control-plane."""

    enabled: bool = False
    url: str = "https://control.example.com"
    push_interval_seconds: float = Field(default=30.0, ge=5.0, le=3600.0)
    timeout_seconds: float = Field(default=10.0, ge=1.0, le=60.0)

    @model_validator(mode="after")
    def _validate_url(self) -> OciPushConfig:
        if self.enabled and not self.url.startswith("https://"):
            raise ValueError("oci_push.url must use HTTPS when enabled")
        return self


class ClusterConfig(BaseModel):
    """Hub & Satellite cluster topology and networking settings."""

    role: Literal["hub", "satellite", "standalone"] = "hub"
    hub_port: int = Field(default=8787, ge=1, le=65535)
    satellite_host: str = "0.0.0.0"  # noqa: S104  # nosec B104
    satellite_port: int = Field(default=8788, ge=1, le=65535)
    satellite_nodes: list[str] = Field(default_factory=list)
    satellite_timeout_seconds: float = Field(default=2.0, ge=0.2, le=15.0)

    @field_validator("satellite_nodes")
    @classmethod
    def _validate_satellite_nodes(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            url = item.strip().rstrip("/")
            if not url:
                continue
            if not (url.startswith("http://") or url.startswith("https://")):
                raise ValueError(
                    f"Satellite node URL must start with http:// or https://, got {url!r}"
                )
            cleaned.append(url)
        return cleaned


class WindowsHardwareConfig(BaseModel):
    """Windows 11 / AMD Ryzen 7 7840U + Radeon 780M tuning and safety configuration."""

    mining_mode: Literal["cpu_only", "dual_hybrid", "alternating"] = "cpu_only"
    ryzenadj_path: str = "ryzenadj.exe"
    stapm_limit_mw: int = Field(default=25000, ge=10000, le=54000)
    fast_limit_mw: int = Field(default=30000, ge=10000, le=54000)
    slow_limit_mw: int = Field(default=28000, ge=10000, le=54000)
    tctl_temp_c: int = Field(default=85, ge=60, le=100)
    throttled_stapm_limit_mw: int = Field(default=18000, ge=8000, le=35000)
    pause_on_battery: bool = True
    turn_off_display: bool = True
    prevent_sleep: bool = True
    require_admin: bool = True
    enable_huge_pages: bool = True
    enable_msr_mod: bool = True
    srbminer_path: str = "SRBMiner-MULTI.exe"
    igpu_algorithm: str = "autolykos2"
    igpu_pool_url: str = "stratum+ssl://autolykos.unmineable.com:4444"
    igpu_api_port: int = Field(default=21550, ge=1024, le=65535)
    alternating_window_minutes: int = Field(default=60, ge=5, le=1440)


class NotificationsConfig(BaseModel):
    """Alerting and deduplication settings."""

    cooldown_seconds: float = Field(default=300.0, ge=10.0, le=86400.0)
    macos_enabled: bool = True
    windows_enabled: bool = True
    telegram_enabled: bool = False
    discord_enabled: bool = False


class EnvSecretsSettings(BaseSettings):
    """Environment-backed runtime settings and secret placeholders."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = Field(default="development", alias="APP_ENV")
    m4miner_config_path: str | None = Field(default=None, alias="M4MINER_CONFIG_PATH")
    binance_api_key: str | None = Field(default=None, alias="BINANCE_API_KEY")
    binance_api_secret: str | None = Field(default=None, alias="BINANCE_API_SECRET")
    control_plane_token: str | None = Field(default=None, alias="CONTROL_PLANE_TOKEN")
    oci_control_plane_url: str | None = Field(default=None, alias="OCI_CONTROL_PLANE_URL")
    telegram_bot_token: str | None = Field(default=None, alias="TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str | None = Field(default=None, alias="TELEGRAM_CHAT_ID")
    discord_webhook_url: str | None = Field(default=None, alias="DISCORD_WEBHOOK_URL")
    xmrig_api_token: str | None = Field(default=None, alias="XMRIG_API_TOKEN")
    role: str | None = Field(default=None, alias="ROLE")
    worker_name: str | None = Field(default=None, alias="WORKER_NAME")
    hub_port: int | None = Field(default=None, alias="HUB_PORT")
    satellite_port: int | None = Field(default=None, alias="SATELLITE_PORT")
    node_token: str | None = Field(default=None, alias="NODE_TOKEN")
    satellite_nodes: str | None = Field(default=None, alias="SATELLITE_NODES")

    @field_validator("hub_port", "satellite_port", mode="before")
    @classmethod
    def _empty_int_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("role", "worker_name", "node_token", "satellite_nodes", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value


class AppSettings(BaseModel):
    """Top-level validated application configuration."""

    profile: ProfileConfig = Field(default_factory=ProfileConfig)
    cluster: ClusterConfig = Field(default_factory=ClusterConfig)
    windows: WindowsHardwareConfig = Field(default_factory=WindowsHardwareConfig)
    miner: MinerConfig = Field(default_factory=MinerConfig)
    thermal: ThermalConfig = Field(default_factory=ThermalConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    pool: PoolConfig = Field(default_factory=PoolConfig)
    exchange: ExchangeConfig = Field(default_factory=ExchangeConfig)
    watchdog: WatchdogConfig = Field(default_factory=WatchdogConfig)
    ledger: LedgerConfig = Field(default_factory=LedgerConfig)
    dashboard: DashboardConfig = Field(default_factory=DashboardConfig)
    oci_push: OciPushConfig = Field(default_factory=OciPushConfig)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    app_env: str = "development"

    @model_validator(mode="after")
    def _validate_cross_field_rules(self) -> AppSettings:
        if self.thermal.throttled_threads > self.miner.threads:
            raise ValueError(
                f"thermal.throttled_threads ({self.thermal.throttled_threads}) "
                f"cannot exceed miner.threads ({self.miner.threads})"
            )

        if self.exchange.enabled and self.exchange.destination == "binance":
            if self.pool.coin.upper() in BINANCE_DELISTED_COINS:
                raise ValueError(
                    f"Coin {self.pool.coin.upper()} is delisted on Binance "
                    "(e.g. XMR removed in Feb 2024). Use an auto-exchange pool paying a "
                    "supported coin (such as LTC) or set exchange.destination='self_custody'."
                )
        return self


def load_settings(
    config_path: str | Path | None = None,
    env_file: str | Path | None = None,
) -> AppSettings:
    """Load and validate AppSettings from a YAML file plus environment overrides."""
    env_kwargs: dict[str, Any] = {}
    if env_file is not None:
        env_kwargs["_env_file"] = str(env_file)
    env_settings = EnvSecretsSettings(**env_kwargs)

    resolved_path: Path | None = None
    if config_path is not None:
        resolved_path = Path(config_path)
    elif env_settings.m4miner_config_path:
        resolved_path = Path(env_settings.m4miner_config_path)
    elif Path("config/settings.yaml").exists():
        resolved_path = Path("config/settings.yaml")

    raw_data: dict[str, Any] = {}
    if resolved_path is not None:
        if not resolved_path.exists():
            raise FileNotFoundError(f"Configuration file not found: {resolved_path}")
        with resolved_path.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"Configuration root in {resolved_path} must be a mapping")
        raw_data = loaded

    raw_data.setdefault("app_env", env_settings.app_env or os.getenv("APP_ENV", "development"))

    if env_settings.oci_control_plane_url:
        oci_block = raw_data.setdefault("oci_push", {})
        if isinstance(oci_block, dict):
            oci_block.setdefault("url", env_settings.oci_control_plane_url)

    cluster_block = raw_data.setdefault("cluster", {})
    if isinstance(cluster_block, dict):
        if env_settings.role:
            cluster_block.setdefault("role", env_settings.role.strip().lower())
        if env_settings.hub_port is not None:
            cluster_block.setdefault("hub_port", env_settings.hub_port)
        if env_settings.satellite_port is not None:
            cluster_block.setdefault("satellite_port", env_settings.satellite_port)
        if env_settings.satellite_nodes:
            nodes = [n.strip() for n in env_settings.satellite_nodes.split(",") if n.strip()]
            if nodes:
                cluster_block.setdefault("satellite_nodes", nodes)

    if env_settings.worker_name:
        miner_block = raw_data.setdefault("miner", {})
        if isinstance(miner_block, dict):
            miner_block.setdefault("worker_name", env_settings.worker_name.strip())

    return AppSettings.model_validate(raw_data)
