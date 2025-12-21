"""Prometheus metrics for observability."""

from prometheus_client import Counter, Gauge, Histogram, start_http_server


class Metrics:
    """Prometheus metrics collector."""

    def __init__(self, enabled: bool = True) -> None:
        """
        Initialize metrics.

        Args:
            enabled: Whether metrics collection is enabled
        """
        self.enabled = enabled

        if not enabled:
            return

        # Trading metrics
        self.trades_total = Counter(
            "scalper_trades_total",
            "Total number of trades",
            ["symbol", "side", "strategy"],
        )

        self.trades_wins = Counter(
            "scalper_trades_wins_total",
            "Total number of winning trades",
            ["symbol", "strategy"],
        )

        self.trades_losses = Counter(
            "scalper_trades_losses_total",
            "Total number of losing trades",
            ["symbol", "strategy"],
        )

        # P&L metrics
        self.pnl_realized = Gauge(
            "scalper_pnl_realized_usdt",
            "Realized P&L in USDT",
            ["symbol", "strategy"],
        )

        self.pnl_unrealized = Gauge(
            "scalper_pnl_unrealized_usdt",
            "Unrealized P&L in USDT",
            ["symbol", "strategy"],
        )

        self.fees_paid = Counter(
            "scalper_fees_paid_usdt_total",
            "Total fees paid in USDT",
            ["symbol", "strategy"],
        )

        self.slippage_cost = Counter(
            "scalper_slippage_cost_usdt_total",
            "Estimated slippage cost in USDT",
            ["symbol", "strategy"],
        )

        # Order metrics
        self.orders_submitted = Counter(
            "scalper_orders_submitted_total",
            "Orders submitted",
            ["symbol", "side", "order_type"],
        )

        self.orders_filled = Counter(
            "scalper_orders_filled_total",
            "Orders filled",
            ["symbol", "side"],
        )

        self.orders_rejected = Counter(
            "scalper_orders_rejected_total",
            "Orders rejected",
            ["symbol", "reason"],
        )

        self.orders_canceled = Counter(
            "scalper_orders_canceled_total",
            "Orders canceled",
            ["symbol", "reason"],
        )

        # Position metrics
        self.positions_open = Gauge(
            "scalper_positions_open",
            "Number of open positions",
            ["symbol"],
        )

        self.position_value = Gauge(
            "scalper_position_value_usdt",
            "Position value in USDT",
            ["symbol"],
        )

        # Risk metrics
        self.risk_checks_failed = Counter(
            "scalper_risk_checks_failed_total",
            "Failed risk checks",
            ["reason"],
        )

        self.kill_switch_triggered = Counter(
            "scalper_kill_switch_triggered_total",
            "Kill switch triggers",
            ["reason"],
        )

        self.circuit_breaker_trips = Counter(
            "scalper_circuit_breaker_trips_total",
            "Circuit breaker trips",
            ["reason"],
        )

        self.daily_trades_count = Gauge(
            "scalper_daily_trades_count",
            "Daily trade count",
        )

        self.consecutive_losses = Gauge(
            "scalper_consecutive_losses",
            "Current consecutive losses",
        )

        # API metrics
        self.api_requests = Counter(
            "scalper_api_requests_total",
            "Total API requests",
            ["endpoint", "method"],
        )

        self.api_request_weight = Counter(
            "scalper_api_request_weight_total",
            "Total API request weight",
        )

        self.api_errors = Counter(
            "scalper_api_errors_total",
            "API errors",
            ["endpoint", "error_type"],
        )

        self.api_rate_limit_hits = Counter(
            "scalper_api_rate_limit_hits_total",
            "Rate limit hits (429 errors)",
        )

        self.api_latency = Histogram(
            "scalper_api_latency_seconds",
            "API request latency",
            ["endpoint"],
            buckets=[0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0],
        )

        # WebSocket metrics
        self.ws_connected = Gauge(
            "scalper_ws_connected",
            "WebSocket connection status",
            ["stream"],
        )

        self.ws_messages_received = Counter(
            "scalper_ws_messages_received_total",
            "WebSocket messages received",
            ["stream", "message_type"],
        )

        self.ws_reconnects = Counter(
            "scalper_ws_reconnects_total",
            "WebSocket reconnections",
            ["stream"],
        )

        self.ws_errors = Counter(
            "scalper_ws_errors_total",
            "WebSocket errors",
            ["stream", "error_type"],
        )

        # Strategy metrics
        self.signals_generated = Counter(
            "scalper_signals_generated_total",
            "Trading signals generated",
            ["symbol", "strategy", "signal_type"],
        )

        self.signals_filtered = Counter(
            "scalper_signals_filtered_total",
            "Signals filtered out",
            ["symbol", "strategy", "filter_reason"],
        )

        # Performance metrics
        self.spread_bps = Histogram(
            "scalper_spread_bps",
            "Market spread in basis points",
            ["symbol"],
            buckets=[1, 2, 5, 10, 20, 50, 100],
        )

        self.execution_latency = Histogram(
            "scalper_execution_latency_seconds",
            "Order execution latency",
            ["symbol"],
            buckets=[0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0],
        )

    def start_server(self, port: int = 8000) -> None:
        """
        Start Prometheus metrics HTTP server.

        Args:
            port: Port to listen on
        """
        if not self.enabled:
            return

        start_http_server(port)

    def record_trade(
        self,
        symbol: str,
        side: str,
        strategy: str,
        is_winner: bool,
        pnl: float,
        fees: float,
    ) -> None:
        """Record a completed trade."""
        if not self.enabled:
            return

        self.trades_total.labels(symbol=symbol, side=side, strategy=strategy).inc()

        if is_winner:
            self.trades_wins.labels(symbol=symbol, strategy=strategy).inc()
        else:
            self.trades_losses.labels(symbol=symbol, strategy=strategy).inc()

        self.fees_paid.labels(symbol=symbol, strategy=strategy).inc(fees)

    def record_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        status: str,
        reason: str = "",
    ) -> None:
        """Record order event."""
        if not self.enabled:
            return

        if status == "submitted":
            self.orders_submitted.labels(symbol=symbol, side=side, order_type=order_type).inc()
        elif status == "filled":
            self.orders_filled.labels(symbol=symbol, side=side).inc()
        elif status == "rejected":
            self.orders_rejected.labels(symbol=symbol, reason=reason).inc()
        elif status == "canceled":
            self.orders_canceled.labels(symbol=symbol, reason=reason).inc()

    def record_risk_event(self, event_type: str, reason: str = "") -> None:
        """Record risk management event."""
        if not self.enabled:
            return

        if event_type == "check_failed":
            self.risk_checks_failed.labels(reason=reason).inc()
        elif event_type == "kill_switch":
            self.kill_switch_triggered.labels(reason=reason).inc()
        elif event_type == "circuit_breaker":
            self.circuit_breaker_trips.labels(reason=reason).inc()

    def update_position(self, symbol: str, is_open: bool, value: float = 0.0) -> None:
        """Update position metrics."""
        if not self.enabled:
            return

        self.positions_open.labels(symbol=symbol).set(1 if is_open else 0)
        self.position_value.labels(symbol=symbol).set(value)

    def record_api_call(
        self,
        endpoint: str,
        method: str,
        latency: float,
        weight: int = 1,
        error: str = "",
    ) -> None:
        """Record API call metrics."""
        if not self.enabled:
            return

        self.api_requests.labels(endpoint=endpoint, method=method).inc()
        self.api_request_weight.inc(weight)
        self.api_latency.labels(endpoint=endpoint).observe(latency)

        if error:
            self.api_errors.labels(endpoint=endpoint, error_type=error).inc()
            if "429" in error or "418" in error:
                self.api_rate_limit_hits.inc()

    def record_order_event(
        self,
        symbol: str,
        side: str,
        event: str,
    ) -> None:
        """Record order lifecycle event."""
        if not self.enabled:
            return

        if event == "submitted":
            self.orders_submitted.labels(symbol=symbol, side=side, order_type="MARKET").inc()
        elif event == "filled":
            self.orders_filled.labels(symbol=symbol, side=side).inc()
        elif event == "rejected":
            self.orders_rejected.labels(symbol=symbol, reason="api_error").inc()
        elif event == "cancelled":
            self.orders_canceled.labels(symbol=symbol, reason="user").inc()

    def record_fill(
        self,
        symbol: str,
        side: str,
        quantity: float,
        price: float,
        fee: float,
    ) -> None:
        """Record fill execution."""
        if not self.enabled:
            return

        self.orders_filled.labels(symbol=symbol, side=side).inc()


# Global metrics instance
_metrics = None


def get_metrics() -> Metrics:
    """Get global metrics instance."""
    global _metrics
    if _metrics is None:
        _metrics = Metrics()
    return _metrics
