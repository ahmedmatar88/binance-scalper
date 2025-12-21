"""Slippage simulation for realistic backtest fills."""

import random
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Optional

from loguru import logger


class SlippageModel(Enum):
    """Slippage simulation models."""
    NONE = "none"                    # No slippage (optimistic)
    FIXED = "fixed"                  # Fixed basis points
    PERCENTAGE = "percentage"        # Percentage of spread
    VOLUME_IMPACT = "volume_impact"  # Impact based on order size
    STOCHASTIC = "stochastic"        # Random within range


@dataclass
class SlippageConfig:
    """Configuration for slippage simulation."""

    model: SlippageModel = SlippageModel.VOLUME_IMPACT

    # Fixed model parameters
    fixed_slippage_bps: float = 5.0  # Fixed slippage in basis points

    # Percentage model parameters
    spread_percentage: float = 0.5   # Percentage of spread as slippage

    # Volume impact model parameters
    base_impact_bps: float = 2.0     # Base impact in bps
    volume_coefficient: float = 0.1  # Impact per % of avg volume
    max_impact_bps: float = 50.0     # Maximum impact cap

    # Stochastic model parameters
    min_slippage_bps: float = 1.0
    max_slippage_bps: float = 10.0

    # Market conditions
    volatility_multiplier: float = 1.0  # Increase during high volatility
    low_liquidity_multiplier: float = 1.5  # During low liquidity periods


