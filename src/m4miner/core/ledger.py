"""Auditable SQLite ledger for telemetry samples, payout reconciliation, and audit events."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS telemetry_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at REAL NOT NULL,
    hashrate_hs REAL NOT NULL,
    threads INTEGER NOT NULL,
    cpu_temp_c REAL,
    gpu_temp_c REAL,
    package_power_watts REAL,
    thermal_state TEXT NOT NULL,
    cpu_speed_limit_pct INTEGER,
    thermal_throttling INTEGER NOT NULL DEFAULT 0,
    accepted_shares INTEGER NOT NULL DEFAULT 0,
    rejected_shares INTEGER NOT NULL DEFAULT 0,
    unpaid_balance REAL NOT NULL DEFAULT 0.0,
    efficiency_hs_per_watt REAL
);

CREATE INDEX IF NOT EXISTS idx_telemetry_recorded_at
    ON telemetry_samples (recorded_at DESC);

CREATE TABLE IF NOT EXISTS payout_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txid TEXT NOT NULL UNIQUE,
    pool_provider TEXT NOT NULL,
    coin TEXT NOT NULL,
    network TEXT NOT NULL,
    amount REAL NOT NULL,
    status TEXT NOT NULL,
    exchange_status_code INTEGER,
    pool_seen_at REAL NOT NULL,
    exchange_seen_at REAL,
    credited_at REAL,
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_payout_status
    ON payout_events (status, pool_seen_at DESC);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at REAL NOT NULL,
    event_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    message TEXT NOT NULL,
    details_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_audit_recorded_at
    ON audit_events (recorded_at DESC);
"""


_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    (
        "worker_name",
        "ALTER TABLE telemetry_samples ADD COLUMN worker_name TEXT NOT NULL DEFAULT 'mac-mini-m4'",
    ),
    (
        "device_role",
        "ALTER TABLE telemetry_samples ADD COLUMN device_role TEXT NOT NULL DEFAULT 'hub'",
    ),
    (
        "igpu_hashrate_hs",
        "ALTER TABLE telemetry_samples ADD COLUMN igpu_hashrate_hs REAL NOT NULL DEFAULT 0.0",
    ),
    (
        "tdp_watts",
        "ALTER TABLE telemetry_samples ADD COLUMN tdp_watts REAL",
    ),
    (
        "ac_connected",
        "ALTER TABLE telemetry_samples ADD COLUMN ac_connected INTEGER",
    ),
    (
        "battery_pct",
        "ALTER TABLE telemetry_samples ADD COLUMN battery_pct INTEGER",
    ),
    (
        "mining_mode",
        "ALTER TABLE telemetry_samples ADD COLUMN mining_mode TEXT NOT NULL DEFAULT 'cpu_only'",
    ),
)


