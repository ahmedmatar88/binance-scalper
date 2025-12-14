"""Circuit breaker for system health monitoring."""

import time
from collections import deque

from loguru import logger

from ..domain.entities import RiskState
from ..ops.config import RiskConfig
from ..ops.metrics import get_metrics


class CircuitBreaker:
    """
    Circuit breaker for system health.

    Monitors:
    - API error rate
    - WebSocket disconnections
    - Slippage violations
    - Trips when thresholds exceeded
    """

    def __init__(self, risk_config: RiskConfig) -> None:
        """
        Initialize circuit breaker.

        Args:
            risk_config: Risk configuration
        """
        self.config = risk_config
        self.metrics = get_metrics()

        # Tracking windows
        self.api_errors: deque = deque()
        self.ws_disconnects: deque = deque()
        self.slippage_violations: deque = deque()

    def record_api_error(self, risk_state: RiskState) -> RiskState:
        """
        Record API error and check circuit breaker.

        Args:
            risk_state: Current risk state

        Returns:
            Updated risk state
        """
        now = time.time()
        self.api_errors.append(now)
        risk_state.api_error_count += 1

        # Clean old errors outside window
        self._cleanup_window(self.api_errors)

        # Check threshold
        if len(self.api_errors) >= self.config.circuit_breaker_api_errors:
            if not risk_state.circuit_breaker_tripped:
                risk_state.circuit_breaker_tripped = True
                risk_state.api_error_window_start = now
                self._trip_breaker("api_errors", f"API errors: {len(self.api_errors)}")

        return risk_state

    def record_ws_disconnect(self, risk_state: RiskState) -> RiskState:
        """
        Record WebSocket disconnect.

        Args:
            risk_state: Current risk state

        Returns:
            Updated risk state
        """
        now = time.time()
        self.ws_disconnects.append(now)
        risk_state.ws_disconnect_count += 1

        self._cleanup_window(self.ws_disconnects)

        # Trip if too many disconnects
        if len(self.ws_disconnects) >= 5:  # 5 disconnects in window
            if not risk_state.circuit_breaker_tripped:
                risk_state.circuit_breaker_tripped = True
                self._trip_breaker("ws_disconnects", f"WS disconnects: {len(self.ws_disconnects)}")

        return risk_state

    def record_slippage_violation(self, risk_state: RiskState) -> RiskState:
        """
        Record slippage violation.

        Args:
            risk_state: Current risk state

        Returns:
            Updated risk state
        """
        now = time.time()
        self.slippage_violations.append(now)
        risk_state.slippage_violations += 1

        self._cleanup_window(self.slippage_violations)

        # Check threshold
        if len(self.slippage_violations) >= self.config.circuit_breaker_slippage_violations:
            if not risk_state.circuit_breaker_tripped:
                risk_state.circuit_breaker_tripped = True
                self._trip_breaker(
                    "slippage_violations",
                    f"Slippage violations: {len(self.slippage_violations)}",
                )

        return risk_state

    def _cleanup_window(self, window: deque) -> None:
        """
        Clean old entries outside time window.

        Args:
            window: Deque to clean
        """
        now = time.time()
        cutoff = now - self.config.circuit_breaker_window_seconds

        while window and window[0] < cutoff:
            window.popleft()

    def _trip_breaker(self, reason: str, message: str) -> None:
        """
        Trip circuit breaker.

        Args:
            reason: Breaker reason
            message: Log message
        """
        logger.critical("CIRCUIT BREAKER TRIPPED", reason=reason, message=message)
        self.metrics.record_risk_event("circuit_breaker", reason=reason)

    def reset(self, risk_state: RiskState) -> RiskState:
        """
        Reset circuit breaker (manual intervention).

        Args:
            risk_state: Current risk state

        Returns:
            Reset risk state
        """
        logger.warning("Manually resetting circuit breaker")

        risk_state.circuit_breaker_tripped = False
        risk_state.api_error_count = 0
        risk_state.ws_disconnect_count = 0
        risk_state.slippage_violations = 0

        self.api_errors.clear()
        self.ws_disconnects.clear()
        self.slippage_violations.clear()

        return risk_state

    def get_status(self) -> dict:
        """
        Get circuit breaker status.

        Returns:
            Status dictionary
        """
        self._cleanup_window(self.api_errors)
        self._cleanup_window(self.ws_disconnects)
        self._cleanup_window(self.slippage_violations)

        return {
            "api_errors_in_window": len(self.api_errors),
            "api_error_threshold": self.config.circuit_breaker_api_errors,
            "ws_disconnects_in_window": len(self.ws_disconnects),
            "slippage_violations_in_window": len(self.slippage_violations),
            "slippage_threshold": self.config.circuit_breaker_slippage_violations,
            "window_seconds": self.config.circuit_breaker_window_seconds,
        }
