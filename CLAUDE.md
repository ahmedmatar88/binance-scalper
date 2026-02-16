# CLAUDE.md

## Project Identity

This is **binance-scalper**: an async Python framework for automated taker scalping on Binance Spot markets (BTC/USDT, ETH/USDT). It is not a toy. It is a production-grade system with institutional-quality risk management, realistic cost modeling, and full observability. The central invariant of the entire codebase is that **no trade is ever placed unless the expected edge exceeds all costs**: fees, slippage, spread, and a safety buffer, measured in basis points.

## Architecture

Layered, event-driven, async-first. The dependency graph flows strictly downward:

```
CLI (typer) → TradingBot (orchestrator)
  → Risk Layer (KillSwitch, CircuitBreaker, PreTradeChecker)
  → Strategy Layer (BaseStrategy ABC → MicroMomentumStrategy)
  → Execution Layer (OrderRouter / PaperExecutor, FillProcessor, PositionManager)
  → Exchange Layer (BinanceRestClient, BinanceWebSocket, RateLimiter)
  → Accounting Layer (FeeModel, PnLTracker)
  → Operations Layer (Config, StateStore, Metrics, Logging)
```

No circular dependencies. Domain entities are pure dataclasses. Exchange adapters are isolated behind clear interfaces. Strategies implement `BaseStrategy` ABC.

**Four trading modes, progression-locked:**
1. `BACKTEST` — replay historical klines, no API calls
2. `PAPER` — live WebSocket data, simulated fills
3. `TESTNET` — real orders on Binance testnet (fake money)
4. `LIVE` — production Binance, requires two explicit env var safety gates

## Language, Runtime, and Build

- **Python 3.12+** (uses built-in generics: `list[T]`, `dict[K,V]`)
- **Poetry** for dependency management (`pyproject.toml` with `poetry-core` backend)
- Entry point: `bot` console script → `scalper.cli.main:app`
- Install: `poetry install`
- Run: `poetry run bot <command>` or activate shell with `poetry shell`

## Repository Layout

```
src/scalper/
├── bot.py                  # TradingBot orchestrator
├── domain/
│   ├── entities.py         # OrderIntent, Order, Fill, Position, Trade, RiskState
│   └── events.py           # EventType enum, MarketEvent
├── strategy/
│   ├── base.py             # BaseStrategy ABC, Signal, StrategyState
│   └── micro_momentum.py   # Reference strategy implementation
├── execution/
│   ├── order_router.py     # OrderIntent → Order → Exchange
│   ├── fill_processor.py   # Execution report handling
│   ├── position_manager.py # Position lifecycle, P&L
│   └── paper_executor.py   # Simulated fills for paper/backtest
├── exchange/
│   ├── binance_rest.py     # REST API client (HMAC-SHA256 signed)
│   ├── binance_ws.py       # WebSocket with auto-reconnect
│   └── rate_limiter.py     # Token bucket rate limiter
├── risk/
│   ├── pre_trade_checks.py # 7-check validation pipeline
│   ├── kill_switch.py      # Daily loss/trade/consecutive loss limits
│   └── circuit_breaker.py  # API error/WS/slippage health monitor
├── accounting/
│   ├── fee_model.py        # Binance fee calculations, minimum edge
│   └── pnl_tracker.py      # Realized/unrealized P&L, FIFO cost basis
├── backtest/
│   ├── engine.py           # BacktestEngine: kline replay simulation
│   ├── gate.py             # ProfitabilityGate: quality gate before live
│   ├── metrics.py          # Sharpe, Sortino, Calmar, drawdown, etc.
│   ├── slippage.py         # 5 slippage models, latency simulation
│   └── validation.py       # Walk-forward and k-fold cross-validation
├── data/
│   ├── downloader.py       # Paginated Binance kline/trade fetcher
│   └── storage.py          # SQLite + CSV dual storage backend
├── ops/
│   ├── config.py           # Pydantic-settings, nested env-based config
│   ├── logging.py          # Loguru + structlog JSON logging
│   ├── metrics.py          # Prometheus metric definitions
│   ├── reconciliation.py   # Local vs. exchange state sync
│   └── state_store.py      # SQLite-backed persistence (sessions, orders, fills)
└── cli/
    └── main.py             # Typer CLI commands
```

Tests live in `tests/unit/` and `tests/e2e/`. Integration tests directory exists but is a placeholder.