class SlippageSimulator:
    """
    Simulates realistic slippage for backtest fills.

    Models multiple slippage factors:
    - Spread crossing cost
    - Market impact from order size
    - Volatility-adjusted slippage
    - Liquidity conditions
    """

    def __init__(self, config: Optional[SlippageConfig] = None) -> None:
        """
        Initialize slippage simulator.

        Args:
            config: Slippage configuration
        """
        self.config = config or SlippageConfig()
        self._volatility_state: float = 1.0
        self._liquidity_state: float = 1.0

        logger.info(
            "Initialized SlippageSimulator",
            model=self.config.model.value,
        )

    def calculate_slippage(
        self,
        side: str,
        quantity: Decimal,
        price: Decimal,
        spread_bps: float,
        avg_volume: Optional[Decimal] = None,
        volatility: Optional[float] = None,
    ) -> Decimal:
        """
        Calculate slippage for an order.

        Args:
            side: "BUY" or "SELL"
            quantity: Order quantity
            price: Current price
            spread_bps: Current spread in basis points
            avg_volume: Average volume for volume impact model
            volatility: Current volatility multiplier

        Returns:
            Slippage amount in quote currency
        """
        # Calculate slippage in basis points
        slippage_bps = self._calculate_slippage_bps(
            side=side,
            quantity=quantity,
            price=price,
            spread_bps=spread_bps,
            avg_volume=avg_volume,
        )

        # Apply volatility adjustment
        if volatility is not None:
            slippage_bps *= volatility
        else:
            slippage_bps *= self._volatility_state

        # Apply liquidity adjustment
        slippage_bps *= self._liquidity_state

        # Convert to absolute amount
        notional = quantity * price
        slippage_amount = notional * Decimal(str(slippage_bps)) / Decimal("10000")

        return slippage_amount

    def _calculate_slippage_bps(
        self,
        side: str,
        quantity: Decimal,
        price: Decimal,
        spread_bps: float,
        avg_volume: Optional[Decimal] = None,
    ) -> float:
        """Calculate raw slippage in basis points."""
        if self.config.model == SlippageModel.NONE:
            return 0.0

        elif self.config.model == SlippageModel.FIXED:
            return self.config.fixed_slippage_bps

        elif self.config.model == SlippageModel.PERCENTAGE:
            return spread_bps * self.config.spread_percentage

        elif self.config.model == SlippageModel.VOLUME_IMPACT:
            return self._calculate_volume_impact(
                quantity=quantity,
                price=price,
                spread_bps=spread_bps,
                avg_volume=avg_volume,
            )

        elif self.config.model == SlippageModel.STOCHASTIC:
            return random.uniform(
                self.config.min_slippage_bps,
                self.config.max_slippage_bps,
            )

        return self.config.fixed_slippage_bps

    def _calculate_volume_impact(
        self,
        quantity: Decimal,
        price: Decimal,
        spread_bps: float,
        avg_volume: Optional[Decimal] = None,
    ) -> float:
        """
        Calculate market impact based on order volume.

        Uses square-root market impact model:
        Impact = base_impact + coefficient * sqrt(order_volume / avg_volume)
        """
        # Base impact
        impact = self.config.base_impact_bps

        # Add spread-based component (crossing the spread)
        impact += spread_bps * 0.5

        # Volume impact component
        if avg_volume and avg_volume > 0:
            volume_ratio = float(quantity / avg_volume)
            # Square root impact model
            volume_impact = self.config.volume_coefficient * (volume_ratio ** 0.5) * 100
            impact += volume_impact

        # Cap at maximum
        return min(impact, self.config.max_impact_bps)

    def get_fill_price(
        self,
        side: str,
        reference_price: Decimal,
        quantity: Decimal,
        spread_bps: float,
        avg_volume: Optional[Decimal] = None,
        volatility: Optional[float] = None,
    ) -> Decimal:
        """
        Get simulated fill price including slippage.

        Args:
            side: "BUY" or "SELL"
            reference_price: Current mid or quote price
            quantity: Order quantity
            spread_bps: Current spread in basis points
            avg_volume: Average volume
            volatility: Volatility multiplier

        Returns:
            Simulated fill price
        """
        slippage_bps = self._calculate_slippage_bps(
            side=side,
            quantity=quantity,
            price=reference_price,
            spread_bps=spread_bps,
            avg_volume=avg_volume,
        )

        # Apply adjustments
        if volatility is not None:
            slippage_bps *= volatility
        else:
            slippage_bps *= self._volatility_state

        slippage_bps *= self._liquidity_state

        # Convert to price impact
        slippage_factor = Decimal(str(slippage_bps)) / Decimal("10000")

        if side.upper() == "BUY":
            # Buy: pay more
            fill_price = reference_price * (Decimal("1") + slippage_factor)
        else:
            # Sell: receive less
            fill_price = reference_price * (Decimal("1") - slippage_factor)

        return fill_price

    def update_market_conditions(
        self,
        volatility: Optional[float] = None,
        liquidity: Optional[float] = None,
    ) -> None:
        """
        Update market condition multipliers.

        Args:
            volatility: Volatility multiplier (1.0 = normal)
            liquidity: Liquidity multiplier (1.0 = normal, > 1 = low liquidity)
        """
        if volatility is not None:
            self._volatility_state = max(0.1, min(volatility, 5.0))

        if liquidity is not None:
            self._liquidity_state = max(0.5, min(liquidity, 3.0))

    def estimate_execution_cost(
        self,
        side: str,
        quantity: Decimal,
        price: Decimal,
        spread_bps: float,
        fee_rate: Decimal,
        avg_volume: Optional[Decimal] = None,
    ) -> dict:
        """
        Estimate total execution cost including slippage and fees.

        Args:
            side: "BUY" or "SELL"
            quantity: Order quantity
            price: Current price
            spread_bps: Current spread
            fee_rate: Trading fee rate
            avg_volume: Average volume

        Returns:
            Dictionary with cost breakdown
        """
        notional = quantity * price

        # Calculate slippage
        slippage_bps = self._calculate_slippage_bps(
            side=side,
            quantity=quantity,
            price=price,
            spread_bps=spread_bps,
            avg_volume=avg_volume,
        )
        slippage_cost = notional * Decimal(str(slippage_bps)) / Decimal("10000")

        # Calculate fee
        fee_cost = notional * fee_rate

        # Total cost
        total_cost = slippage_cost + fee_cost
        total_bps = slippage_bps + float(fee_rate * 10000)

        return {
            "slippage_bps": slippage_bps,
            "slippage_cost": slippage_cost,
            "fee_bps": float(fee_rate * 10000),
            "fee_cost": fee_cost,
            "total_bps": total_bps,
            "total_cost": total_cost,
            "notional": notional,
        }


