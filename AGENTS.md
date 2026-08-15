# AGENTS.md

Algorithmic trading platform for Binance Spot (FastAPI + SQLAlchemy 2.0 async). Three modes: `paper` (local sim), `testnet` (fake funds), `live` (real money mainnet). No futures/margin/leverage.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
python scripts/check_environment.py
```

## Commands

```bash
make test        # pytest tests/ (all offline, ~90 tests, no network)
make lint        # ruff check app tests scripts (line-length 100, E501 ignored)
make typecheck   # mypy app — STRICT: disallow_untyped_defs, every def in app/ needs types
make migrate     # alembic upgrade head
make migrate-new # alembic revision --autogenerate -m "$(m)"
make run         # uvicorn app.main:app --reload :8000
```

- mypy excludes `tests`, `scripts`, `migrations`.
- CI has no workflow files; `make test && make lint && make typecheck` is the whole gate (all green).
- `scripts/` imports `app` after a `sys.path` bootstrap — `E402` is ignored per-file in pyproject.
- `init_db()` auto-creates tables; lifespan also runs `prune_old_data()` (signals/snapshots > 7d, candles > 30d) — new data tables get pruned there too.

## Money and safety (non-negotiable)

- **All monetary/percentage values are `Decimal` parsed from strings. Never `float`.** `app/config/settings.py` raises on float money input. Use `Decimal("0.001")`, not `0.001`.
- Safety gates default `false`: `TRADING_ENABLED`, `REAL_TRADING_ENABLED`. Live mode requires triple opt-in (`EXECUTION_MODE=live` + `REAL_TRADING_ENABLED=true` + `LIVE_TRADING_ACK=I_UNDERSTAND_RISK`); testnet base URL is host-allowlisted (`testnet.binance.vision` only). Never relax these defaults. Keep them true in `tests/conftest.py` env-forcing block if you add one.
- `Settings` is an `lru_cache` singleton via `get_settings()` — `get_settings.cache_clear()` before/after tests (autouse fixture already does it; do the same anywhere you construct `Settings()` directly).
- `PaperBroker` is a module-level singleton — call `reset_paper_broker()` in tests (see `tests/conftest.py:96`).

## Architecture

- Entrypoint `app/main.py` (`create_app` + lifespan: `init_db()` auto-creates tables via `Base.metadata.create_all`; agent loop auto-starts only if `bot_auto_start`/`bot_enabled` AND `trading_enabled`).
- Signal→fill flow: collector → repo upsert (dedup symbol/interval/open_time) → `EmaCrossStrategy.generate` (pure, Decimal) → `RiskManager.evaluate` → broker (`PaperBroker`/`TestnetBroker`/`LiveBroker` via factory).
- Backtest convention — **no look-ahead**: signal computed on candle N, filled at open of candle N+1, with fees/slippage matching PaperBroker. Keep this invariant in any backtest change.
- Full details: `docs/architecture.md`, `docs/risk-management.md`, `docs/security.md`, `docs/money-flow.md`.

## Tests

- All offline: API tests use `httpx.ASGITransport`, no external calls. `tests/test_find_edge.py` explicitly avoids network.
- `tests/conftest.py` sets safe env vars BEFORE app imports (top of file) and uses a throwaway SQLite file (`tests/test_trader.db`, recreated per fixture). `db_session` fixture uses `create_all`, not Alembic — schema changes to ORM models must be reflected there or new tests fail.
- pytest config: `asyncio_mode = "auto"`, no `asyncio` marks needed.

## Conventions

- Code, comments, and commit messages in English (conventional commits: `feat(agent): ...`, `fix(dashboard): ...`). README/docs are PT-BR — leave them that way.
- Reuse `Candle.from_binance_kline` for exchange data; domain models in `app/domain` are pure and use Decimal.
- `scripts/` contains one-off CLI tools: `collect_candles.py`, `collect_history.py` (deep history, paginated, for research), `run_backtest.py`, `walk_forward.py` (OOS validation with bootstrap p-value — the anti-overfit gate; see `app/backtesting/walkforward.py`), `find_edge.py` (network sweep, paper only, measures historical edge), `check_environment.py`. Scripts run against local `.env`.
