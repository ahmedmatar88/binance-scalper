"""Binance REST API client with rate limiting and retry logic."""

import hashlib
import hmac
import time
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional
from urllib.parse import urlencode

import httpx
from loguru import logger
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from ..domain.entities import Fill, Order, OrderSide, OrderStatus, OrderType
from ..ops.config import TradingMode
from ..ops.metrics import get_metrics
from .rate_limiter import RateLimiter


class BinanceAPIError(Exception):
    """Binance API error."""

    def __init__(self, code: int, message: str) -> None:
        """Initialize error."""
        self.code = code
        self.message = message
        super().__init__(f"Binance API Error {code}: {message}")


class BinanceRestClient:
    """
    Binance REST API client.

    Features:
    - Rate limiting compliance
    - Automatic retry with exponential backoff
    - Request signing
    - Testnet/live URL switching
    - Comprehensive error handling
    """

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        mode: TradingMode = TradingMode.PAPER,
        base_url: str = "https://api.binance.com",
        testnet_url: str = "https://testnet.binance.vision",
        request_timeout: float = 10.0,
        rate_limiter: Optional[RateLimiter] = None,
    ) -> None:
        """
        Initialize Binance REST client.

        Args:
            api_key: API key
            api_secret: API secret
            mode: Trading mode
            base_url: Production base URL
            testnet_url: Testnet base URL
            request_timeout: Request timeout in seconds
            rate_limiter: Rate limiter instance
        """
        self.api_key = api_key
        self.api_secret = api_secret
        self.mode = mode
        self.base_url = testnet_url if mode == TradingMode.TESTNET else base_url
        self.request_timeout = request_timeout
        self.rate_limiter = rate_limiter or RateLimiter()
        self.metrics = get_metrics()

        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=request_timeout,
            headers={"X-MBX-APIKEY": self.api_key} if self.api_key else {},
        )

        logger.info(
            "Initialized Binance REST client",
            mode=mode.value,
            base_url=self.base_url,
        )

    async def close(self) -> None:
        """Close HTTP client."""
        await self.client.aclose()

    def _sign_request(self, params: dict[str, Any]) -> dict[str, Any]:
        """
        Sign request with HMAC SHA256.

        Args:
            params: Request parameters

        Returns:
            Signed parameters with signature
        """
        if not self.api_secret:
            return params

        # Add timestamp
        params["timestamp"] = int(time.time() * 1000)

        # Create query string
        query_string = urlencode(params)

        # Generate signature
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            query_string.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        params["signature"] = signature
        return params

    @retry(
        retry=retry_if_exception_type(httpx.RequestError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
    )
    async def _request(
        self,
        method: str,
        endpoint: str,
        params: Optional[dict[str, Any]] = None,
        signed: bool = False,
        weight: int = 1,
        is_order: bool = False,
    ) -> dict[str, Any]:
        """
        Make HTTP request to Binance API.

        Args:
            method: HTTP method (GET, POST, DELETE)
            endpoint: API endpoint
            params: Request parameters
            signed: Whether request requires signature
            weight: Request weight for rate limiting
            is_order: Whether this is an order request

        Returns:
            Response JSON

        Raises:
            BinanceAPIError: API error response
        """
        params = params or {}

        # Acquire rate limit permission
        await self.rate_limiter.acquire(weight=weight, is_order=is_order)

        # Sign if needed
        if signed:
            params = self._sign_request(params)

        # Make request
        start_time = time.time()
        try:
            if method == "GET":
                response = await self.client.get(endpoint, params=params)
            elif method == "POST":
                response = await self.client.post(endpoint, params=params)
            elif method == "DELETE":
                response = await self.client.delete(endpoint, params=params)
            else:
                raise ValueError(f"Unsupported method: {method}")

            latency = time.time() - start_time

            # Record metrics
            error_str = ""
            if response.status_code != 200:
                error_str = f"{response.status_code}"

            self.metrics.record_api_call(
                endpoint=endpoint,
                method=method,
                latency=latency,
                weight=weight,
                error=error_str,
            )

            # Handle response
            response.raise_for_status()
            return response.json()

        except httpx.HTTPStatusError as e:
            # Parse Binance error
            try:
                error_data = e.response.json()
                code = error_data.get("code", e.response.status_code)
                msg = error_data.get("msg", str(e))
            except Exception:
                code = e.response.status_code
                msg = str(e)

            logger.error(
                "Binance API error",
                endpoint=endpoint,
                method=method,
                code=code,
                message=msg,
            )

            raise BinanceAPIError(code, msg)

        except httpx.RequestError as e:
            logger.error(
                "HTTP request error",
                endpoint=endpoint,
                method=method,
                error=str(e),
            )
            raise

    # ========== Public endpoints ==========

    async def get_exchange_info(self, symbol: Optional[str] = None) -> dict[str, Any]:
        """
        Get exchange trading rules and symbol information.

        Args:
            symbol: Optional specific symbol

        Returns:
            Exchange info
        """
        params = {"symbol": symbol} if symbol else {}
        return await self._request("GET", "/api/v3/exchangeInfo", params=params, weight=10)

    async def get_ticker_price(self, symbol: str) -> dict[str, Any]:
        """
        Get latest price for symbol.

        Args:
            symbol: Trading symbol

        Returns:
            Price ticker
        """
        return await self._request("GET", "/api/v3/ticker/price", params={"symbol": symbol}, weight=1)

    async def get_order_book(self, symbol: str, limit: int = 100) -> dict[str, Any]:
        """
        Get order book depth.

        Args:
            symbol: Trading symbol
            limit: Depth limit (5, 10, 20, 50, 100, 500, 1000, 5000)

        Returns:
            Order book
        """
        weight = 1 if limit <= 100 else 5 if limit <= 500 else 10
        return await self._request(
            "GET",
            "/api/v3/depth",
            params={"symbol": symbol, "limit": limit},
            weight=weight,
        )

    # ========== Account endpoints ==========

    async def get_account(self) -> dict[str, Any]:
        """
        Get account information including balances.

        Returns:
            Account info
        """
        return await self._request("GET", "/api/v3/account", signed=True, weight=10)

    async def get_balance(self, asset: str) -> Optional[dict[str, Any]]:
        """
        Get balance for specific asset.

        Args:
            asset: Asset symbol (e.g., "USDT", "BTC")

        Returns:
            Balance info or None if not found
        """
        account = await self.get_account()
        for balance in account.get("balances", []):
            if balance["asset"] == asset:
                return balance
        return None

    # ========== Order endpoints ==========

    async def create_order(
        self,
        symbol: str,
        side: OrderSide,
        order_type: OrderType,
        quantity: Optional[Decimal] = None,
        quote_order_qty: Optional[Decimal] = None,
        price: Optional[Decimal] = None,
        time_in_force: str = "GTC",
        client_order_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Create new order.

        Args:
            symbol: Trading symbol
            side: Order side (BUY/SELL)
            order_type: Order type
            quantity: Base asset quantity
            quote_order_qty: Quote asset quantity (for MARKET buy only)
            price: Price (for LIMIT orders)
            time_in_force: Time in force
            client_order_id: Custom client order ID

        Returns:
            Order response
        """
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side.value,
            "type": order_type.value,
        }

        if quantity:
            params["quantity"] = str(quantity)
        if quote_order_qty:
            params["quoteOrderQty"] = str(quote_order_qty)
        if price:
            params["price"] = str(price)
        if order_type in (OrderType.LIMIT, OrderType.STOP_LOSS_LIMIT, OrderType.TAKE_PROFIT_LIMIT):
            params["timeInForce"] = time_in_force
        if client_order_id:
            params["newClientOrderId"] = client_order_id

        return await self._request(
            "POST",
            "/api/v3/order",
            params=params,
            signed=True,
            weight=1,
            is_order=True,
        )

    async def cancel_order(
        self,
        symbol: str,
        order_id: Optional[int] = None,
        client_order_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Cancel active order.

        Args:
            symbol: Trading symbol
            order_id: Exchange order ID
            client_order_id: Client order ID

        Returns:
            Canceled order info
        """
        params: dict[str, Any] = {"symbol": symbol}
        if order_id:
            params["orderId"] = order_id
        if client_order_id:
            params["origClientOrderId"] = client_order_id

        return await self._request(
            "DELETE",
            "/api/v3/order",
            params=params,
            signed=True,
            weight=1,
        )

    async def get_order(
        self,
        symbol: str,
        order_id: Optional[int] = None,
        client_order_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Query order status.

        Args:
            symbol: Trading symbol
            order_id: Exchange order ID
            client_order_id: Client order ID

        Returns:
            Order info
        """
        params: dict[str, Any] = {"symbol": symbol}
        if order_id:
            params["orderId"] = order_id
        if client_order_id:
            params["origClientOrderId"] = client_order_id

        return await self._request("GET", "/api/v3/order", params=params, signed=True, weight=2)

    async def get_open_orders(self, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        """
        Get all open orders.

        Args:
            symbol: Optional symbol filter

        Returns:
            List of open orders
        """
        params = {"symbol": symbol} if symbol else {}
        weight = 3 if symbol else 40
        return await self._request("GET", "/api/v3/openOrders", params=params, signed=True, weight=weight)

    async def get_my_trades(
        self,
        symbol: str,
        limit: int = 500,
        from_id: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """
        Get account trade history.

        Args:
            symbol: Trading symbol
            limit: Number of trades (max 1000)
            from_id: Trade ID to fetch from

        Returns:
            List of trades
        """
        params: dict[str, Any] = {"symbol": symbol, "limit": limit}
        if from_id:
            params["fromId"] = from_id

        return await self._request("GET", "/api/v3/myTrades", params=params, signed=True, weight=10)

    # ========== Helper methods ==========

    async def create_market_order(
        self,
        symbol: str,
        side: OrderSide,
        notional_usdt: Decimal,
        client_order_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Create market order by notional value.

        Args:
            symbol: Trading symbol
            side: Order side
            notional_usdt: Notional value in USDT
            client_order_id: Custom client order ID

        Returns:
            Order response
        """
        if side == OrderSide.BUY:
            # Use quoteOrderQty for market buy
            return await self.create_order(
                symbol=symbol,
                side=side,
                order_type=OrderType.MARKET,
                quote_order_qty=notional_usdt,
                client_order_id=client_order_id,
            )
        else:
            # Get current price to calculate quantity
            ticker = await self.get_ticker_price(symbol)
            price = Decimal(ticker["price"])
            quantity = notional_usdt / price

            # Round to proper precision (should use exchangeInfo filters)
            # Simplified here
            quantity = quantity.quantize(Decimal("0.00001"))

            return await self.create_order(
                symbol=symbol,
                side=side,
                order_type=OrderType.MARKET,
                quantity=quantity,
                client_order_id=client_order_id,
            )
