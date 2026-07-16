# Binance Spot Testnet (fake funds, real API)

This app can run in **`EXECUTION_MODE=testnet`**: it sends **real HTTP orders** to
**Binance Spot Testnet**, with **fake balances**. It is **not** mainnet and **not** real money.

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

## What you will see (real-time)

- Dashboard feed: signals (BUY/SELL/HOLD), risk decisions, fills  
- Metrics: iterations, fills, risk blocks  
- Chart: public klines (testnet or mainnet public URL)  
- Orders hit **testnet** only (`TestnetBroker`)

## Hard safety

| Rule | Result |
|------|--------|
| `REAL_TRADING_ENABLED=true` | App refuses to start / rejects |
| Order host must be `testnet.binance.vision` | Mainnet blocked in code |
| No `RealBroker` | Does not exist |

## Disclaimer

Testnet liquidity and prices can differ from production.  
Educational use only. Past / testnet results do not predict live trading.
