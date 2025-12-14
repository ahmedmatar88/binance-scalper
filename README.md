# Binance Spot Scalping Framework

> **⚠️ CRITICAL DISCLAIMER**: This software is provided AS-IS for educational and research purposes. Trading cryptocurrency involves substantial risk of loss. This framework does NOT guarantee profits. You are solely responsible for any trading losses. Past performance does not indicate future results.

## Overview

Production-grade Python framework for automated taker scalping on Binance Spot markets (BTC/USDT, ETH/USDT). Built with institutional-quality risk management, cost modeling, and observability.

**Key Features:**
- ✅ **Cost-Aware Design**: Realistic fee + slippage modeling; trades only when expected edge > costs
- ✅ **Strict Risk Controls**: Kill switches, circuit breakers, position limits, daily loss caps
- ✅ **Multi-Mode Operation**: Backtest → Paper → Testnet → Live progression with profitability gates
- ✅ **Production Quality**: Rate limiting, retry logic, state recovery, structured logging, Prometheus metrics
- ✅ **Safety-First**: Live trading disabled by default; requires explicit enablement + passing gates

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                      CLI Interface                          │
│         backtest | paper | testnet | live | report          │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│                    Risk Management                          │
│   Pre-Trade Checks │ Kill Switch │ Circuit Breaker          │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│                  Strategy Layer                             │
│    Signal Generation │ Edge Calculation │ Feature Pipeline  │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│                  Execution Engine                           │
│   Order Router │ Fill Processor │ Position Manager          │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│               Exchange Adapters                             │
│   REST Client │ WebSocket │ Rate Limiter                    │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│                Accounting & Observability                   │
│   P&L Tracker │ Fee Model │ Metrics │ Logging               │
└─────────────────────────────────────────────────────────────┘
```

## 🚀 Quick Start

**⭐ NEW: Paper trading is now FULLY FUNCTIONAL!** See [QUICK_START.md](QUICK_START.md) for detailed guide.

### 1. Installation

**Requirements:**
- Python 3.12+
- Poetry (or uv)
- Binance account (with API keys for testnet/live)

```bash
# Clone repository
git clone <your-repo-url>
cd binance-scalper

# Install dependencies
poetry install

# Activate virtual environment
poetry shell
```

### 2. Configuration

Create `.env` file (see `.env.example`):

```bash
# Mode
MODE=paper

# Binance API (required for testnet/live)
BINANCE_API_KEY=your_api_key_here
BINANCE_API_SECRET=your_api_secret_here

# Live Trading Safety Gates (CRITICAL)
LIVE_TRADING_ENABLED=false
LIVE_ACKNOWLEDGE_RISK=false

# Risk Limits
RISK_MAX_DAILY_LOSS=20
RISK_MAX_DAILY_TRADES=60
RISK_MAX_NOTIONAL_PER_TRADE=200
RISK_MIN_EXPECTED_EDGE_BPS=20

# Fees (update based on your VIP level)
TAKER_FEE_RATE=0.001
BNB_DISCOUNT_ENABLED=false

# Logging
LOG_LEVEL=INFO
LOG_JSON=true
```

### 3. Validate Setup

```bash
# Check configuration and connectivity
bot validate

# View current settings
bot status
```

### 4. Trading Modes

#### A. Backtest (Historical Simulation)

```bash
# Download historical data first (TODO: implement downloader)
# Then run backtest
bot backtest --start 2024-01-01 --end 2024-01-31

# Review results
bot report
```

**Requirements to pass backtest gate:**
- Profit factor ≥ 1.5
- Minimum 30 trades
- Positive net P&L after fees

#### B. Paper Trading (Live Data, Simulated Fills) ✅ WORKING

```bash
# Run paper trading for 24 hours
bot paper --duration 24

# Run for 1 hour (quick test)
bot paper --duration 1

# Monitor metrics at http://localhost:8000
```

**✅ Paper trading is FULLY FUNCTIONAL!**
- Connects to live Binance WebSocket
- Streams real market data (BTC/USDT, ETH/USDT)
- Generates signals via MicroMomentumStrategy
- Simulates fills with realistic fees and slippage
- Tracks positions and P&L
- Enforces all risk controls

**Requirements to pass paper gate:**
- Minimum 20 trades
- Win rate ≥ 45%
- Net P&L ≥ $0

#### C. Testnet (Binance Testnet, Fake Money)

```bash
# Get testnet API keys from https://testnet.binance.vision/
# Set BINANCE_API_KEY and BINANCE_API_SECRET

bot testnet --duration 12
```

**Purpose:** Validate order lifecycle, reconciliation, edge cases

#### D. Live Trading (REAL MONEY - USE WITH EXTREME CAUTION)

```bash
# Prerequisites:
# 1. Pass backtest gate
# 2. Pass paper gate
# 3. Set LIVE_TRADING_ENABLED=true
# 4. Set LIVE_ACKNOWLEDGE_RISK=true
# 5. Configure risk limits appropriately

bot live

