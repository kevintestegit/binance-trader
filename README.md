# binance-trader

Plataforma **educacional** para estudo de estratégias no **Binance Spot**:

- Coleta de dados públicos  
- Indicadores EMA (Decimal)  
- Sinais (`ema_cross_9_21`)  
- Backtesting **sem look-ahead bias**  
- Simulação local (`PaperBroker`)  
- RiskManager + Kill Switch  
- API FastAPI + Dashboard  

> **AVISO FORTE:** sistema educacional.  
> **Não opera com dinheiro real.**  
> Não existe `RealBroker`. Não há Futures, margem ou alavancagem.  
> Desempenho passado **não** garante resultados futuros.

---

## Stack

- Python 3.11+  
- FastAPI + Uvicorn  
- SQLAlchemy 2.0 async  
- SQLite local · PostgreSQL opcional  
- Pydantic Settings · HTTPX · Decimal em todo caminho financeiro  

---

## Setup local (Windows, **sem Docker**)

### Caminho com acento (`Área de Trabalho`)

```powershell
cd "$env:USERPROFILE\OneDrive\Área de Trabalho\binance-trader"
powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
```

Isso cria junction `C:\dev\binance-trader` e venv em `%USERPROFILE%\.venvs\binance-trader`.

### Ou setup manual (pasta sem acento)

```bash
python -m venv .venv
# Windows: .\.venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -U pip
pip install -e ".[dev]"
copy .env.example .env   # ou: cp .env.example .env
python scripts/check_environment.py
```

### Subir API + dashboard

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

| URL | Descrição |
|-----|-----------|
| http://127.0.0.1:8000/ | Dashboard |
| http://127.0.0.1:8000/health | Health |
| http://127.0.0.1:8000/docs | OpenAPI |

---

## Configurar `.env`

```env
# Banco local (padrão)
DATABASE_URL=sqlite+aiosqlite:///./data/trader.db

# Segurança (mantenha assim até querer paper ativo)
TRADING_ENABLED=false
REAL_TRADING_ENABLED=false

INITIAL_PAPER_BALANCE=10000.00
MAX_POSITION_PERCENT=0.10
STOP_LOSS_PERCENT=0.02
TAKE_PROFIT_PERCENT=0.04
```

Valores monetários e percentuais devem ser **strings decimais** (nunca float no código).

---

## Coletar candles

```bash
python scripts/collect_candles.py --symbol BTCUSDT --interval 1h --limit 500
```

Ou via API: `POST /api/market/collect` com body JSON  
`{"symbol":"BTCUSDT","interval":"1h","limit":500}`.

---

## Rodar backtest

```bash
python scripts/run_backtest.py --symbol BTCUSDT --interval 1h --fast 9 --slow 21 --capital 10000
```

Gera em `data/output/`:

- `backtest_*_*.json` — resultado completo  
- `backtest_*_*_trades.csv` — operações  
- `backtest_*_*_metrics.json` — métricas + disclaimer  

Motor:

- Sinal no candle **N** → execução na **abertura** do candle **N+1**  
- Taxa + slippage no mesmo modelo do PaperBroker  
- RiskManager no caminho de fill  
- Sem look-ahead bias  

---

## Ativar agente (paper local)

```env
EXECUTION_MODE=paper
TRADING_ENABLED=true
REAL_TRADING_ENABLED=false
BOT_POLL_SECONDS=15
```

Dashboard → **Start agente**, ou:

```bash
curl -X POST http://127.0.0.1:8000/api/bot/start-paper
curl http://127.0.0.1:8000/api/agent/live
```

## Binance Spot Testnet (API real, saldo fake)

Ver [docs/testnet.md](docs/testnet.md). Resumo:

```env
EXECUTION_MODE=testnet
TRADING_ENABLED=true
REAL_TRADING_ENABLED=false
BINANCE_TESTNET_BASE_URL=https://testnet.binance.vision
BINANCE_API_KEY=...
BINANCE_API_SECRET=...
BOT_INTERVAL=1m
BOT_POLL_SECONDS=15
```

Chaves em https://testnet.binance.vision (não é dinheiro real).  
Mainnet real-money **continua proibido**.

---

## Makefile (opcional)

```bash
make check      # ambiente + segurança
make collect    # candles
make backtest   # backtest
make run        # uvicorn
make test       # pytest
```

---

## Preparar VM (Docker / PostgreSQL)

Local **não** exige Docker. Para VM futura:

```bash
# Ajuste compose.yaml se necessário
docker compose up --build
```

Variáveis:

```env
DATABASE_URL=postgresql+asyncpg://trader:trader@db:5432/binance_trader
REAL_TRADING_ENABLED=false
TRADING_ENABLED=false
```

Arquivos: `Dockerfile`, `compose.yaml`.

---

## Documentação

| Doc | Conteúdo |
|------|----------|
| [docs/architecture.md](docs/architecture.md) | Camadas e fluxos |
| [docs/security.md](docs/security.md) | Portões, kill switch, sem RealBroker |
| [docs/risk-management.md](docs/risk-management.md) | Ordem das regras e fórmulas |

---

## Testes

```bash
pytest tests -v
```

---

## Licença

MIT — ver [LICENSE](LICENSE).

**Disclaimer:** software educacional. Trading de criptoativos envolve risco de perda.  
Não use este código para operar capital real.
