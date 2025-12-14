"""Binance WebSocket client with automatic reconnection."""

import asyncio
import json
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable, Optional

import websockets
from loguru import logger

from ..domain.events import EventType, FillEvent, MarketEvent, OrderEvent
from ..ops.config import TradingMode
from ..ops.metrics import get_metrics


class BinanceWebSocket:
    """
    Binance WebSocket client.

    Features:
    - Automatic reconnection with exponential backoff
    - Multiple stream subscriptions
    - User data stream (execution reports)
    - Market data streams (ticker, depth, trades)
    """

    def __init__(
        self,
        mode: TradingMode = TradingMode.PAPER,
        base_url: str = "wss://stream.binance.com:9443/ws",
        testnet_url: str = "wss://testnet.binance.vision/ws",
        reconnect_delay: float = 5.0,
        max_reconnect_attempts: int = 10,
    ) -> None:
        """
        Initialize WebSocket client.

        Args:
            mode: Trading mode
            base_url: Production WebSocket URL
            testnet_url: Testnet WebSocket URL
            reconnect_delay: Initial reconnect delay (seconds)
            max_reconnect_attempts: Max reconnection attempts
        """
        self.mode = mode
        self.base_url = testnet_url if mode == TradingMode.TESTNET else base_url
        self.reconnect_delay = reconnect_delay
        self.max_reconnect_attempts = max_reconnect_attempts
        self.metrics = get_metrics()

        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self.running = False
        self.reconnect_count = 0

        self.message_handlers: dict[str, list[Callable]] = {}

        logger.info(
            "Initialized Binance WebSocket client",
            mode=mode.value,
            base_url=self.base_url,
        )

    def subscribe(self, event_type: str, handler: Callable) -> None:
        """
        Subscribe to event type.

        Args:
            event_type: Event type
            handler: Async handler function
        """
        if event_type not in self.message_handlers:
            self.message_handlers[event_type] = []
        self.message_handlers[event_type].append(handler)
        logger.debug(f"Subscribed handler to {event_type}")

    async def connect(self, streams: list[str]) -> None:
        """
        Connect to WebSocket with stream subscriptions.

        Args:
            streams: List of streams to subscribe
                     (e.g., ["btcusdt@bookTicker", "ethusdt@bookTicker"])
        """
        self.running = True
        stream_path = "/".join(streams)
        url = f"{self.base_url}/{stream_path}"

        while self.running:
            try:
                logger.info("Connecting to WebSocket", url=url)
                async with websockets.connect(url) as ws:
                    self.ws = ws
                    self.reconnect_count = 0
                    self.metrics.ws_connected.labels(stream=stream_path).set(1)

                    logger.info("WebSocket connected")

                    # Message loop
                    async for message in ws:
                        await self._handle_message(message)

            except websockets.ConnectionClosed as e:
                logger.warning("WebSocket connection closed", error=str(e))
                self.metrics.ws_connected.labels(stream=stream_path).set(0)
                await self._handle_reconnect(stream_path)

            except Exception as e:
                logger.error("WebSocket error", error=str(e))
                self.metrics.ws_errors.labels(stream=stream_path, error_type=type(e).__name__).inc()
                await self._handle_reconnect(stream_path)

        self.ws = None

    async def _handle_reconnect(self, stream: str) -> None:
        """Handle reconnection with exponential backoff."""
        if not self.running:
            return

        self.reconnect_count += 1
        if self.reconnect_count > self.max_reconnect_attempts:
            logger.error("Max reconnection attempts reached, stopping")
            self.running = False
            return

        delay = min(self.reconnect_delay * (2 ** (self.reconnect_count - 1)), 60)
        logger.info(f"Reconnecting in {delay}s (attempt {self.reconnect_count})")
        self.metrics.ws_reconnects.labels(stream=stream).inc()

        await asyncio.sleep(delay)

    async def _handle_message(self, message: str) -> None:
        """
        Handle incoming WebSocket message.

        Args:
            message: Raw message string
        """
        try:
            data = json.loads(message)

            # Determine message type
            if "e" in data:
                event_type = data["e"]
                self.metrics.ws_messages_received.labels(
                    stream="user_data", message_type=event_type
                ).inc()

                # Dispatch to handlers
                if event_type in self.message_handlers:
                    for handler in self.message_handlers[event_type]:
                        await handler(data)

            elif "stream" in data:
                # Combined stream message
                stream = data["stream"]
                payload = data["data"]
                event_type = payload.get("e", "unknown")

                self.metrics.ws_messages_received.labels(
                    stream=stream, message_type=event_type
                ).inc()

                if event_type in self.message_handlers:
                    for handler in self.message_handlers[event_type]:
                        await handler(payload)

            else:
                logger.debug("Unknown message format", data=data)

        except json.JSONDecodeError as e:
            logger.error("Failed to decode message", error=str(e), message=message[:100])
        except Exception as e:
            logger.error("Error handling message", error=str(e))

    async def disconnect(self) -> None:
        """Disconnect WebSocket."""
        self.running = False
        if self.ws:
            await self.ws.close()
        logger.info("WebSocket disconnected")


def create_market_event_from_ticker(data: dict[str, Any]) -> MarketEvent:
    """
    Create MarketEvent from bookTicker message.

    Args:
        data: WebSocket message data

    Returns:
        MarketEvent
    """
    return MarketEvent(
        event_type=EventType.MARKET_TICK,
        symbol=data.get("s", ""),
        bid_price=Decimal(data.get("b", "0")) if "b" in data else None,
        ask_price=Decimal(data.get("a", "0")) if "a" in data else None,
        bid_quantity=Decimal(data.get("B", "0")) if "B" in data else None,
        ask_quantity=Decimal(data.get("A", "0")) if "A" in data else None,
        event_time=datetime.fromtimestamp(data.get("E", 0) / 1000) if "E" in data else None,
    )