class LatencySimulator:
    """
    Simulates order execution latency.

    Models realistic delays:
    - Network latency
    - Exchange processing time
    - Order queue time
    """

    def __init__(
        self,
        base_latency_ms: float = 50.0,
        network_latency_ms: float = 20.0,
        latency_std_ms: float = 15.0,
        max_latency_ms: float = 500.0,
    ) -> None:
        """
        Initialize latency simulator.

        Args:
            base_latency_ms: Base execution latency
            network_latency_ms: Network round-trip time
            latency_std_ms: Standard deviation for randomness
            max_latency_ms: Maximum latency cap
        """
        self.base_latency_ms = base_latency_ms
        self.network_latency_ms = network_latency_ms
        self.latency_std_ms = latency_std_ms
        self.max_latency_ms = max_latency_ms

    def get_latency_ms(self, market_volatility: float = 1.0) -> float:
        """
        Get simulated execution latency.

        Args:
            market_volatility: Volatility multiplier (affects latency)

        Returns:
            Latency in milliseconds
        """
        # Base latency
        latency = self.base_latency_ms + self.network_latency_ms

        # Add randomness
        latency += random.gauss(0, self.latency_std_ms)

        # Volatility can increase latency
        latency *= (1 + (market_volatility - 1) * 0.3)

        # Cap and floor
        latency = max(10.0, min(latency, self.max_latency_ms))

        return latency

    def can_fill_at_price(
        self,
        target_price: Decimal,
        price_at_arrival: Decimal,
        side: str,
        latency_ms: float,
    ) -> bool:
        """
        Check if order can fill at target price given latency.

        This simulates the price movement during order transit.

        Args:
            target_price: Original target price
            price_at_arrival: Price when order reaches exchange
            side: "BUY" or "SELL"
            latency_ms: Order latency

        Returns:
            True if fill is possible at target price
        """
        if side.upper() == "BUY":
            # Buy order: can fill if price hasn't moved up too much
            return price_at_arrival <= target_price * Decimal("1.001")
        else:
            # Sell order: can fill if price hasn't moved down too much
            return price_at_arrival >= target_price * Decimal("0.999")


class FillSimulator:
    """
    Combined fill simulation for backtesting.

    Combines slippage and latency simulation.
    """

    def __init__(
        self,
        slippage_config: Optional[SlippageConfig] = None,
        enable_latency: bool = True,
    ) -> None:
        """
        Initialize fill simulator.

        Args:
            slippage_config: Slippage configuration
            enable_latency: Whether to simulate latency
        """
        self.slippage = SlippageSimulator(config=slippage_config)
        self.latency = LatencySimulator() if enable_latency else None

    def simulate_fill(
        self,
        side: str,
        quantity: Decimal,
        reference_price: Decimal,
        spread_bps: float,
        fee_rate: Decimal,
        avg_volume: Optional[Decimal] = None,
        volatility: float = 1.0,
    ) -> dict:
        """
        Simulate a complete order fill.

        Args:
            side: "BUY" or "SELL"
            quantity: Order quantity
            reference_price: Reference/mid price
            spread_bps: Current spread
            fee_rate: Fee rate
            avg_volume: Average volume
            volatility: Market volatility

        Returns:
            Fill simulation result
        """
        # Get latency
        latency_ms = 0.0
        if self.latency:
            latency_ms = self.latency.get_latency_ms(volatility)

        # Get fill price with slippage
        fill_price = self.slippage.get_fill_price(
            side=side,
            reference_price=reference_price,
            quantity=quantity,
            spread_bps=spread_bps,
            avg_volume=avg_volume,
            volatility=volatility,
        )

        # Calculate costs
        notional = quantity * fill_price
        fee = notional * fee_rate

        # Calculate slippage cost
        price_diff = abs(fill_price - reference_price)
        slippage_cost = quantity * price_diff

        return {
            "fill_price": fill_price,
            "reference_price": reference_price,
            "quantity": quantity,
            "notional": notional,
            "fee": fee,
            "slippage_cost": slippage_cost,
            "slippage_bps": float(price_diff / reference_price * 10000),
            "latency_ms": latency_ms,
            "side": side,
        }
