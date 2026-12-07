"""OWASP API security tests for dashboard/control-plane FastAPI app."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import respx
from fastapi.testclient import TestClient

from m4miner.core.ledger import Ledger
from m4miner.observability.dashboard import MAX_BODY_BYTES, create_app


def _make_client(
    tmp_path: Path,
    *,
    app_env: str = "production",
    token: str | None = "test-control-plane-token-32chars-ok",  # noqa: S107
    rate_limit_requests: int = 120,
    ledger: Ledger | None = None,
) -> TestClient:
    db = ledger or Ledger(tmp_path / "api_sec.db")
    app = create_app(
        ledger=db,
        control_plane_token=token,
        app_env=app_env,
        rate_limit_requests=rate_limit_requests,
        rate_limit_window_seconds=60.0,
    )
    return TestClient(app)


def test_production_hides_swagger_redoc_and_openapi(tmp_path: Path) -> None:
    prod_client = _make_client(tmp_path, app_env="production")
    for path in ("/docs", "/redoc", "/openapi.json"):
        resp = prod_client.get(path)
        assert resp.status_code == 404

    dev_client = _make_client(tmp_path, app_env="development")
    assert dev_client.get("/docs").status_code == 200
    assert dev_client.get("/redoc").status_code == 200
    assert dev_client.get("/openapi.json").status_code == 200


def test_bearer_auth_enforced_on_ingest_and_control(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    payload = {"worker": "mac-mini-m4", "profile": "balanced", "snapshot": {}}

    for method, url in (
        ("POST", "/api/v1/telemetry/ingest"),
        ("POST", "/api/v1/control/pause"),
        ("POST", "/api/v1/control/resume"),
    ):
        # Missing Authorization header
        r_missing = client.request(method, url, json=payload)
        assert r_missing.status_code in (401, 403)

        # Malformed Authorization header
        r_basic = client.request(method, url, json=payload, headers={"Authorization": "Basic abc"})
        assert r_basic.status_code in (401, 403)

        # Wrong token
        r_wrong = client.request(
            method, url, json=payload, headers={"Authorization": "Bearer wrong-token"}
        )
        assert r_wrong.status_code in (401, 403)

    # Valid Bearer token succeeds
    ok_headers = {"Authorization": "Bearer test-control-plane-token-32chars-ok"}
    r_ok = client.post("/api/v1/telemetry/ingest", json=payload, headers=ok_headers)
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "accepted"
    assert client.post("/api/v1/control/pause", headers=ok_headers).status_code == 200
    assert client.post("/api/v1/control/resume", headers=ok_headers).status_code == 200


def test_payload_size_limit_returns_413(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    headers = {"Authorization": "Bearer test-control-plane-token-32chars-ok"}
    oversized = b"x" * (MAX_BODY_BYTES + 128)
    resp = client.post(
        "/api/v1/telemetry/ingest",
        content=oversized,
        headers={**headers, "Content-Type": "application/json"},
    )
    assert resp.status_code == 413
    assert resp.headers["X-Content-Type-Options"] == "nosniff"


def test_rate_limit_returns_429_and_retry_after(tmp_path: Path) -> None:
    client = _make_client(tmp_path, rate_limit_requests=3)
    assert client.get("/api/v1/status").status_code == 200
    assert client.get("/api/v1/status").status_code == 200
    assert client.get("/api/v1/status").status_code == 200

    limited = client.get("/api/v1/status")
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1
    assert limited.headers["X-Content-Type-Options"] == "nosniff"

    # Liveness probe bypasses rate limiter
    assert client.get("/health/live").status_code == 200


def test_security_headers_and_sanitized_errors(tmp_path: Path) -> None:
    failing_ledger = MagicMock(spec=Ledger)
    failing_ledger.get_summary.side_effect = sqlite3.OperationalError(
        "unable to open /internal/secret/path/m4miner.db"
    )
    client = _make_client(tmp_path, ledger=failing_ledger)

    live = client.get("/health/live")
    assert live.status_code == 200
    assert live.headers["X-Content-Type-Options"] == "nosniff"
    assert live.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in live.headers["Content-Security-Policy"]
    assert live.headers["Cache-Control"] == "no-store"
    assert "max-age=31536000" in live.headers["Strict-Transport-Security"]

    ready = client.get("/health/ready")
    assert ready.status_code == 503
    body = ready.json()
    assert body["status"] == "not_ready"
    assert "/internal/secret/path" not in body["detail"]
    assert "OperationalError" not in body["detail"]


def test_dashboard_html_escapes_xss(tmp_path: Path) -> None:
    db = Ledger(tmp_path / "api_xss.db")
    db.upsert_payout_event(
        txid="<img src=x onerror=alert(2)>",
        pool_provider="unmineable",
        coin="SOL",
        network="SOL",
        amount=0.055,
        status="credited",
        exchange_status_code=1,
    )
    db.record_audit_event(
        event_type="xss_probe",
        severity="warning",
        message="<svg onload=alert(3)>",
    )
    client = _make_client(tmp_path, ledger=db)
    headers = {"Authorization": "Bearer test-control-plane-token-32chars-ok"}
    resp = client.post(
        "/api/v1/telemetry/ingest",
        json={
            "worker": "<script>alert(1)</script>",
            "profile": "p",
            "snapshot": {
                "pool": {
                    "provider": "unmineable",
                    "coin": "SOL",
                    "network": "SOL",
                    "unpaid_balance": 0.025,
                    "payout_threshold": 0.05,
                    "payout_progress_pct": 50.0,
                    "auto_pay": True,
                    "mining_fee_pct": 1.0,
                    "dashboard_url": "javascript:alert(99)",
                    "workers": [
                        {
                            "name": "<b>m4</b>",
                            "algorithm": "randomx",
                            "online": True,
                            "reported_hs": 500.0,
                            "calculated_hs": 500.0,
                        }
                    ],
                }
            },
        },
        headers=headers,
    )
    assert resp.status_code == 200
    html_resp = client.get("/")
    assert html_resp.status_code == 200
    assert "<script>alert(1)</script>" not in html_resp.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_resp.text
    assert "<img src=x onerror=alert(2)>" not in html_resp.text
    assert "&lt;img src=x onerror=alert(2)&gt;" in html_resp.text
    assert "<svg onload=alert(3)>" not in html_resp.text
    assert "&lt;svg onload=alert(3)&gt;" in html_resp.text
    assert "<b>m4</b>" not in html_resp.text
    assert "&lt;b&gt;m4&lt;/b&gt;" in html_resp.text
    assert "javascript:alert(99)" not in html_resp.text
    assert "50.0%" in html_resp.text
    assert "unMineable Pool Monitor" in html_resp.text
    assert "Conciliated Payouts" in html_resp.text
    assert 'id="chart-hashrate"' in html_resp.text
    assert 'id="chart-thermal"' in html_resp.text
    assert "/static/dashboard.js" in html_resp.text


def test_history_and_static_dashboard_js(tmp_path: Path) -> None:
    db = Ledger(tmp_path / "history.db")
    db.record_telemetry(
        hashrate_hs=3800.0,
        threads=6,
        cpu_temp_c=68.0,
        gpu_temp_c=61.0,
        package_power_watts=21.0,
        thermal_state="NORMAL",
        recorded_at=1000.0,
    )
    db.record_telemetry(
        hashrate_hs=4050.0,
        threads=6,
        cpu_temp_c=71.0,
        gpu_temp_c=63.0,
        package_power_watts=23.0,
        thermal_state="NORMAL",
        recorded_at=1005.0,
    )
    client = _make_client(tmp_path, ledger=db)

    hist = client.get("/api/v1/history?limit=10")
    assert hist.status_code == 200
    samples = hist.json()["samples"]
    assert len(samples) == 2
    assert samples[0]["recorded_at"] < samples[1]["recorded_at"]
    assert samples[1]["hashrate_hs"] == 4050.0

    assert client.get("/api/v1/history?limit=0").status_code == 422

    js = client.get("/static/dashboard.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]
    assert js.headers["Cache-Control"] == "no-store"
    assert "renderHashrateSvg" in js.text

    css = client.get("/static/dashboard.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert css.headers["Cache-Control"] == "no-store"
    assert "--emerald" in css.text


@respx.mock
def test_market_endpoint_cached_and_validated(tmp_path: Path) -> None:
    respx.get("https://api.binance.com/api/v3/ticker/price").mock(
        return_value=httpx.Response(200, json={"symbol": "USDTBRL", "price": "5.80"})
    )
    respx.get("https://api.binance.com/api/v3/ticker/24hr").mock(
        return_value=httpx.Response(
            200,
            json={
                "symbol": "SOLUSDT",
                "lastPrice": "180.50",
                "priceChangePercent": "4.25",
                "highPrice": "185.00",
                "lowPrice": "172.00",
            },
        )
    )
    client = _make_client(tmp_path)
    res = client.get("/api/v1/market?coin=SOL")
    assert res.status_code == 200
    data = res.json()
    assert data["available"] is True
    assert data["coin"] == "SOL"
    assert data["price_usd"] == 180.5
    assert data["price_brl"] == 1046.9
    assert data["change_24h_pct"] == 4.25

    bad = client.get("/api/v1/market?coin=SOL$BAD")
    assert bad.status_code == 422
