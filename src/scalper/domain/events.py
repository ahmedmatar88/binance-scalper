"""Domain events for event-driven architecture."""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Optional
from uuid import uuid4

from .entities import Fill, Order, OrderSide


class EventType(str, Enum):
    """Event type enumeration."""

    # Market events
    MARKET_TICK = "market_tick"
    MARKET_DEPTH = "market_depth"
    MARKET_TRADE = "market_trade"

    # Order events
    ORDER_SUBMITTED = "order_submitted"
    ORDER_ACCEPTED = "order_accepted"
    ORDER_REJECTED = "order_rejected"
    ORDER_FILLED = "order_filled"
    ORDER_PARTIALLY_FILLED = "order_partially_filled"
    ORDER_CANCELED = "order_canceled"

    # Fill events
    FILL_RECEIVED = "fill_received"

    # Position events
    POSITION_OPENED = "position_opened"
    POSITION_UPDATED = "position_updated"
    POSITION_CLOSED = "position_closed"

    # Risk events
    RISK_CHECK_FAILED = "risk_check_failed"
    KILL_SWITCH_TRIGGERED = "kill_switch_triggered"
    CIRCUIT_BREAKER_TRIPPED = "circuit_breaker_tripped"

    # System events
    SYSTEM_STARTED = "system_started"
    SYSTEM_STOPPED = "system_stopped"
    WS_CONNECTED = "ws_connected"
    WS_DISCONNECTED = "ws_disconnected"


@dataclass
class Event:
    """Base event class."""

    event_id: str = field(default_factory=lambda: uuid4().hex)
    event_type: EventType = EventType.MARKET_TICK
    timestamp: datetime = field(default_factory=datetime.utcnow)
    run_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class MarketEvent(Event):
    """Market data event."""

    symbol: str = ""
    bid_price: Optional[Decimal] = None
    ask_price: Optional[Decimal] = None
    bid_quantity: Optional[Decimal] = None
    ask_quantity: Optional[Decimal] = None
    last_price: Optional[Decimal] = None
    last_quantity: Optional[Decimal] = None
    event_time: Optional[datetime] = None

    # Convenience aliases for compatibility
    @property
    def price(self) -> Decimal:
        """Get price (last price or mid)."""
        if self.last_price:
            return self.last_price
        return self.mid_price or Decimal("0")

    @property
    def volume(self) -> float:
        """Get volume (last quantity)."""
        return float(self.last_quantity or Decimal("0"))

    @property
    def bid(self) -> Optional[Decimal]:
        """Alias for bid_price."""
        return self.bid_price

    @property
    def ask(self) -> Optional[Decimal]:
        """Alias for ask_price."""
        return self.ask_price

    @property
    def mid_price(self) -> Optional[Decimal]:
        """Calculate mid price."""
        if self.bid_price is not None and self.ask_price is not None:
            return (self.bid_price + self.ask_price) / Decimal("2")
        return None

    @property
    def spread(self) -> Optional[Decimal]:
        """Calculate spread."""
        if self.bid_price is not None and self.ask_price is not None:
            return self.ask_price - self.bid_price
        return None

    @property
    def spread_bps(self) -> Optional[float]:
        """Calculate spread in basis points."""
        if self.bid_price is not None and self.ask_price is not None and self.bid_price > 0:
            spread = self.ask_price - self.bid_price
            return float(spread / self.bid_price * 10000)
        return None


@dataclass
class OrderEvent(Event):
    """Order lifecycle event."""

    order: Optional[Order] = None
    client_order_id: str = ""
    exchange_order_id: Optional[str] = None
    symbol: str = ""
    side: Optional[OrderSide] = None
    reason: str = ""


@dataclass
class FillEvent(Event):
    """Fill event."""

    fill: Optional[Fill] = None
    client_order_id: str = ""
    exchange_order_id: str = ""
    symbol: str = ""


@dataclass
class RiskEvent(Event):
    """Risk management event."""

    reason: str = ""
    severity: str = "INFO"  # INFO, WARNING, CRITICAL
    details: dict[str, Any] = field(default_factory=dict)
