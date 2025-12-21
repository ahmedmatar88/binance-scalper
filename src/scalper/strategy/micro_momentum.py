"""Micro-momentum scalping strategy.

This strategy looks for short-term momentum signals with volume confirmation.
It calculates expected edge based on momentum strength and market conditions,
only trading when the expected profit exceeds costs.
"""

import statistics
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from loguru import logger

from ..accounting.fee_model import FeeModel
from ..domain.entities import Fill, OrderIntent, OrderSide, Position
from ..domain.events import MarketEvent
from ..ops.config import StrategyConfig
from .base import BaseStrategy, Signal


class MicroMomentumStrategy(BaseStrategy):
    """
    Micro-momentum scalping strategy.

    Entry Logic:
    1. Price momentum exceeds threshold
    2. Volume spike confirms momentum
    3. EMA alignment (fast > slow for long, fast < slow for short)
    4. Spread is acceptable
    5. Expected edge > costs + buffer

    Exit Logic:
    1. Take profit at target (configurable bps)
    2. Stop loss at limit (configurable bps)
    3. Time-based exit if no movement
    4. Momentum reversal
    """

    def __init__(
        self,
        symbol: str,
        config: StrategyConfig,
        fee_model: FeeModel,
        max_notional: Decimal = Decimal("200"),
    ) -> None:
        """
        Initialize micro-momentum strategy.

        Args:
            symbol: Trading symbol
            config: Strategy configuration
            fee_model: Fee model for cost calculations
            max_notional: Maximum notional per trade
        """
        super().__init__(symbol, name="micro_momentum")

        self.config = config
        self.fee_model = fee_model
        self.max_notional = max_notional

        # Strategy parameters
        self.momentum_period = config.momentum_period
        self.momentum_threshold = config.momentum_threshold
        self.volume_spike_threshold = config.volume_spike_threshold
        self.ema_fast_period = config.ema_fast_period
        self.ema_slow_period = config.ema_slow_period
        self.signal_confidence_threshold = config.signal_confidence_threshold

        # Exit parameters (default values)
        self.take_profit_bps = 30.0
        self.stop_loss_bps = 50.0
        self.max_hold_seconds = 300  # 5 minutes

        # Position tracking
        self.current_position: Optional[Position] = None
        self.entry_time: Optional[datetime] = None
        self.last_signal_time: Optional[datetime] = None

        # Cooldown to prevent overtrading
        self.cooldown_seconds = 5.0
        self.last_trade_time: Optional[datetime] = None

        logger.info(
            "Initialized MicroMomentumStrategy",
            symbol=symbol,
            momentum_period=self.momentum_period,
            momentum_threshold=self.momentum_threshold,
        )

    async def on_market_event(self, event: MarketEvent) -> Optional[OrderIntent]:
        """
        Process market event and generate order intent if conditions met.

        Args:
            event: Market tick event

        Returns:
            OrderIntent if signal generated, None otherwise
        """
        if not self.is_active:
            return None

        # Filter for our symbol
        if event.symbol != self.symbol:
            return None

        # Update order book state
        if event.bid_price and event.ask_price:
            self.update_order_book(
                best_bid=event.bid_price,
                best_ask=event.ask_price,
                bid_volume=event.bid_quantity or Decimal("0"),
                ask_volume=event.ask_quantity or Decimal("0"),
            )

        # Get mid price
        mid_price = self.get_mid_price()
        if mid_price <= 0:
            return None

        # Update price history
        timestamp = event.event_time or datetime.utcnow()
        volume = float(event.bid_quantity or Decimal("0")) + float(event.ask_quantity or Decimal("0"))
        self.state.add_price(float(mid_price), volume, timestamp)

        # Need enough history for indicators
        if len(self.state.prices) < self.ema_slow_period:
            return None

        # Calculate indicators
        self._calculate_indicators()

        # Check if we have a position - if so, check exit
        if self.current_position and self.current_position.is_open:
            return await self._check_exit_conditions(mid_price, timestamp)

        # Check cooldown
        if self.last_trade_time:
            elapsed = (timestamp - self.last_trade_time).total_seconds()
            if elapsed < self.cooldown_seconds:
                return None

        # Generate entry signal
        signal = self._generate_signal(timestamp)
        if signal is None or not signal.is_valid:
            return None

        # Calculate expected edge
        edge_bps = self.calculate_expected_edge(signal, self.state.spread_bps)

        # Check if edge is sufficient
        min_edge = self.fee_model.calculate_minimum_edge_bps(
            notional=self.max_notional,
            spread_bps=self.state.spread_bps,
            safety_buffer_bps=5.0,
        )

        if edge_bps < min_edge:
            logger.debug(
                "Signal rejected: insufficient edge",
                edge_bps=edge_bps,
                min_edge=min_edge,
                symbol=self.symbol,
            )
            return None

        # Calculate quantity
        quantity = self.calculate_quantity(mid_price, self.max_notional)
        if quantity <= 0:
            return None

        # Create order intent
        intent = self.create_order_intent(
            side=signal.side,
            quantity=quantity,
            expected_edge_bps=edge_bps,
            reason=signal.reason,
        )

        self.last_signal_time = timestamp
        logger.info(
            "Generated order intent",
            symbol=self.symbol,
            side=signal.side.value,
            quantity=float(quantity),
            edge_bps=edge_bps,
            momentum=self.state.momentum,
            reason=signal.reason,
        )

        return intent

    async def on_fill(self, fill: Fill, position: Optional[Position]) -> Optional[OrderIntent]:
        """
        Process fill and update position tracking.

        Args:
            fill: Execution fill
            position: Current position after fill

        Returns:
            Exit OrderIntent if needed, None otherwise
        """
        self.current_position = position
        self.last_trade_time = fill.timestamp

        if position and position.is_open:
            # Entry fill
            self.entry_time = fill.timestamp
            logger.info(
                "Position opened",
                symbol=self.symbol,
                side=position.side.value,
                entry_price=float(position.entry_price),
                quantity=float(position.quantity),
            )
        else:
            # Exit fill
            self.entry_time = None
            logger.info(
                "Position closed",
                symbol=self.symbol,
                fill_price=float(fill.price),
            )

        return None

    def calculate_quantity(self, price: Decimal, available_capital: Decimal) -> Decimal:
        """
        Calculate order quantity based on price and capital.

        Args:
            price: Current market price
            available_capital: Available capital for trading

        Returns:
            Order quantity in base asset
        """
        if price <= 0:
            return Decimal("0")

        # Use min of available capital and max notional
        notional = min(available_capital, self.max_notional)

        # Calculate quantity
        quantity = notional / price

        # Round to reasonable precision (8 decimals for most pairs)
        quantity = quantity.quantize(Decimal("0.00000001"))

        return quantity

    def calculate_expected_edge(self, signal: Signal, spread_bps: float) -> float:
        """
        Calculate expected edge after costs.

        Args:
            signal: Trading signal
            spread_bps: Current spread in basis points

        Returns:
            Expected edge in basis points
        """
        # Expected move based on signal
        expected_move = signal.expected_move_bps * signal.strength

        # Costs
        roundtrip_fees = self.fee_model.calculate_roundtrip_cost_bps()
        slippage = self.fee_model.estimate_slippage(
            notional=self.max_notional,
            spread_bps=spread_bps,
        )

        # Edge = expected move - costs
        edge = expected_move - roundtrip_fees - slippage

        return edge

    def _calculate_indicators(self) -> None:
        """Calculate technical indicators from price history."""
        prices = self.state.prices
        volumes = self.state.volumes

        if len(prices) < self.ema_slow_period:
            return

        # Momentum (rate of change)
        if len(prices) >= self.momentum_period:
            recent_prices = prices[-self.momentum_period:]
            self.state.momentum = (recent_prices[-1] - recent_prices[0]) / recent_prices[0]

        # EMAs
        self.state.ema_fast = self._calculate_ema(prices, self.ema_fast_period)
        self.state.ema_slow = self._calculate_ema(prices, self.ema_slow_period)

        # Volume MA
        if len(volumes) >= 20:
            self.state.volume_ma = sum(volumes[-20:]) / 20

        # ATR approximation (using price range)
        if len(prices) >= 14:
            ranges = []
            for i in range(-14, 0):
                if i - 1 >= -len(prices):
                    high_low_range = abs(prices[i] - prices[i - 1])
                    ranges.append(high_low_range)
            if ranges:
                self.state.atr = sum(ranges) / len(ranges)

    def _calculate_ema(self, prices: list[float], period: int) -> float:
        """Calculate Exponential Moving Average."""
        if len(prices) < period:
            return 0.0

        multiplier = 2 / (period + 1)
        ema = sum(prices[:period]) / period  # SMA for initial value

        for price in prices[period:]:
            ema = (price - ema) * multiplier + ema

        return ema

    def _generate_signal(self, timestamp: datetime) -> Optional[Signal]:
        """
        Generate trading signal based on current indicators.

        Returns:
            Signal if conditions met, None otherwise
        """
        momentum = self.state.momentum
        ema_fast = self.state.ema_fast
        ema_slow = self.state.ema_slow
        volume = self.state.volumes[-1] if self.state.volumes else 0
        volume_ma = self.state.volume_ma
        spread_bps = self.state.spread_bps

        # Check spread
        if spread_bps > 15.0:  # Skip if spread too wide
            return None

        # Volume spike check
        volume_spike = volume > volume_ma * self.volume_spike_threshold if volume_ma > 0 else False

        # Bullish signal
        if momentum > self.momentum_threshold:
            # EMA alignment (fast > slow)
            ema_aligned = ema_fast > ema_slow

            if ema_aligned or volume_spike:
                # Calculate signal strength
                strength = min(1.0, abs(momentum) / (self.momentum_threshold * 3))
                if volume_spike:
                    strength = min(1.0, strength * 1.2)

                if strength >= self.signal_confidence_threshold:
                    # Expected move based on momentum and volatility
                    expected_move_bps = abs(momentum) * 10000 * 1.5  # Scale momentum to bps

                    return Signal(
                        symbol=self.symbol,
                        side=OrderSide.BUY,
                        strength=strength,
                        expected_move_bps=expected_move_bps,
                        reason=f"bullish_momentum_{momentum:.4f}",
                        timestamp=timestamp,
                        metadata={
                            "momentum": momentum,
                            "ema_aligned": ema_aligned,
                            "volume_spike": volume_spike,
                        },
                    )

        # Bearish signal
        elif momentum < -self.momentum_threshold:
            # EMA alignment (fast < slow)
            ema_aligned = ema_fast < ema_slow

            if ema_aligned or volume_spike:
                strength = min(1.0, abs(momentum) / (self.momentum_threshold * 3))
                if volume_spike:
                    strength = min(1.0, strength * 1.2)

                if strength >= self.signal_confidence_threshold:
                    expected_move_bps = abs(momentum) * 10000 * 1.5

                    return Signal(
                        symbol=self.symbol,
                        side=OrderSide.SELL,
                        strength=strength,
                        expected_move_bps=expected_move_bps,
                        reason=f"bearish_momentum_{momentum:.4f}",
                        timestamp=timestamp,
                        metadata={
                            "momentum": momentum,
                            "ema_aligned": ema_aligned,
                            "volume_spike": volume_spike,
                        },
                    )

        return None

    async def _check_exit_conditions(
        self, current_price: Decimal, timestamp: datetime
    ) -> Optional[OrderIntent]:
        """
        Check if position should be exited.

        Args:
            current_price: Current market price
            timestamp: Current timestamp

        Returns:
            Exit OrderIntent if exit conditions met
        """
        if not self.current_position or not self.current_position.is_open:
            return None

        position = self.current_position
        entry_price = position.entry_price

        # Calculate P&L in bps
        if position.side == OrderSide.BUY:
            pnl_bps = float((current_price - entry_price) / entry_price * 10000)
            exit_side = OrderSide.SELL
        else:
            pnl_bps = float((entry_price - current_price) / entry_price * 10000)
            exit_side = OrderSide.BUY

        # Take profit
        if pnl_bps >= self.take_profit_bps:
            logger.info(
                "Take profit triggered",
                symbol=self.symbol,
                pnl_bps=pnl_bps,
                target_bps=self.take_profit_bps,
            )
            return self._create_exit_intent(exit_side, position.quantity, "take_profit")

        # Stop loss
        if pnl_bps <= -self.stop_loss_bps:
            logger.warning(
                "Stop loss triggered",
                symbol=self.symbol,
                pnl_bps=pnl_bps,
                stop_bps=self.stop_loss_bps,
            )
            return self._create_exit_intent(exit_side, position.quantity, "stop_loss")

        # Time-based exit
        if self.entry_time:
            hold_time = (timestamp - self.entry_time).total_seconds()
            if hold_time > self.max_hold_seconds:
                logger.info(
                    "Time-based exit triggered",
                    symbol=self.symbol,
                    hold_seconds=hold_time,
                    pnl_bps=pnl_bps,
                )
                return self._create_exit_intent(exit_side, position.quantity, "time_exit")

        # Momentum reversal exit
        if position.side == OrderSide.BUY and self.state.momentum < -self.momentum_threshold:
            logger.info(
                "Momentum reversal exit (long)",
                symbol=self.symbol,
                momentum=self.state.momentum,
                pnl_bps=pnl_bps,
            )
            return self._create_exit_intent(exit_side, position.quantity, "momentum_reversal")

        elif position.side == OrderSide.SELL and self.state.momentum > self.momentum_threshold:
            logger.info(
                "Momentum reversal exit (short)",
                symbol=self.symbol,
                momentum=self.state.momentum,
                pnl_bps=pnl_bps,
            )
            return self._create_exit_intent(exit_side, position.quantity, "momentum_reversal")

        return None

    def _create_exit_intent(
        self, side: OrderSide, quantity: Decimal, reason: str
    ) -> OrderIntent:
        """Create exit order intent."""
        return OrderIntent(
            symbol=self.symbol,
            side=side,
            order_type="MARKET",
            quantity=quantity,
            expected_edge_bps=0.0,  # Exit doesn't need edge check
            reason=reason,
            metadata={
                "strategy": self.name,
                "is_exit": True,
            },
        )

    def set_position(self, position: Optional[Position]) -> None:
        """
        Set current position (for state recovery).

        Args:
            position: Current position or None
        """
        self.current_position = position
        if position and position.is_open:
            self.entry_time = position.opened_at
