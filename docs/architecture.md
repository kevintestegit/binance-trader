# Architecture — binance-trader

## Purpose

Algorithmic trading platform for **Binance Spot** supporting three execution modes:
**Paper** (local simulation), **Testnet** (exchange API, fake funds), and **Live** (real money mainnet).

There is **no** Futures, **no** margin, **no** leverage.

## Layers

```text
┌──────────────────────────────────────────────────────────────┐
│  Presentation                                                │
│  FastAPI routes + Dashboard (HTML/CSS/JS)                    │
├──────────────────────────────────────────────────────────────┤
│  Application services                                        │
│  TradingLoop (paper/testnet/live) · scripts                  │
├──────────────┬──────────────┬────────────────────────────────┤
│ Strategies   │ RiskManager  │ Brokers                        │
│ (pure)       │ + KillSwitch │ Paper · Testnet · Live         │
├──────────────┼──────────────┼────────────────────────────────┤
│ Market       │ Indicators   │ Domain (Decimal models)        │
│ collector    │ EMA (Decimal)│                                │
├──────────────┴──────────────┴────────────────────────────────┤
│ Exchange REST + Signed Clients │ Storage (SQLAlchemy async)  │
│ BinancePublic / Testnet / Live │ SQLite · PostgreSQL         │
└──────────────────────────────────────────────────────────────┘
```

## Package responsibilities

| Package | Responsibility |
|---------|---------------|
| `app/domain` | Pure types: `Candle`, `Signal`, `Order`, `Position`, `RiskDecision` |
| `app/config` | Pydantic Settings + logging |
| `app/exchange` | Public market data + signed clients (testnet/live) |
| `app/market` | Collector, repository, Decimal EMA indicators |
| `app/strategies` | Pure signal generation (`EmaCrossStrategy`) |
| `app/risk` | Pre-trade gates + kill switch |
| `app/execution` | `PaperBroker`, `TestnetBroker`, `LiveBroker` |
| `app/backtesting` | Historical sim without look-ahead bias |
| `app/storage` | ORM models + async engine |
| `app/services` | Trading loop orchestration |
| `app/api` | REST + dashboard |

## Flow: signal → fill

### Paper/Backtest

```text
1. CandleCollector → public /api/v3/klines → Candle.from_binance_kline
2. CandleRepository.upsert_many (dedup by symbol/interval/open_time)
3. EmaCrossStrategy.generate(candles) → Signal | None
4. RiskManager.evaluate(...) → RiskDecision
5. PaperBroker.submit_order(...) → simulated fill with slippage + fee
```

### Live (real money)

```text
1-4. Same market data + signal + risk flow
5. LiveBroker.submit_order(...) → BinanceSignedClient.place_market_order(...)
   → Real fill from exchange matching engine
   → Balance/position updated from exchange response
   → Stop-loss/take-profit managed by bot loop (check_stops)
```

## Backtest flow (no look-ahead)

```text
Signal computed on candle N (data ≤ N only)
  → queued as pending
  → filled at open of candle N+1
  → fees/slippage same model as PaperBroker
  → RiskManager consulted before each simulated fill
```

## Execution modes

| Mode | Broker | Exchange | Risk | Money |
|------|--------|----------|------|-------|
| `paper` | `PaperBroker` | None (local sim) | Full | 💸 Fake |
| `testnet` | `TestnetBroker` | Binance Spot Testnet | Full | 💸 Fake |
| `live` | `LiveBroker` | Binance Mainnet | Full | 💵 **Real** |

## Database

| Environment | Engine | URL |
|-------------|--------|-----|
| Local | **SQLite** + aiosqlite | `sqlite+aiosqlite:///./data/trader.db` |
| VM / Docker | **PostgreSQL** + asyncpg | `postgresql+asyncpg://trader:trader@db:5432/binance_trader` |

## Safety architecture

- Triple opt-in for live mode (`EXECUTION_MODE=live` + `REAL_TRADING_ENABLED=true` + `LIVE_TRADING_ACK=I_UNDERSTAND_RISK`)
- `TRADING_ENABLED=false` by default (prevents accidental order placement)
- Kill switch has maximum priority across all modes
- Allowlisted mainnet hosts in settings validation
- RiskManager evaluates 10 rules before every order (paper, testnet, or live)
