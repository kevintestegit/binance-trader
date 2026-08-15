# Risk management

Limits apply to all execution modes (paper, testnet, live).  
Percentages are configurable defaults — **not** financial advice.

## Evaluation order (`RiskManager.evaluate`)

Mandatory sequence — first match rejects:

| # | Rule | `rule_violated` |
|---|------|-----------------|
| 1 | Kill switch active | `kill_switch` |
| 2 | `TRADING_ENABLED=false` | `trading_disabled` |
| 3 | Live mode validation (if `EXECUTION_MODE=live`) | `live_not_armed` / `live_ack_missing` |
| 4 | Signal is HOLD | `signal_hold` |
| 5 | Candle missing / not closed / too old | `candle_missing` / `candle_not_closed` / `candle_stale` |
| 6 | Max open positions (new BUY) | `max_open_positions` |
| 7 | Daily loss limit | `max_daily_loss` |
| 8 | Max orders per hour | `max_orders_per_hour` |
| 9 | No martingale / average-down (second BUY same symbol) | `no_martingale` |
| 10 | Position sizing (Decimal, `ROUND_DOWN`) + SL/TP | approve or `insufficient_balance` / `zero_quantity` |

On rejection: `RiskDecision.quantity = Decimal("0")`.

## Configuration (defaults)

| Setting | Default | Meaning | Live recommendation |
|---------|---------|---------|---------------------|
| `MAX_POSITION_PERCENT` | `0.12` | Max % of equity per position | Start at `0.02` (2%) |
| `MAX_DAILY_LOSS_PERCENT` | `0.03` | Halt if daily loss ≥ % of equity | Keep at `0.03` or lower |
| `MAX_OPEN_POSITIONS` | `3` | Concurrent position limit | Start at `1` |
| `STOP_LOSS_PERCENT` | `0.015` | SL below entry (long) | Keep |
| `TAKE_PROFIT_PERCENT` | `0.045` | TP above entry (long) | Adjust as needed |
| `MAX_ORDERS_PER_HOUR` | `12` | Rate limit | Keep |
| `MAX_CANDLE_AGE_SECONDS` | `7200` | Stale data protection | Keep |
| `PAPER_FEE_PERCENT` | `0.001` | 0.10% fee on notional | Adjust to real Binance fee |
| `PAPER_SLIPPAGE_PERCENT` | `0.0005` | ~0.05% adverse slippage | Adjust based on liquidity |

## Formulas (Decimal)

### Position size (BUY)

```text
max_notional = equity × MAX_POSITION_PERCENT
affordable   = min(max_notional, quote_balance)
quantity     = floor(affordable / price, 8 dp)   # ROUND_DOWN
```

### ATR-based sizing (optional)

When `BOT_ATR_SIZING=true`, position size scales inversely with volatility:
```text
scale = ATR_REF_PERCENT / ATR_PERCENT   # higher volatility → smaller size
pos_pct = MAX_POSITION_PERCENT × scale   # clamped to [25%, 100%]
```

### Stop-loss / take-profit (long)

```text
stop_loss_price   = entry × (1 − STOP_LOSS_PERCENT)
take_profit_price = entry × (1 + TAKE_PROFIT_PERCENT)
```

### Daily loss

```text
max_daily_loss = equity × MAX_DAILY_LOSS_PERCENT
reject if daily_pnl < 0 and |daily_pnl| ≥ max_daily_loss
```

### Paper fill costs (broker / backtest)

```text
buy_fill  = ref_price × (1 + slippage_rate)
sell_fill = ref_price × (1 − slippage_rate)
fee       = notional_after_slippage × PAPER_FEE_PERCENT
```

## Who decides what

| Component | Decides risk? | Places orders? |
|-----------|--------------|----------------|
| Strategy | No | No |
| RiskManager | **Yes** | No |
| PaperBroker | No | Simulated only |
| TestnetBroker | No | Testnet |
| LiveBroker | No | **Mainnet** (real money) |
| BacktestEngine | Uses RiskManager | Simulated |

## Important caveats

- Slippage/fees are simplified in paper mode — real slippage depends on order book depth
- There are no partial fill simulations
- Backtests are **not** predictive
- Past performance does not guarantee future results
- Real trading has additional risks: exchange downtime, network issues, slippage, liquidity gaps

## Kill switch

Highest priority — see [security.md](security.md).
