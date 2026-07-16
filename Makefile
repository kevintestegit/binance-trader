.PHONY: help install install-dev run collect backtest check test lint typecheck migrate migrate-new clean env

help:
	@echo "binance-trader — educational paper trading only (NO real money)"
	@echo ""
	@echo "  make env           Copy .env.example -> .env if missing"
	@echo "  make install       Install runtime dependencies"
	@echo "  make install-dev   Install with dev tools"
	@echo "  make check         Validate environment / safety gates"
	@echo "  make collect       Collect public candles (BTCUSDT 1h)"
	@echo "  make backtest      Run EMA cross backtest + export data/output"
	@echo "  make run           Start FastAPI (uvicorn --reload)"
	@echo "  make test          Run pytest"
	@echo "  make lint          Run ruff"
	@echo "  make typecheck     Run mypy"
	@echo "  make clean         Remove caches"

env:
	python -c "from pathlib import Path; p=Path('.env'); p.write_text(Path('.env.example').read_text(encoding='utf-8'), encoding='utf-8') if not p.exists() else print('.env already exists')"

install:
	python -m pip install -e .

install-dev:
	python -m pip install -e ".[dev]"

run:
	python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

collect:
	python scripts/collect_candles.py --symbol BTCUSDT --interval 1h --limit 500

backtest:
	python scripts/run_backtest.py --symbol BTCUSDT --interval 1h --fast 9 --slow 21

check:
	python scripts/check_environment.py

test:
	python -m pytest tests/ -v

lint:
	python -m ruff check app tests scripts

typecheck:
	python -m mypy app

migrate:
	python -m alembic upgrade head

migrate-new:
	python -m alembic revision --autogenerate -m "$(m)"

clean:
	python -c "import pathlib, shutil; [shutil.rmtree(p, ignore_errors=True) for p in pathlib.Path('.').rglob('__pycache__')]"
	python -c "import shutil; shutil.rmtree('.pytest_cache', ignore_errors=True); shutil.rmtree('.mypy_cache', ignore_errors=True); shutil.rmtree('.ruff_cache', ignore_errors=True)"
