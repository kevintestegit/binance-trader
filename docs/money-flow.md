# Money Flow — binance-trader

## Modelo: API Binance (sem custódia)

O dinheiro **nunca entra na plataforma**. A plataforma apenas **envia ordens** para a
conta do usuário na Binance via API. O saldo permanece na exchange o tempo todo.

```
┌──────────────────────────────────────────────────────────────────┐
│                      USUÁRIO                                      │
│                                                                  │
│  ┌───────────────────┐           ┌──────────────────────────┐    │
│  │  Conta Binance     │           │  binance-trader          │    │
│  │                    │           │                          │    │
│  │  USDT: 10.000,00  │◄─────────►│  LiveBroker              │    │
│  │  BTC: 0,5         │   API     │  BinanceLiveSignedClient │    │
│  │                    │   HMAC    │                          │    │
│  │  Ordem de Compra  │──────────►│  RiskManager (aprova)    │    │
│  │  Ordem de Venda   │◄──────────│  TradingLoop (executa)   │    │
│  └───────────────────┘           └──────────────────────────┘    │
│                                                                  │
│  Chaves API (na Binance):                                        │
│  - Criadas pelo usuário no painel da Binance                     │
│  - Restritas por IP (whitelist)                                  │
│  - Permissão apenas de trading (sem saque)                       │
│                                                                  │
│  Configuração (.env):                                            │
│  EXECUTION_MODE=live                                             │
│  TRADING_ENABLED=true                                            │
│  REAL_TRADING_ENABLED=true                                       │
│  LIVE_TRADING_ACK=I_UNDERSTAND_RISK                              │
│  BINANCE_LIVE_API_KEY=xxx                                        │
│  BINANCE_LIVE_API_SECRET=xxx                                     │
└──────────────────────────────────────────────────────────────────┘
```

---

## Fluxo Completo do Dinheiro

### 1. Preparação (offline, feita pelo usuário)

```
Usuário → Cria conta na Binance
       → Deposita fundos (PIX, TED, cripto)
       → Cria API Key (painel Binance → API Management)
       → Restringe IP da API Key
       → Desabilita permissão de saque na API Key
       → Copia Key + Secret para .env da plataforma
```

### 2. Conexão (startup da plataforma)

```
Settings._validate_execution_safety()
  ├── Verifica EXECUTION_MODE=live
  ├── Verifica REAL_TRADING_ENABLED=true
  ├── Verifica LIVE_TRADING_ACK=I_UNDERSTAND_RISK
  ├── Verifica host em allowlist (api.binance.com)
  └── OK → LiveBroker criado com sucesso
```

### 3. Ciclo de Trading

```
TradingLoop._iteration()
  │
  ├── CandleCollector → /api/v3/klines (público, sem chave)
  ├── EmaCrossStrategy.generate(candles) → Signal
  │
  ├── RiskManager.evaluate()
  │    ├── Regra 1: Kill switch ativo?
  │    ├── Regra 2: TRADING_ENABLED?
  │    ├── Regra 3: Live mode armed?
  │    ├── Regra 4-9: Hold, candle, posições, daily loss, etc
  │    └── Regra 10: Sizing + SL/TP → RiskDecision
  │
  ├── Se aprovado:
  │    └── LiveBroker.submit_order()
  │         ├── BinanceLiveSignedClient.place_market_order()
  │         │    ├── HMAC SHA256 signature
  │         │    ├── POST /api/v3/order
  │         │    ├── Params: symbol, side, quantity, type=MARKET
  │         │    └── Response: fillPrice, executedQty, fills[], fee
  │         │
  │         ├── Order.mark_filled(fill_price, qty, fee)
  │         ├── Position atualizada (tracking local)
  │         └── _persist() → DB (Orders, Positions, AccountSnapshot)
  │
  └── check_stops() → SL/TP baseado em mark price
```

### 4. Sincronização com a Binance

O `LiveBroker` consulta o saldo real da Binance em cada ciclo:

| Método | Fonte | Frequência |
|--------|-------|------------|
| `get_balance()` | `GET /api/v3/account` | A cada iteração |
| `get_positions()` | Cache local + DB | Atualizado após cada fill |
| `get_equity()` | Saldo + mark-to-market | A cada iteração |
| `check_stops()` | Preço atual via ticker | A cada iteração |

---

## Segurança do Dinheiro

### Camadas de Proteção

