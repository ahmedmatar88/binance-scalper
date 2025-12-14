"""Base strategy interface."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Optional

from ..domain.entities import Fill, OrderIntent, OrderSide, Position
from ..domain.events import MarketEvent


@dataclass
class StrategyState:
    """
    Strategy state for persistence and recovery.

    Strategies should serialize their state here for restart recovery.
    """

    strategy_name: str
    symbol: str
    last_update: datetime = field(default_factory=datetime.utcnow)

    # Position tracking
    is_in_position: bool = False
    position_side: Optional[OrderSide] = None
    entry_price: Optional[Decimal] = None

    # Feature state (for indicators that need memory)
    feature_state: dict = field(default_factory=dict)

    # Trade tracking
    trades_today: int = 0
    last_trade_time: Optional[datetime] = None

    # Custom strategy state
    custom_state: dict = field(default_factory=dict)


class BaseStrategy(ABC):
    """
    Abstract base class for trading strategies.

    Strategies must implement:
    1. on_market_event() - Process market data and generate signals
    2. on_fill() - Handle fill events and manage exits
    3. should_exit() - Decide if position should be closed

    Cost-Aware Design:
    - Strategies must calculate expected_edge_bps before signaling
    - Edge must exceed fees + slippage + safety buffer
    - PreTradeChecker enforces this, but strategy should self-filter
    """

    def __init__(
        self,
        strategy_name: str,
        symbols: list[str],
        run_id: str,
        min_expected_edge_bps: float = 20.0,
        fee_bps_roundtrip: float = 20.0,  # Default for taker-taker at 0.1%
    ) -> None:
        """
        Initialize strategy.

        Args:
            strategy_name: Strategy identifier
            symbols: Trading symbols
            run_id: Current run ID
            min_expected_edge_bps: Minimum edge requirement (bps)
            fee_bps_roundtrip: Round-trip fee cost (bps)
        """
        self.strategy_name = strategy_name
        self.symbols = symbols
        self.run_id = run_id
        self.min_expected_edge_bps = min_expected_edge_bps
        self.fee_bps_roundtrip = fee_bps_roundtrip

        # State per symbol
        self.state: dict[str, StrategyState] = {
            symbol: StrategyState(strategy_name=strategy_name, symbol=symbol)
            for symbol in symbols
        }

        # Cooldown tracking
        self.last_signal_time: dict[str, datetime] = {}

    @abstractmethod
    def on_market_event(self, event: MarketEvent) -> Optional[OrderIntent]:
        """
        Process market event and potentially generate trading signal.

        Args:
            event: Market event (price update, trade, book update, etc.)

        Returns:
            OrderIntent if signal generated, None otherwise
        """
        pass

    @abstractmethod
    def on_fill(self, fill: Fill, position: Optional[Position]) -> Optional[OrderIntent]:
        """
        Handle fill event - typically used for exit orders.

        Args:
            fill: The fill that just occurred
            position: Current position (if any)

        Returns:
            OrderIntent for exit/management order, or None
        """
        pass

    @abstractmethod
    def should_exit(self, position: Position, current_price: Decimal) -> tuple[bool, str]:
        """
        Check if position should be exited.

        Called periodically to check exit conditions (stop loss, take profit, time-based).

        Args:
            position: Current position
            current_price: Current market price

        Returns:
            (should_exit, reason) tuple
        """
        pass

    def get_state(self, symbol: str) -> StrategyState:
        """Get strategy state for symbol."""
        return self.state[symbol]

    def update_state(self, symbol: str, state: StrategyState) -> None:
        """Update strategy state for symbol."""
        state.last_update = datetime.utcnow()
        self.state[symbol] = state

    def can_signal(self, symbol: str, cooldown_seconds: float) -> bool:
        """
        Check if enough time has passed since last signal (cooldown).

        Args:
            symbol: Trading symbol
            cooldown_seconds: Required cooldown period

        Returns:
            True if can signal, False if in cooldown
        """
        if symbol not in self.last_signal_time:
            return True

        elapsed = (datetime.utcnow() - self.last_signal_time[symbol]).total_seconds()
        return elapsed >= cooldown_seconds

    def record_signal(self, symbol: str) -> None:
        """Record that a signal was generated (for cooldown tracking)."""
        self.last_signal_time[symbol] = datetime.utcnow()

    def reset(self) -> None:
        """Reset strategy state (for backtesting or recovery)."""
        self.state = {
            symbol: StrategyState(strategy_name=self.strategy_name, symbol=symbol)
            for symbol in self.symbols
        }
        self.last_signal_time = {}
