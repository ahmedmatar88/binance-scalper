"""Feature pipeline for technical indicators and signal calculation."""

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

import numpy as np
import pandas as pd


@dataclass
class MarketFeatures:
    """
    Calculated market features for strategy decision-making.

    Features are derived from recent price/volume data.
    """

    # Price features
    last_price: Decimal
    price_change_bps: float  # Price change in basis points
    momentum: float  # Short-term momentum
    ema_fast: Optional[float] = None
    ema_slow: Optional[float] = None
    ema_cross_signal: int = 0  # 1=bullish, -1=bearish, 0=neutral

    # Volume features
    volume: float = 0.0
    volume_ma: Optional[float] = None
    volume_spike: float = 1.0  # volume / volume_ma

    # Volatility features
    atr: Optional[float] = None  # Average True Range
    realized_vol: Optional[float] = None

    # Spread features
    bid: Optional[Decimal] = None
    ask: Optional[Decimal] = None
    spread_bps: Optional[float] = None
    mid_price: Optional[Decimal] = None

    # Micro-structure
    tick_direction: int = 0  # 1=uptick, -1=downtick, 0=no change
    trade_imbalance: float = 0.0  # buy volume / sell volume

    def __post_init__(self) -> None:
        """Calculate derived features."""
        if self.bid and self.ask:
            self.mid_price = (self.bid + self.ask) / Decimal("2")
            self.spread_bps = float((self.ask - self.bid) / self.mid_price * 10000)