| Camada | Mecanismo | Descrição |
|--------|-----------|-----------|
| 🏦 **Exchange** | API Key restrita | Chave sem permissão de saque — mesmo se vazar, não consegue retirar fundos |
| 🔐 **API** | HMAC SHA256 | Todas as requisições assinadas com timestamp + recvWindow |
| 🚦 **Triplo opt-in** | 3 flags | `EXECUTION_MODE=live` + `REAL_TRADING_ENABLED=true` + `LIVE_TRADING_ACK` |
| 🛑 **Kill Switch** | Prioridade máxima | Desliga tudo instantaneamente via dashboard ou API |
| 📋 **RiskManager** | 10 regras | Avaliado antes de CADA ordem — SL obrigatório, limite de perda diária |
| 🔒 **Host allowlist** | `api.binance.com` | Apenas hosts autorizados recebem requisições signed |
| ⏱️ **Rate limiting** | `MAX_ORDERS_PER_HOUR` | Previne flood de ordens |
| 📊 **Dashboard** | Monitoramento | Feed ao vivo de todas as decisões e ordens |
| 📝 **Audit trail** | DB persistente | Todas as ordens, sinais e eventos de risco registrados |

### O que a API Key NÃO pode fazer

Por segurança, a chave API deve ser criada na Binance com **apenas** permissão de trading:

| Permissão | Necessária? | Risco se habilitada |
|-----------|-------------|-------------------|
| **Enable Trading** | ✅ Sim | — |
| **Enable Withdrawals** | ❌ **NÃO** | Alguém pode roubar seus fundos |
| **Enable Margin** | ❌ **NÃO** | Perdas podem exceder o saldo |
| **Enable Futures** | ❌ **NÃO** | Alavancagem aumenta risco |
| **Read-only** | ✅ Sim (adicional) | Para consultar saldo sem trading |

> ⚠️ **REGRRA DE OURO:** A chave usada pela plataforma **nunca** deve ter permissão de saque.

---

## Riscos e Mitigações

| Risco | Probabilidade | Impacto | Mitigação |
|-------|--------------|---------|-----------|
| **Erro de estratégia** | Média | Alto | Testar exaustivamente em paper/testnet antes; começar com posições pequenas (1-2%) |
| **Slippage excessivo** | Baixa | Médio | Operar pares líquidos (BTC, ETH); configurar `PAPER_SLIPPAGE_PERCENT` realista |
| **Queda da Binance** | Baixa | Médio | Kill switch manual; monitorar dashboard |
| **API Key vazar** | Média | Alto | Restrição de IP na chave; sem permissão de saque |
| **Bug no código** | Média | Alto | Testes automatizados; RiskManager como barreira final |
| **Problema de rede** | Alta | Baixo | Timeout configurável; retry automático |
| **Perda diária excessiva** | Baixa | Alto | `MAX_DAILY_LOSS_PERCENT` — bot para sozinho |
| **Erro de timing (look-ahead)** | Muito baixa | Médio | Backtest engine validado sem look-ahead bias |

---

## Arquitetura de Componentes (Live Trading)

```
┌────────────────────────────────────────────────────────────────┐
│                    BINANCE-TRADER PLATFORM                      │
├────────────────────────────────────────────────────────────────┤
│                                                                │
│  ┌──────────────────────────────┐                              │
│  │       TradingLoop            │  ← Loop principal            │
│  │  (coleta → sinal → risco →  │                              │
│  │         → execução)         │                              │
│  └──────────────┬───────────────┘                              │
│                 │                                              │
│  ┌──────────────▼───────────────┐                              │
│  │       LiveBroker             │  ← Execução real             │
│  │  - submit_order()            │                              │
│  │  - check_stops()            │                              │
│  │  - get_balance()            │                              │
│  └──────────────┬───────────────┘                              │
│                 │                                              │
│  ┌──────────────▼───────────────┐                              │
│  │  BinanceLiveSignedClient     │  ← API signed                │
│  │  - HMAC SHA256               │                              │
│  │  - place_market_order()     │                              │
│  │  - get_account()            │                              │
│  │  - sync_time()              │                              │
│  └──────────────┬───────────────┘                              │
│                 │                                              │
│  ┌──────────────▼───────────────┐                              │
│  │   Binance Mainnet API       │  ← Exchange                  │
│  │   api.binance.com           │                              │
│  └──────────────────────────────┘                              │
│                                                                │
│  ┌──────────────────────────────┐                              │
│  │     RiskManager              │  ← Segurança                 │
│  │   (10 regras obrigatórias)  │                              │
│  └──────────────────────────────┘                              │
│                                                                │
│  ┌──────────────────────────────┐                              │
│  │     KillSwitch               │  ← Emergência                │
│  │   (prioridade máxima)       │                              │
│  └──────────────────────────────┘                              │
│                                                                │
│  ┌──────────────────────────────┐                              │
│  │     Database (SQLite/PG)     │  ← Persistência              │
│  │  Orders, Positions,         │                              │
│  │  AccountSnapshots, RiskLogs │                              │
│  └──────────────────────────────┘                              │
└────────────────────────────────────────────────────────────────┘
```

---

## Gaps para Produção (o que ainda falta)

