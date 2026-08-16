# binance-trader

Plataforma de **trading algorítmico** para **Binance Spot** com três modos de operação:

| Modo | Execução | Dinheiro | Ideal para |
|------|----------|----------|------------|
| **Paper** | Simulação local | 💸 Fake | Desenvolvimento e testes |
| **Testnet** | Binance Testnet API | 💸 Fake | Validação com Exchange real |
| **Live** | Binance Mainnet | 💵 **Real** | Trading ao vivo |

### Funcionalidades

- Coleta de dados públicos (candles OHLCV)
- Indicadores EMA (Decimal — sem float em valores financeiros)
- Estratégia EMA Cross com filtros de qualidade (RSI, tendência, volume)
- **Agente autônomo**: escolhe sozinho qual estratégia opera cada par e negocia uma watchlist multi-par
- Backtesting **sem look-ahead bias** (sinal na barra N → execução na abertura N+1)
- Sistema completo de gerenciamento de risco (10 regras)
- RiskManager + Kill Switch
- API FastAPI completa + Dashboard em tempo real
- Suporte a múltiplos pares (ranking de universo USDT)
- Notificações Telegram
- SQLite local / PostgreSQL opcional

---

## 🧠 Agente Autônomo

Desde a v-autônoma o agente não é mais um robô de estratégia única — ele **decide sozinho**:

| Capacidade | Como funciona |
|------------|---------------|
| **Seleção de estratégia** | A cada `AGENT_REVIEW_MINUTES`, roda backtests sem look-ahead de todos os candidatos (EMA Cross base + variantes, Donchian 55/20 e 20/8, Mean Reversion RSI) sobre as últimas `AGENT_BACKTEST_BARS` barras de cada par e adota a vencedora |
| **Memória de performance** | PnL realizado live por (par, estratégia) persistido em `data/agent_memory.json` — estratégias que funcionam de verdade ganham bônus; as que sangram levam penalidade (limitado a ±10%) |
| **Histerese anti-thrash** | Um desafiante só toma o lugar da estratégia incumbente se superar o score dela + `AGENT_SWITCH_MARGIN_PCT` pontos, com no mínimo `AGENT_MIN_TRADES` trades no backtest |
| **Watchlist multi-par** | Opera os `AGENT_WATCHLIST_SIZE` melhores pares do universo simultaneamente (posições abertas sempre permanecem na watchlist) |
| **Transparência** | `GET /api/agent/brain` mostra seleção por par, histórico de revisões e memória; `POST /api/agent/brain/review` força uma revisão |

**A autonomia nunca ultrapassa o risco**: o cérebro apenas escolhe o gerador de sinal — toda ordem continua passando pelo RiskManager (10 regras), kill switch e portões de segurança (`TRADING_ENABLED`, triplo opt-in para live).

```env
AGENT_AUTONOMOUS=true          # falso = comportamento legado (EMA fixa)
AGENT_REVIEW_MINUTES=240       # frequência da revisão por par
AGENT_SWITCH_MARGIN_PCT=1.5    # margem para trocar de estratégia
AGENT_WATCHLIST_SIZE=3         # pares operados simultaneamente
```

---

## Stack

- Python 3.11+
- FastAPI + Uvicorn
- SQLAlchemy 2.0 async
- SQLite local · PostgreSQL (Docker)
- Pydantic Settings · HTTPX · Decimal em todo caminho financeiro
- Alembic (migrations)

---

## Setup local

```bash
python -m venv .venv
source .venv/bin/activate   # Linux/macOS
# .\.venv\Scripts\Activate.ps1  # Windows
pip install -U pip
pip install -e ".[dev]"
cp .env.example .env
python scripts/check_environment.py
```

### Subir API + Dashboard

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

| URL | Descrição |
|-----|-----------|
| http://127.0.0.1:8000/ | Dashboard |
| http://127.0.0.1:8000/health | Health Check |
| http://127.0.0.1:8000/docs | OpenAPI (Swagger) |

---

## Configuração

### `.env` básico (desenvolvimento)

```env
# Banco local (padrão)
DATABASE_URL=sqlite+aiosqlite:///./data/trader.db

# Segurança — padrão desligado
TRADING_ENABLED=false
REAL_TRADING_ENABLED=false

# Capital paper inicial
INITIAL_PAPER_BALANCE=10000.00
MAX_POSITION_PERCENT=0.10
STOP_LOSS_PERCENT=0.02
TAKE_PROFIT_PERCENT=0.04
```

> ⚠️ Valores monetários e percentuais devem ser **strings decimais** (nunca float no código).

---

## Modos de Operação

### 1️⃣ Paper Trading (simulação local)

Modo padrão. Tudo roda localmente sem contato com a exchange.

```env
EXECUTION_MODE=paper
TRADING_ENABLED=true
REAL_TRADING_ENABLED=false
```

