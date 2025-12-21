"""Main CLI application."""

import asyncio
import sys
from pathlib import Path

import typer
from rich import print as rprint
from rich.console import Console
from rich.table import Table

from ..ops.config import Config, TradingMode, get_config
from ..ops.logging import setup_logging

app = typer.Typer(
    name="bot",
    help="Binance Spot Scalping Framework - Production-Grade Trading Bot",
    no_args_is_help=True,
)
console = Console()


def _run_async(coro):
    """Run async function in event loop."""
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    return loop.run_until_complete(coro)


@app.command()
def backtest(
    config_file: Path = typer.Option(None, "--config", "-c", help="Config file path"),
    start_date: str = typer.Option(None, "--start", help="Start date (YYYY-MM-DD)"),
    end_date: str = typer.Option(None, "--end", help="End date (YYYY-MM-DD)"),
    symbols: str = typer.Option("BTCUSDT,ETHUSDT", "--symbols", help="Comma-separated symbols"),
) -> None:
    """
    Run backtest on historical data.

    Example:
        bot backtest --start 2024-01-01 --end 2024-01-31
    """
    rprint("[bold blue]Starting Backtest Mode[/bold blue]")

    config = get_config()
    setup_logging(
        log_level=config.log_level,
        log_json=config.log_json,
        log_file=config.log_file,
        run_id=config.run_id,
    )

    rprint(f"[yellow]Run ID: {config.run_id}[/yellow]")
    rprint(f"Symbols: {symbols}")
    rprint(f"Period: {start_date} to {end_date}")

    # TODO: Implement backtest execution
    rprint("[red]Backtest implementation pending - see docs/architecture.md[/red]")


@app.command()
def paper(
    config_file: Path = typer.Option(None, "--config", "-c", help="Config file path"),
    duration_hours: float = typer.Option(None, "--duration", help="Run duration in hours (None = indefinite)"),
) -> None:
    """
    Run paper trading (simulated fills on live market data).

    Example:
        bot paper --duration 48
        bot paper  # Run indefinitely
    """
    rprint("[bold green]Starting Paper Trading Mode[/bold green]")

    config = get_config()
    config.mode = TradingMode.PAPER

    setup_logging(
        log_level=config.log_level,
        log_json=config.log_json,
        log_file=config.log_file,
        run_id=config.run_id,
    )

    rprint(f"[yellow]Run ID: {config.run_id}[/yellow]")
    rprint(f"Duration: {duration_hours if duration_hours else 'indefinite'} hours")
    rprint(f"Symbols: {', '.join(config.strategy.symbols)}")
    rprint(f"Initial Capital: ${config.backtest.initial_capital}")
    rprint("[yellow]Paper mode uses live market data with simulated fills[/yellow]")
    rprint("")

    # Display configuration
    config_table = Table(title="Paper Trading Configuration")
    config_table.add_column("Setting", style="cyan")
    config_table.add_column("Value", style="yellow")

    config_table.add_row("Strategy", config.strategy.name)
    config_table.add_row("Max Notional/Trade", f"${config.risk.max_notional_per_trade}")
    config_table.add_row("Min Expected Edge", f"{config.risk.min_expected_edge_bps} bps")
    config_table.add_row("Stop Loss", f"{config.risk.default_stop_loss_bps} bps")
    config_table.add_row("Take Profit", f"{config.risk.default_take_profit_bps} bps")
    config_table.add_row("Taker Fee", f"{float(config.taker_fee_rate) * 100}%")
    config_table.add_row("Max Daily Trades", str(config.risk.max_daily_trades))
    config_table.add_row("Max Daily Loss", f"${config.risk.max_daily_loss}")

    console.print(config_table)
    rprint("")

    # Confirm start
    rprint("[cyan]Press Ctrl+C to stop trading[/cyan]")
    rprint("")

    try:
        # Import and run paper trading
        from ..bot import run_paper_trading

        metrics = _run_async(run_paper_trading(config=config, duration_hours=duration_hours))

        # Display results
        if metrics:
            rprint("\n[bold green]Paper Trading Session Complete[/bold green]")

            results_table = Table(title="Session Results")
            results_table.add_column("Metric", style="cyan")
            results_table.add_column("Value", style="green")

            results_table.add_row("Total Trades", str(metrics.get("total_trades", 0)))
            results_table.add_row("Winning Trades", str(metrics.get("winning_trades", 0)))
            results_table.add_row("Losing Trades", str(metrics.get("losing_trades", 0)))
            results_table.add_row("Win Rate", f"{metrics.get('win_rate', 0):.1%}")
            results_table.add_row("Gross P&L", f"${float(metrics.get('gross_pnl', 0)):.2f}")
            results_table.add_row("Net P&L", f"${float(metrics.get('net_pnl', 0)):.2f}")
            results_table.add_row("Total Fees", f"${float(metrics.get('total_fees', 0)):.2f}")
            results_table.add_row("Profit Factor", f"{metrics.get('profit_factor', 0):.2f}")

            if "return_pct" in metrics:
                results_table.add_row("Return", f"{metrics.get('return_pct', 0):.2f}%")

            console.print(results_table)

    except KeyboardInterrupt:
        rprint("\n[yellow]Paper trading stopped by user[/yellow]")
    except Exception as e:
        rprint(f"\n[bold red]Error: {e}[/bold red]")
        raise


