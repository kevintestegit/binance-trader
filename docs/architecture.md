# Architecture — binance-trader

## Purpose

Educational platform for studying **Binance Spot** strategies using **paper trading only**.

There is **no** real-order path, **no** Futures, **no** margin, **no** leverage.

## Layers

```text
┌─────────────────────────────────────────────────────────────┐
│  Presentation                                               │
│  FastAPI routes + Dashboard (HTML/CSS/JS)                   │
├─────────────────────────────────────────────────────────────┤
│  Application services                                       │
│  TradingLoop (paper) · scripts                              │
├──────────────┬──────────────┬───────────────────────────────┤
│ Strategies   │ RiskManager  │ PaperBroker (execution only)  │
│ (pure)       │ + KillSwitch │                               │
├──────────────┼──────────────┼───────────────────────────────┤
│ Market       │ Indicators   │ Domain (Decimal models)       │
│ collector    │ EMA (Decimal)│                               │
├──────────────┴──────────────┴───────────────────────────────┤
│ Exchange public REST │ Storage (SQLAlchemy async)           │
│ BinancePublicClient  │ SQLite local · PostgreSQL (VM)       │
└─────────────────────────────────────────────────────────────┘
```

| Package | Responsibility |
|---------|----------------|
| `app/domain` | Pure types: `Candle`, `Signal`, `Order`, `Position`, `RiskDecision` |
| `app/config` | Pydantic Settings + logging |
| `app/exchange` | Public market data only |
| `app/market` | Collector, repository, Decimal EMA |
| `app/strategies` | Pure signal generation (`EmaCrossStrategy`) |
| `app/risk` | Pre-trade gates + kill switch |
| `app/execution` | `PaperBroker` simulation |
| `app/backtesting` | Historical sim without look-ahead bias |
| `app/storage` | ORM models + async engine |
| `app/services` | Trading loop orchestration |
| `app/api` | REST + dashboard |

## Flow: signal → paper fill

```text
1. CandleCollector → public /api/v3/klines → Candle.from_binance_kline
2. CandleRepository.upsert_many (dedupe by symbol/interval/open_time)
3. EmaCrossStrategy.generate(candles) → Signal | None
   (no broker, no risk, no DB)
4. RiskManager.evaluate(signal, candle, equity, balance, positions, daily_pnl)
   → RiskDecision (quantity=0 if rejected)
5. Only if approved: PaperBroker.submit_order(...)
   → slippage + fee + balance/position update
6. Optional: persist RiskEvent / Order / Signal rows
```

## Backtest flow (no look-ahead)

```text
Signal computed on candle N (data ≤ N only)
  → queued as pending
  → filled at open of candle N+1
  → fees/slippage same model as PaperBroker
  → RiskManager consulted before each simulated fill
```

## Database choice

| Environment | Engine | URL example |
|-------------|--------|-------------|
| Local Windows | **SQLite** + aiosqlite | `sqlite+aiosqlite:///./data/trader.db` |
| VM / compose | **PostgreSQL** + asyncpg | `postgresql+asyncpg://trader:trader@db:5432/binance_trader` |

Code path is dialect-agnostic. `init_db()` creates tables on startup; Alembic files exist for future migrations.

## Safety

- Only `PaperBroker` exists
- `REAL_TRADING_ENABLED` is always rejected by risk
- `TRADING_ENABLED` defaults to `false`
- Kill switch has maximum priority
- Future AI assistants must only call risk + paper APIs — never invent a live broker
