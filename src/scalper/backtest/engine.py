"""Backtest engine for historical strategy simulation."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Callable, Optional
from uuid import uuid4

from loguru import logger

from ..accounting.fee_model import FeeModel
from ..accounting.pnl_tracker import PnLTracker
from ..data.storage import DataStorage
from ..domain.entities import Fill, OrderIntent, OrderSide, Position, RiskState, Trade
from ..domain.events import EventType, MarketEvent
from ..ops.config import RiskConfig, StrategyConfig
from ..risk.circuit_breaker import CircuitBreaker
from ..risk.kill_switch import KillSwitch
from ..risk.pre_trade_checks import PreTradeChecker
from ..strategy.base import BaseStrategy
from .slippage import FillSimulator, SlippageConfig


@dataclass
class BacktestConfig:
    """Configuration for backtest execution."""

    # Capital
    initial_capital: Decimal = Decimal("10000")
    max_position_size: Decimal = Decimal("200")

    # Simulation settings
    slippage_config: Optional[SlippageConfig] = None
    enable_latency_sim: bool = False

    # Fee configuration
    maker_fee_rate: Decimal = Decimal("0.001")
    taker_fee_rate: Decimal = Decimal("0.001")
    bnb_discount_enabled: bool = False

    # Risk limits
    max_daily_loss: Decimal = Decimal("500")
    max_daily_trades: int = 100
    max_consecutive_losses: int = 5

    # Execution
    fill_delay_bars: int = 0  # Delay fills by N bars (for lookahead prevention)

    # Output
    verbose: bool = False
    progress_interval: int = 1000  # Log progress every N bars


@dataclass
class BacktestResult:
    """Results from a backtest run."""

    # Run info
    run_id: str
    symbol: str
    interval: str
    start_time: datetime
    end_time: datetime
    duration: timedelta

    # Capital
    initial_capital: Decimal
    final_capital: Decimal
    peak_capital: Decimal
    min_capital: Decimal

    # Trade statistics
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    breakeven_trades: int = 0

    # P&L
    gross_pnl: Decimal = Decimal("0")
    net_pnl: Decimal = Decimal("0")
    total_fees: Decimal = Decimal("0")
    total_slippage: Decimal = Decimal("0")

    # Metrics
    win_rate: float = 0.0
    profit_factor: float = 0.0
    avg_win: Decimal = Decimal("0")
    avg_loss: Decimal = Decimal("0")
    largest_win: Decimal = Decimal("0")
    largest_loss: Decimal = Decimal("0")
    max_consecutive_wins: int = 0
    max_consecutive_losses: int = 0

    # Risk metrics
    max_drawdown: Decimal = Decimal("0")
    max_drawdown_pct: float = 0.0
    sharpe_ratio: float = 0.0
    sortino_ratio: float = 0.0
    calmar_ratio: float = 0.0

    # Execution metrics
    avg_bars_in_trade: float = 0.0
    total_bars: int = 0

    # Trade log
    trades: list = field(default_factory=list)
    equity_curve: list = field(default_factory=list)

    def return_pct(self) -> float:
        """Calculate return percentage."""
        if self.initial_capital == 0:
            return 0.0
        return float((self.final_capital - self.initial_capital) / self.initial_capital * 100)

    def annualized_return(self) -> float:
        """Calculate annualized return."""
        if self.duration.days == 0:
            return 0.0
        years = self.duration.days / 365.0
        total_return = float(self.final_capital / self.initial_capital)
        return (total_return ** (1 / years) - 1) * 100


class BacktestEngine:
    """
    Historical backtest engine for strategy validation.

    Features:
    - Kline-based replay simulation
    - Realistic slippage and fee modeling
    - Position and P&L tracking
    - Risk management integration
    - Comprehensive performance metrics
    """

    def __init__(
        self,
        strategy: BaseStrategy,
        config: BacktestConfig,
        data_storage: Optional[DataStorage] = None,
    ) -> None:
        """
        Initialize backtest engine.

        Args:
            strategy: Trading strategy to test
            config: Backtest configuration
            data_storage: Data storage for loading klines
        """
        self.strategy = strategy
        self.config = config
        self.data_storage = data_storage or DataStorage()
        self.run_id = uuid4().hex[:8]

        # Initialize components
        self.fee_model = FeeModel(
            maker_fee_rate=config.maker_fee_rate,
            taker_fee_rate=config.taker_fee_rate,
            bnb_discount_enabled=config.bnb_discount_enabled,
        )
        self.pnl_tracker = PnLTracker(fee_model=self.fee_model)
        self.fill_simulator = FillSimulator(
            slippage_config=config.slippage_config,
            enable_latency=config.enable_latency_sim,
        )

        # Risk management
        risk_config = RiskConfig(
            max_daily_loss=float(config.max_daily_loss),
            max_daily_trades=config.max_daily_trades,
            max_consecutive_losses=config.max_consecutive_losses,
        )
        self.pre_trade_checker = PreTradeChecker(
            risk_config=risk_config,
            fee_model=self.fee_model,
        )
        self.kill_switch = KillSwitch(risk_config=risk_config)
        self.circuit_breaker = CircuitBreaker(risk_config=risk_config)

        # State
        self.capital = config.initial_capital
        self.peak_capital = config.initial_capital
        self.min_capital = config.initial_capital
        self.position: Optional[Position] = None
        self.risk_state = RiskState(run_id=self.run_id)

        # Trade tracking
        self.trades: list[Trade] = []
        self.equity_curve: list[dict] = []
        self.pending_orders: list[dict] = []

        # Statistics
        self.bar_count = 0
        self.bars_in_current_trade = 0

        logger.info(
            "Initialized BacktestEngine",
            strategy=strategy.name,
            initial_capital=float(config.initial_capital),
        )

    async def run(
        self,
        symbol: str,
        interval: str,
        start_time: datetime,
        end_time: datetime,
        klines: Optional[list[dict]] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> BacktestResult:
        """
        Run backtest on historical data.

        Args:
            symbol: Trading symbol
            interval: Kline interval
            start_time: Backtest start time
            end_time: Backtest end time
            klines: Optional pre-loaded klines (loads from storage if None)
            progress_callback: Optional callback for progress updates

        Returns:
            BacktestResult with performance metrics
        """
        logger.info(
            "Starting backtest",
            symbol=symbol,
            interval=interval,
            start=start_time.isoformat(),
            end=end_time.isoformat(),
        )

        # Load data
        if klines is None:
            klines = self.data_storage.load_klines(
                symbol=symbol,
                interval=interval,
                start_time=start_time,
                end_time=end_time,
            )

        if not klines:
            raise ValueError(f"No klines found for {symbol} {interval}")

        logger.info(f"Loaded {len(klines)} klines for backtest")

        # Initialize equity curve
        self.equity_curve = [
            {
                "time": start_time,
                "equity": float(self.capital),
                "position_value": 0.0,
            }
        ]

        # Process each kline
        total_bars = len(klines)
        for i, kline in enumerate(klines):
            await self._process_kline(kline, i)

            # Progress callback
            if progress_callback and i % 100 == 0:
                progress_callback(i, total_bars)

            # Verbose logging
            if self.config.verbose and i % self.config.progress_interval == 0:
                logger.info(
                    f"Backtest progress: {i}/{total_bars} bars",
                    equity=float(self.capital),
                    trades=len(self.trades),
                )

        # Close any remaining position
        if self.position and self.position.is_open:
            last_kline = klines[-1]
            await self._force_close_position(last_kline)

        # Calculate final result
        result = self._calculate_result(
            symbol=symbol,
            interval=interval,
            start_time=klines[0]["open_time"],
            end_time=klines[-1]["close_time"],
        )

        logger.info(
            "Backtest complete",
            total_trades=result.total_trades,
            net_pnl=float(result.net_pnl),
            return_pct=result.return_pct(),
            win_rate=result.win_rate,
        )

        return result

    async def _process_kline(self, kline: dict, bar_index: int) -> None:
        """Process a single kline bar."""
        self.bar_count = bar_index

        # Update position if exists
        if self.position and self.position.is_open:
            self.bars_in_current_trade += 1
            self._update_position_price(kline["close"])

        # Create market event from kline
        event = self._create_market_event(kline)

        # Update strategy with kline data
        self.strategy.update_order_book(
            best_bid=kline["close"] * Decimal("0.9999"),  # Simulate spread
            best_ask=kline["close"] * Decimal("1.0001"),
            bid_volume=kline["volume"] / 2,
            ask_volume=kline["volume"] / 2,
        )

        # Get signal from strategy
        if self.risk_state.is_trading_allowed:
            intent = await self.strategy.on_market_event(event)
            if intent:
                await self._process_intent(intent, kline)

        # Record equity
        self._record_equity(kline)

    def _create_market_event(self, kline: dict) -> MarketEvent:
        """Create market event from kline."""
        close_price = kline["close"]
        # Simulate realistic spread based on price
        spread = close_price * Decimal("0.0002")  # 2 bps spread

        return MarketEvent(
            event_type=EventType.MARKET_TICK,
            symbol=kline["symbol"],
            bid_price=close_price - spread / 2,
            ask_price=close_price + spread / 2,
            bid_quantity=kline["volume"] / 2,
            ask_quantity=kline["volume"] / 2,
            event_time=kline["open_time"],
        )

    async def _process_intent(self, intent: OrderIntent, kline: dict) -> None:
        """Process order intent."""
        is_exit = intent.metadata.get("is_exit", False)

        # Skip risk checks for exits
        if not is_exit:
            open_positions = [self.position] if self.position and self.position.is_open else []

            result = await self.pre_trade_checker.check_order_intent(
                intent=intent,
                risk_state=self.risk_state,
                open_positions=open_positions,
                current_spread_bps=2.0,  # Assumed spread
                current_price=kline["close"],
            )

            if not result.passed:
                if self.config.verbose:
                    logger.debug(f"Order rejected: {result.reason}")
                return

        # Simulate fill
        await self._execute_order(intent, kline)

    async def _execute_order(self, intent: OrderIntent, kline: dict) -> None:
        """Execute order with simulated fill."""
        # Calculate fill with slippage
        fill_result = self.fill_simulator.simulate_fill(
            side=intent.side.value,
            quantity=intent.quantity,
            reference_price=kline["close"],
            spread_bps=2.0,
            fee_rate=self.config.taker_fee_rate,
            avg_volume=kline.get("volume"),
            volatility=1.0,
        )

        fill_price = fill_result["fill_price"]
        fee = fill_result["fee"]
        slippage_cost = fill_result["slippage_cost"]

        # Create fill
        fill = Fill(
            symbol=intent.symbol,
            side=intent.side,
            price=fill_price,
            quantity=intent.quantity,
            quote_quantity=intent.quantity * fill_price,
            fee_amount=fee,
            fee_asset="USDT" if intent.side == OrderSide.SELL else intent.symbol.replace("USDT", ""),
            timestamp=kline["open_time"],
            order_id=f"BT-{self.run_id}-{self.bar_count}",
            trade_id=f"BT-{self.run_id}-{self.bar_count}",
        )

        # Update position
        is_exit = intent.metadata.get("is_exit", False)

        if is_exit and self.position:
            # Close position
            await self._close_position(fill, kline, slippage_cost)
        else:
            # Open position
            await self._open_position(fill, intent, kline, slippage_cost)

    async def _open_position(
        self,
        fill: Fill,
        intent: OrderIntent,
        kline: dict,
        slippage_cost: Decimal,
    ) -> None:
        """Open a new position."""
        # Deduct capital
        cost = fill.quantity * fill.price
        self.capital -= cost

        # Create position
        self.position = Position(
            symbol=fill.symbol,
            side=fill.side,
            quantity=fill.quantity,
            entry_price=fill.price,
            current_price=fill.price,
            opened_at=kline["open_time"],
            strategy_name=intent.metadata.get("strategy", "unknown"),
            total_fees_paid=fill.fee_amount,
        )

        self.bars_in_current_trade = 0

        if self.config.verbose:
            logger.debug(
                f"Opened position: {fill.side.value} {float(fill.quantity)} @ {float(fill.price)}"
            )

        # Notify strategy
        await self.strategy.on_fill(fill, self.position)

    async def _close_position(
        self,
        fill: Fill,
        kline: dict,
        slippage_cost: Decimal,
    ) -> None:
        """Close existing position."""
        if not self.position:
            return

        # Calculate P&L
        exit_value = fill.quantity * fill.price
        entry_value = self.position.quantity * self.position.entry_price

        if self.position.side == OrderSide.BUY:
            gross_pnl = exit_value - entry_value
        else:
            gross_pnl = entry_value - exit_value

        total_fees = self.position.total_fees_paid + fill.fee_amount
        net_pnl = gross_pnl - total_fees

        # Add exit value to capital
        self.capital += exit_value

        # Update position
        self.position.closed_at = kline["open_time"]
        self.position.total_fees_paid += fill.fee_amount
        self.position.realized_pnl = net_pnl
        self.position.quantity = Decimal("0")  # Mark as closed

        # Create trade record
        trade = Trade(
            trade_id=f"BT-{self.run_id}-{len(self.trades)}",
            symbol=fill.symbol,
            side=self.position.side,
            quantity=fill.quantity,
            entry_price=self.position.entry_price,
            exit_price=fill.price,
            entry_time=self.position.opened_at,
            exit_time=kline["open_time"],
            gross_pnl=gross_pnl,
            net_pnl=net_pnl,
            fees_paid=total_fees,
            strategy_name=self.position.strategy_name,
            metadata={
                "slippage_cost": float(slippage_cost),
                "bars_held": self.bars_in_current_trade,
            },
        )
        self.trades.append(trade)

        # Update risk state
        self.risk_state = self.kill_switch.update_with_trade(self.risk_state, trade)

        # Track peak/min capital
        self.peak_capital = max(self.peak_capital, self.capital)
        self.min_capital = min(self.min_capital, self.capital)

        if self.config.verbose:
            logger.debug(
                f"Closed position: {float(net_pnl):+.2f} P&L ({self.bars_in_current_trade} bars)"
            )

        # Notify strategy
        await self.strategy.on_fill(fill, None)
        self.position = None

    async def _force_close_position(self, kline: dict) -> None:
        """Force close position at end of backtest."""
        if not self.position or not self.position.is_open:
            return

        # Create exit intent
        exit_side = OrderSide.SELL if self.position.side == OrderSide.BUY else OrderSide.BUY
        intent = OrderIntent(
            symbol=self.position.symbol,
            side=exit_side,
            quantity=self.position.quantity,
            expected_edge_bps=0.0,
            metadata={"is_exit": True, "reason": "backtest_end"},
        )

        await self._process_intent(intent, kline)

    def _update_position_price(self, current_price: Decimal) -> None:
        """Update position with current price."""
        if self.position and self.position.is_open:
            self.position.current_price = current_price

            # Calculate unrealized P&L
            if self.position.side == OrderSide.BUY:
                self.position.unrealized_pnl = (
                    (current_price - self.position.entry_price) * self.position.quantity
                )
            else:
                self.position.unrealized_pnl = (
                    (self.position.entry_price - current_price) * self.position.quantity
                )

    def _record_equity(self, kline: dict) -> None:
        """Record equity at current bar."""
        position_value = Decimal("0")
        if self.position and self.position.is_open:
            position_value = self.position.quantity * kline["close"]

        total_equity = self.capital + position_value

        self.equity_curve.append({
            "time": kline["open_time"],
            "equity": float(total_equity),
            "position_value": float(position_value),
            "capital": float(self.capital),
        })

    def _calculate_result(
        self,
        symbol: str,
        interval: str,
        start_time: datetime,
        end_time: datetime,
    ) -> BacktestResult:
        """Calculate comprehensive backtest result."""
        # Trade statistics
        winning = [t for t in self.trades if t.net_pnl > 0]
        losing = [t for t in self.trades if t.net_pnl < 0]
        breakeven = [t for t in self.trades if t.net_pnl == 0]

        gross_pnl = sum(t.gross_pnl for t in self.trades)
        net_pnl = sum(t.net_pnl for t in self.trades)
        total_fees = sum(t.fees_paid for t in self.trades)
        total_slippage = sum(t.metadata.get("slippage_cost", 0.0) for t in self.trades)

        # Win rate
        win_rate = len(winning) / len(self.trades) if self.trades else 0.0

        # Average win/loss
        avg_win = sum(t.net_pnl for t in winning) / len(winning) if winning else Decimal("0")
        avg_loss = abs(sum(t.net_pnl for t in losing) / len(losing)) if losing else Decimal("0")

        # Largest win/loss
        largest_win = max((t.net_pnl for t in winning), default=Decimal("0"))
        largest_loss = abs(min((t.net_pnl for t in losing), default=Decimal("0")))

        # Profit factor
        gross_profit = sum(t.net_pnl for t in winning)
        gross_loss = abs(sum(t.net_pnl for t in losing))
        profit_factor = float(gross_profit / gross_loss) if gross_loss > 0 else 0.0

        # Consecutive wins/losses
        max_consec_wins, max_consec_losses = self._calculate_consecutive_streaks()

        # Max drawdown
        max_dd, max_dd_pct = self._calculate_max_drawdown()

        # Risk-adjusted returns
        sharpe = self._calculate_sharpe_ratio()
        sortino = self._calculate_sortino_ratio()
        calmar = self._calculate_calmar_ratio(max_dd_pct)

        # Average bars in trade
        avg_bars = sum(t.metadata.get("bars_held", 0) for t in self.trades) / len(self.trades) if self.trades else 0.0

        return BacktestResult(
            run_id=self.run_id,
            symbol=symbol,
            interval=interval,
            start_time=start_time,
            end_time=end_time,
            duration=end_time - start_time,
            initial_capital=self.config.initial_capital,
            final_capital=self.capital,
            peak_capital=self.peak_capital,
            min_capital=self.min_capital,
            total_trades=len(self.trades),
            winning_trades=len(winning),
            losing_trades=len(losing),
            breakeven_trades=len(breakeven),
            gross_pnl=gross_pnl,
            net_pnl=net_pnl,
            total_fees=total_fees,
            total_slippage=total_slippage,
            win_rate=win_rate,
            profit_factor=profit_factor,
            avg_win=avg_win,
            avg_loss=avg_loss,
            largest_win=largest_win,
            largest_loss=largest_loss,
            max_consecutive_wins=max_consec_wins,
            max_consecutive_losses=max_consec_losses,
            max_drawdown=max_dd,
            max_drawdown_pct=max_dd_pct,
            sharpe_ratio=sharpe,
            sortino_ratio=sortino,
            calmar_ratio=calmar,
            avg_bars_in_trade=avg_bars,
            total_bars=self.bar_count,
            trades=[self._trade_to_dict(t) for t in self.trades],
            equity_curve=self.equity_curve,
        )

    def _calculate_consecutive_streaks(self) -> tuple[int, int]:
        """Calculate maximum consecutive wins and losses."""
        max_wins = 0
        max_losses = 0
        current_wins = 0
        current_losses = 0

        for trade in self.trades:
            if trade.net_pnl > 0:
                current_wins += 1
                current_losses = 0
                max_wins = max(max_wins, current_wins)
            elif trade.net_pnl < 0:
                current_losses += 1
                current_wins = 0
                max_losses = max(max_losses, current_losses)
            else:
                current_wins = 0
                current_losses = 0

        return max_wins, max_losses

    def _calculate_max_drawdown(self) -> tuple[Decimal, float]:
        """Calculate maximum drawdown."""
        if not self.equity_curve:
            return Decimal("0"), 0.0

        peak = self.equity_curve[0]["equity"]
        max_dd = 0.0
        max_dd_pct = 0.0

        for point in self.equity_curve:
            equity = point["equity"]
            peak = max(peak, equity)

            if peak > 0:
                dd = peak - equity
                dd_pct = dd / peak * 100

                if dd > max_dd:
                    max_dd = dd
                    max_dd_pct = dd_pct

        return Decimal(str(max_dd)), max_dd_pct

    def _calculate_sharpe_ratio(self) -> float:
        """Calculate Sharpe ratio (assuming 0 risk-free rate)."""
        if len(self.trades) < 2:
            return 0.0

        returns = [float(t.net_pnl / self.config.initial_capital) for t in self.trades]
        avg_return = sum(returns) / len(returns)

        if len(returns) < 2:
            return 0.0

        variance = sum((r - avg_return) ** 2 for r in returns) / (len(returns) - 1)
        std_dev = variance ** 0.5

        if std_dev == 0:
            return 0.0

        # Annualize (assuming ~252 trading days)
        return avg_return / std_dev * (252 ** 0.5)

    def _calculate_sortino_ratio(self) -> float:
        """Calculate Sortino ratio (downside deviation only)."""
        if len(self.trades) < 2:
            return 0.0

        returns = [float(t.net_pnl / self.config.initial_capital) for t in self.trades]
        avg_return = sum(returns) / len(returns)

        # Only negative returns for downside deviation
        negative_returns = [r for r in returns if r < 0]
        if not negative_returns:
            return float("inf") if avg_return > 0 else 0.0

        downside_variance = sum(r ** 2 for r in negative_returns) / len(negative_returns)
        downside_std = downside_variance ** 0.5

        if downside_std == 0:
            return 0.0

        return avg_return / downside_std * (252 ** 0.5)

    def _calculate_calmar_ratio(self, max_dd_pct: float) -> float:
        """Calculate Calmar ratio (return / max drawdown)."""
        if max_dd_pct == 0:
            return 0.0

        total_return = float(
            (self.capital - self.config.initial_capital) / self.config.initial_capital * 100
        )
        return total_return / max_dd_pct

    def _trade_to_dict(self, trade: Trade) -> dict:
        """Convert trade to dictionary for output."""
        return {
            "trade_id": trade.trade_id,
            "symbol": trade.symbol,
            "side": trade.side.value,
            "quantity": float(trade.quantity),
            "entry_price": float(trade.entry_price),
            "exit_price": float(trade.exit_price),
            "entry_time": trade.entry_time.isoformat() if trade.entry_time else None,
            "exit_time": trade.exit_time.isoformat() if trade.exit_time else None,
            "gross_pnl": float(trade.gross_pnl),
            "net_pnl": float(trade.net_pnl),
            "fees": float(trade.fees_paid),
            "bars_held": trade.metadata.get("bars_held", 0),
        }