@app.command()
def testnet(
    config_file: Path = typer.Option(None, "--config", "-c", help="Config file path"),
    duration_hours: float = typer.Option(None, "--duration", help="Run duration in hours"),
) -> None:
    """
    Run on Binance Testnet (real orders, fake money).

    Example:
        bot testnet --duration 12
    """
    rprint("[bold yellow]Starting Testnet Mode[/bold yellow]")

    config = get_config()
    config.mode = TradingMode.TESTNET

    setup_logging(
        log_level=config.log_level,
        log_json=config.log_json,
        log_file=config.log_file,
        run_id=config.run_id,
    )

    # Validate API credentials
    if not config.binance.api_key or not config.binance.api_secret:
        rprint("[red]ERROR: Testnet requires API credentials[/red]")
        rprint("Set BINANCE_API_KEY and BINANCE_API_SECRET environment variables")
        rprint("\nGet testnet credentials at: https://testnet.binance.vision/")
        sys.exit(1)

    rprint(f"[yellow]Run ID: {config.run_id}[/yellow]")
    rprint(f"Duration: {duration_hours if duration_hours else 'indefinite'} hours")
    rprint(f"Testnet URL: {config.binance.testnet_rest_url}")
    rprint("[yellow]Using Binance Spot Testnet - fake money, real orders[/yellow]")
    rprint("")

    # Display configuration
    config_table = Table(title="Testnet Configuration")
    config_table.add_column("Setting", style="cyan")
    config_table.add_column("Value", style="yellow")

    config_table.add_row("Symbols", ", ".join(config.strategy.symbols))
    config_table.add_row("Strategy", config.strategy.name)
    config_table.add_row("Max Notional/Trade", f"${config.risk.max_notional_per_trade}")

    console.print(config_table)
    rprint("")

    try:
        # Import and run testnet trading
        from ..bot import TradingBot

        bot = TradingBot(config=config)

        async def run_testnet():
            await bot.setup()
            try:
                if duration_hours:
                    await asyncio.wait_for(
                        bot.start(),
                        timeout=duration_hours * 3600,
                    )
                else:
                    await bot.start()
            finally:
                await bot.stop()

        _run_async(run_testnet())

    except KeyboardInterrupt:
        rprint("\n[yellow]Testnet trading stopped by user[/yellow]")
    except Exception as e:
        rprint(f"\n[bold red]Error: {e}[/bold red]")
        raise