Dashboard → **Start agente**, ou via API:
```bash
curl -X POST http://127.0.0.1:8000/api/bot/start-paper
```

### 2️⃣ Testnet (API real, saldo fake)

Ordens reais enviadas para **Binance Spot Testnet** com fundos fictícios.  
Perfeito para validar a integração antes do dinheiro real.

```env
EXECUTION_MODE=testnet
TRADING_ENABLED=true
REAL_TRADING_ENABLED=false
BINANCE_TESTNET_BASE_URL=https://testnet.binance.vision
BINANCE_API_KEY=sua_chave_testnet
BINANCE_API_SECRET=sua_chave_secreta_testnet
```

1. Crie chaves em https://testnet.binance.vision
2. Use o faucet do site para obter BTC/USDT fictícios
3. Configure o `.env` e inicie o agente

Mais detalhes: [docs/testnet.md](docs/testnet.md)

### 3️⃣ Live Trading (dinheiro real) ⚠️

**ATENÇÃO:** Trading de criptoativos envolve **risco substancial de perda**.  
Este modo envia ordens reais para a **Binance Mainnet**.

Requer **triplo opt-in** por segurança:

```env
EXECUTION_MODE=live
TRADING_ENABLED=true
REAL_TRADING_ENABLED=true
LIVE_TRADING_ACK=I_UNDERSTAND_RISK
BINANCE_LIVE_API_KEY=sua_chave_mainnet
BINANCE_LIVE_API_SECRET=sua_chave_secreta_mainnet

# Parâmetros de risco
MAX_POSITION_PERCENT=0.05        # Máx 5% do equity por posição
STOP_LOSS_PERCENT=0.02           # Stop Loss 2%
TAKE_PROFIT_PERCENT=0.04         # Take Profit 4%
MAX_DAILY_LOSS_PERCENT=0.03      # Parar se perda diária > 3%
MAX_OPEN_POSITIONS=2             # Máximo 2 posições simultâneas
```

**Pré-requisitos:**
1. Conta na Binance com saldo real
2. API Keys criadas no [Painel API da Binance](https://www.binance.com/en/support/faq/how-to-create-api-keys-on-binance-360002502072)
3. Restrições de IP configuradas nas chaves API
4. Conexão estável com a internet

**Proteções integradas:**
- 🛑 **Kill Switch** — desliga tudo instantaneamente via API/dashboard
- 🚦 **RiskManager** — 10 regras avaliadas antes de cada ordem
- ⛔ **Stop Loss** obrigatório em toda posição
- 📉 **Limite de perda diária** — bot para automaticamente
- 🔒 **Triplo opt-in** — 3 flags necessárias para armar ordens reais

---

## Coletar candles

```bash
python scripts/collect_candles.py --symbol BTCUSDT --interval 1h --limit 500
```

Ou via API: `POST /api/market/collect` com body JSON
```json
{"symbol":"BTCUSDT","interval":"1h","limit":500}
```

---

## Rodar backtest

```bash
python scripts/run_backtest.py --symbol BTCUSDT --interval 1h --fast 9 --slow 21 --capital 10000
```

Gera em `data/output/`:
- `backtest_*_*.json` — resultado completo
- `backtest_*_*_trades.csv` — operações
- `backtest_*_*_metrics.json` — métricas

Motor:
- Sinal no candle **N** → execução na **abertura** do candle **N+1** (sem look-ahead)
- Taxa + slippage no mesmo modelo do PaperBroker
- RiskManager no caminho de fill

---

## Makefile

```bash
make check      # Valida ambiente e segurança
make collect    # Coleta candles
make backtest   # Executa backtest
make run        # Inicia servidor
make test       # Roda testes
make lint       # Ruff linting
make typecheck  # Mypy type checking
```

---

## Docker / PostgreSQL

```bash
docker compose up --build
```

Variáveis:
```env
DATABASE_URL=postgresql+asyncpg://trader:trader@db:5432/binance_trader
```

---

## Documentação

| Doc | Conteúdo |
|------|----------|
| [docs/architecture.md](docs/architecture.md) | Arquitetura e fluxos |
| [docs/security.md](docs/security.md) | Segurança e kill switch |
| [docs/risk-management.md](docs/risk-management.md) | Regras de risco e fórmulas |
| [docs/testnet.md](docs/testnet.md) | Setup do Testnet |

---

## Testes

```bash
pytest tests -v
```

---

## ⚠️ Aviso de Risco

**Trading de criptoativos envolve risco substancial de perda de capital.**  
Você pode perder **todo o seu dinheiro**. Nunca invista mais do que você pode perder.

- Desempenho passado **não** garante resultados futuros
- Backtests são simulados e não representam performance real
- Este software é fornecido "como está", sem garantias
- Você é o único responsável por suas decisões de trading

---

## Licença

MIT — ver [LICENSE](LICENSE).
