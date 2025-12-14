# Architecture Guide

## System Overview

The Binance Spot Scalping Framework is built on an **event-driven architecture** with strict separation of concerns. Each layer has a well-defined responsibility and communicates through standardized interfaces.

## Core Principles

1. **Cost-Aware by Design**: Every trading decision factors in fees and slippage
2. **Safety-First**: Multiple layers of risk controls prevent catastrophic losses
3. **Observable**: Comprehensive logging and metrics for debugging and optimization
4. **Testable**: Clean architecture enables thorough unit and integration testing
5. **Production-Ready**: Rate limiting, retry logic, state recovery, and error handling

## Layer Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                         CLI Layer                               │
│  User commands → Mode selection → Configuration loading         │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│                     Strategy Layer                              │
│  • Signal generation based on market events                     │
│  • Edge calculation (expected profit > costs?)                  │
│  • Generates OrderIntent (pre-validation)                       │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│                      Risk Layer                                 │
│  • Pre-trade checks (position limits, spread, edge)             │
│  • Kill switches (daily loss, max trades, consecutive losses)   │
│  • Circuit breakers (API errors, WS drops, slippage)            │
│  • Approves or rejects OrderIntent                              │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│                    Execution Layer                              │
│  • Order router: converts OrderIntent → Order                   │
│  • Submits order via Exchange API                               │
│  • Fill processor: handles execution reports                    │
│  • Position manager: maintains position state                   │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│                    Exchange Layer                               │
│  • REST client: account, orders, trades                         │
│  • WebSocket: market data, user data stream                     │
│  • Rate limiter: prevents API ban                               │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│                  Accounting Layer                               │
│  • Fee model: calculates costs                                  │
│  • P&L tracker: maintains cost basis, realized/unrealized P&L   │
│  • Reconciliation: validates fills vs exchange                  │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│                  Data & Observability                           │
│  • Storage: SQLite/Postgres, CSV blotter                        │
│  • Logging: Structured JSON logs with correlation IDs           │
│  • Metrics: Prometheus counters, gauges, histograms             │
└─────────────────────────────────────────────────────────────────┘
```

## Domain Model

### Core Entities

1. **OrderIntent**: Strategy's desire to trade (pre-risk approval)
2. **Order**: Actual order submitted to exchange
3. **Fill**: Execution of order (may be partial)
4. **Position**: Open position tracking (cost basis, P&L)
5. **Trade**: Completed round trip (entry + exit)
6. **RiskState**: System-wide risk metrics and kill switches

### Events

- **MarketEvent**: Price tick, depth update
- **OrderEvent**: Order submitted, accepted, rejected, filled
- **FillEvent**: Order execution
- **RiskEvent**: Kill switch, circuit breaker

## Trading Lifecycle

### 1. Signal Generation

```
Market Data (WS) → Strategy.on_market_event()
                        ↓
                  Calculate indicators
                        ↓
                  Detect pattern/signal
                        ↓
                  Calculate expected edge
                        ↓
                  Generate OrderIntent
```

**Key Logic:**
```python
expected_move_bps = momentum * volatility
required_edge_bps = fees + slippage + buffer

if expected_move_bps >= required_edge_bps:
    return OrderIntent(...)
```

### 2. Risk Validation

```
OrderIntent → PreTradeChecker.check()
                  ↓
            Check kill switches
                  ↓
            Check position limits
                  ↓
            Check spread filter
                  ↓
            Check edge requirement
                  ↓
            Approve or Reject
```

**If approved:**
- Intent converted to Order
- Order submitted via REST API

**If rejected:**
- Logged with reason
- Metrics incremented
- Strategy notified

### 3. Order Execution

```
Order → OrderRouter.submit()
            ↓
      Rate limiter acquire
            ↓
      Binance REST API
            ↓
      Order accepted/rejected
            ↓
      Store order state
```

### 4. Fill Processing

```
Fill Event (WS User Data) → FillProcessor.on_fill()
                                    ↓
                          Update Order.filled_qty
                                    ↓
                          Update Position
                                    ↓
                          Calculate P&L
                                    ↓
                          Check exit conditions