@app.command()
def live(
    config_file: Path = typer.Option(None, "--config", "-c", help="Config file path"),
    force: bool = typer.Option(False, "--force", help="Skip profitability gate checks"),
) -> None:
    """
    Run LIVE trading (REAL MONEY).

    ⚠️  WARNING: This trades real money on Binance. USE AT YOUR OWN RISK.

    Safety Requirements:
    1. Set LIVE_TRADING_ENABLED=true
    2. Set LIVE_ACKNOWLEDGE_RISK=true
    3. Pass profitability gates (unless --force)
    4. Valid API credentials

    Example:
        bot live
    """
    rprint("[bold red]⚠️  LIVE TRADING MODE - REAL MONEY ⚠️[/bold red]")

    config = get_config()
    config.mode = TradingMode.LIVE

    setup_logging(
        log_level=config.log_level,
        log_json=config.log_json,
        log_file=config.log_file,
        run_id=config.run_id,
    )

    # Validate live trading safety gates
    is_valid, errors = config.validate_live_mode()
    if not is_valid:
        rprint("[bold red]LIVE TRADING BLOCKED - Safety gates not satisfied:[/bold red]")
        for error in errors:
            rprint(f"  ❌ {error}")
        rprint("\n[yellow]See SECURITY.md for configuration details[/yellow]")
        sys.exit(1)

    # Check profitability gates (unless forced)
    if not force:
        rprint("[yellow]Checking profitability gates...[/yellow]")
        # TODO: Implement profitability gate checks
        rprint("[yellow]Profitability gate checks not yet implemented[/yellow]")
        rprint("[red]Set --force to bypass (NOT RECOMMENDED)[/red]")
        sys.exit(1)

    rprint(f"[yellow]Run ID: {config.run_id}[/yellow]")
    rprint(f"Max Daily Loss: ${config.risk.max_daily_loss}")
    rprint(f"Max Daily Trades: {config.risk.max_daily_trades}")
    rprint(f"Max Notional/Trade: ${config.risk.max_notional_per_trade}")

    if config.live_micro_size_mode:
        rprint(f"[yellow]Micro-size mode enabled: ${config.live_micro_notional}/trade[/yellow]")

    # Final confirmation
    confirm = typer.confirm("\n⚠️  Proceed with LIVE trading (real money)?")
    if not confirm:
        rprint("[yellow]Cancelled by user[/yellow]")
        sys.exit(0)

    rprint("[bold red]Starting live trading...[/bold red]")

    try:
        from ..bot import TradingBot

        bot = TradingBot(config=config)

        async def run_live():
            await bot.setup()
            try:
                await bot.start()
            finally:
                await bot.stop()

        _run_async(run_live())

    except KeyboardInterrupt:
        rprint("\n[yellow]Live trading stopped by user[/yellow]")
    except Exception as e:
        rprint(f"\n[bold red]Error: {e}[/bold red]")
        raise


@app.command()
def report(
    run_id: str = typer.Option(None, "--run-id", help="Specific run ID to report"),
    output: Path = typer.Option(None, "--output", "-o", help="Output file path"),
) -> None:
    """
    Generate P&L and performance report.

    Example:
        bot report --run-id abc123
        bot report --output report.html
    """
    rprint("[bold cyan]Generating Performance Report[/bold cyan]")

    config = get_config()

    if run_id:
        rprint(f"Run ID: {run_id}")

    # TODO: Implement report generation
    rprint("[red]Report generation pending - see docs/architecture.md[/red]")

    # Mock report table
    table = Table(title="Trading Performance Summary")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("Total Trades", "0")
    table.add_row("Win Rate", "0.0%")
    table.add_row("Net P&L", "$0.00")
    table.add_row("Total Fees", "$0.00")
    table.add_row("Profit Factor", "0.0")

    console.print(table)