class Ledger:
    """Thread-safe SQLite persistence layer for mining telemetry and payout audits."""

    def __init__(self, db_path: str | Path = "data/m4miner.db") -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            existing_cols = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(telemetry_samples)").fetchall()
            }
            for col_name, alter_sql in _MIGRATION_COLUMNS:
                if col_name not in existing_cols:
                    conn.execute(alter_sql)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_telemetry_worker_time "
                "ON telemetry_samples (worker_name, recorded_at DESC)"
            )

    def record_telemetry(
        self,
        *,
        hashrate_hs: float,
        threads: int,
        cpu_temp_c: float | None,
        gpu_temp_c: float | None,
        package_power_watts: float | None,
        thermal_state: str,
        cpu_speed_limit_pct: int | None = None,
        thermal_throttling: bool = False,
        accepted_shares: int = 0,
        rejected_shares: int = 0,
        unpaid_balance: float = 0.0,
        recorded_at: float | None = None,
        worker_name: str = "mac_mini_m4",
        device_role: str = "hub",
        igpu_hashrate_hs: float = 0.0,
        tdp_watts: float | None = None,
        ac_connected: bool | None = None,
        battery_pct: int | None = None,
        mining_mode: str = "cpu_only",
    ) -> int:
        ts = recorded_at if recorded_at is not None else time.time()
        combined_hs = hashrate_hs + igpu_hashrate_hs
        efficiency = (
            combined_hs / package_power_watts
            if package_power_watts and package_power_watts > 0.0
            else None
        )
        ac_int = None if ac_connected is None else int(ac_connected)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO telemetry_samples (
                    recorded_at, hashrate_hs, threads, cpu_temp_c, gpu_temp_c,
                    package_power_watts, thermal_state, cpu_speed_limit_pct,
                    thermal_throttling, accepted_shares, rejected_shares,
                    unpaid_balance, efficiency_hs_per_watt,
                    worker_name, device_role, igpu_hashrate_hs, tdp_watts,
                    ac_connected, battery_pct, mining_mode
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    hashrate_hs,
                    threads,
                    cpu_temp_c,
                    gpu_temp_c,
                    package_power_watts,
                    thermal_state,
                    cpu_speed_limit_pct,
                    int(thermal_throttling),
                    accepted_shares,
                    rejected_shares,
                    unpaid_balance,
                    efficiency,
                    worker_name,
                    device_role,
                    igpu_hashrate_hs,
                    tdp_watts,
                    ac_int,
                    battery_pct,
                    mining_mode,
                ),
            )
            return int(cur.lastrowid or 0)

    def get_latest_by_worker(self) -> list[dict[str, Any]]:
        """Return the most recent telemetry sample for each distinct worker_name."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT t.*
                FROM telemetry_samples t
                INNER JOIN (
                    SELECT worker_name, MAX(id) AS max_id
                    FROM telemetry_samples
                    GROUP BY worker_name
                ) latest ON t.id = latest.max_id
                ORDER BY t.recorded_at DESC, t.id DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def get_recent_telemetry(
        self, limit: int = 120, *, chronological: bool = False
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM telemetry_samples ORDER BY recorded_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        items = [dict(r) for r in rows]
        if chronological:
            items.reverse()
        return items

    def upsert_payout_event(
        self,
        *,
        txid: str,
        pool_provider: str,
        coin: str,
        network: str,
        amount: float,
        status: str,
        exchange_status_code: int | None = None,
        notes: str | None = None,
        now: float | None = None,
    ) -> None:
        ts = now if now is not None else time.time()
        exchange_seen_at = ts if status in {"exchange_pending", "credited"} else None
        credited_at = ts if status == "credited" else None
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO payout_events (
                    txid, pool_provider, coin, network, amount, status,
                    exchange_status_code, pool_seen_at, exchange_seen_at,
                    credited_at, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(txid) DO UPDATE SET
                    amount = excluded.amount,
                    status = excluded.status,
                    exchange_status_code = COALESCE(
                        excluded.exchange_status_code, payout_events.exchange_status_code
                    ),
                    exchange_seen_at = COALESCE(
                        payout_events.exchange_seen_at, excluded.exchange_seen_at
                    ),
                    credited_at = COALESCE(
                        payout_events.credited_at, excluded.credited_at
                    ),
                    notes = COALESCE(excluded.notes, payout_events.notes)
                """,
                (
                    txid,
                    pool_provider,
                    coin.upper(),
                    network.upper(),
                    amount,
                    status,
                    exchange_status_code,
                    ts,
                    exchange_seen_at,
                    credited_at,
                    notes,
                ),
            )

    def get_payout_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM payout_events ORDER BY pool_seen_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_audit_event(
        self,
        *,
        event_type: str,
        severity: str,
        message: str,
        details: dict[str, Any] | None = None,
        recorded_at: float | None = None,
    ) -> int:
        ts = recorded_at if recorded_at is not None else time.time()
        details_json = json.dumps(details, sort_keys=True) if details is not None else None
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO audit_events (
                    recorded_at, event_type, severity, message, details_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (ts, event_type, severity.upper(), message, details_json),
            )
            return int(cur.lastrowid or 0)

    def get_audit_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_events ORDER BY recorded_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_summary(self) -> dict[str, Any]:
        with self._connect() as conn:
            latest = conn.execute(
                "SELECT * FROM telemetry_samples ORDER BY recorded_at DESC, id DESC LIMIT 1"
            ).fetchone()
            payout_counts = conn.execute(
                "SELECT status, COUNT(*) AS cnt, COALESCE(SUM(amount), 0.0) AS total_amount "
                "FROM payout_events GROUP BY status"
            ).fetchall()
            sample_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM telemetry_samples"
            ).fetchone()
        return {
            "telemetry_samples": int(sample_count["cnt"]) if sample_count else 0,
            "latest_telemetry": dict(latest) if latest else None,
            "payout_summary": {row["status"]: dict(row) for row in payout_counts},
        }
