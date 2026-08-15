# Binance Spot Testnet (fake funds, real API)

Use the Testnet to validate the full trading pipeline **before** going live with real money.

## Setup

1. Open https://testnet.binance.vision
2. Login (GitHub) and create **API Key + Secret**
3. Use the faucet on the site to get free test BTC/USDT
4. Put keys in `.env`:

```env
EXECUTION_MODE=testnet
TRADING_ENABLED=true
REAL_TRADING_ENABLED=false
BINANCE_TESTNET_BASE_URL=https://testnet.binance.vision
BINANCE_API_KEY=your_testnet_key
BINANCE_API_SECRET=your_testnet_secret
BOT_SYMBOL=BTCUSDT
BOT_INTERVAL=1m
BOT_POLL_SECONDS=15
```

5. Restart the app and click **Start agente** on the dashboard
   or `POST /api/bot/start-paper`

## What you get

- Dashboard feed: signals (BUY/SELL/HOLD), risk decisions, fills
- Metrics: iterations, fills, risk blocks
- Chart: public klines
- Orders hit **testnet** only (`TestnetBroker`)
- Testnet balances are simulated — no real money at risk

## Safety

| Rule | Result |
|------|--------|
| Order host must be `testnet.binance.vision` | Mainnet blocked in code |
| `REAL_TRADING_ENABLED=true` without `EXECUTION_MODE=live` | Rejected |

## Before going live

Use testnet to validate:
1. ✅ API connectivity and authentication
2. ✅ Signal generation and risk decisions
3. ✅ Order placement and fill flow
4. ✅ Stop-loss and take-profit execution
5. ✅ Dashboard monitoring works
6. ✅ Kill switch behavior

## Disclaimer

Testnet liquidity and prices may differ from production.  
Past performance does not guarantee future results.