@app.command()
def status() -> None:
    """
    Show current system status and configuration.
    """
    rprint("[bold cyan]System Status[/bold cyan]\n")

    config = get_config()

    # Configuration table
    config_table = Table(title="Configuration")
    config_table.add_column("Setting", style="cyan")
    config_table.add_column("Value", style="yellow")

    config_table.add_row("Mode", config.mode.value)
    config_table.add_row("Run ID", config.run_id)
    config_table.add_row("Symbols", ", ".join(config.strategy.symbols))
    config_table.add_row("Strategy", config.strategy.name)

    console.print(config_table)

    # Risk limits table
    risk_table = Table(title="Risk Limits")
    risk_table.add_column("Limit", style="cyan")
    risk_table.add_column("Value", style="yellow")

    risk_table.add_row("Max Notional/Trade", f"${config.risk.max_notional_per_trade}")
    risk_table.add_row("Max Daily Trades", str(config.risk.max_daily_trades))
    risk_table.add_row("Max Daily Loss", f"${config.risk.max_daily_loss}")
    risk_table.add_row("Max Consecutive Losses", str(config.risk.max_consecutive_losses))
    risk_table.add_row("Min Expected Edge", f"{config.risk.min_expected_edge_bps} bps")

    console.print(risk_table)

    # Fee configuration
    rprint(f"\n[cyan]Fee Configuration:[/cyan]")
    rprint(f"  Taker Fee Rate: {float(config.taker_fee_rate) * 100}%")
    rprint(f"  BNB Discount: {'Enabled' if config.bnb_discount_enabled else 'Disabled'}")
    rprint(f"  Round-trip Cost: {config.get_total_roundtrip_fee_bps()} bps")

    # Live trading status
    if config.mode == TradingMode.LIVE:
        is_valid, errors = config.validate_live_mode()
        if is_valid:
            rprint("\n[bold green]✓ Live trading ENABLED[/bold green]")
        else:
            rprint("\n[bold red]✗ Live trading BLOCKED:[/bold red]")
            for error in errors:
                rprint(f"  • {error}")


@app.command()
def validate() -> None:
    """
    Validate configuration and connectivity.

    Checks:
    - Configuration validity
    - API credentials
    - Exchange connectivity
    - Symbol filters
    """
    rprint("[bold cyan]Validating Configuration[/bold cyan]\n")

    config = get_config()

    # Config validation
    rprint("[cyan]1. Configuration:[/cyan]")
    rprint(f"  ✓ Config loaded (mode: {config.mode.value})")

    # Live mode validation
    if config.mode == TradingMode.LIVE:
        is_valid, errors = config.validate_live_mode()
        if is_valid:
            rprint("  ✓ Live mode safety gates: PASSED")
        else:
            rprint("  ✗ Live mode safety gates: FAILED")
            for error in errors:
                rprint(f"    • {error}")

    # API credentials
    rprint("\n[cyan]2. API Credentials:[/cyan]")
    if config.binance.api_key:
        masked_key = config.binance.api_key[:8] + "..." + config.binance.api_key[-4:]
        rprint(f"  ✓ API Key: {masked_key}")
    else:
        rprint("  ✗ API Key: Not set")

    if config.binance.api_secret:
        rprint("  ✓ API Secret: Set")
    else:
        rprint("  ✗ API Secret: Not set")

    # Test connectivity
    rprint("\n[cyan]3. Exchange Connectivity:[/cyan]")

    async def test_connectivity():
        from ..exchange.binance_rest import BinanceRestClient

        try:
            client = BinanceRestClient(
                api_key="",
                api_secret="",
                mode=TradingMode.PAPER,
            )
            # Try to get ticker
            ticker = await client.get_ticker_price("BTCUSDT")
            await client.close()
            return True, ticker.get("price", "N/A")
        except Exception as e:
            return False, str(e)

    success, result = _run_async(test_connectivity())
    if success:
        rprint(f"  ✓ Connected to Binance (BTC price: ${result})")
    else:
        rprint(f"  ✗ Connection failed: {result}")

    rprint("\n[cyan]4. Symbol Validation:[/cyan]")
    rprint(f"  Configured symbols: {', '.join(config.strategy.symbols)}")
    rprint("  ✓ Symbols configured")


if __name__ == "__main__":
    app()
