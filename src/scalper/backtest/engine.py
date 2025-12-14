"""Backtest engine - historical simulation."""

import asyncio
from datetime import datetime
from decimal import Decimal
from typing import Optional

import pandas as pd
from loguru import logger

from ..accounting.fee_model import FeeModel
from ..accounting.pnl_tracker import PnLTracker
from ..data.replay import DataReplay
from ..domain.entities import Fill, Order, OrderIntent, OrderSide, OrderStatus, OrderType
from ..execution.position_manager import PositionManager
from ..ops.config import Config
from ..ops.metrics import MetricsCollector
from ..risk.circuit_breaker import CircuitBreaker
from ..risk.kill_switch import KillSwitch
from ..risk.pre_trade_checks import PreTradeChecker
from ..strategy.base import BaseStrategy
from .performance import PerformanceMetrics, PerformanceReporter
from .slippage import SlippageSimulator


class BacktestEngine:
    """
    Backtest engine - simulate strategy on historical data.

    Provides:
    - Realistic fill simulation with fees and slippage
    - Full risk management integration
    - Performance metrics calculation
    - Trade blotter export
    """

    def __init__(
        self,
        strategy: BaseStrategy,
        config: Config,
    ) -> None:
        """
        Initialize backtest engine.

        Args:
            strategy: Strategy to backtest
            config: Application configuration
        """
        self.strategy = strategy
        self.config = config
        self.run_id = config.run_id

        # Components
        self.metrics = MetricsCollector()
        self.fee_model = FeeModel(
            maker_fee_rate=config.maker_fee_rate,
            taker_fee_rate=config.taker_fee_rate,
            bnb_discount_enabled=config.bnb_discount_enabled,
            bnb_discount_rate=config.bnb_discount_rate,
        )
        self.pnl_tracker = PnLTracker(fee_model=self.fee_model, run_id=self.run_id)
        self.position_manager = PositionManager(
            run_id=self.run_id,
            strategy_name=strategy.strategy_name,
            metrics=self.metrics,
        )
        self.kill_switch = KillSwitch(
            max_daily_loss=float(config.risk.max_daily_loss),
            max_daily_trades=config.risk.max_daily_trades,
            max_consecutive_losses=config.risk.max_consecutive_losses,
            metrics=self.metrics,
        )
        self.circuit_breaker = CircuitBreaker(
            api_error_threshold=config.risk.circuit_breaker_api_errors,
            window_seconds=config.risk.circuit_breaker_window_seconds,
            slippage_violation_threshold=config.risk.circuit_breaker_slippage_violations,
            metrics=self.metrics,
        )
        self.risk_checker = PreTradeChecker(
            config=config,
            position_manager=self.position_manager,
            kill_switch=self.kill_switch,
            circuit_breaker=self.circuit_breaker,
        )

        self.slippage_simulator = SlippageSimulator(config=config)
        self.performance_reporter = PerformanceReporter(
            initial_capital=config.backtest.initial_capital
        )

        # Simulated state
        self.balances = {
            "USDT": config.backtest.initial_capital,
            "BTC": Decimal("0"),
            "ETH": Decimal("0"),
        }

        # Current market prices
        self.current_prices: dict[str, dict[str, Decimal]] = {}

        # Order counter
        self.order_counter = 0

    async def run(
        self,
        data: dict[str, pd.DataFrame],
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ) -> PerformanceMetrics:
        """
        Run backtest on historical data.

        Args:
            data: Dict mapping symbol to DataFrame
            start_date: Optional start date filter
            end_date: Optional end date filter

        Returns:
            PerformanceMetrics
        """
        logger.info(f"Starting backtest (run_id={self.run_id})")
        logger.info(f"Initial capital: ${self.config.backtest.initial_capital}")

        # Filter data by date range
        filtered_data = self._filter_data(data, start_date, end_date)

        # Create data replay
        replay = DataReplay(run_id=self.run_id)

        # Process events
        event_count = 0
        for event in replay.replay_multiple_symbols(filtered_data):
            event_count += 1

            # Update current prices
            symbol = event.symbol
            if symbol not in self.current_prices:
                self.current_prices[symbol] = {}

            self.current_prices[symbol] = {
                "bid": event.bid_price or Decimal("0"),
                "ask": event.ask_price or Decimal("0"),
                "mid": event.mid_price or Decimal("0"),
            }

            # Update position mark prices
            self.position_manager.update_mark_price(symbol, event.price)

            # Check kill switches
            if not self.kill_switch.is_trading_allowed():
                logger.warning(f"Kill switch triggered, stopping backtest")
                break

            # Check circuit breaker
            if self.circuit_breaker.is_tripped():
                logger.warning(f"Circuit breaker tripped, stopping backtest")
                break

            # Check exits for open positions
            await self._check_exits()

            # Process event through strategy
            intent = self.strategy.on_market_event(event)

            if intent:
                await self._execute_intent(intent, event)

            # Log progress
            if event_count % 1000 == 0:
                logger.debug(f"Processed {event_count} events")

        logger.info(f"Backtest complete: processed {event_count} events")

        # Calculate performance metrics
        trades = self.position_manager.get_trades()
        metrics = self.performance_reporter.calculate_metrics(trades)

        # Print report
        report = self.performance_reporter.generate_report(metrics)
        logger.info(f"\n{report}")

        return metrics

    async def _execute_intent(self, intent: OrderIntent, event) -> None:
        """Execute order intent in backtest."""
        symbol = intent.symbol
        prices = self.current_prices.get(symbol, {})
        bid = prices.get("bid", Decimal("0"))
        ask = prices.get("ask", Decimal("0"))
        mid = prices.get("mid", Decimal("0"))

        # Calculate quantity
        quantity = self._calculate_quantity(intent, mid)

        if quantity <= Decimal("0"):
            return

        # Run risk checks
        risk_result = self.risk_checker.check_order_intent(
            intent=intent,
            current_price=mid,
            quantity=quantity,
        )

        if not risk_result.passed:
            return

        # Create order
        self.order_counter += 1
        order = Order(
            client_order_id=f"backtest_{self.order_counter:06d}",
            exchange_order_id=f"backtest_exch_{self.order_counter:06d}",
            symbol=symbol,
            side=intent.side,
            order_type=intent.order_type,
            quantity=quantity,
            price=intent.price,
            status=OrderStatus.NEW,
            reason=intent.reason,
            strategy_name=self.strategy.strategy_name,
            run_id=self.run_id,
        )

        # Simulate fill
        fill_price = self.slippage_simulator.calculate_fill_price(
            order=order,
            bid=bid,
            ask=ask,
        )

        # Calculate fee
        fee_amount, fee_asset = self._calculate_fee(
            order=order,
            fill_quantity=quantity,
            fill_price=fill_price,
        )

        # Create fill
        fill = Fill(
            trade_id=f"backtest_{self.order_counter}",
            order_id=order.exchange_order_id,
            client_order_id=order.client_order_id,
            symbol=symbol,
            side=order.side,
            price=fill_price,
            quantity=quantity,
            quote_quantity=quantity * fill_price,
            fee_amount=fee_amount,
            fee_asset=fee_asset,
            commission=fee_amount,
            commission_asset=fee_asset,
            timestamp=event.event_time or datetime.utcnow(),
            is_buyer=(order.side == OrderSide.BUY),
            is_maker=False,
            run_id=self.run_id,
        )

        # Update balances
        self._update_balances(fill)

        # Process fill through position manager
        trade = self.position_manager.process_fill(fill)

        # Update kill switch
        if trade:
            self.kill_switch.record_trade(
                pnl=float(trade.net_pnl),
                is_win=trade.is_winner,
            )

        # Call strategy fill handler
        position = self.position_manager.get_position(symbol)
        self.strategy.on_fill(fill, position)

    async def _check_exits(self) -> None:
        """Check open positions for exit conditions."""
        for position in self.position_manager.get_all_positions():
            symbol = position.symbol
            current_price = self.current_prices.get(symbol, {}).get("mid", Decimal("0"))

            if current_price == Decimal("0"):
                continue

            # Check exit conditions
            should_exit, reason = self.strategy.should_exit(position, current_price)

            if should_exit:
                # Create exit intent
                exit_intent = OrderIntent(
                    symbol=symbol,
                    side=OrderSide.SELL if position.side == OrderSide.BUY else OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=position.quantity,
                    reason=reason,
                )

                # Execute exit
                # We need to create a fake event for the exit
                from ..domain.events import MarketEvent

                exit_event = MarketEvent(
                    symbol=symbol,
                    bid_price=self.current_prices[symbol]["bid"],
                    ask_price=self.current_prices[symbol]["ask"],
                    last_price=current_price,
                    run_id=self.run_id,
                )

                await self._execute_intent(exit_intent, exit_event)

    def _calculate_quantity(self, intent: OrderIntent, current_price: Decimal) -> Decimal:
        """Calculate order quantity based on available balance."""
        target_notional = self.config.risk.max_notional_per_trade
        quantity = Decimal(str(target_notional)) / current_price

        # Check balance
        if intent.side == OrderSide.BUY:
            available = self.balances.get("USDT", Decimal("0"))
            fee_rate = self.config.get_effective_fee_rate()
            max_quantity = available / (current_price * (Decimal("1") + fee_rate))
            quantity = min(quantity, max_quantity)
        else:
            base_asset = intent.symbol.replace("USDT", "")
            available = self.balances.get(base_asset, Decimal("0"))
            quantity = min(quantity, available)

        return quantity

    def _calculate_fee(
        self, order: Order, fill_quantity: Decimal, fill_price: Decimal
    ) -> tuple[Decimal, str]:
        """Calculate fee for backtest fill."""
        fee_rate = self.config.get_effective_fee_rate()

        if order.side == OrderSide.BUY:
            fee_amount = fill_quantity * fee_rate
            fee_asset = order.symbol.replace("USDT", "")
        else:
            quote_quantity = fill_quantity * fill_price
            fee_amount = quote_quantity * fee_rate
            fee_asset = "USDT"

        return fee_amount, fee_asset

    def _update_balances(self, fill: Fill) -> None:
        """Update simulated balances after fill."""
        base_asset = fill.symbol.replace("USDT", "")
        quote_asset = "USDT"

        if fill.side == OrderSide.BUY:
            # Bought base, spent quote
            self.balances[quote_asset] -= fill.quote_quantity
            base_received = fill.quantity - fill.fee_amount
            self.balances[base_asset] = self.balances.get(base_asset, Decimal("0")) + base_received
        else:
            # Sold base, received quote
            self.balances[base_asset] -= fill.quantity
            quote_received = fill.quote_quantity - fill.fee_amount
            self.balances[quote_asset] += quote_received

    def _filter_data(
        self,
        data: dict[str, pd.DataFrame],
        start_date: Optional[datetime],
        end_date: Optional[datetime],
    ) -> dict[str, pd.DataFrame]:
        """Filter data by date range."""
        filtered = {}

        for symbol, df in data.items():
            df_filtered = df.copy()

            if start_date:
                df_filtered = df_filtered[df_filtered.index >= start_date]
            if end_date:
                df_filtered = df_filtered[df_filtered.index <= end_date]

            filtered[symbol] = df_filtered

        return filtered
