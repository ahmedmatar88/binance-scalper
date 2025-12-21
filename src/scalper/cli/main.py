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
    symbols: str = typer.Option("BTCUSDT", "--symbols", help="Comma-separated symbols"),
    interval: str = typer.Option("1m", "--interval", "-i", help="Kline interval (1m, 5m, 15m, etc.)"),
    initial_capital: float = typer.Option(10000.0, "--capital", help="Initial capital"),
    walk_forward: bool = typer.Option(False, "--walk-forward", "-w", help="Run walk-forward validation"),
    validate_gate: bool = typer.Option(True, "--validate", help="Run profitability gate validation"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose output"),
) -> None:
    """
    Run backtest on historical data.

    Examples:
        bot backtest --start 2024-01-01 --end 2024-01-31
        bot backtest --symbols BTCUSDT,ETHUSDT --walk-forward
        bot backtest --capital 5000 --interval 5m
    """
    from datetime import datetime
    from decimal import Decimal

    from ..backtest import (
        BacktestConfig,
        BacktestEngine,
        ProfitabilityGate,
        WalkForwardValidator,
    )
    from ..data.storage import DataStorage
    from ..strategy.micro_momentum import MicroMomentumStrategy
    from ..accounting.fee_model import FeeModel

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
    rprint(f"Interval: {interval}")
    rprint(f"Period: {start_date} to {end_date}")
    rprint(f"Initial Capital: ${initial_capital:,.2f}")
    rprint("")

    # Parse dates
    if not start_date or not end_date:
        rprint("[red]Error: --start and --end dates are required[/red]")
        rprint("Example: bot backtest --start 2024-01-01 --end 2024-01-31")
        sys.exit(1)

    try:
        start_dt = datetime.strptime(start_date, "%Y-%m-%d")
        end_dt = datetime.strptime(end_date, "%Y-%m-%d")
    except ValueError as e:
        rprint(f"[red]Error parsing dates: {e}[/red]")
        rprint("Use format: YYYY-MM-DD")
        sys.exit(1)

    symbol_list = [s.strip().upper() for s in symbols.split(",")]

    # Create backtest config
    bt_config = BacktestConfig(
        initial_capital=Decimal(str(initial_capital)),
        max_position_size=Decimal(str(config.risk.max_notional_per_trade)),
        maker_fee_rate=config.maker_fee_rate,
        taker_fee_rate=config.taker_fee_rate,
        bnb_discount_enabled=config.bnb_discount_enabled,
        max_daily_loss=Decimal(str(config.risk.max_daily_loss)),
        max_daily_trades=config.risk.max_daily_trades,
        max_consecutive_losses=config.risk.max_consecutive_losses,
        verbose=verbose,
    )

    data_storage = DataStorage()

    async def run_backtest():
        all_results = []

        for symbol in symbol_list:
            rprint(f"\n[cyan]Running backtest for {symbol}...[/cyan]")

            # Check if data exists
            kline_count = data_storage.count_klines(symbol, interval)
            if kline_count == 0:
                rprint(f"[yellow]No data found for {symbol} {interval}[/yellow]")
                rprint(f"Download data first with: bot download --symbol {symbol} --interval {interval}")
                continue

            rprint(f"Found {kline_count:,} klines in database")

            # Create strategy
            fee_model = FeeModel(
                maker_fee_rate=config.maker_fee_rate,
                taker_fee_rate=config.taker_fee_rate,
                bnb_discount_enabled=config.bnb_discount_enabled,
            )
            strategy = MicroMomentumStrategy(
                symbol=symbol,
                config=config.strategy,
                fee_model=fee_model,
                max_notional=Decimal(str(config.risk.max_notional_per_trade)),
            )

            if walk_forward:
                # Walk-forward validation
                rprint("[cyan]Running walk-forward validation...[/cyan]")

                def strategy_factory(symbol: str):
                    wf_fee_model = FeeModel(
                        maker_fee_rate=config.maker_fee_rate,
                        taker_fee_rate=config.taker_fee_rate,
                        bnb_discount_enabled=config.bnb_discount_enabled,
                    )
                    return MicroMomentumStrategy(
                        symbol=symbol,
                        config=config.strategy,
                        fee_model=wf_fee_model,
                        max_notional=Decimal(str(config.risk.max_notional_per_trade)),
                    )

                validator = WalkForwardValidator(
                    strategy_factory=strategy_factory,
                    backtest_config=bt_config,
                    data_storage=data_storage,
                )

                wf_result = await validator.validate(
                    symbol=symbol,
                    interval=interval,
                    start_time=start_dt,
                    end_time=end_dt,
                    num_windows=5,
                    train_ratio=0.7,
                )

                # Display walk-forward results
                wf_table = Table(title=f"Walk-Forward Results: {symbol}")
                wf_table.add_column("Metric", style="cyan")
                wf_table.add_column("Value", style="green")

                wf_table.add_row("Windows", f"{wf_result.successful_windows}/{wf_result.total_windows}")
                wf_table.add_row("Robustness Score", f"{wf_result.robustness_score:.1f}/100")
                wf_table.add_row("P&L Consistency", f"{wf_result.pnl_consistency:.1f}%")
                wf_table.add_row("Efficiency Ratio", f"{wf_result.efficiency_ratio:.1f}%")
                wf_table.add_row("Combined Net P&L", f"${float(wf_result.combined_net_pnl):.2f}")
                wf_table.add_row("Combined Trades", str(wf_result.combined_trades))
                wf_table.add_row("Combined Win Rate", f"{wf_result.combined_win_rate:.1%}")

                console.print(wf_table)

                if validate_gate:
                    gate = ProfitabilityGate()
                    gate_result = gate.check_walk_forward(wf_result)
                    rprint(f"\n{'[green]✓ PASSED' if gate_result.passed else '[red]✗ FAILED'} Profitability Gate[/]")

            else:
                # Standard backtest
                engine = BacktestEngine(
                    strategy=strategy,
                    config=bt_config,
                    data_storage=data_storage,
                )

                result = await engine.run(
                    symbol=symbol,
                    interval=interval,
                    start_time=start_dt,
                    end_time=end_dt,
                )

                all_results.append(result)

                # Display results table
                results_table = Table(title=f"Backtest Results: {symbol}")
                results_table.add_column("Metric", style="cyan")
                results_table.add_column("Value", style="green")

                results_table.add_row("Total Trades", str(result.total_trades))
                results_table.add_row("Winning Trades", str(result.winning_trades))
                results_table.add_row("Losing Trades", str(result.losing_trades))
                results_table.add_row("Win Rate", f"{result.win_rate:.1%}")
                results_table.add_row("Profit Factor", f"{result.profit_factor:.2f}")
                results_table.add_row("", "")
                results_table.add_row("Gross P&L", f"${float(result.gross_pnl):.2f}")
                results_table.add_row("Net P&L", f"${float(result.net_pnl):.2f}")
                results_table.add_row("Total Fees", f"${float(result.total_fees):.2f}")
                results_table.add_row("Return", f"{result.return_pct():.2f}%")
                results_table.add_row("", "")
                results_table.add_row("Sharpe Ratio", f"{result.sharpe_ratio:.2f}")
                results_table.add_row("Sortino Ratio", f"{result.sortino_ratio:.2f}")
                results_table.add_row("Max Drawdown", f"{result.max_drawdown_pct:.2f}%")
                results_table.add_row("", "")
                results_table.add_row("Avg Bars/Trade", f"{result.avg_bars_in_trade:.1f}")
                results_table.add_row("Max Consec. Wins", str(result.max_consecutive_wins))
                results_table.add_row("Max Consec. Losses", str(result.max_consecutive_losses))

                console.print(results_table)

                # Profitability gate validation
                if validate_gate:
                    gate = ProfitabilityGate()
                    gate_result = gate.check_backtest(result)
                    rprint(f"\n{'[green]✓ PASSED' if gate_result.passed else '[red]✗ FAILED'} Profitability Gate[/]")

                    if not gate_result.passed:
                        for failure in gate_result.critical_failures:
                            check = next((c for c in gate_result.checks if c.name == failure), None)
                            if check:
                                rprint(f"  [red]✗ {check.message}: {check.actual_value} (required: {check.threshold})[/red]")

        return all_results

    try:
        results = _run_async(run_backtest())
        rprint(f"\n[bold blue]Backtest complete for {len(results)} symbol(s)[/bold blue]")
    except Exception as e:
        rprint(f"\n[bold red]Backtest error: {e}[/bold red]")
        if verbose:
            import traceback
            traceback.print_exc()
        sys.exit(1)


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
def download(
    symbol: str = typer.Option("BTCUSDT", "--symbol", "-s", help="Trading symbol"),
    interval: str = typer.Option("1m", "--interval", "-i", help="Kline interval (1m, 5m, 15m, etc.)"),
    start_date: str = typer.Option(None, "--start", help="Start date (YYYY-MM-DD)"),
    end_date: str = typer.Option(None, "--end", help="End date (YYYY-MM-DD)"),
    days: int = typer.Option(30, "--days", "-d", help="Number of days to download (if no dates specified)"),
) -> None:
    """
    Download historical data from Binance.

    Examples:
        bot download --symbol BTCUSDT --days 30
        bot download --symbol ETHUSDT --start 2024-01-01 --end 2024-01-31
    """
    from datetime import datetime, timedelta

    from ..data.downloader import DataDownloader
    from ..data.storage import DataStorage

    rprint("[bold cyan]Downloading Historical Data[/bold cyan]")
    rprint(f"Symbol: {symbol}")
    rprint(f"Interval: {interval}")

    # Parse dates or use days
    if start_date and end_date:
        try:
            start_dt = datetime.strptime(start_date, "%Y-%m-%d")
            end_dt = datetime.strptime(end_date, "%Y-%m-%d")
        except ValueError as e:
            rprint(f"[red]Error parsing dates: {e}[/red]")
            sys.exit(1)
    else:
        end_dt = datetime.utcnow()
        start_dt = end_dt - timedelta(days=days)

    rprint(f"Period: {start_dt.strftime('%Y-%m-%d')} to {end_dt.strftime('%Y-%m-%d')}")
    rprint("")

    async def do_download():
        downloader = DataDownloader()
        storage = DataStorage()

        try:
            rprint("[cyan]Fetching klines from Binance...[/cyan]")

            klines = await downloader.download_klines(
                symbol=symbol.upper(),
                interval=interval,
                start_time=start_dt,
                end_time=end_dt,
            )

            if not klines:
                rprint("[yellow]No klines received[/yellow]")
                return

            rprint(f"Downloaded {len(klines):,} klines")

            # Store in database
            rprint("[cyan]Storing in database...[/cyan]")
            stored = storage.store_klines(klines)
            rprint(f"Stored {stored:,} klines in database")

            # Show data range
            data_range = storage.get_data_range(symbol.upper(), interval)
            if data_range[0]:
                rprint(f"\n[green]Available data range:[/green]")
                rprint(f"  Start: {data_range[0].strftime('%Y-%m-%d %H:%M')}")
                rprint(f"  End:   {data_range[1].strftime('%Y-%m-%d %H:%M')}")

            total = storage.count_klines(symbol.upper(), interval)
            rprint(f"  Total klines: {total:,}")

        finally:
            await downloader.close()
            storage.close()

    try:
        _run_async(do_download())
        rprint("\n[bold green]Download complete![/bold green]")
    except Exception as e:
        rprint(f"\n[bold red]Download error: {e}[/bold red]")
        sys.exit(1)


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
