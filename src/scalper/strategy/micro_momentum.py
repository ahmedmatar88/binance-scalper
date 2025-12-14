"""
Micro-momentum scalping strategy implementation.

Strategy Logic:
- Enter on short-term momentum breakout + volume confirmation + tight spread
- Exit at take-profit target or stop-loss
- Cost-aware: only trades when expected edge > fees + slippage + buffer

This is a REFERENCE implementation. It may or may not be profitable.
The framework enforces cost-awareness but profitability depends on parameter tuning.
"""

from decimal import Decimal
from typing import Optional

from ..domain.entities import Fill, OrderIntent, OrderSide, OrderType, Position
from ..domain.events import MarketEvent
from .base import BaseStrategy
from .features import FeaturePipeline, MarketFeatures


class MicroMomentumStrategy(BaseStrategy):
    """
    Micro-momentum breakout scalping strategy.

    Entry Conditions:
    1. Momentum > threshold (price moving in one direction)
    2. Volume spike > threshold (confirmation)
    3. Spread < max_spread_bps (liquidity check)
    4. EMA cross alignment (optional filter)
    5. Expected edge >= min_expected_edge_bps (cost gate)

    Exit Conditions:
    1. Take profit hit (default 30 bps)
    2. Stop loss hit (default 50 bps)
    3. Time-based exit (optional, if hold too long)
    """

    def __init__(
        self,
        symbols: list[str],
        run_id: str,
        # Strategy parameters
        momentum_threshold: float = 0.0002,  # 0.02% = 2 bps
        volume_spike_threshold: float = 1.5,  # 1.5x average volume
        max_spread_bps: float = 10.0,
        # Indicator periods
        momentum_period: int = 20,
        ema_fast_period: int = 10,
        ema_slow_period: int = 30,
        volume_ma_period: int = 20,
        # Risk parameters
        take_profit_bps: float = 30.0,
        stop_loss_bps: float = 50.0,
        min_expected_edge_bps: float = 20.0,
        fee_bps_roundtrip: float = 20.0,
        # Filters
        use_ema_filter: bool = True,
        min_confidence: float = 0.6,
    ) -> None:
        """Initialize micro-momentum strategy."""
        super().__init__(
            strategy_name="micro_momentum",
            symbols=symbols,
            run_id=run_id,
            min_expected_edge_bps=min_expected_edge_bps,
            fee_bps_roundtrip=fee_bps_roundtrip,
        )

        # Strategy parameters
        self.momentum_threshold = momentum_threshold
        self.volume_spike_threshold = volume_spike_threshold
        self.max_spread_bps = max_spread_bps

        self.take_profit_bps = take_profit_bps
        self.stop_loss_bps = stop_loss_bps

        self.use_ema_filter = use_ema_filter
        self.min_confidence = min_confidence

        # Feature pipelines per symbol
        self.features: dict[str, FeaturePipeline] = {
            symbol: FeaturePipeline(
                symbol=symbol,
                momentum_period=momentum_period,
                ema_fast_period=ema_fast_period,
                ema_slow_period=ema_slow_period,
                volume_ma_period=volume_ma_period,
            )
            for symbol in symbols
        }

        # Cooldown tracking
        self.cooldown_seconds = 5.0

    def on_market_event(self, event: MarketEvent) -> Optional[OrderIntent]:
        """
        Process market event and generate entry signal if conditions met.

        Args:
            event: Market data event

        Returns:
            OrderIntent if entry signal generated, None otherwise
        """
        symbol = event.symbol

        # Check cooldown
        if not self.can_signal(symbol, self.cooldown_seconds):
            return None

        # Check if already in position
        state = self.get_state(symbol)
        if state.is_in_position:
            return None

        # Update features
        pipeline = self.features[symbol]
        features = pipeline.update(
            price=event.price,
            volume=event.volume if hasattr(event, "volume") else 0.0,
            bid=event.bid if hasattr(event, "bid") else None,
            ask=event.ask if hasattr(event, "ask") else None,
        )

        # Evaluate entry conditions
        signal = self._evaluate_entry(features)

        if signal is None:
            return None

        # Generate order intent
        side, confidence, expected_edge_bps = signal

        # Update state to prevent duplicate signals
        state.is_in_position = True
        state.position_side = side
        state.entry_price = event.price
        self.update_state(symbol, state)
        self.record_signal(symbol)

        # Calculate position size (simplified - use current price * target notional)
        # In real implementation, this would come from risk management
        # For now, we use a placeholder quantity
        quantity = Decimal("0.001")  # Will be overridden by execution layer

        # Create order intent
        return OrderIntent(
            symbol=symbol,
            side=side,
            order_type=OrderType.MARKET,
            quantity=quantity,
            reason=f"micro_momentum_entry (confidence={confidence:.2f})",
            expected_edge_bps=expected_edge_bps,
            metadata={
                "strategy": self.strategy_name,
                "momentum": features.momentum,
                "volume_spike": features.volume_spike,
                "spread_bps": features.spread_bps,
                "confidence": confidence,
            },
        )

    def on_fill(self, fill: Fill, position: Optional[Position]) -> Optional[OrderIntent]:
        """
        Handle fill event - set up exit orders.

        Args:
            fill: The fill that occurred
            position: Current position after fill

        Returns:
            OrderIntent for exit management, or None
        """
        # For spot taker strategy, we don't immediately place exit orders
        # Instead, we rely on should_exit() being called periodically
        # to check stop/take-profit conditions

        # Update state
        state = self.get_state(fill.symbol)
        if position and position.is_open:
            state.is_in_position = True
            state.position_side = position.side
            state.entry_price = position.entry_price
        else:
            state.is_in_position = False
            state.position_side = None
            state.entry_price = None

        self.update_state(fill.symbol, state)

        return None

    def should_exit(self, position: Position, current_price: Decimal) -> tuple[bool, str]:
        """
        Check if position should be exited (stop loss or take profit).

        Args:
            position: Current position
            current_price: Current market price

        Returns:
            (should_exit, reason) tuple
        """
        if not position.is_open:
            return False, ""

        entry_price = position.entry_price
        if entry_price <= Decimal("0"):
            return False, ""

        # Calculate P&L in basis points
        if position.side == OrderSide.BUY:
            pnl_bps = float((current_price - entry_price) / entry_price * 10000)
        else:
            # Short position (not used in spot, but implemented for completeness)
            pnl_bps = float((entry_price - current_price) / entry_price * 10000)

        # Check take profit
        if pnl_bps >= self.take_profit_bps:
            return True, f"take_profit (pnl={pnl_bps:.1f}bps)"

        # Check stop loss
        if pnl_bps <= -self.stop_loss_bps:
            return True, f"stop_loss (pnl={pnl_bps:.1f}bps)"

        return False, ""

    def _evaluate_entry(
        self, features: MarketFeatures
    ) -> Optional[tuple[OrderSide, float, float]]:
        """
        Evaluate entry conditions and return signal if valid.

        Args:
            features: Calculated market features

        Returns:
            (side, confidence, expected_edge_bps) if signal valid, None otherwise
        """
        # Check data availability
        if features.ema_fast is None or features.ema_slow is None:
            return None

        if features.volume_ma is None or features.volume_ma == 0:
            return None

        if features.spread_bps is None:
            return None

        # Filter 1: Spread check (liquidity)
        if features.spread_bps > self.max_spread_bps:
            return None

        # Filter 2: Momentum check
        momentum = features.momentum
        if abs(momentum) < self.momentum_threshold:
            return None

        # Filter 3: Volume confirmation
        if features.volume_spike < self.volume_spike_threshold:
            return None

        # Filter 4: EMA alignment (optional)
        if self.use_ema_filter:
            # For long: fast EMA > slow EMA and momentum positive
            # For short: fast EMA < slow EMA and momentum negative
            if momentum > 0 and features.ema_cross_signal != 1:
                return None
            if momentum < 0 and features.ema_cross_signal != -1:
                return None

        # Determine side
        side = OrderSide.BUY if momentum > 0 else OrderSide.SELL

        # Calculate confidence (0-1 scale)
        # Higher momentum + higher volume spike = higher confidence
        momentum_score = min(abs(momentum) / (self.momentum_threshold * 3), 1.0)
        volume_score = min(features.volume_spike / (self.volume_spike_threshold * 2), 1.0)
        confidence = (momentum_score + volume_score) / 2

        if confidence < self.min_confidence:
            return None

        # Calculate expected edge
        # Expected move = momentum * alpha (assume some fraction captures)
        # For scalping, we assume we capture ~30% of the momentum move
        capture_rate = 0.3
        expected_move_bps = abs(features.price_change_bps) * capture_rate

        # Cost calculation
        total_cost_bps = self.fee_bps_roundtrip + features.spread_bps + 5.0  # 5 bps safety

        # Expected edge = expected move - costs
        expected_edge_bps = expected_move_bps - total_cost_bps

        # Edge gate
        if expected_edge_bps < self.min_expected_edge_bps:
            return None

        return side, confidence, expected_edge_bps

    def reset(self) -> None:
        """Reset strategy state."""
        super().reset()
        for pipeline in self.features.values():
            pipeline.reset()