```

### 5. Position Management

```
Position → PositionManager.update()
                ↓
        Calculate unrealized P&L
                ↓
        Check stop loss
                ↓
        Check take profit
                ↓
        Generate exit OrderIntent if needed
```

### 6. Trade Completion

```
Position closed → PnLTracker.create_trade()
                        ↓
                  Calculate metrics
                        ↓
                  Update RiskState
                        ↓
                  Check kill switches
                        ↓
                  Store to database/CSV
```

## Fee & Cost Handling

### CRITICAL: Fee-in-Received-Asset

Binance charges fees in the asset you **receive**, not the asset you pay with:

**BUY Order (receive BTC, pay USDT):**
```
Quote Spent: 1000 USDT
Gross BTC Received: 0.025 BTC
Fee (0.1%): 0.000025 BTC
Net BTC Received: 0.024975 BTC
```

**SELL Order (receive USDT, pay BTC):**
```
BTC Sold: 0.025 BTC
Gross USDT Received: 1050 USDT
Fee (0.1%): 1.05 USDT
Net USDT Received: 1048.95 USDT
```

### Cost Calculation

```python
# Round-trip cost (taker on entry and exit)
entry_fee = 0.1%
exit_fee = 0.1%
spread_cost = bid_ask_spread
slippage = base_slippage + market_impact

total_cost_bps = (entry_fee + exit_fee + spread_cost + slippage) * 10000
# Example: (0.001 + 0.001 + 0.0005 + 0.0002) * 10000 = 27 bps

# For trade to be profitable:
expected_profit_bps >= total_cost_bps + safety_buffer_bps
```

## Risk Management in Depth

### Pre-Trade Checks (Preventive)

1. **Kill Switch Status**: Trading allowed?
2. **Daily Trade Count**: < max_daily_trades?
3. **Position Count**: < max_open_positions?
4. **Notional Limit**: trade_size <= max_notional_per_trade?
5. **Total Exposure**: sum(positions) + new_trade <= max_total_exposure?
6. **Spread Filter**: spread_bps <= max_spread_bps?
7. **Edge Filter**: expected_edge >= min_required_edge?

**All must pass for order to be submitted.**

### Kill Switches (Reactive)

Triggered when limits breached:

1. **Daily Loss**: `realized_pnl <= -max_daily_loss` → HALT
2. **Max Trades**: `trade_count >= max_daily_trades` → HALT
3. **Consecutive Losses**: `consecutive_losses >= limit` → HALT

**When kill switch trips:**
- All trading stops
- Open positions remain (not auto-closed)
- Manual review required
- Reset only after analysis

### Circuit Breakers (System Health)

Monitors operational health:

1. **API Errors**: >10 errors in 60s → TRIP
2. **WS Disconnects**: >5 disconnects in 60s → TRIP
3. **Slippage Violations**: >3 trades with excessive slippage → TRIP

**When circuit breaker trips:**
- Trading pauses
- System continues to monitor positions
- Auto-recovers if health improves (configurable)

## State Management

### Persistent State

Stored in database:
- Open orders
- Open positions
- Fills
- Completed trades
- Risk state

### In-Memory State

- Current market data
- Recent ticks for indicators
- Pending order intents
- Circuit breaker windows

### State Recovery

On restart:
1. Load risk state from DB
2. Fetch open orders from exchange
3. Fetch account balances
4. Reconcile internal vs. exchange state
5. Resume or flatten if uncertainty detected

## Observability

### Structured Logging

Every log entry includes:
- `run_id`: Unique session identifier
- `timestamp`: ISO 8601
- `level`: DEBUG/INFO/WARNING/ERROR/CRITICAL
- `module`: Source module
- `message`: Human-readable message
- `context`: Structured data (symbol, order_id, etc.)

**Example:**
```json
{
  "timestamp": "2024-01-15T10:30:45.123Z",
  "level": "INFO",
  "run_id": "abc123",
  "module": "execution.order_router",
  "function": "submit_order",
  "line": 45,
  "message": "Order submitted",
  "symbol": "BTCUSDT",
  "side": "BUY",
  "client_order_id": "scalper_xyz789",
  "notional": 200
}
```

### Metrics

**Trading Metrics:**
- `scalper_trades_total{symbol, side, strategy}`: Counter
- `scalper_pnl_realized_usdt{symbol, strategy}`: Gauge
- `scalper_fees_paid_usdt_total{symbol}`: Counter

**Risk Metrics:**
- `scalper_daily_trades_count`: Gauge
- `scalper_consecutive_losses`: Gauge
- `scalper_kill_switch_triggered_total{reason}`: Counter

**API Metrics:**
- `scalper_api_request_weight_total`: Counter
- `scalper_api_latency_seconds{endpoint}`: Histogram
- `scalper_api_rate_limit_hits_total`: Counter

**Dashboards:**
- Grafana dashboard connects to Prometheus
- Real-time P&L, trade count, win rate
- System health (API latency, WS status)

## Mode-Specific Behavior

### Backtest Mode

- Reads historical data from files
- Simulates fills with configurable slippage
- No actual API calls
- Fast execution for parameter optimization

### Paper Mode

- Connects to live WebSocket for market data
- Simulates fills based on bid/ask + slippage model
- No real orders
- Used to validate strategy in live conditions

### Testnet Mode

- Connects to Binance Spot Testnet
- Real order placement (fake money)
- Validates order lifecycle, reconciliation
- Full API integration testing

### Live Mode

- Connects to production Binance
- Real orders, real money
- Requires safety gates to be satisfied
- Starts in micro-size mode, scales after validation

## Error Handling

### Retry Strategy

- Transient errors (network): exponential backoff, 3 retries
- Rate limit (429): respect Retry-After header, max 5 retries
- Permanent errors (4xx): no retry, log and alert

### Circuit Breaker Pattern

```
Closed → (errors) → Open → (timeout) → Half-Open → (success) → Closed
                       ↓                    ↓
                    REJECT              TEST REQUEST
