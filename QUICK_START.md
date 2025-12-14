# Quick Start Guide - Paper Trading Bot

## 🎉 Congratulations! Your Paper Trading Bot is Ready

The Binance Scalping Framework Phase 1 (MVP) is **100% functional**. You can now run paper trading with live market data!

## Prerequisites

1. **Python 3.12+** installed
2. **Poetry** for dependency management
3. **Internet connection** (for live market data from Binance)

## Installation

```bash
# 1. Install dependencies
poetry install

# 2. Activate virtual environment
poetry shell

# 3. Create .env file from example
cp .env.example .env

# 4. Edit .env (optional - defaults work for paper trading)
# For paper trading, you DON'T need API keys
```

## Running Paper Trading (No API Keys Required!)

Paper trading connects to live Binance market data but simulates all fills locally. **Zero risk, zero cost.**

```bash
# Run paper trading for 1 hour
bot paper --duration 1

# Run for 24 hours
bot paper --duration 24

# Check system status first
bot status
```

### What You'll See

The bot will:
1. ✅ Connect to Binance WebSocket (BTC/USDT and ETH/USDT)
2. ✅ Stream live market data (prices, trades)
3. ✅ Calculate technical indicators (momentum, EMA, volume)
4. ✅ Generate trading signals when conditions are met
5. ✅ Simulate fills with realistic fees (0.1%) and slippage (~2 bps)
6. ✅ Track positions and calculate P&L
7. ✅ Enforce risk controls (max loss, max trades, consecutive losses)

### Example Output

```
Starting Paper Trading Mode
Run ID: abc12345
Duration: 1 hours
Paper mode uses live market data with simulated fills
Symbols: BTCUSDT, ETHUSDT
Initial Capital: $1000

[INFO] TradingBot initialized successfully
[INFO] Subscribed to market data for ['BTCUSDT', 'ETHUSDT']
[INFO] Strategy signal: BUY BTCUSDT (confidence=0.72, edge=25.3 bps)
[INFO] Paper order executed: BTCUSDT BUY 0.005 @ 42150.50
[INFO] Position opened: BTCUSDT BUY 0.005 @ 42150.50
[INFO] Position closed: BTCUSDT PnL=$0.85 (0.40%)
...
[INFO] Final stats: 12 trades, win_rate=58.3%, total_pnl=$4.23
```

## Configuration (Optional)

Edit `.env` to customize:

```bash
# Risk Parameters
RISK_MAX_DAILY_LOSS=20              # Stop if lose $20/day
RISK_MAX_DAILY_TRADES=60            # Max 60 trades/day
RISK_MAX_NOTIONAL_PER_TRADE=200     # $200 per trade
RISK_MIN_EXPECTED_EDGE_BPS=20       # Min 20 bps edge required

# Strategy Parameters
STRATEGY_MOMENTUM_THRESHOLD=0.0002   # 2 bps momentum
STRATEGY_VOLUME_SPIKE_THRESHOLD=1.5  # 1.5x avg volume

# Fees
TAKER_FEE_RATE=0.001                # 0.1% (VIP 0)
BNB_DISCOUNT_ENABLED=false

# Logging
LOG_LEVEL=INFO
LOG_JSON=true
```

## Monitoring

### Live Metrics (Prometheus)

Metrics exposed at `http://localhost:8000/metrics`:

- `scalper_trades_total` - Total trades
- `scalper_pnl_realized_usdt` - Realized P&L
- `scalper_fees_paid_usdt_total` - Total fees
- `scalper_positions_opened` - Open positions

### Logs

Structured JSON logs in `logs/scalper.log`:

```json
{
  "timestamp": "2025-01-15 10:30:45",
  "level": "INFO",
  "run_id": "abc12345",
  "message": "Position closed",
  "symbol": "BTCUSDT",
  "pnl": 0.85,
  "return_pct": 0.40
}
```

## Common Commands

```bash
# Check system status and configuration
bot status

# Validate configuration
bot validate

# View trade report (after running)
bot report

# Run paper trading indefinitely (Ctrl+C to stop)
bot paper --duration 999999
```

## Testnet Trading (Optional - Requires API Keys)

To test with real orders (fake money) on Binance Spot Testnet:

1. **Get testnet API keys**: https://testnet.binance.vision/
2. **Set environment variables**:
   ```bash
   export BINANCE_API_KEY="your_testnet_key"
   export BINANCE_API_SECRET="your_testnet_secret"
   ```
3. **Run**:
   ```bash
   bot testnet --duration 12
   ```

## Understanding the Strategy

The **MicroMomentumStrategy** looks for:

