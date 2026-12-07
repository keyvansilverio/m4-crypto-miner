"""Typer + Rich CLI for M4 Crypto Miner orchestration, validation, and control-plane."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from pathlib import Path
from typing import Annotated

import typer
import uvicorn
from rich.console import Console
from rich.table import Table

from m4miner.adapters.exchange.binance import BinanceClient, BinanceValidationError
from m4miner.adapters.miner.base import MinerAdapter
from m4miner.adapters.miner.srbminer import SimulatedIGPUMinerAdapter, SRBMinerAdapter
from m4miner.adapters.miner.xmrig import SimulatedMinerAdapter, XMRigAdapter
from m4miner.adapters.pool.base import PoolAdapter
from m4miner.adapters.pool.moneroocean import MoneroOceanAdapter
from m4miner.adapters.pool.twominers import TwoMinersAdapter, ZergpoolAdapter
from m4miner.adapters.pool.unmineable import UnmineableAdapter
from m4miner.adapters.telemetry.base import TelemetryProvider
from m4miner.adapters.telemetry.macos import CompositeTelemetryProvider
from m4miner.adapters.telemetry.windows import WindowsTelemetryProvider
from m4miner.cluster.hub import SatellitePoller
from m4miner.cluster.satellite import create_satellite_app
from m4miner.config import AppSettings, load_settings
from m4miner.core.ledger import Ledger
from m4miner.core.orchestrator import Orchestrator
from m4miner.observability.dashboard import create_app
from m4miner.observability.notifiers import (
    CompositeNotifier,
    DiscordNotifier,
    MacOSNotifier,
    Notifier,
    TelegramNotifier,
    WindowsToastNotifier,
)
from m4miner.security.secrets import SecretManager, install_log_redaction
from m4miner.windows.display import WindowsDisplayController
from m4miner.windows.preflight import run_windows_preflight
from m4miner.windows.ryzenadj import RyzenAdjController

app = typer.Typer(
    name="m4miner",
    help="Mac Mini M4 Crypto Miner Orchestrator, Thermal Guard & OCI Control-Plane",
    no_args_is_help=True,
)
console = Console()


def _setup_logging(secrets: SecretManager, verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    redactor = install_log_redaction(logging.getLogger())
    secrets.redacting_filter = redactor


def _build_pool_adapter(settings: AppSettings) -> PoolAdapter:
    provider = settings.pool.provider
    if provider == "unmineable":
        return UnmineableAdapter()
    if provider == "moneroocean":
        return MoneroOceanAdapter()
    if provider == "2miners":
        return TwoMinersAdapter()
    if provider == "zergpool":
        return ZergpoolAdapter()
    raise ValueError(f"Unsupported pool provider: {provider}")


def _build_telemetry_provider(settings: AppSettings) -> TelemetryProvider:
    if sys.platform == "win32":
        return WindowsTelemetryProvider(
            tdp_limit_watts=settings.windows.stapm_limit_mw / 1000.0
        )
    return CompositeTelemetryProvider()


def _build_miner_adapter(
    settings: AppSettings,
    secrets: SecretManager,
    dry_run: bool,
    *,
    force_no_msr: bool = False,
) -> MinerAdapter:
    if dry_run or settings.profile.dry_run or settings.miner.engine == "simulated":
        return SimulatedMinerAdapter(
            threads=settings.miner.threads,
            algorithm=settings.miner.algorithm,
        )
    token = secrets.get("XMRIG_API_TOKEN")
    no_msr = settings.miner.no_msr or force_no_msr
    return XMRigAdapter(
        miner_config=settings.miner,
        pool_config=settings.pool,
        api_token=token,
        no_msr=no_msr,
    )


def _build_igpu_miner_adapter(
    settings: AppSettings,
    dry_run: bool,
) -> MinerAdapter | None:
    if settings.windows.mining_mode not in {"dual_hybrid", "alternating"}:
        return None
    if dry_run or settings.profile.dry_run or settings.miner.engine == "simulated":
        return SimulatedIGPUMinerAdapter(algorithm=settings.windows.igpu_algorithm)
    return SRBMinerAdapter(
        pool_config=settings.pool,
        binary_path=settings.windows.srbminer_path,
        worker_name=settings.miner.worker_name,
        algorithm=settings.windows.igpu_algorithm,
        pool_url=settings.windows.igpu_pool_url,
        api_port=settings.windows.igpu_api_port,
    )


def _build_binance_client(
    settings: AppSettings, secrets: SecretManager
) -> BinanceClient | None:
    if not settings.exchange.enabled or settings.exchange.destination != "binance":
        return None
    api_key = secrets.get("BINANCE_API_KEY", "") or ""
    api_secret = secrets.get("BINANCE_API_SECRET", "") or ""
    if not api_key or not api_secret:
        return None
    return BinanceClient(
        api_key=api_key,
        api_secret=api_secret,
        base_url=settings.exchange.base_url,
    )


def _build_notifier(settings: AppSettings, secrets: SecretManager) -> CompositeNotifier:
    channels: list[Notifier] = []
    if settings.notifications.macos_enabled:
        channels.append(MacOSNotifier())
    if settings.notifications.windows_enabled:
        channels.append(WindowsToastNotifier())
    if settings.notifications.telegram_enabled:
        bot_token = secrets.get("TELEGRAM_BOT_TOKEN")
        chat_id = secrets.get("TELEGRAM_CHAT_ID")
        if bot_token and chat_id:
            channels.append(TelegramNotifier(bot_token=bot_token, chat_id=chat_id))
    if settings.notifications.discord_enabled:
        webhook_url = secrets.get("DISCORD_WEBHOOK_URL")
        if webhook_url:
            channels.append(DiscordNotifier(webhook_url=webhook_url))
    return CompositeNotifier(
        channels=channels,
        cooldown_seconds=settings.notifications.cooldown_seconds,
    )


@app.command()
def run(
    config: Annotated[Path | None, typer.Option("--config", "-c", help="YAML config path")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Use simulated miner")] = False,
    no_dashboard: Annotated[
        bool, typer.Option("--no-dashboard", help="Disable local HTTP server")
    ] = False,
    host: Annotated[str | None, typer.Option("--host", help="Override bind host")] = None,
    port: Annotated[int | None, typer.Option("--port", help="Override HTTP port")] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Start the mining orchestrator loop and Hub dashboard (8787) or Satellite API (8788)."""
    secrets = SecretManager()
    _setup_logging(secrets, verbose=verbose)
    settings = load_settings(config)
    if dry_run:
        settings.profile.dry_run = True

    role = settings.cluster.role
    force_no_msr = False
    ryzenadj: RyzenAdjController | None = None
    display_ctrl: WindowsDisplayController | None = None

    if role == "satellite" and sys.platform == "win32" and not settings.profile.dry_run:
        pf = run_windows_preflight(settings)
        for warn in pf.warnings:
            logging.getLogger(__name__).warning("Windows preflight warning: %s", warn)
        if not pf.passed:
            for err in pf.errors:
                console.print(f"[bold red]Windows preflight error:[/bold red] {err}")
            raise typer.Exit(code=1)
        force_no_msr = not pf.msr_recommended
        ryzenadj = RyzenAdjController(
            binary_path=settings.windows.ryzenadj_path,
            stapm_limit_mw=settings.windows.stapm_limit_mw,
            fast_limit_mw=settings.windows.fast_limit_mw,
            slow_limit_mw=settings.windows.slow_limit_mw,
            tctl_temp_c=settings.windows.tctl_temp_c,
            throttled_stapm_limit_mw=settings.windows.throttled_stapm_limit_mw,
        )
        display_ctrl = WindowsDisplayController()

    ledger = Ledger(settings.ledger.db_path)
    miner = _build_miner_adapter(settings, secrets, dry_run=dry_run, force_no_msr=force_no_msr)
    igpu_miner = _build_igpu_miner_adapter(settings, dry_run=dry_run)
    telemetry = _build_telemetry_provider(settings)
    pool = _build_pool_adapter(settings)
    binance = None if role == "satellite" else _build_binance_client(settings, secrets)
    notifier = _build_notifier(settings, secrets)
    control_token = secrets.get("CONTROL_PLANE_TOKEN")
    node_token = secrets.get("NODE_TOKEN")

    satellite_poller = (
        SatellitePoller(
            nodes=settings.cluster.satellite_nodes,
            node_token=node_token,
            timeout_seconds=settings.cluster.satellite_timeout_seconds,
        )
        if role == "hub" and settings.cluster.satellite_nodes
        else None
    )

    orchestrator = Orchestrator(
        settings=settings,
        miner=miner,
        telemetry=telemetry,
        pool=pool,
        ledger=ledger,
        binance=binance,
        notifier=notifier,
        oci_token=control_token,
        igpu_miner=igpu_miner,
        ryzenadj=ryzenadj,
        display_ctrl=display_ctrl,
        satellite_poller=satellite_poller,
    )

    async def _serve() -> None:
        if no_dashboard or (role != "satellite" and not settings.dashboard.enabled):
            await orchestrator.run_forever()
            return

        if role == "satellite":
            web_app = create_satellite_app(
                orchestrator=orchestrator,
                node_token=node_token,
                app_env=settings.app_env,
            )
            bind_host = host or settings.cluster.satellite_host
            bind_port = port or settings.cluster.satellite_port
        else:
            web_app = create_app(
                ledger=ledger,
                orchestrator=orchestrator,
                control_plane_token=control_token,
                app_env=settings.app_env,
            )
            bind_host = host or settings.dashboard.host
            default_port = (
                settings.cluster.hub_port if role == "hub" else settings.dashboard.port
            )
            bind_port = port or default_port

        uv_config = uvicorn.Config(
            web_app,
            host=bind_host,
            port=bind_port,
            log_level="warning",
        )
        server = uvicorn.Server(uv_config)
        orch_task = asyncio.create_task(orchestrator.run_forever())
        srv_task = asyncio.create_task(server.serve())
        try:
            done, pending = await asyncio.wait(
                {orch_task, srv_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                exc = task.exception()
                if exc is not None:
                    raise exc
            orchestrator.request_stop()
            server.should_exit = True
            for task in pending:
                await task
        finally:
            orchestrator.request_stop()
            server.should_exit = True

    try:
        asyncio.run(_serve())
    except BinanceValidationError as exc:
        console.print(f"[bold red]Pre-flight Binance validation failed:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc
    except KeyboardInterrupt:
        console.print("\n[yellow]Shutting down cleanly...[/yellow]")


@app.command()
def status(
    config: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """Display latest hardware telemetry, ledger summary, and recent payouts."""
    settings = load_settings(config)
    ledger = Ledger(settings.ledger.db_path)
    summary = ledger.get_summary()
    telemetry = asyncio.run(CompositeTelemetryProvider().read())

    table = Table(title="M4 Crypto Miner Status")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="white")
    table.add_row("Profile", settings.profile.name)
    table.add_row(
        "Pool / Payout",
        f"{settings.pool.provider} -> {settings.pool.coin} ({settings.pool.network})",
    )
    table.add_row(
        "CPU / GPU Temp",
        f"{telemetry.cpu_temp_c or 'N/A'} C / {telemetry.gpu_temp_c or 'N/A'} C",
    )
    table.add_row("Package Power", f"{telemetry.package_power_watts or 'N/A'} W")
    table.add_row("Thermal Throttling", str(telemetry.thermal_throttling))
    table.add_row("Ledger Samples", str(summary["telemetry_samples"]))

    latest = summary.get("latest_telemetry")
    if latest:
        unpaid = float(latest["unpaid_balance"])
        threshold = settings.pool.payout_threshold
        pct = min(100.0, (unpaid / threshold) * 100.0) if threshold > 0 else 0.0
        table.add_row(
            "Last Hashrate",
            f"{latest['hashrate_hs']:.1f} H/s ({latest['threads']} threads)",
        )
        table.add_row("Last Thermal State", str(latest["thermal_state"]))
        table.add_row(
            "Last Unpaid Balance",
            f"{unpaid:.6f} / {threshold:.6f} {settings.pool.coin} ({pct:.1f}%)",
        )
    console.print(table)

    payouts = ledger.get_payout_events(limit=5)
    if payouts:
        p_table = Table(title="Recent Conciliated Payouts")
        p_table.add_column("Coin/Net")
        p_table.add_column("Amount", justify="right")
        p_table.add_column("Status")
        p_table.add_column("TXID")
        for row in payouts:
            p_table.add_row(
                f"{row['coin']}/{row['network']}",
                f"{float(row['amount']):.6f}",
                str(row["status"]),
                str(row["txid"]),
            )
        console.print(p_table)


@app.command()
def bench(
    threads: Annotated[
        str, typer.Option("--threads", help="Comma-separated thread counts")
    ] = "2,4,6",
    duration: Annotated[float, typer.Option("--duration", help="Seconds per step")] = 2.0,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Simulate benchmark without xmrig")
    ] = True,
    json_out: Annotated[bool, typer.Option("--json", help="Print JSON output")] = False,
) -> None:
    """Benchmark M4 CPU thread configurations and measure H/s per Watt efficiency."""
    thread_list = [int(t.strip()) for t in threads.split(",") if t.strip()]

    async def _run_bench() -> list[dict[str, float | int | bool | None]]:
        telemetry = CompositeTelemetryProvider()
        results: list[dict[str, float | int | bool | None]] = []
        for t_count in thread_list:
            miner = SimulatedMinerAdapter(threads=t_count)
            await miner.start()
            await asyncio.sleep(min(duration, 0.2) if dry_run else duration)
            m_status = await miner.get_status()
            hw = await telemetry.read()
            await miner.stop()

            watts = hw.package_power_watts or (
                12.0 + min(t_count, 4) * 4.2 + max(0, t_count - 4) * 1.5
            )
            eff = m_status.hashrate_hs / watts if watts > 0 else 0.0
            results.append(
                {
                    "threads": t_count,
                    "hashrate_hs": round(m_status.hashrate_hs, 2),
                    "watts": round(watts, 2),
                    "hs_per_watt": round(eff, 2),
                    "soc_temp_c": hw.soc_temp_c,
                    "throttling": hw.thermal_throttling,
                }
            )
            time.sleep(0.05)
        return results

    rows = asyncio.run(_run_bench())
    if json_out:
        typer.echo(json.dumps(rows, indent=2))
        return

    table = Table(title="Apple Silicon M4 Benchmark")
    table.add_column("Threads", justify="right")
    table.add_column("Hashrate (H/s)", justify="right")
    table.add_column("Power (W)", justify="right")
    table.add_column("Efficiency (H/s/W)", justify="right")
    table.add_column("SoC Temp (C)", justify="right")
    for row in rows:
        table.add_row(
            str(row["threads"]),
            f"{row['hashrate_hs']}",
            f"{row['watts']}",
            f"{row['hs_per_watt']}",
            str(row["soc_temp_c"] if row["soc_temp_c"] is not None else "N/A"),
        )
    console.print(table)


@app.command("validate-exchange")
def validate_exchange(
    config: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """Verify Binance API key permissions, deposit status, dust limit, and address match."""
    secrets = SecretManager()
    _setup_logging(secrets)
    settings = load_settings(config)
    client = _build_binance_client(settings, secrets)
    if client is None:
        console.print("[bold red]Binance credentials missing or exchange disabled.[/bold red]")
        raise typer.Exit(code=1)

    async def _check() -> None:
        try:
            res = await client.validate_deposit_target(
                coin=settings.pool.coin,
                network=settings.pool.network,
                expected_address=settings.pool.address,
                expected_memo=settings.pool.memo,
                pool_payout_threshold=settings.pool.payout_threshold,
                require_withdrawals_disabled=settings.exchange.require_withdrawals_disabled,
                require_read_only=settings.exchange.require_read_only,
            )
            console.print(
                f"[bold green]VALIDATED:[/bold green] {res.coin}/{res.network} "
                f"dust={res.deposit_dust}, withdrawals_disabled={res.withdrawals_disabled}"
            )
        finally:
            await client.aclose()

    try:
        asyncio.run(_check())
    except BinanceValidationError as exc:
        console.print(f"[bold red]VALIDATION FAILED:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc


@app.command("keychain-set")
def keychain_set(
    key: Annotated[str, typer.Argument(help="Secret name (e.g. BINANCE_API_KEY)")],
) -> None:
    """Store a secret securely in the macOS Keychain under service 'm4-crypto-miner'."""
    value = typer.prompt(f"Enter secret value for {key}", hide_input=True)
    secrets = SecretManager()
    secrets.set_keychain(key, value)
    console.print(f"[green]Stored {key} in macOS Keychain.[/green]")


@app.command()
def dashboard(
    config: Annotated[Path | None, typer.Option("--config", "-c")] = None,
    host: Annotated[str | None, typer.Option("--host")] = None,
    port: Annotated[int | None, typer.Option("--port")] = None,
) -> None:
    """Run the local observability dashboard HTTP server."""
    secrets = SecretManager()
    _setup_logging(secrets)
    settings = load_settings(config)
    ledger = Ledger(settings.ledger.db_path)
    web_app = create_app(
        ledger=ledger,
        control_plane_token=secrets.get("CONTROL_PLANE_TOKEN"),
        app_env=settings.app_env,
    )
    uvicorn.run(
        web_app,
        host=host or settings.dashboard.host,
        port=port or settings.dashboard.port,
        log_level="info",
    )


@app.command("control-plane")
def control_plane(
    config: Annotated[Path | None, typer.Option("--config", "-c")] = None,
    host: Annotated[str, typer.Option("--host")] = "0.0.0.0",  # nosec B104  # noqa: S104
    port: Annotated[int, typer.Option("--port")] = 8765,
) -> None:
    """Run the OCI Always Free control-plane ingestion & dashboard server (no miner)."""
    secrets = SecretManager()
    _setup_logging(secrets)
    settings = load_settings(config)
    ledger = Ledger(settings.ledger.db_path)
    web_app = create_app(
        ledger=ledger,
        control_plane_token=secrets.get("CONTROL_PLANE_TOKEN"),
        app_env=settings.app_env,
    )
    uvicorn.run(web_app, host=host, port=port, log_level="info")


@app.command("preflight-windows")
def preflight_windows(
    config: Annotated[Path | None, typer.Option("--config", "-c")] = None,
    require_ac: Annotated[
        bool, typer.Option("--require-ac", help="Fail if running on battery")
    ] = False,
    json_out: Annotated[bool, typer.Option("--json", help="Print JSON output")] = False,
) -> None:
    """Validate Windows 11 Admin/UAC, AC power, Huge Pages, HVCI/WinRing0, and pool rules."""
    settings = load_settings(config)
    result = run_windows_preflight(settings, require_ac=require_ac)
    if json_out:
        typer.echo(
            json.dumps(
                {
                    "passed": result.passed,
                    "is_admin": result.is_admin,
                    "ac_connected": result.ac_connected,
                    "battery_pct": result.battery_pct,
                    "huge_pages_enabled": result.huge_pages_enabled,
                    "hvci_enabled": result.hvci_enabled,
                    "msr_recommended": result.msr_recommended,
                    "warnings": result.warnings,
                    "errors": result.errors,
                },
                indent=2,
            )
        )
    else:
        table = Table(title="Windows 11 / AOKZOE A1 Pro Preflight")
        table.add_column("Check", style="cyan")
        table.add_column("Result", style="white")
        table.add_row("Admin / UAC", str(result.is_admin))
        table.add_row("AC Connected", f"{result.ac_connected} (Battery: {result.battery_pct}%)")
        table.add_row("Huge Pages (SeLockMemoryPrivilege)", str(result.huge_pages_enabled))
        table.add_row("HVCI Enabled", str(result.hvci_enabled))
        table.add_row("MSR Mod Recommended", str(result.msr_recommended))
        table.add_row("Overall Passed", str(result.passed))
        console.print(table)
        for warn in result.warnings:
            console.print(f"[yellow]WARNING:[/yellow] {warn}")
        for err in result.errors:
            console.print(f"[bold red]ERROR:[/bold red] {err}")

    if not result.passed:
        raise typer.Exit(code=1)


@app.command("benchmark-7840u")
def benchmark_7840u(
    threads: Annotated[
        str, typer.Option("--threads", help="Comma-separated CPU thread counts")
    ] = "4,6,8",
    tdp_watts: Annotated[
        str, typer.Option("--tdp-watts", help="Comma-separated STAPM TDP targets in Watts")
    ] = "25,28,30",
    duration: Annotated[float, typer.Option("--duration", help="Seconds per step")] = 2.0,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Simulate benchmark without xmrig/ryzenadj")
    ] = True,
    json_out: Annotated[bool, typer.Option("--json", help="Print JSON output")] = False,
) -> None:
    """Benchmark Ryzen 7 7840U thread counts and TDP envelopes for H/s/W efficiency."""
    thread_list = [int(t.strip()) for t in threads.split(",") if t.strip()]
    tdp_list = [int(w.strip()) for w in tdp_watts.split(",") if w.strip()]

    async def _run_7840u() -> list[dict[str, float | int | bool | None]]:
        telemetry = WindowsTelemetryProvider()
        results: list[dict[str, float | int | bool | None]] = []
        for tdp in tdp_list:
            ryzen = RyzenAdjController(
                stapm_limit_mw=tdp * 1000,
                fast_limit_mw=min(54000, (tdp + 5) * 1000),
                slow_limit_mw=min(54000, (tdp + 3) * 1000),
            )
            if not dry_run and sys.platform == "win32":
                await ryzen.apply_normal()

            for t_count in thread_list:
                miner = SimulatedMinerAdapter(threads=t_count, hashrate_per_pcore_hs=520.0)
                await miner.start()
                await asyncio.sleep(min(duration, 0.15) if dry_run else duration)
                m_status = await miner.get_status()
                hw = await telemetry.read()
                await miner.stop()

                watts = hw.package_power_watts or float(tdp)
                eff = m_status.hashrate_hs / watts if watts > 0 else 0.0
                results.append(
                    {
                        "tdp_watts": tdp,
                        "threads": t_count,
                        "hashrate_hs": round(m_status.hashrate_hs, 2),
                        "watts": round(watts, 2),
                        "hs_per_watt": round(eff, 2),
                        "tctl_temp_c": hw.cpu_temp_c,
                        "throttling": hw.thermal_throttling,
                    }
                )
        return results

    rows = asyncio.run(_run_7840u())
    if json_out:
        typer.echo(json.dumps(rows, indent=2))
        return

    table = Table(title="AMD Ryzen 7 7840U Benchmark")
    table.add_column("TDP (W)", justify="right")
    table.add_column("Threads", justify="right")
    table.add_column("Hashrate (H/s)", justify="right")
    table.add_column("Power (W)", justify="right")
    table.add_column("Efficiency (H/s/W)", justify="right")
    table.add_column("Tctl (C)", justify="right")
    for row in rows:
        table.add_row(
            str(row["tdp_watts"]),
            str(row["threads"]),
            f"{row['hashrate_hs']}",
            f"{row['watts']}",
            f"{row['hs_per_watt']}",
            str(row["tctl_temp_c"] if row["tctl_temp_c"] is not None else "N/A"),
        )
    console.print(table)


if __name__ == "__main__":
    app()