```

### Idempotency

- `client_order_id` ensures duplicate orders aren't created
- Retry-safe: same order can be submitted multiple times
- Reconciliation detects and deduplicates fills

## Profitability Gates

Before live trading, system enforces progression:

```
Backtest Gate:
  - Profit factor >= 1.5
  - Trades >= 30
  - Net P&L > 0

    ↓ PASS ↓

Paper Gate:
  - Trades >= 20
  - Win rate >= 45%
  - Net P&L >= 0

    ↓ PASS ↓

Configuration Gate:
  - LIVE_TRADING_ENABLED = true
  - LIVE_ACKNOWLEDGE_RISK = true

    ↓ PASS ↓

Live Trading (Micro-Size) → (validation) → Live Trading (Full Size)
```

## Extension Points

### Custom Strategies

Implement `src/scalper/strategy/base.py`:

```python
class BaseStrategy(ABC):
    @abstractmethod
    async def on_market_event(self, event: MarketEvent) -> Optional[OrderIntent]:
        """Process market event, optionally generate order intent."""
        pass

    @abstractmethod
    async def on_fill(self, fill: Fill) -> Optional[OrderIntent]:
        """Process fill, optionally generate exit order intent."""
        pass
```

### Custom Risk Checks

Add to `PreTradeChecker`:

```python
async def check_custom_condition(self, intent: OrderIntent) -> RiskCheckResult:
    if not self.my_custom_logic(intent):
        return RiskCheckResult(passed=False, reason="Custom check failed")
    return RiskCheckResult(passed=True)
```

### Data Sources

Implement data adapter interface for alternative sources (e.g., other exchanges, tick databases).

## Performance Considerations

- **Async/Await**: All I/O operations are asynchronous
- **Rate Limiting**: Proactive rate limit compliance prevents blocking
- **WebSocket**: Market data via WS (not polling) for low latency
- **Batching**: Multiple symbols on single WS connection
- **Caching**: Exchange info cached, refreshed periodically

## Security Architecture

- API keys: Environment variables, never logged
- Permissions: Spot trading only, withdrawals disabled
- IP whitelist: Optional but recommended
- Secrets management: Supports AWS Secrets Manager, Vault
- Least privilege: Bot runs as non-root user

---

**This architecture balances speed, safety, and observability for production scalping.**
