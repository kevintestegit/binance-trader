# Security — binance-trader

## Primary rule

**This software never trades real money.**

| Control | Behavior |
|---------|----------|
| No `RealBroker` | Module/class does **not** exist |
| No signed Binance trading endpoints | Exchange client is public-only |
| No Futures / margin / leverage | Spot public data only |
| `REAL_TRADING_ENABLED` | Even if `true`, **RiskManager rejects** (`real_trading_not_supported`) |
| `TRADING_ENABLED` | Default `false` → all actionable trades rejected (`trading_disabled`) |
| Default broker | `PaperBroker` only |

## Safety gates

### `TRADING_ENABLED` (default: `false`)

Master switch for **paper** activity.

- `false` → RiskManager rejects BUY/SELL before any broker call  
- `true` → paper simulation allowed (still not real money)

### `REAL_TRADING_ENABLED` (default: `false`)

Must remain `false`.

- There is **no** implementation path to send live orders  
- RiskManager rule order step 3 always rejects if this flag is true  
- `scripts/check_environment.py` flags it as a failure

## Kill switch

Process-wide, thread-safe (`app/risk/kill_switch.py`):

| Method | Behavior |
|--------|----------|
| `activate(reason)` | Engages maximum-priority halt |
| `reset(confirm=True)` | Clears only when `confirm=True` |
| `is_active` | Current state |
| `status()` | Snapshot for API/dashboard |

API:

- `POST /api/bot/emergency-stop`
- `POST /api/bot/reset-emergency-stop`

While active, RiskManager returns `rule_violated=kill_switch` and the paper loop stops.

## Future AI / automation

Any future AI agent integrated into this system:

1. **Must not** invent or call a live trading API  
2. **Must** go through `RiskManager` before `PaperBroker`  
3. **Must not** store or request Binance API secrets for trading  
4. **Must** respect kill switch and `TRADING_ENABLED`

Public market data does not require API keys.

## Secrets

| Variable | Required? | Notes |
|----------|-----------|-------|
| Binance API key/secret | **No** | Not used |
| `TELEGRAM_BOT_TOKEN` | Optional | Masked via `Settings.masked_dict()` |
| DB password | Only for PostgreSQL | Prefer secrets manager on VMs |

Copy `.env.example` → `.env`. Never commit `.env`.

## Network surface

- Default bind: `127.0.0.1:8000` (local)  
- Docker may expose `0.0.0.0:8000` — put auth/TLS in front if internet-facing  
- Outbound: Binance public REST + optional Telegram  

## Incident response (paper)

1. `POST /api/bot/emergency-stop`  
2. `POST /api/bot/stop`  
3. Inspect logs / `risk_events` / dashboard  
4. Reset emergency only after review  

## Disclaimer

Educational software. Cryptocurrency markets involve substantial risk of loss.  
Do not use this codebase to operate real capital.
