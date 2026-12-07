"""Binance Wallet SAPI client with HMAC-SHA256 signing and strict pre-flight guardrails."""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from m4miner.config import BINANCE_DELISTED_COINS

DEPOSIT_STATUS_LABELS: dict[int, str] = {
    0: "pending",
    1: "success",
    6: "credited",
    7: "wrong_deposit",
    8: "waiting_user_confirm",
}


class BinanceValidationError(ValueError):
    """Raised when pre-flight Binance deposit or API key safety checks fail."""


@dataclass(slots=True)
class DepositValidationResult:
    """Result of validating Binance API key safety and deposit target readiness."""

    valid: bool
    coin: str
    network: str
    address: str
    memo: str | None
    deposit_dust: float
    withdrawals_disabled: bool
    reason: str = "ok"


@dataclass(slots=True)
class ExchangeDeposit:
    """Normalized deposit history record from Binance `/sapi/v1/capital/deposit/hisrec`."""

    tx_id: str
    coin: str
    network: str
    amount: float
    status: int
    status_label: str
    address: str
    insert_time_ms: int


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class BinanceClient:
    """Async Binance Wallet SAPI client with HMAC-SHA256 signatures."""

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        base_url: str = "https://api.binance.com",
        recv_window: int = 5000,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if not base_url.startswith("https://"):
            raise ValueError("Binance base_url must use HTTPS")
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = base_url.rstrip("/")
        self.recv_window = recv_window
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(15.0),
        )

    def sign_params(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Add timestamp, recvWindow, and HMAC-SHA256 signature to query parameters."""
        signed: dict[str, Any] = {
            k: v for k, v in (params or {}).items() if v is not None
        }
        signed.setdefault("timestamp", int(time.time() * 1000))
        signed.setdefault("recvWindow", self.recv_window)
        query_string = urlencode(signed)
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            query_string.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        signed["signature"] = signature
        return signed

    async def _signed_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not self.api_key or not self.api_secret:
            raise BinanceValidationError("BINANCE_API_KEY and BINANCE_API_SECRET are required")
        signed_params = self.sign_params(params)
        resp = await self._client.get(
            path,
            params=signed_params,
            headers={"X-MBX-APIKEY": self.api_key},
        )
        resp.raise_for_status()
        return resp.json()

    async def get_api_restrictions(self) -> dict[str, Any]:
        """Fetch `/sapi/v1/account/apiRestrictions`."""
        data = await self._signed_get("/sapi/v1/account/apiRestrictions")
        if not isinstance(data, dict):
            raise BinanceValidationError("Unexpected response from apiRestrictions")
        return data

    async def get_capital_config(self) -> list[dict[str, Any]]:
        """Fetch `/sapi/v1/capital/config/getall`."""
        data = await self._signed_get("/sapi/v1/capital/config/getall")
        if not isinstance(data, list):
            raise BinanceValidationError("Unexpected response from capital/config/getall")
        return data

    async def get_deposit_address(
        self, coin: str, network: str | None = None
    ) -> dict[str, Any]:
        """Fetch `/sapi/v1/capital/deposit/address`."""
        params: dict[str, Any] = {"coin": coin.upper()}
        if network:
            params["network"] = network.upper()
        data = await self._signed_get("/sapi/v1/capital/deposit/address", params)
        if not isinstance(data, dict):
            raise BinanceValidationError("Unexpected response from capital/deposit/address")
        return data

    async def validate_deposit_target(
        self,
        coin: str,
        network: str,
        expected_address: str,
        expected_memo: str | None = None,
        pool_payout_threshold: float = 0.0,
        require_withdrawals_disabled: bool = True,
        require_read_only: bool = True,
    ) -> DepositValidationResult:
        """Strictly verify API key safety, coin listing, network deposit status,
        dust limit, and address match.
        """
        norm_coin = coin.strip().upper()
        norm_network = network.strip().upper()

        if norm_coin in BINANCE_DELISTED_COINS:
            raise BinanceValidationError(
                f"Coin {norm_coin} is delisted on Binance and cannot be used as a deposit target"
            )

        restrictions = await self.get_api_restrictions()
        withdrawals_enabled = bool(restrictions.get("enableWithdrawals", False))
        if require_withdrawals_disabled and withdrawals_enabled:
            raise BinanceValidationError(
                "Refusing startup: Binance API key has enableWithdrawals=True. "
                "Create a Read-Only API key with withdrawals disabled."
            )

        if require_read_only:
            if restrictions.get("enableReading") is False:
                raise BinanceValidationError(
                    "Refusing startup: Binance API key must have enableReading=True."
                )
            forbidden_perms = (
                "enableSpotAndMarginTrading",
                "enableMargin",
                "enableFutures",
                "enableInternalTransfer",
                "enableVanillaOptions",
                "permitsUniversalTransfer",
            )
            active_forbidden = [
                perm for perm in forbidden_perms if bool(restrictions.get(perm, False))
            ]
            if active_forbidden:
                raise BinanceValidationError(
                    "Refusing startup: Binance API key is not strictly Read-Only "
                    f"(active permissions: {', '.join(active_forbidden)}). "
                    "Enable only 'Enable Reading'."
                )

        capital_items = await self.get_capital_config()
        coin_entry = next(
            (item for item in capital_items if str(item.get("coin", "")).upper() == norm_coin),
            None,
        )
        if coin_entry is None:
            raise BinanceValidationError(
                f"Coin {norm_coin} was not found in Binance capital/config/getall "
                "(possibly delisted)"
            )

        if not coin_entry.get("depositAllEnable", True):
            raise BinanceValidationError(
                f"All deposits are currently disabled on Binance for coin {norm_coin}"
            )

        networks = coin_entry.get("networkList") or []
        net_entry = next(
            (n for n in networks if str(n.get("network", "")).upper() == norm_network),
            None,
        )
        if net_entry is None:
            available = [str(n.get("network", "")) for n in networks]
            raise BinanceValidationError(
                f"Network {norm_network} not available for {norm_coin} on Binance "
                f"(available: {available})"
            )

        if not bool(net_entry.get("depositEnable", False)):
            desc = net_entry.get("depositDesc") or "deposit disabled"
            raise BinanceValidationError(
                f"Deposits disabled on Binance for {norm_coin}/{norm_network}: {desc}"
            )

        deposit_dust = _to_float(net_entry.get("depositDust"), default=0.0)
        if deposit_dust > 0.0 and pool_payout_threshold < deposit_dust:
            raise BinanceValidationError(
                f"Pool payout threshold ({pool_payout_threshold} {norm_coin}) is below "
                f"Binance depositDust ({deposit_dust} {norm_coin}) and would not be credited"
            )

        addr_info = await self.get_deposit_address(norm_coin, norm_network)
        actual_addr = str(addr_info.get("address") or "").strip()
        actual_memo = str(addr_info.get("tag") or "").strip() or None
        exp_addr = expected_address.strip()
        exp_memo = (expected_memo or "").strip() or None

        if not actual_addr or actual_addr != exp_addr:
            raise BinanceValidationError(
                f"Configured pool address does not match Binance deposit address for "
                f"{norm_coin}/{norm_network}"
            )

        if actual_memo != exp_memo:
            raise BinanceValidationError(
                f"Configured memo/tag ({exp_memo!r}) does not match Binance deposit tag "
                f"({actual_memo!r}) for {norm_coin}/{norm_network}"
            )

        return DepositValidationResult(
            valid=True,
            coin=norm_coin,
            network=norm_network,
            address=actual_addr,
            memo=actual_memo,
            deposit_dust=deposit_dust,
            withdrawals_disabled=not withdrawals_enabled,
        )

    async def fetch_recent_deposits(
        self,
        coin: str | None = None,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
        status: int | None = None,
    ) -> list[ExchangeDeposit]:
        """Fetch `/sapi/v1/capital/deposit/hisrec` and return normalized ExchangeDeposit records."""
        params: dict[str, Any] = {}
        if coin:
            params["coin"] = coin.strip().upper()
        if start_time_ms is not None:
            params["startTime"] = start_time_ms
        if end_time_ms is not None:
            params["endTime"] = end_time_ms
        if status is not None:
            params["status"] = status

        rows = await self._signed_get("/sapi/v1/capital/deposit/hisrec", params)
        if not isinstance(rows, list):
            return []

        deposits: list[ExchangeDeposit] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            tx_id = str(row.get("txId") or "").strip()
            if not tx_id:
                continue
            status_code = int(row.get("status", 0))
            deposits.append(
                ExchangeDeposit(
                    tx_id=tx_id,
                    coin=str(row.get("coin") or "").upper(),
                    network=str(row.get("network") or "").upper(),
                    amount=_to_float(row.get("amount")),
                    status=status_code,
                    status_label=DEPOSIT_STATUS_LABELS.get(status_code, f"unknown_{status_code}"),
                    address=str(row.get("address") or ""),
                    insert_time_ms=int(row.get("insertTime", 0)),
                )
            )
        return deposits

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
