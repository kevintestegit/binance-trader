# Security — binance-trader

## Safety architecture

The platform has **multiple layers of protection** to prevent accidental or unauthorized trading.

| Layer | Mechanism |
|-------|-----------|
| Default state | `TRADING_ENABLED=false` — nothing trades until explicitly enabled |
| Live opt-in | Triple flag: `EXECUTION_MODE=live` + `REAL_TRADING_ENABLED=true` + `LIVE_TRADING_ACK=I_UNDERSTAND_RISK` |
| Host allowlist | Live mode only allows `api.binance.com`, `api1-3.binance.com` — no arbitrary endpoints |
| RiskManager | 10-rule mandatory check before every order (all modes) |
| Kill switch | Maximum priority halt — overrides everything while active |
| Stop loss | Mandatory on every new position |
| Daily loss limit | Bot auto-stops if daily PnL exceeds configured threshold |
| Max positions | Hard cap on concurrent positions |

## Safety gates

### `TRADING_ENABLED` (default: `false`)

Master switch for **all** order activity (paper, testnet, and live).

- `false` → RiskManager rejects every BUY/SELL signal
- `true` → orders may be placed according to execution mode

### `REAL_TRADING_ENABLED` (default: `false`)

Must only be `true` together with `EXECUTION_MODE=live`.

- Without live mode: RiskManager rejects with `real_trading_misconfigured`
- With live mode: enables real-money order placement on Binance Mainnet

### `LIVE_TRADING_ACK` (default: `""`)

Explicit acknowledgment string: `LIVE_TRADING_ACK=I_UNDERSTAND_RISK`

Required to arm the LiveBroker. Prevents accidental live trading from a misconfigured `.env`.

## Execution mode validation

The `Settings` class validates configuration at startup:

| Scenario | Result |
|----------|--------|
| `REAL_TRADING_ENABLED=true` + `EXECUTION_MODE=paper` | ❌ App refuses to start |
| `EXECUTION_MODE=live` + no keys | ❌ Start rejected with error |
| `EXECUTION_MODE=live` + triple opt-in | ✅ Orders go to Binance Mainnet |
| `EXECUTION_MODE=testnet` + wrong host | ❌ App refuses to start |

## Kill switch

Process-wide, thread-safe (`app/risk/kill_switch.py`):

| Method | Behavior |
|--------|----------|
| `activate(reason)` | Engages maximum-priority halt |
| `reset(confirm=True)` | Only clears when `confirm=True` (prevents accidental reset) |
| `is_active` | Current state |
| `status()` | Snapshot for API/dashboard |

API:

- `POST /api/bot/emergency-stop` — activate kill switch + stop agent
- `POST /api/bot/reset-emergency-stop` — reset (requires confirm)

While active, the RiskManager returns `rule_violated=kill_switch` and all trading stops.

## Incident response

1. `POST /api/bot/emergency-stop` — immediately halts everything
2. Inspect logs, `risk_events`, and dashboard
3. Review positions manually on Binance if live mode
4. Identify root cause before resetting kill switch
5. `POST /api/bot/reset-emergency-stop` — only after review

## Network security

- Default bind: `127.0.0.1:8000` (localhost only)
- Docker may expose `0.0.0.0:8000` — put auth/TLS in front if internet-facing
- Outbound: Binance REST API + optional Telegram
- API keys stored in `.env` only — never hardcoded

## Secrets management

| Variable | Required for live? | Notes |
|----------|-------------------|-------|
| `BINANCE_LIVE_API_KEY` | ✅ Yes | Masked in logs |
| `BINANCE_LIVE_API_SECRET` | ✅ Yes | Masked in logs |
| `BINANCE_API_KEY` | Only for testnet | Separate from mainnet keys |
| `TELEGRAM_BOT_TOKEN` | Optional | Masked in logs |
| DB password | Only for PostgreSQL | Prefer secrets manager on VMs |

## Recommended practices for live trading

1. **Use a dedicated Binance API key** with strict IP whitelist
2. **Start with small position sizes** (e.g., `MAX_POSITION_PERCENT=0.02`)
3. **Monitor the dashboard** during the first hours of live operation
4. **Test thoroughly with paper/testnet** before going live
5. **Keep the kill switch accessible** (dashboard bookmark, API script)
6. **Use a stable internet connection** or VPS
7. **Set realistic stop losses** — markets can move fast

## Disclaimer

Cryptocurrency markets involve substantial risk of loss.  
You can lose **all** of your invested capital.  
This software is provided "as is" — use at your own risk.