O fluxo básico de dinheiro **já está implementado**. Abaixo, os itens que
recomendo para operar em produção com segurança:

| Item | Prioridade | Descrição | Arquivo |
|------|-----------|-----------|---------|
| 1. **✅ WebSocket** | ✅ **Implementado** | Preços em tempo real via `app/exchange/binance_ws.py`. Fast stop-check loop a cada 2s entre iterações. | `app/exchange/binance_ws.py` + `TradingLoop._run_stop_check_loop()` |
| 2. **✅ OCO Orders** | ✅ **Implementado** | SL/TP nativo na exchange via Binance OCO. Colocado automaticamente após BUY fill com SL+TP. Exchange executa stops sem depender do bot loop. | `LiveBroker._place_oco_sell()` + `BinanceLiveSignedClient.place_oco_order()` |
| 3. **🟡 Sincronização inicial** | Média | Ao iniciar, sincronizar posições reais da Binance com o DB local | `LiveBroker.ensure_loaded()` |
| 4. **🟢 LIMIT Orders** | Baixa | Suporte a ordens LIMIT (não apenas MARKET) | `LiveBroker.submit_order()` |
| 5. **🟢 Healthcheck avançado** | Baixa | Endpoint `/health` com latência da Binance, tempo desde último fill, status da API key | `app/api/routes/health.py` |
| 6. **🟢 Notificações aprimoradas** | Baixa | Alertas no Telegram para fills reais com PnL, stops ativados, erros críticos | `app/services/trading_loop.py` |
| 7. **🟢 Rate limiter** | Média | Respeitar limites de taxa da API Binance (1200 requisições/minuto) | `BinanceLiveSignedClient` |
| 8. **🟢 Log de auditoria** | Média | Log imutável de todas as operações (WORM) para compliance | `app/storage/models.py` |

### Legenda
- 🔴 **Alta** — Recomendo implementar antes de operar com dinheiro real significativo
- 🟡 **Média** — Importante para segurança e confiabilidade
- 🟢 **Baixa** — Melhoria incremental, pode operar sem

---

## Recomendações para Começar

### Passo 1 — Testnet (obrigatório)

```env
EXECUTION_MODE=testnet
TRADING_ENABLED=true
REAL_TRADING_ENABLED=false
```

Valide por pelo menos **1 semana** em testnet:
- ✅ Sinais estão sendo gerados corretamente
- ✅ Ordens estão sendo preenchidas na testnet
- ✅ SL/TP estão funcionando
- ✅ Dashboard reflete o estado real
- ✅ Kill switch funciona

### Passo 2 — Live com valor pequeno

```env
EXECUTION_MODE=live
TRADING_ENABLED=true
REAL_TRADING_ENABLED=true
LIVE_TRADING_ACK=I_UNDERSTAND_RISK
MAX_POSITION_PERCENT=0.02   # 2% do equity
MAX_DAILY_LOSS_PERCENT=0.02 # Para se perder 2% no dia
BOT_SYMBOL=BTCUSDT
BOT_INTERVAL=15m            # Timeframe mais lento para começar
```

Comece com **USDT 50-100** na Binance e monitore de perto.

### Passo 3 — Escalar gradualmente

Após 1-2 semanas estáveis:
- Aumente `MAX_POSITION_PERCENT` gradualmente (2% → 3% → 5%)
- Experimente timeframes menores (15m → 5m → 1m)
- Ative multi-pair universe se desejar

---

## Disclaimer

**Este documento descreve a arquitetura pretendida para operação com dinheiro real.**

- Trading de criptoativos envolve **risco substancial de perda**
- Você pode perder **todo o seu capital**
- Nenhum robô garante lucro
- Teste exaustivamente antes de arriscar capital real
- A plataforma é fornecida "como está" — use por sua conta e risco

---

## Resumo

```
         ┌──────────────┐
         │  USUÁRIO     │
         │  Conta       │
         │  Binance     │ ← Dinheiro REAL fica aqui
         └──────┬───────┘
                │ API Key (HMAC, sem saque)
                ▼
         ┌──────────────┐
         │  binance-    │
         │  trader      │ ← Apenas ENVIA ORDENS
         │  LiveBroker  │   (nunca custodia)
         └──────┬───────┘
                │ POST /api/v3/order
                ▼
         ┌──────────────┐
         │  Binance     │
         │  Mainnet     │ ← Execução real na exchange
         └──────────────┘
```

**A plataforma nunca detém os fundos.** Ela apenas envia ordens assinadas
para a conta do usuário na Binance. A segurança máxima está em:
1. **API Key sem permissão de saque** ← mais importante
2. **Triplo opt-in** ← evita ativação acidental
3. **RiskManager + Kill Switch** ← proteção em tempo real
4. **Testnet primeiro** ← validação antes do dinheiro real