1. **Momentum breakout**: Price moving strongly in one direction (>2 bps)
2. **Volume confirmation**: Volume spike >1.5x average
3. **Tight spread**: Spread <10 bps (good liquidity)
4. **EMA alignment**: Fast EMA > Slow EMA for longs
5. **Edge requirement**: Expected profit > fees + slippage + buffer

**Exit conditions**:
- Take profit: +30 bps
- Stop loss: -50 bps

**Cost awareness**:
- Only trades when expected edge ≥ 20 bps (after all costs)
- This prevents trading in unfavorable conditions

## Troubleshooting

### "No trades executed"

This is **expected behavior** when:
- Market conditions don't meet edge requirements
- Spread is too wide (>10 bps)
- Insufficient momentum or volume

The bot is designed to **wait for good opportunities** rather than overtrade.

**Solutions**:
- Lower `RISK_MIN_EXPECTED_EDGE_BPS` (carefully!)
- Increase `STRATEGY_MOMENTUM_THRESHOLD`
- Run for longer duration

### "WebSocket connection failed"

Check your internet connection. The bot needs to connect to:
- `wss://stream.binance.com:9443/ws`

### "Daily loss limit reached"

The kill switch has been triggered. This is a **safety feature**.

Reset by restarting with a new run:
```bash
bot paper --duration 1
```

## Next Steps

### 1. Analyze Performance

After running paper trading:
```bash
bot report
```

Check:
- Win rate ≥ 45%?
- Net P&L positive?
- Profit factor ≥ 1.5?
- Enough trades (>20)?

### 2. Tune Parameters

Edit `.env` to optimize:
- Momentum threshold
- Volume spike threshold
- Min expected edge
- Take profit / stop loss levels

### 3. Backtest (Coming Soon)

Once data layer is implemented:
```bash
bot backtest --start 2024-01-01 --end 2024-01-31
```

### 4. Live Trading (REAL MONEY - EXTREME CAUTION)

⚠️ **Only after**:
- Passing backtest gates
- Passing paper trading gates
- Understanding the risks
- Setting appropriate limits

```bash
# Set safety flags in .env
LIVE_TRADING_ENABLED=true
LIVE_ACKNOWLEDGE_RISK=true

# Run with force (bypasses gates - not recommended)
bot live --force
```

## Architecture Overview

```
┌─────────────────────────────────────┐
│   WebSocket (Live Market Data)     │
└───────────┬─────────────────────────┘
            │
            ▼
┌─────────────────────────────────────┐
│   Strategy (MicroMomentum)          │
│   - Feature Pipeline                │
│   - Signal Generation               │
│   - Edge Calculation                │
└───────────┬─────────────────────────┘
            │
            ▼
┌─────────────────────────────────────┐
│   Risk Checks                       │
│   - Pre-trade validation            │
│   - Kill switches                   │
│   - Circuit breakers                │
└───────────┬─────────────────────────┘
            │
            ▼
┌─────────────────────────────────────┐
│   Paper Executor                    │
│   - Simulated fills                 │
│   - Fee calculation                 │
│   - Slippage modeling               │
└───────────┬─────────────────────────┘
            │
            ▼
┌─────────────────────────────────────┐
│   Position Manager                  │
│   - P&L tracking                    │
│   - Trade creation                  │
│   - Exit monitoring                 │
└─────────────────────────────────────┘
```

## Safety Features

✅ **Kill Switches**
- Daily loss limit
- Max trades per day
- Consecutive loss limit

✅ **Circuit Breakers**
- API error monitoring
- WebSocket disconnect detection
- Slippage violation tracking

✅ **Pre-Trade Checks**
- Position sizing limits
- Spread filters
- Edge requirement validation

✅ **Paper Mode Default**
- No real money at risk
- Realistic simulation
- Full feature testing

## Performance Expectations

**Realistic expectations**:
- Win rate: 55-65% (scalping typical)
- Avg win: Small (0.2-0.5%)
- Avg loss: Slightly larger (0.3-0.6%)
- Daily trades: 10-30 (depends on market conditions)

**This is NOT a guarantee**:
- Markets are unpredictable
- Past performance ≠ future results
- The strategy is a REFERENCE implementation
- Profitability requires tuning and favorable conditions

## Getting Help

1. **Check logs**: `tail -f logs/scalper.log`
2. **Review metrics**: http://localhost:8000/metrics
3. **Validate config**: `bot validate`
4. **Check status**: `bot status`
5. **Read docs**: `docs/architecture.md`

## Disclaimer

This software is provided AS-IS for educational purposes. **You are solely responsible for any losses.** Cryptocurrency trading is highly risky. The framework enforces cost-awareness and risk controls but does NOT guarantee profitability.

Only trade with capital you can afford to lose.

---

**Happy (paper) trading! 🚀**