## How to Build and Run

```bash
poetry install                          # install all deps
poetry run bot backtest --symbol BTCUSDT --start 2024-01-01 --end 2024-01-31
poetry run bot paper --duration 24      # 24-hour paper trading session
poetry run bot download --symbol BTCUSDT --interval 1m --days 30
poetry run bot report                   # display session report
poetry run bot status                   # show current state
poetry run bot validate                 # run validation checks
```

## How to Run Tests

```bash
pytest tests/unit/ -v                   # unit tests
pytest tests/unit/ -v --cov=src/scalper --cov-report=term-missing  # with coverage
pytest tests/e2e/ -v                    # e2e (requires BINANCE_TESTNET_API_KEY)
```

Pytest is configured with `asyncio_mode = "auto"` — no `@pytest.mark.asyncio` decorators needed.

## How to Lint and Type-Check

```bash
ruff check src/ tests/                  # linting (13 rule categories)
black --check src/ tests/               # formatting check
mypy src/                               # strict type checking
```

- **Black**: line length 100, target Python 3.12
- **Ruff**: line length 100, rules E/F/I/N/W/UP/B/A/C4/DTZ/PIE/PT/SIM, ignores E501
- **Mypy**: strict mode — `disallow_untyped_defs`, `warn_return_any`

## Critical Conventions

**Financial arithmetic uses `Decimal` everywhere.** Prices, quantities, fees, P&L, notional values — all `Decimal`. Float is only for ratios, percentages, and non-financial computations. Convert via `Decimal(str(float_val))`, never `Decimal(float_val)`.

**All costs and edges are expressed in basis points (bps).** 1 bps = 0.01%. This eliminates ambiguity between percentage and decimal formats. The central profitability filter: `expected_edge_bps >= fees_bps + spread_bps + 2 * slippage_bps + buffer_bps`.

**All I/O is async.** Strategy evaluation, order execution, exchange calls, fill processing — everything uses `async def` and `await`. The event loop is driven by WebSocket messages.

**Structured logging with keyword arguments.** Every log call uses `logger.info("message", key=value, ...)`. JSON output includes `run_id` for correlation.

**Enums for fixed-value constants.** `OrderSide`, `OrderType`, `OrderStatus`, `TradingMode`, `SlippageModel` all use `(str, Enum)` pattern for type safety and Binance API compatibility.

**Domain entities are `@dataclass`.** Pure data containers with computed `@property` methods for derived values (`Order.is_terminal`, `Position.total_pnl`, `RiskState.is_trading_allowed`). Mutable defaults use `field(default_factory=...)`.

**Guard clauses over nested conditionals.** Return early on invalid state. Keep the happy path at the lowest indentation level.

**Constructor injection for dependencies.** Components receive their collaborators via `__init__`. No global singletons except `get_config()` and `get_metrics()` module-level lazy initializers.

## Configuration

All configuration flows through `src/scalper/ops/config.py` using `pydantic-settings`. Six nested `BaseSettings` classes with env prefixes:

| Class | Prefix | Governs |
|---|---|---|
| `BinanceConfig` | `BINANCE_` | API keys, URLs, rate limits, WS reconnect |
| `RiskConfig` | `RISK_` | Position limits, daily limits, spread/edge filters |
| `StrategyConfig` | `STRATEGY_` | Momentum params, EMA periods, confidence |
| `ExecutionConfig` | `EXECUTION_` | Order type, timeout, paper simulation params |
| `BacktestConfig` | `BACKTEST_` | Data dir, dates, capital, slippage config |
| `Config` | (root) | Mode, live gates, fees, DB/log, aggregates all |

Reference `.env.example` for the full parameter set with documentation.

**Live mode safety:** `Config.validate_live_mode()` requires both `LIVE_TRADING_ENABLED=true` and `LIVE_ACKNOWLEDGE_RISK=true`, plus valid API credentials.

## Risk Management Architecture

Three independent, complementary layers:

1. **PreTradeChecker** (`risk/pre_trade_checks.py`): 7 sequential checks on every `OrderIntent` — kill switch, daily trade count, open positions, notional size, total exposure, spread width, minimum edge. Short-circuits on first failure.

