"""Rate limiter for Binance API compliance."""

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from typing import Optional

from loguru import logger


@dataclass
class RateLimitWindow:
    """Rate limit tracking window."""

    capacity: int
    window_seconds: int
    requests: deque
    weight_sum: int = 0

    def __post_init__(self) -> None:
        """Initialize requests deque."""
        if not isinstance(self.requests, deque):
            self.requests = deque()


class RateLimiter:
    """
    Rate limiter for Binance API.

    Tracks:
    - Request weight per minute (default 6000/min)
    - Orders per 10 seconds (default 100/10s)
    - Orders per day (default 200k/day)

    Implements token bucket with sliding window.
    """

    def __init__(
        self,
        weight_limit: int = 6000,
        weight_window: int = 60,
        order_rate_limit: int = 100,
        order_window: int = 10,
        daily_order_limit: int = 200000,
    ) -> None:
        """
        Initialize rate limiter.

        Args:
            weight_limit: Max request weight per window
            weight_window: Weight window in seconds
            order_rate_limit: Max orders per order window
            order_window: Order window in seconds
            daily_order_limit: Max orders per day
        """
        self.weight_window = RateLimitWindow(
            capacity=weight_limit,
            window_seconds=weight_window,
            requests=deque(),
        )

        self.order_window = RateLimitWindow(
            capacity=order_rate_limit,
            window_seconds=order_window,
            requests=deque(),
        )

        self.daily_orders = 0
        self.daily_order_limit = daily_order_limit
        self.daily_reset_time = time.time() + 86400  # 24 hours

        self.lock = asyncio.Lock()

    def _cleanup_old_requests(self, window: RateLimitWindow) -> None:
        """Remove expired requests from window."""
        now = time.time()
        cutoff = now - window.window_seconds

        while window.requests and window.requests[0][0] < cutoff:
            timestamp, weight = window.requests.popleft()
            window.weight_sum -= weight

    def _reset_daily_if_needed(self) -> None:
        """Reset daily counter if 24 hours passed."""
        now = time.time()
        if now >= self.daily_reset_time:
            self.daily_orders = 0
            self.daily_reset_time = now + 86400
            logger.info("Daily order counter reset")

    async def acquire(self, weight: int = 1, is_order: bool = False) -> None:
        """
        Acquire permission to make API call.

        Blocks until rate limit allows the request.

        Args:
            weight: Request weight (default 1)
            is_order: True if this is an order placement
        """
        async with self.lock:
            self._reset_daily_if_needed()

            # Check daily order limit
            if is_order and self.daily_orders >= self.daily_order_limit:
                logger.error(
                    "Daily order limit reached",
                    daily_orders=self.daily_orders,
                    limit=self.daily_order_limit,
                )
                raise Exception("Daily order limit exceeded")

            while True:
                # Cleanup old requests
                self._cleanup_old_requests(self.weight_window)
                if is_order:
                    self._cleanup_old_requests(self.order_window)

                # Check if we can proceed
                weight_available = (
                    self.weight_window.weight_sum + weight <= self.weight_window.capacity
                )
                order_available = True
                if is_order:
                    order_available = len(self.order_window.requests) < self.order_window.capacity

                if weight_available and order_available:
                    # Grant permission
                    now = time.time()
                    self.weight_window.requests.append((now, weight))
                    self.weight_window.weight_sum += weight

                    if is_order:
                        self.order_window.requests.append((now, 1))
                        self.daily_orders += 1

                    return

                # Calculate wait time
                wait_time = self._calculate_wait_time(weight, is_order)
                logger.warning(
                    "Rate limit would be exceeded, waiting",
                    wait_time=wait_time,
                    weight=weight,
                    is_order=is_order,
                    current_weight=self.weight_window.weight_sum,
                    weight_capacity=self.weight_window.capacity,
                    current_orders=len(self.order_window.requests) if is_order else 0,
                    order_capacity=self.order_window.capacity if is_order else 0,
                )

                await asyncio.sleep(wait_time)

    def _calculate_wait_time(self, weight: int, is_order: bool) -> float:
        """
        Calculate time to wait before request can proceed.

        Args:
            weight: Request weight
            is_order: Whether this is an order

        Returns:
            Wait time in seconds
        """
        wait_times = []

        # Check weight window
        if self.weight_window.weight_sum + weight > self.weight_window.capacity:
            if self.weight_window.requests:
                oldest_timestamp = self.weight_window.requests[0][0]
                weight_wait = (oldest_timestamp + self.weight_window.window_seconds) - time.time()
                wait_times.append(max(0, weight_wait))

        # Check order window
        if is_order and len(self.order_window.requests) >= self.order_window.capacity:
            if self.order_window.requests:
                oldest_timestamp = self.order_window.requests[0][0]
                order_wait = (oldest_timestamp + self.order_window.window_seconds) - time.time()
                wait_times.append(max(0, order_wait))

        return max(wait_times) if wait_times else 0.1

    def get_status(self) -> dict:
        """
        Get current rate limiter status.

        Returns:
            Dictionary with current usage
        """
        self._cleanup_old_requests(self.weight_window)
        self._cleanup_old_requests(self.order_window)
        self._reset_daily_if_needed()

        return {
            "weight_used": self.weight_window.weight_sum,
            "weight_capacity": self.weight_window.capacity,
            "weight_available": self.weight_window.capacity - self.weight_window.weight_sum,
            "orders_in_window": len(self.order_window.requests),
            "order_window_capacity": self.order_window.capacity,
            "daily_orders": self.daily_orders,
            "daily_order_limit": self.daily_order_limit,
            "daily_orders_remaining": self.daily_order_limit - self.daily_orders,
        }
