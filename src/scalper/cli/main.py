"""Main CLI application."""

import asyncio
import sys
from pathlib import Path

import typer
from rich import print as rprint
from rich.console import Console
from rich.table import Table

from ..backtest.engine import BacktestEngine
from ..bot.trading_bot import TradingBot
from ..data.downloader import BinanceDataDownloader
from ..data.storage import DataStorage
from ..gates.validator import GateValidator
from ..ops.config import Config, TradingMode, get_config
from ..ops.logging import setup_logging
from ..strategy.micro_momentum import MicroMomentumStrategy

app = typer.Typer(
    name="bot",
    help="Binance Spot Scalping Framework - Production-Grade Trading Bot",
    no_args_is_help=True,
)
console = Console()


async def _run_bot(bot: TradingBot, duration_hours: int) -> None:
    """
    Helper function to run the trading bot.

    Args:
        bot: TradingBot instance
        duration_hours: Run duration in hours
    """
    await bot.initialize()
    await bot.run(duration_hours=float(duration_hours))


async def _run_backtest(
    config: Config,
    symbols: list[str],
    start_date: Optional[str],
    end_date: Optional[str],
) -> None:
    """
    Helper function to run backtest.

    Args:
        config: Configuration
        symbols: List of symbols
        start_date: Start date string (YYYY-MM-DD)
        end_date: End date string (YYYY-MM-DD)
    """
    from datetime import datetime

    # Parse dates
    start_dt = datetime.strptime(start_date, "%Y-%m-%d") if start_date else None
    end_dt = datetime.strptime(end_date, "%Y-%m-%d") if end_date else None

    # Initialize data storage
    storage = DataStorage(data_dir=config.backtest.data_dir)

    # Check if data exists, otherwise download
    data_dict = {}
    downloader = None

    for symbol in symbols:
        if storage.data_exists(symbol, interval="1m"):
            rprint(f"[green]Loading {symbol} data from disk...[/green]")
            df = storage.load_klines(symbol, interval="1m", start_date=start_dt, end_date=end_dt)
        else:
            rprint(f"[yellow]Downloading {symbol} data...[/yellow]")
            if downloader is None:
                downloader = BinanceDataDownloader()

            df = await downloader.download_klines(
                symbol=symbol,
                interval="1m",
                start_date=start_dt,
                end_date=end_dt,
            )

            # Save for future use
            storage.save_klines(symbol, df, interval="1m")

        data_dict[symbol] = df
        rprint(f"[cyan]Loaded {len(df)} klines for {symbol}[/cyan]")

    if downloader:
        await downloader.close()

    # Create strategy
    strategy = MicroMomentumStrategy(
        symbols=symbols,
        run_id=config.run_id,
        momentum_threshold=config.strategy.momentum_threshold,
        volume_spike_threshold=config.strategy.volume_spike_threshold,
        min_expected_edge_bps=config.risk.min_expected_edge_bps,
        fee_bps_roundtrip=config.get_total_roundtrip_fee_bps(),
    )

    # Create backtest engine
    engine = BacktestEngine(strategy=strategy, config=config)

    # Run backtest
    rprint("\n[bold cyan]Running backtest...[/bold cyan]")
    metrics = await engine.run(data=data_dict, start_date=start_dt, end_date=end_dt)

    # Validate against gate
    gate_validator = GateValidator(config)
    gate_result = gate_validator.validate_backtest(metrics)

    # Print gate report
    rprint("\n" + gate_validator.generate_report(backtest_result=gate_result))

    # Return success/failure
    if not gate_result.passed:
        rprint("\n[bold red]⚠️  Backtest did not pass profitability gate[/bold red]")
        sys.exit(1)
    else:
        rprint("\n[bold green]✅ Backtest passed profitability gate![/bold green]")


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
    symbol_list = [s.strip() for s in symbols.split(",")]
    rprint(f"Symbols: {', '.join(symbol_list)}")
    rprint(f"Period: {start_date or 'auto'} to {end_date or 'auto'}")
    rprint(f"Initial Capital: ${config.backtest.initial_capital}")
    rprint()

    # Run backtest
    try:
        asyncio.run(_run_backtest(config, symbol_list, start_date, end_date))
    except KeyboardInterrupt:
        rprint("\n[yellow]Stopped by user[/yellow]")
    except Exception as e:
        rprint(f"[red]Error: {e}[/red]")
        import traceback
        traceback.print_exc()
        sys.exit(1)


@app.command()
def paper(
    config_file: Path = typer.Option(None, "--config", "-c", help="Config file path"),
    duration_hours: int = typer.Option(24, "--duration", help="Run duration in hours"),
) -> None:
    """
    Run paper trading (simulated fills on live market data).

    Example:
        bot paper --duration 48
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
    rprint(f"Duration: {duration_hours} hours")
    rprint("[yellow]Paper mode uses live market data with simulated fills[/yellow]")
    rprint("[cyan]Symbols: " + ", ".join(config.strategy.symbols) + "[/cyan]")
    rprint(f"[cyan]Initial Capital: ${config.backtest.initial_capital}[/cyan]")
    rprint()

    # Run paper trading
    try:
        bot = TradingBot(config)
        asyncio.run(_run_bot(bot, duration_hours))
    except KeyboardInterrupt:
        rprint("\n[yellow]Stopped by user[/yellow]")
    except Exception as e:
        rprint(f"[red]Error: {e}[/red]")
        sys.exit(1)


@app.command()
def testnet(
    config_file: Path = typer.Option(None, "--config", "-c", help="Config file path"),
    duration_hours: int = typer.Option(24, "--duration", help="Run duration in hours"),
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
        sys.exit(1)

    rprint(f"[yellow]Run ID: {config.run_id}[/yellow]")
    rprint(f"Testnet URL: {config.binance.testnet_rest_url}")
    rprint("[yellow]Using Binance Spot Testnet - fake money, real orders[/yellow]")
    rprint("[cyan]Symbols: " + ", ".join(config.strategy.symbols) + "[/cyan]")
    rprint()

    # Run testnet trading
    try:
        bot = TradingBot(config)
        asyncio.run(_run_bot(bot, duration_hours))
    except KeyboardInterrupt:
        rprint("\n[yellow]Stopped by user[/yellow]")
    except Exception as e:
        rprint(f"[red]Error: {e}[/red]")
        sys.exit(1)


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

    # Run live trading
    try:
        bot = TradingBot(config)
        asyncio.run(_run_bot(bot, duration_hours=None))  # Run indefinitely
    except KeyboardInterrupt:
        rprint("\n[yellow]Stopped by user[/yellow]")
    except Exception as e:
        rprint(f"[red]Error: {e}[/red]")
        sys.exit(1)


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

    # TODO: Test connectivity
    rprint("\n[cyan]3. Exchange Connectivity:[/cyan]")
    rprint("  ⚠ Connectivity test not yet implemented")

    rprint("\n[cyan]4. Symbol Validation:[/cyan]")
    rprint(f"  Configured symbols: {', '.join(config.strategy.symbols)}")
    rprint("  ⚠ Symbol filter validation not yet implemented")


if __name__ == "__main__":
    app()