class FeaturePipeline:
    """
    Feature calculation pipeline.

    Maintains rolling windows of market data and computes technical indicators.
    Designed for real-time streaming data with efficient updates.
    """

    def __init__(
        self,
        symbol: str,
        momentum_period: int = 20,
        ema_fast_period: int = 10,
        ema_slow_period: int = 30,
        atr_period: int = 14,
        volume_ma_period: int = 20,
        max_history: int = 200,
    ) -> None:
        """
        Initialize feature pipeline.

        Args:
            symbol: Trading symbol
            momentum_period: Period for momentum calculation
            ema_fast_period: Fast EMA period
            ema_slow_period: Slow EMA period
            atr_period: ATR period
            volume_ma_period: Volume moving average period
            max_history: Maximum history to retain
        """
        self.symbol = symbol
        self.momentum_period = momentum_period
        self.ema_fast_period = ema_fast_period
        self.ema_slow_period = ema_slow_period
        self.atr_period = atr_period
        self.volume_ma_period = volume_ma_period
        self.max_history = max_history

        # Rolling windows (using deque for efficient append/pop)
        self.prices: deque[float] = deque(maxlen=max_history)
        self.volumes: deque[float] = deque(maxlen=max_history)
        self.highs: deque[float] = deque(maxlen=max_history)
        self.lows: deque[float] = deque(maxlen=max_history)

        # EMA state (for incremental calculation)
        self.ema_fast: Optional[float] = None
        self.ema_slow: Optional[float] = None

        # Current state
        self.last_price: Optional[float] = None
        self.last_tick_direction: int = 0

        # Bid/Ask tracking
        self.current_bid: Optional[Decimal] = None
        self.current_ask: Optional[Decimal] = None

    def update(
        self,
        price: Decimal,
        volume: float = 0.0,
        high: Optional[Decimal] = None,
        low: Optional[Decimal] = None,
        bid: Optional[Decimal] = None,
        ask: Optional[Decimal] = None,
    ) -> MarketFeatures:
        """
        Update pipeline with new market data and compute features.

        Args:
            price: Current price
            volume: Trade volume
            high: Period high (optional, for ATR)
            low: Period low (optional, for ATR)
            bid: Current bid price
            ask: Current ask price

        Returns:
            Computed MarketFeatures
        """
        price_float = float(price)

        # Update bid/ask
        if bid:
            self.current_bid = bid
        if ask:
            self.current_ask = ask

        # Tick direction
        tick_direction = 0
        if self.last_price is not None:
            if price_float > self.last_price:
                tick_direction = 1
            elif price_float < self.last_price:
                tick_direction = -1

        # Append to history
        self.prices.append(price_float)
        self.volumes.append(volume)

        if high:
            self.highs.append(float(high))
        if low:
            self.lows.append(float(low))

        # Calculate features
        features = MarketFeatures(
            last_price=price,
            price_change_bps=self._calculate_price_change_bps(),
            momentum=self._calculate_momentum(),
            ema_fast=self._calculate_ema_fast(price_float),
            ema_slow=self._calculate_ema_slow(price_float),
            volume=volume,
            volume_ma=self._calculate_volume_ma(),
            atr=self._calculate_atr(),
            bid=self.current_bid,
            ask=self.current_ask,
            tick_direction=tick_direction,
        )

        # EMA cross signal
        if features.ema_fast and features.ema_slow:
            if features.ema_fast > features.ema_slow:
                features.ema_cross_signal = 1  # Bullish
            elif features.ema_fast < features.ema_slow:
                features.ema_cross_signal = -1  # Bearish

        # Volume spike
        if features.volume_ma and features.volume_ma > 0:
            features.volume_spike = volume / features.volume_ma

        # Update state
        self.last_price = price_float
        self.last_tick_direction = tick_direction

        return features

    def _calculate_price_change_bps(self) -> float:
        """Calculate price change in basis points over momentum period."""
        if len(self.prices) < 2:
            return 0.0

        lookback = min(self.momentum_period, len(self.prices))
        old_price = self.prices[-lookback]
        new_price = self.prices[-1]

        if old_price == 0:
            return 0.0

        return ((new_price - old_price) / old_price) * 10000

    def _calculate_momentum(self) -> float:
        """Calculate momentum (rate of change)."""
        if len(self.prices) < self.momentum_period:
            return 0.0

        old_price = self.prices[-self.momentum_period]
        new_price = self.prices[-1]

        if old_price == 0:
            return 0.0

        return (new_price - old_price) / old_price

    def _calculate_ema_fast(self, price: float) -> Optional[float]:
        """Calculate fast EMA using incremental formula."""
        if self.ema_fast is None:
            # Initialize with SMA
            if len(self.prices) >= self.ema_fast_period:
                self.ema_fast = float(
                    np.mean(list(self.prices)[-self.ema_fast_period :])
                )
            return self.ema_fast

        # EMA formula: EMA = price * k + EMA_prev * (1 - k)
        # where k = 2 / (period + 1)
        k = 2.0 / (self.ema_fast_period + 1)
        self.ema_fast = price * k + self.ema_fast * (1 - k)
        return self.ema_fast

    def _calculate_ema_slow(self, price: float) -> Optional[float]:
        """Calculate slow EMA using incremental formula."""
        if self.ema_slow is None:
            # Initialize with SMA
            if len(self.prices) >= self.ema_slow_period:
                self.ema_slow = float(
                    np.mean(list(self.prices)[-self.ema_slow_period :])
                )
            return self.ema_slow

        k = 2.0 / (self.ema_slow_period + 1)
        self.ema_slow = price * k + self.ema_slow * (1 - k)
        return self.ema_slow

    def _calculate_volume_ma(self) -> Optional[float]:
        """Calculate volume moving average."""
        if len(self.volumes) < self.volume_ma_period:
            return None
        return float(np.mean(list(self.volumes)[-self.volume_ma_period :]))

    def _calculate_atr(self) -> Optional[float]:
        """
        Calculate Average True Range.

        ATR = MA(True Range) where True Range = max(H-L, |H-C_prev|, |L-C_prev|)
        """
        if (
            len(self.highs) < self.atr_period
            or len(self.lows) < self.atr_period
            or len(self.prices) < self.atr_period + 1
        ):
            return None

        true_ranges = []
        for i in range(-self.atr_period, 0):
            high = self.highs[i]
            low = self.lows[i]
            prev_close = self.prices[i - 1]

            tr = max(
                high - low,
                abs(high - prev_close),
                abs(low - prev_close),
            )
            true_ranges.append(tr)

        return float(np.mean(true_ranges))

    def reset(self) -> None:
        """Reset pipeline state."""
        self.prices.clear()
        self.volumes.clear()
        self.highs.clear()
        self.lows.clear()
        self.ema_fast = None
        self.ema_slow = None
        self.last_price = None
        self.last_tick_direction = 0
        self.current_bid = None
        self.current_ask = None