2. **KillSwitch** (`risk/kill_switch.py`): Fires after each completed trade. Monitors daily realized P&L, daily trade count, consecutive losses. Sets boolean flags on `RiskState` that block all further trading until manual reset or daily rollover.

3. **CircuitBreaker** (`risk/circuit_breaker.py`): Monitors system health via sliding time windows — API errors (>10/60s), WebSocket disconnects (>5/60s), slippage violations (>3). Trips independently of kill switch. Supports auto-reset when health improves.

## The Backtest System

The backtest engine (`backtest/engine.py`) replays kline bars through the strategy, applying realistic execution simulation:

- **5 slippage models**: NONE, FIXED, PERCENTAGE, VOLUME_IMPACT (square-root market impact), STOCHASTIC
- **Latency simulation**: base + network jitter + volatility-dependent component
- **Fill simulation**: combines slippage and latency; validates that price hasn't moved beyond tolerance during simulated latency window
- **Profitability gate** (`backtest/gate.py`): 6 critical thresholds (net P&L, profit factor, Sharpe, Sortino, max drawdown, minimum trades) plus 6 warning thresholds. Failing critical thresholds blocks progression to live trading.
- **Walk-forward validation** (`backtest/validation.py`): rolling train/test splits with robustness scoring (0-100) based on consistency, efficiency ratio, and cross-fold stability.
- **Performance metrics** (`backtest/metrics.py`): 35+ metrics including Sharpe, Sortino, Calmar, Omega ratio, Ulcer index, recovery factor, monthly return decomposition.

## Data Pipeline

- **Downloader** (`data/downloader.py`): paginated Binance REST kline/trade fetches via `httpx`, 1000 records per page, 100ms inter-request delay
- **Storage** (`data/storage.py`): dual backend — SQLite for structured queries, CSV for streaming/portability. SQLite uses `UNIQUE(symbol, interval, open_time)` constraint for idempotent inserts.

## Persistence and State

`StateStore` (`ops/state_store.py`) uses raw `sqlite3` (not SQLAlchemy ORM despite the dependency declaration). Schema: `sessions`, `orders`, `fills`, `positions`, `trades`, `risk_states`, `audit_log`. Supports crash recovery by loading open orders and positions on restart.

`StateReconciler` (`ops/reconciliation.py`) syncs local state against exchange state on startup, detecting discrepancies in order status and position balances.

## Observability

- **Logging**: Loguru + structlog, JSON format, `run_id` correlation, file + console sinks
- **Metrics**: Prometheus client on port 8000 (configurable). Counters for trades, fees, risk check failures, kill switch triggers, API requests, rate limit hits, WS disconnects. Gauges for realized P&L, consecutive losses. Histogram for API latency.

## Adding a New Strategy

1. Subclass `BaseStrategy` from `strategy/base.py`
2. Implement `on_market_event(event) -> Optional[OrderIntent]` for signal generation
3. Implement `on_fill(fill, position) -> Optional[OrderIntent]` for exit logic
4. Use `self.fee_model.calculate_minimum_edge_bps(...)` to enforce the cost filter
5. Use `self.create_order_intent(...)` helper to construct intents
6. Register the strategy in `TradingBot` or CLI

The `MicroMomentumStrategy` in `strategy/micro_momentum.py` is the reference implementation. Study its indicator calculations (momentum, dual EMA, volume MA, ATR), entry conditions (7 conjunctive checks), and exit conditions (TP/SL/time/reversal) before writing your own.

## Key Dependencies

| Package | Purpose |
|---|---|
| `httpx` | Async HTTP for Binance REST |
| `websockets` | Market data + user stream |
| `pydantic` / `pydantic-settings` | Validation, env-based config |
| `typer` + `rich` | CLI framework with formatted output |
| `loguru` + `structlog` | Structured JSON logging |
| `prometheus-client` | Metrics exposure |
| `tenacity` | Retry with exponential backoff |
| `pandas` / `numpy` | Backtest data processing, statistical calculations |

## What Does Not Exist Yet

- Docker / docker-compose configuration
- CI/CD pipeline
- Grafana dashboard templates (referenced in docs but not included)
- Integration tests (directory exists, empty)
- SQLAlchemy ORM usage (declared as dependency but `state_store.py` uses raw `sqlite3`)
- Alembic migrations (declared, unused)
- Redis support (mentioned in docs, not implemented)
- Multi-strategy portfolio management
- Multi-symbol correlation analysis
