# Security Best Practices

## API Key Management

### CRITICAL RULES

1. **NEVER commit API keys to version control**
   - Add `.env` to `.gitignore`
   - Use environment variables or secret managers

2. **Use API key restrictions on Binance**
   - Enable only "Spot Trading" permission
   - Disable "Withdrawal" permission (NOT NEEDED)
   - Enable IP whitelist if possible
   - Use separate keys for testnet and live

3. **Rotate keys regularly**
   - Change API keys every 30-90 days
   - Immediately rotate if compromised

4. **Use read-only keys for monitoring**
   - For reporting/analysis, create keys with only "Read" permission

### Creating Binance API Keys

**Live Trading:**
1. Log in to Binance → API Management
2. Create API Key
3. **Enable:** Spot Trading
4. **Disable:** Withdrawal, Margin, Futures
5. **Optional:** Set IP whitelist
6. Save API Key and Secret immediately (secret shown only once)

**Testnet:**
1. Visit https://testnet.binance.vision/
2. Log in with GitHub
3. Generate Test API Keys (fake money, no restrictions needed)

## Environment Variables

### Required for Testnet/Live

```bash
BINANCE_API_KEY=your_api_key
BINANCE_API_SECRET=your_api_secret
```

### Live Trading Safety Gates

```bash
LIVE_TRADING_ENABLED=false      # Must be true for live
LIVE_ACKNOWLEDGE_RISK=false     # Must be true (acknowledges risk)
```

**WARNING:** Setting these to `true` enables real money trading. Only do this after:
- Passing backtest profitability gates
- Passing paper trading profitability gates
- Understanding the risk of loss

## File Permissions

Protect configuration files:

```bash
# .env should not be world-readable
chmod 600 .env

# API credentials in environment
export BINANCE_API_KEY="..."
export BINANCE_API_SECRET="..."
```

## Network Security

### IP Whitelisting

**Highly Recommended for Live Trading:**

1. Determine your server's public IP:
   ```bash
   curl ifconfig.me
   ```

2. Add IP to Binance API Key restrictions
3. If using dynamic IP, consider VPN with static IP

### Firewall Rules

```bash
# Allow outbound HTTPS to Binance
# Block all unnecessary inbound traffic
# Allow inbound only for Prometheus metrics if needed (port 8000)
```

## Secret Management (Production)

For production deployments, consider:

### AWS Secrets Manager

```python
import boto3

client = boto3.client('secretsmanager')
response = client.get_secret_value(SecretId='binance/api-key')
api_key = response['SecretString']
```

### HashiCorp Vault

```python
import hvac

client = hvac.Client(url='http://vault:8200')
secret = client.secrets.kv.v2.read_secret_version(path='binance')
api_key = secret['data']['data']['api_key']
```

### Environment-Only (Minimal)

```bash
# In .bashrc or .zshrc (NOT .env in repo)
export BINANCE_API_KEY="xxx"
export BINANCE_API_SECRET="yyy"
```

## Logging Security

### DO NOT log secrets

The logging module is configured to **never log**:
- API keys
- API secrets
- Full account balances (logs masked values)

### Log Files

```bash
# Logs may contain trade data
chmod 600 logs/*.log

# Rotate and archive securely
logrotate /etc/logrotate.d/scalper
```

## Database Security

### SQLite (Default)

```bash
# Protect database file
chmod 600 data/scalper.db

# Backup encrypted
tar czf - data/scalper.db | gpg -e -r your@email.com > backup.tar.gz.gpg
```

### PostgreSQL (Optional)

```yaml
# Use SSL connections
database_url: postgresql://user:pass@localhost:5432/scalper?sslmode=require

# Strong password
# Network isolation
# Regular backups
```

## Risk Limits (Defense in Depth)

Even if API keys are compromised, risk limits protect you:

```bash
# Maximum daily loss ($20 default)
RISK_MAX_DAILY_LOSS=20

# Maximum per-trade notional ($200 default)
RISK_MAX_NOTIONAL_PER_TRADE=200

# Maximum daily trades
RISK_MAX_DAILY_TRADES=60
```

**Attacker with API access is still limited to:**
- Spot trading only (no withdrawals)
- Maximum $200 per trade
- Maximum 60 trades/day
- Auto-halts at $20 daily loss

## Incident Response

### If API Key is Compromised

1. **Immediately:**
   - Delete API key from Binance
   - Stop all bot instances
   - Review recent trades for unauthorized activity

2. **Investigate:**
   - Check trade logs: `data/trades.csv`
   - Review Binance trade history
   - Identify unauthorized trades

3. **Recover:**
   - Create new API key with restrictions
   - Update `.env` with new credentials
   - Restart bot with increased monitoring

### If Unauthorized Trades Detected

1. **Stop trading immediately:**
   ```bash
   # Kill bot process
   pkill -f "bot live"
   ```

2. **Cancel all open orders via Binance UI**

3. **Flatten positions if needed** (manual via Binance)

4. **Review logs and reconcile:**
   ```bash
   bot report --run-id <suspect_run_id>
   ```

## Deployment Security Checklist

### Before Live Trading

- [ ] API keys created with **Spot Trading only**
- [ ] Withdrawals **disabled** on API key
- [ ] IP whitelist enabled (if applicable)
- [ ] `.env` file has `chmod 600` permissions
- [ ] `.env` is in `.gitignore`
- [ ] Risk limits configured appropriately
- [ ] `LIVE_TRADING_ENABLED=false` initially
- [ ] Tested on testnet successfully
- [ ] Monitoring/alerting configured

### Regular Audits

- [ ] Review API key permissions monthly
- [ ] Rotate API keys quarterly
- [ ] Check for unauthorized trades weekly
- [ ] Verify risk limits are enforced
- [ ] Ensure no secrets in logs

## Additional Recommendations

1. **Use a dedicated machine/VM**
   - Isolated environment for trading
   - No web browsing or email on trading machine

2. **Enable 2FA on Binance account**
   - Protects account even if password leaked

3. **Monitor account activity**
   - Enable Binance email/SMS notifications
   - Review daily trading activity

4. **Use minimal permissions**
   - Bot runs as non-root user
   - No sudo access needed

5. **Backup securely**
   - Encrypt backups
   - Store off-site
   - Test recovery procedure

## Emergency Contacts

- **Binance Support:** https://www.binance.com/en/support
- **API Management:** https://www.binance.com/en/my/settings/api-management

---

**Security is your responsibility. This framework provides tools, but you must use them correctly.**

If you discover a security vulnerability in the framework itself, please report it privately via GitHub Security Advisories.