# Live will start in "micro-size mode" ($25 notional)
# After 10 successful trades, scales to configured size
```

## Risk Management

### Kill Switches (Automatic Trading Halt)

1. **Daily Loss Limit**: Stops trading if daily loss ≥ configured limit (default $20)
2. **Max Daily Trades**: Stops at trade count limit (default 60 trades/day)
3. **Consecutive Losses**: Stops after N consecutive losses (default 5)

### Circuit Breakers (System Health)

Trips on:
- Excessive API errors (10 in 60 seconds)
- Repeated WebSocket disconnections
- Slippage violations (3 trades with excessive slippage)

### Pre-Trade Checks

Every order intent validated against:
- Position sizing limits
- Spread filters (max 10 bps)
- **Edge requirement**: `expected_edge_bps >= fees + slippage + buffer`
- Available capital
- Symbol filters (min notional, lot size, etc.)

## Cost Modeling

### Fee Structure

**CRITICAL:** Binance charges fees in the asset you RECEIVE:
- **Buy order**: Fee reduces base asset received (e.g., BTC quantity reduced)
- **Sell order**: Fee reduces quote asset received (e.g., USDT proceeds reduced)

**Default Rates (VIP 0):**
- Maker: 0.10% (0.075% with BNB discount)
- Taker: 0.10% (0.075% with BNB discount)

**Round-trip cost:** 20 bps (0.20%) for taker-taker

### Slippage Model

```
Total Slippage = Spread Crossing + Base Slippage + Market Impact

Spread Crossing: Taker always pays bid-ask spread
Base Slippage: ~2 bps (latency, adverse selection)
Market Impact: f(order_size / book_depth)
```

### Minimum Edge Requirement

For a trade to be profitable:

```
Expected Move (bps) >= Fees (bps) + Slippage (bps) + Safety Buffer (bps)

Example:
  Fees: 20 bps (round trip, taker)
  Slippage: 5 bps (spread + impact)
  Buffer: 5 bps
  ────────────────────
  MINIMUM EDGE: 30 bps

  Strategy must expect ≥0.30% move to justify trade
```

## Observability

### Structured Logging

JSON logs with correlation IDs:
```json
{
  "timestamp": "2024-01-15 10:30:45.123",
  "level": "INFO",
  "run_id": "abc123",
  "module": "execution",
  "message": "Order filled",
  "symbol": "BTCUSDT",
  "side": "BUY",
  "price": 42150.5,
  "quantity": 0.005
}
```

### Prometheus Metrics

Exposed at `http://localhost:8000/metrics`:

**Trading Metrics:**
- `scalper_trades_total`
- `scalper_trades_wins_total`
- `scalper_pnl_realized_usdt`
- `scalper_fees_paid_usdt_total`

**Risk Metrics:**
- `scalper_risk_checks_failed_total`
- `scalper_kill_switch_triggered_total`
- `scalper_consecutive_losses`

**API Metrics:**
- `scalper_api_requests_total`
- `scalper_api_request_weight_total`
- `scalper_api_rate_limit_hits_total`

## Common Failure Modes & Troubleshooting

### 1. "Daily loss limit reached"

**Cause:** Cumulative losses hit configured limit
**Action:**
- Review trades to understand losses
- Adjust strategy parameters or edge threshold
- Reset kill switch only after analysis

### 2. "Insufficient edge" - No trades executed

**Cause:** Market conditions don't meet edge requirements
**Action:**
- Expected behavior in low-volatility / wide-spread conditions
- Verify spread filter isn't too tight
- Consider lowering `RISK_MIN_EXPECTED_EDGE_BPS` (carefully)

### 3. Rate limit errors (429/418)

**Cause:** Exceeded Binance API limits
**Action:**
- Rate limiter should prevent this; check logs
- Reduce order frequency
- Verify no duplicate clients running

## Project Structure

```
binance-scalper/
├── src/scalper/
│   ├── domain/          # Entities, events
│   ├── exchange/        # Binance REST/WS adapters
│   ├── execution/       # Order routing, position management
│   ├── strategy/        # Signal generation
│   ├── risk/            # Pre-trade checks, kill switches
│   ├── accounting/      # Fee model, P&L tracking
│   ├── backtest/        # Simulation engine
│   ├── data/            # Data downloader, storage
│   ├── ops/             # Config, logging, metrics
│   └── cli/             # CLI commands
├── tests/
│   ├── unit/
│   └── integration/
├── docs/
│   ├── architecture.md
│   ├── trading_lifecycle.md
│   └── risk_rules.md
├── data/                # Historical data, DBs, blotters
├── logs/                # Log files
├── docker/              # Docker configs
├── pyproject.toml
├── README.md
└── SECURITY.md
```

## FAQ

**Q: Is this profitable out-of-the-box?**
A: **NO.** The baseline strategy is a reference implementation. Profitability depends on market conditions, parameter tuning, and strategy edge. The framework enforces cost-awareness but does NOT guarantee profits.

**Q: What's the expected win rate?**
A: Varies. Scalping typically has high win rate (60-70%) but small wins vs. occasional larger losses. Net profitability = (win_rate × avg_win) - ((1 - win_rate) × avg_loss) - fees.

**Q: How much capital do I need?**
A: Minimum $1,000 recommended. Smaller accounts struggle with minimum notional requirements and fee drag.

**Q: Can I use this on margin/futures?**
A: No. Current version is **Spot only**. Futures require different risk modeling.

## License

MIT License - See LICENSE file.

## Disclaimer (AGAIN)

**YOU ARE SOLELY RESPONSIBLE FOR ANY LOSSES.**

This software:
- Is provided AS-IS without warranty
- Does not guarantee profitability
- May have bugs, errors, or unexpected behavior
- Requires understanding of trading and risk management
- Should be thoroughly tested before risking real capital

Cryptocurrency trading is highly risky and volatile. Only trade with capital you can afford to lose.

---

**Built with discipline. Trade with caution.** 🛡️