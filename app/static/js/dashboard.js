/* Trading desk UI — paper / testnet (never real money)
 * Live poll: 1s · Candlestick via Lightweight Charts
 */

const POLL_MS = 1000;
const MARKETS_POLL_MS = 2000;
const MARKETS_LIMIT = 2000;
const PREFERRED_BASES = [
  "BTC", "ETH", "BNB", "SOL", "XRP", "DOGE", "ADA", "AVAX", "LINK", "DOT",
  "LTC", "TRX", "SHIB", "TON", "SUI", "NEAR", "UNI", "ATOM", "PEPE", "POL",
];

let lwChart = null;
let candleSeries = null;
let ema9Series = null;
let ema21Series = null;
let chartSymbol = null;
let chartInterval = null;
/** Increments on every chart fetch; stale responses are discarded. */
let chartGen = 0;
let fullRefreshBusy = false;
let marketsBusy = false;
let lastQuotesFilled = false;
let selectPopulateKey = "";
/** Last tickers from markets API (for auto-select when filter changes). */
let lastTickers = [];

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = data.detail || res.statusText;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

function $(id) {
  return document.getElementById(id);
}

function money(v, digits = 2) {
  if (v === null || v === undefined || v === "") return "—";
  const n = Number(v);
  if (Number.isNaN(n)) return String(v);
  return n.toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

/** Smart price formatting for BTC vs low-cap alts. */
function formatPrice(v) {
  const n = Number(v);
  if (Number.isNaN(n)) return String(v ?? "—");
  if (n >= 1000) return money(n, 2);
  if (n >= 1) return money(n, 4);
  if (n >= 0.01) return money(n, 6);
  return n.toLocaleString("en-US", { maximumSignificantDigits: 6 });
}

function currentSymbol() {
  return ($("symbol").value || "BTCUSDT").trim().toUpperCase() || "BTCUSDT";
}

function parsePair(s) {
  if (!s) return { base: "", quote: "" };
  const quotes = ["USDT", "USDC", "BTC", "ETH", "BNB", "EUR", "BRL", "TRY", "TUSD", "DAI", "FDUSD"];
  for (const q of quotes) {
    if (s.endsWith(q) && s.length > q.length) {
      return { base: s.slice(0, s.length - q.length), quote: q };
    }
  }
  return { base: s, quote: "" };
}

function syncSymbolControls(s) {
  $("symbol").value = s;
  const sel = $("symbol-select");
  if (sel) {
    let opt = Array.from(sel.options).find((o) => o.value === s);
    if (!opt) {
      opt = document.createElement("option");
      opt.value = s;
      opt.textContent = s;
      sel.insertBefore(opt, sel.firstChild);
    }
    sel.value = s;
  }
  document.querySelectorAll("#markets-body tr[data-symbol]").forEach((tr) => {
    tr.classList.toggle("active", tr.dataset.symbol === s);
  });
}

/**
 * Switch active trading pair and force chart reload.
 * Invalidates any in-flight candle request so BTCUSDT cannot overwrite the new pair.
 */
function setSelectedSymbol(sym, { reloadChart = true } = {}) {
  const s = (sym || "").toUpperCase().trim();
  if (!s) return;
  const changed = s !== currentSymbol() || s !== chartSymbol;
  syncSymbolControls(s);
  $("chart-title").textContent = `${s} · ${$("interval").value}`;
  $("chart-status").textContent = changed ? "carregando…" : $("chart-status").textContent;
  if (reloadChart) {
    chartGen += 1; // cancel in-flight renders for previous symbol
    refreshChart(true);
  }
}

/** Pick best default pair for a quote filter (e.g. BRL → BTCBRL). */
function preferredSymbolForQuote(quote, tickers) {
  if (!tickers?.length) return null;
  const q = (quote || "ALL").toUpperCase();
  if (q === "ALL") {
    const btc = tickers.find((t) => t.symbol === "BTCUSDT");
    return (btc || tickers[0]).symbol;
  }
  for (const base of PREFERRED_BASES) {
    const hit = tickers.find((t) => t.base === base && t.quote === q);
    if (hit) return hit.symbol;
  }
  return tickers[0].symbol;
}

function symbolMatchesFilter(symbol, quote, tickers) {
  if (!symbol) return false;
  if ((quote || "ALL").toUpperCase() === "ALL") {
    return tickers.some((t) => t.symbol === symbol);
  }
  const meta = tickers.find((t) => t.symbol === symbol);
  if (meta) return meta.quote === quote.toUpperCase();
  // Fallback: ends with quote (BTCBRL, ETHUSDT)
  return symbol.endsWith(quote.toUpperCase());
}

function fillQuoteFilter(quotes) {
  if (lastQuotesFilled || !quotes?.length) return;
  const sel = $("quote-filter");
  const preferred = ["ALL", "USDT", "BRL", "FDUSD", "USDC", "BTC", "ETH", "BNB", "EUR", "TRY", "TUSD", "DAI"];
  const current = sel.value;
  const all = new Set(["ALL", ...quotes, ...preferred.filter((q) => q !== "ALL")]);
  const ordered = [
    ...preferred.filter((q) => all.has(q)),
    ...[...all].filter((q) => !preferred.includes(q)).sort(),
  ];
  sel.innerHTML = ordered
    .map((q) => {
      const label = q === "ALL" ? "Todas cotações" : q;
      return `<option value="${q}">${label}</option>`;
    })
    .join("");
  sel.value = ordered.includes(current) ? current : "USDT";
  lastQuotesFilled = true;
}

function populateSymbolSelect(tickers) {
  const sel = $("symbol-select");
  const key = `${$("quote-filter").value}|${$("pair-search").value}|${tickers.length}`;
  // Rebuild when filter changes; keep selection when possible
  if (key === selectPopulateKey && sel.options.length > 1) return;
  selectPopulateKey = key;
  const current = currentSymbol();
  const maxOptions = 1500;
  const slice = tickers.slice(0, maxOptions);
  sel.innerHTML = slice.map((t) => `<option value="${t.symbol}">${t.symbol}</option>`).join("");
  if (slice.some((t) => t.symbol === current)) {
    sel.value = current;
  } else if (slice.length) {
    // keep typed symbol even if not in filtered list
    const o = document.createElement("option");
    o.value = current;
    o.textContent = current;
    sel.insertBefore(o, sel.firstChild);
    sel.value = current;
  }
}

async function refreshMarkets({ autoSwitch = false } = {}) {
  if (marketsBusy) return;
  marketsBusy = true;
  try {
    const quote = $("quote-filter").value || "ALL";
    const search = ($("pair-search").value || "").trim();
    const qs = new URLSearchParams({
      quote,
      search,
      limit: String(MARKETS_LIMIT),
    });
    const data = await api(`/api/market/tickers?${qs}`);

    // Also hydrate quote list once via symbols endpoint if needed
    if (!lastQuotesFilled) {
      try {
        const sym = await api(`/api/market/symbols?quote=ALL`);
        fillQuoteFilter(sym.quotes || []);
        $("pairs-meta").textContent = `${sym.total_spot || 0} pares Spot na Binance`;
      } catch {
        /* ignore */
      }
    }

    const tickers = data.tickers || [];
    lastTickers = tickers;
    populateSymbolSelect(tickers);
    $("markets-count").textContent = `${data.count ?? tickers.length}${
      data.matched != null && data.matched !== data.count ? ` / ${data.matched}` : ""
    }`;
    $("pairs-meta").textContent = `${data.matched ?? tickers.length} pares · quote ${data.quote_filter || "ALL"} · clique para abrir o gráfico`;

    // If current pair is not in this quote filter, switch chart to a matching pair
    if (autoSwitch || !symbolMatchesFilter(currentSymbol(), quote, tickers)) {
      const next = preferredSymbolForQuote(quote, tickers);
      if (next && next !== currentSymbol()) {
        setSelectedSymbol(next, { reloadChart: true });
      }
    }

    const active = currentSymbol();
    const body = $("markets-body");
    if (!tickers.length) {
      body.innerHTML = '<tr><td colspan="4" class="dim">Nenhum par neste filtro</td></tr>';
      return;
    }
    // Preserve scroll position while prices refresh
    const scrollEl = body.closest(".markets-scroll");
    const prevScroll = scrollEl ? scrollEl.scrollTop : 0;
    const show = tickers.slice(0, 800);
    body.innerHTML = show
      .map((t) => {
        const cls = t.symbol === active ? ' class="active"' : "";
        return `<tr data-symbol="${t.symbol}"${cls}>
          <td>${t.symbol}</td>
          <td>${t.base}</td>
          <td>${t.quote}</td>
          <td class="num">${formatPrice(t.price)}</td>
        </tr>`;
      })
      .join("");
    if (scrollEl) scrollEl.scrollTop = prevScroll;
  } catch (e) {
    $("markets-body").innerHTML = `<tr><td colspan="4">${e.message}</td></tr>`;
  } finally {
    marketsBusy = false;
  }
}

function setDot(id, state) {
  const el = $(id);
  el.classList.remove("on", "off", "warn");
  if (state === "on") el.classList.add("on");
  else if (state === "warn") el.classList.add("warn");
  else el.classList.add("off");
}

function emaJs(values, period) {
  const out = new Array(values.length).fill(null);
  if (values.length < period) return out;
  let sum = 0;
  for (let i = 0; i < period; i++) sum += values[i];
  let prev = sum / period;
  out[period - 1] = prev;
  const k = 2 / (period + 1);
  for (let i = period; i < values.length; i++) {
    prev = (values[i] - prev) * k + prev;
    out[i] = prev;
  }
  return out;
}

function candleTimeSec(iso) {
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return 0;
  return Math.floor(ms / 1000);
}

function toCandleBars(candles) {
  return candles.map((c) => ({
    time: candleTimeSec(c.open_time),
    open: Number(c.open),
    high: Number(c.high),
    low: Number(c.low),
    close: Number(c.close),
  }));
}

function toEmaLine(candles, period) {
  const closes = candles.map((c) => Number(c.close));
  const ema = emaJs(closes, period);
  const out = [];
  for (let i = 0; i < candles.length; i++) {
    if (ema[i] == null) continue;
    out.push({ time: candleTimeSec(candles[i].open_time), value: ema[i] });
  }
  return out;
}

function ensureChart() {
  if (lwChart) return lwChart;

  const el = $("price-chart");
  lwChart = LightweightCharts.createChart(el, {
    layout: {
      background: { type: "solid", color: "#12151c" },
      textColor: "#7a8499",
      fontFamily: "IBM Plex Mono, ui-monospace, Consolas, monospace",
      fontSize: 11,
    },
    grid: {
      vertLines: { color: "rgba(30, 36, 48, 0.9)" },
      horzLines: { color: "rgba(30, 36, 48, 0.9)" },
    },
    crosshair: {
      mode: LightweightCharts.CrosshairMode.Normal,
      vertLine: { color: "#3a4558", labelBackgroundColor: "#1e2430" },
      horzLine: { color: "#3a4558", labelBackgroundColor: "#1e2430" },
    },
    rightPriceScale: {
      borderColor: "#1e2430",
      scaleMargins: { top: 0.08, bottom: 0.12 },
    },
    timeScale: {
      borderColor: "#1e2430",
      timeVisible: true,
      secondsVisible: false,
      rightOffset: 4,
    },
    handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true },
    handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
  });

  candleSeries = lwChart.addCandlestickSeries({
    upColor: "#3dd68c",
    downColor: "#f07178",
    borderUpColor: "#3dd68c",
    borderDownColor: "#f07178",
    wickUpColor: "#3dd68c",
    wickDownColor: "#f07178",
  });

  ema9Series = lwChart.addLineSeries({
    color: "#3dd68c",
    lineWidth: 1,
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
  });

  ema21Series = lwChart.addLineSeries({
    color: "#e6b450",
    lineWidth: 1,
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
  });

  const ro = new ResizeObserver(() => {
    if (!lwChart) return;
    const { width, height } = el.getBoundingClientRect();
    lwChart.applyOptions({ width: Math.max(width, 1), height: Math.max(height, 1) });
  });
  ro.observe(el);

  return lwChart;
}

function renderPriceChart(candles, symbol, interval, { fit = false } = {}) {
  ensureChart();

  const bars = toCandleBars(candles);
  const ema9 = toEmaLine(candles, 9);
  const ema21 = toEmaLine(candles, 21);

  const symbolChanged = chartSymbol !== symbol || chartInterval !== interval;
  chartSymbol = symbol;
  chartInterval = interval;

  // Preserve user zoom when only data refreshes
  let logicalRange = null;
  if (!fit && !symbolChanged && lwChart) {
    logicalRange = lwChart.timeScale().getVisibleLogicalRange();
  }

  candleSeries.setData(bars);
  ema9Series.setData(ema9);
  ema21Series.setData(ema21);

  if (fit || symbolChanged || !logicalRange) {
    lwChart.timeScale().fitContent();
  } else {
    try {
      lwChart.timeScale().setVisibleLogicalRange(logicalRange);
    } catch {
      lwChart.timeScale().fitContent();
    }
  }

  const last = bars[bars.length - 1]?.close;
  const first = bars[0]?.open;
  const chg = first ? ((last - first) / first) * 100 : 0;
  $("chart-title").textContent = `${symbol} · ${interval} · candlestick · ${candles.length} bars`;
  $("chart-status").textContent = `${money(last)} (${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%) · 1s`;
  if (last != null) $("price-line").textContent = formatPrice(last);
}

async function refreshChart(forceFit = false) {
  const gen = ++chartGen;
  const symbol = currentSymbol();
  const interval = $("interval").value;
  try {
    let data;
    try {
      data = await api(
        `/api/market/candles/${encodeURIComponent(symbol)}/live?interval=${encodeURIComponent(interval)}&limit=300`
      );
    } catch {
      // Fallback: DB + optional collect
      data = await api(
        `/api/market/candles/${encodeURIComponent(symbol)}?interval=${encodeURIComponent(interval)}&limit=300`
      );
      if (!data.candles || data.candles.length < 10) {
        if (gen === chartGen) $("chart-status").textContent = "collecting…";
        await api("/api/market/collect", {
          method: "POST",
          body: JSON.stringify({ symbol, interval, limit: 300 }),
        });
        data = await api(
          `/api/market/candles/${encodeURIComponent(symbol)}?interval=${encodeURIComponent(interval)}&limit=300`
        );
      }
    }

    // Discard if user switched pair while this request was in flight
    if (gen !== chartGen) return;
    if (symbol !== currentSymbol()) return;

    if (!data.candles?.length) {
      $("chart-status").textContent = "sem dados — Coletar";
      return;
    }
    renderPriceChart(data.candles, symbol, interval, { fit: forceFit || symbol !== chartSymbol });
  } catch (e) {
    if (gen === chartGen) $("chart-status").textContent = e.message;
  }
}

async function refreshHealth() {
  try {
    const h = await api("/health");
    setDot("dot-api", "on");
    $("lbl-api").textContent = `API ok · ${h.execution_mode || "paper"}`;
    $("side-mode").textContent = `${h.broker} · ${h.execution_mode}`;
  } catch (e) {
    setDot("dot-api", "off");
    $("lbl-api").textContent = "API offline";
    $("side-mode").textContent = "offline";
  }
}

/** Last free quote seen — used to show Δ after buys/sells */
let lastQuoteFree = null;
let lastQuoteAsset = "USDT";

function flashBalance(direction) {
  const el = $("m-balance");
  if (!el) return;
  el.classList.remove("flash-up", "flash-down");
  // reflow
  void el.offsetWidth;
  el.classList.add(direction === "up" ? "flash-up" : "flash-down");
  setTimeout(() => el.classList.remove("flash-up", "flash-down"), 1200);
}

async function refreshBalances() {
  try {
    const b = await api("/api/account/balances");
    if (!b.ok) {
      $("m-balance").textContent = "—";
      $("m-balance-hint").textContent = b.error || b.hint || "erro ao ler saldo";
      setDot("dot-mkt", "warn");
      return;
    }
    const quote = b.quote || "USDT";
    lastQuoteAsset = quote;
    const free = Number(b.quote_free);
    const locked = Number(b.quote_locked || 0);

    // Big number = free quote (what drops on BUY)
    $("m-balance").textContent = `${money(b.quote_free)} ${quote} livre`;
    if ($("m-quote-free")) $("m-quote-free").textContent = money(b.quote_free);
    if ($("m-quote-locked")) $("m-quote-locked").textContent = money(b.quote_locked || 0);
    if ($("m-equity") && b.equity_estimate != null) {
      $("m-equity").textContent = money(b.equity_estimate);
    }
    if ($("m-open") && b.open_positions != null) {
      $("m-open").textContent = String(b.open_positions);
    }

    // Delta vs previous poll
    const deltaEl = $("m-balance-delta");
    if (deltaEl) {
      if (lastQuoteFree != null && !Number.isNaN(free)) {
        const d = free - lastQuoteFree;
        deltaEl.classList.remove("pos", "neg");
        if (Math.abs(d) >= 0.00000001) {
          const sign = d > 0 ? "+" : "";
          deltaEl.textContent = `Δ ${sign}${money(d)} ${quote} (desde último refresh)`;
          deltaEl.classList.add(d > 0 ? "pos" : "neg");
          flashBalance(d > 0 ? "up" : "down");
        } else {
          deltaEl.textContent = `Δ 0.00 ${quote}`;
        }
      } else {
        deltaEl.textContent = `Δ — (aguardando próximo ciclo)`;
      }
    }
    if (!Number.isNaN(free)) lastQuoteFree = free;

    // Wallet list: free balances that matter
    const wallet = $("m-wallet");
    if (wallet) {
      const rows = b.highlight || [];
      if (!rows.length) {
        wallet.innerHTML = '<span class="dim">Sem saldos</span>';
      } else {
        wallet.innerHTML = rows
          .map((r) => {
            const f = Number(r.free);
            const show =
              r.asset === quote ||
              f >= 0.0001 ||
              Number(r.locked) > 0;
            if (!show) return "";
            return `<div class="row"><span class="asset">${r.asset}</span><span class="amt">${formatPrice(r.free)}${
              Number(r.locked) > 0 ? ` (+${formatPrice(r.locked)} lock)` : ""
            }</span></div>`;
          })
          .filter(Boolean)
          .join("");
      }
    }

    $("m-balance-hint").textContent =
      `${b.mode} · ${b.venue || ""} · ` +
      (b.hint || "Compra: livre ↓ / base ↑ · Venda: base ↓ / livre ↑");
  } catch (e) {
    $("m-balance").textContent = "—";
    $("m-balance-hint").textContent = e.message;
  }
}

function paintPnl(el, value) {
  if (!el) return;
  const n = Number(value);
  el.textContent = money(value);
  el.classList.remove("pos", "neg");
  if (!Number.isNaN(n) && n > 0) el.classList.add("pos");
  if (!Number.isNaN(n) && n < 0) el.classList.add("neg");
}

async function refreshAccount() {
  try {
    const a = await api("/api/positions/account");
    if (a.quote_balance != null) {
      $("m-equity").textContent = money(a.equity);
      paintPnl($("m-pnl"), a.daily_pnl);
      $("m-open").textContent = String(a.open_positions ?? 0);
    }
  } catch {
    /* balances endpoint is primary */
  }
}

async function refreshMarket() {
  try {
    const s = await api("/api/market/status");
    if (s.binance_reachable) {
      setDot("dot-mkt", "on");
      $("lbl-mkt").textContent = "Mercado ok";
    } else {
      setDot("dot-mkt", "warn");
      $("lbl-mkt").textContent = "Mercado instável";
    }
  } catch {
    setDot("dot-mkt", "off");
    $("lbl-mkt").textContent = "Mercado offline";
  }
  try {
    const symbol = currentSymbol();
    const p = await api(`/api/market/price/${symbol}`);
    $("price-line").textContent = formatPrice(p.price);
  } catch {
    /* ignore */
  }
}

async function refreshBot() {
  try {
    const s = await api("/api/bot/status");
    setDot("dot-agent", s.running ? "on" : "warn");
    $("lbl-agent").textContent = s.running ? "Agente running" : "Agente parado";
    $("agent-pair-label").textContent = `${s.symbol || "—"} · ${s.interval || "—"}`;
    $("bot-status").textContent = [
      `running: ${s.running}`,
      `modo: ${s.execution_mode || s.mode} / ${s.broker}`,
      `par: ${s.symbol} ${s.interval}`,
      `poll: ${s.poll_seconds || "?"}s · iter: ${s.iterations || 0}`,
      `strategy: ${s.strategy || "—"} (${s.strategy_mode || ""})`,
      `força mín: ${s.min_strength || "—"}`,
      `SL/TP: ${s.filters?.sl || "?"} / ${s.filters?.tp || "?"}`,
      `err: ${s.last_error || "none"}`,
      `kill: ${s.emergency_stop ? "ON" : "off"}`,
    ].join("\n");
    if ($("a-strategy")) $("a-strategy").textContent = s.strategy || "—";
    if ($("a-strength")) $("a-strength").textContent = s.min_strength || "—";
  } catch (e) {
    setDot("dot-agent", "off");
    $("lbl-agent").textContent = "Agente offline";
    $("bot-status").textContent = e.message;
  }
}

function updateStats(m, perf) {
  if (m) {
    if ($("s-iter")) $("s-iter").textContent = String(m.iterations ?? 0);
    if ($("s-signals")) {
      $("s-signals").textContent = `${m.signals_buy ?? 0} / ${m.signals_sell ?? 0} / ${m.signals_hold ?? 0}`;
    }
    if ($("s-fills")) $("s-fills").textContent = String(m.orders_filled ?? 0);
    if ($("s-wl")) $("s-wl").textContent = `${m.wins ?? 0} · ${m.losses ?? 0}`;
    if ($("s-filters")) {
      $("s-filters").textContent = `${m.filtered_weak ?? 0} / ${m.risk_blocks ?? 0}`;
    }
    if ($("m-winrate")) {
      $("m-winrate").textContent =
        m.win_rate_pct != null ? `${m.win_rate_pct}%` : "—";
    }
  }
  if (!perf) return;
  const q = perf.quote_asset || "USDT";
  if ($("s-initial")) {
    $("s-initial").textContent =
      perf.saldo_inicial != null ? `${money(perf.saldo_inicial)} ${q}` : "—";
  }
  if ($("s-current")) {
    $("s-current").textContent =
      perf.saldo_atual != null ? `${money(perf.saldo_atual)} ${q}` : "—";
  }
  if ($("s-buys")) {
    $("s-buys").textContent =
      perf.valor_compras != null ? `${money(perf.valor_compras)} ${q}` : "—";
  }
  if ($("s-last-buy")) {
    const b = perf.ultima_compra;
    if (b) {
      $("s-last-buy").textContent = `${b.qty} @ ${formatPrice(b.price)}\n= ${money(b.valor)} ${q}`;
    } else {
      $("s-last-buy").textContent = "Nenhuma ainda";
    }
  }
  if ($("s-session-pnl")) paintPnl($("s-session-pnl"), perf.pnl_sessao);
  if ($("s-pnl-split")) {
    $("s-pnl-split").textContent = `R ${money(perf.pnl_realizado)} · A ${money(
      perf.pnl_nao_realizado
    )}`;
  }
  if ($("s-result")) {
    const r = perf.resultado || "—";
    $("s-result").textContent =
      r === "lucro" ? "LUCRO" : r === "prejuizo" ? "PREJUÍZO" : r === "neutro" ? "NEUTRO" : "—";
    $("s-result").classList.remove("pos", "neg");
    if (r === "lucro") $("s-result").classList.add("pos");
    if (r === "prejuizo") $("s-result").classList.add("neg");
  }
  if ($("last-trade-box")) {
    const buy = perf.ultima_compra;
    const sell = perf.ultima_venda;
    const lines = [];
    if (buy) {
      lines.push(
        `COMPRA ${buy.symbol}: ${buy.qty} @ ${formatPrice(buy.price)} = ${money(buy.valor)} ${q}`
      );
      if (buy.sl || buy.tp) lines.push(`  SL ${buy.sl || "—"} · TP ${buy.tp || "—"}`);
    }
    if (sell) {
      lines.push(
        `VENDA ${sell.symbol}: ${sell.qty} @ ${formatPrice(sell.price)} = ${money(sell.valor)} ${q}`
      );
      if (sell.pnl_est != null) lines.push(`  PnL est. ${money(sell.pnl_est)}`);
    }
    $("last-trade-box").textContent = lines.length
      ? lines.join("\n")
      : "Nenhuma compra/venda nesta sessão";
  }
}

function renderThinking(thought) {
  const badge = $("think-decision");
  const summary = $("think-summary");
  const stepsEl = $("think-steps");
  if (!badge || !summary || !stepsEl) return;
  if (!thought) {
    badge.textContent = "—";
    badge.className = "think-badge";
    summary.textContent = "Start o agente (ou Tick) para ver o raciocínio.";
    stepsEl.innerHTML = '<li class="dim">Aguardando ciclo…</li>';
    return;
  }
  const d = (thought.decision || "—").toUpperCase();
  badge.textContent = d;
  badge.className = "think-badge";
  if (d.includes("BUY")) badge.classList.add("buy");
  else if (d.includes("SELL")) badge.classList.add("sell");
  else badge.classList.add("hold");
  summary.textContent = thought.summary || thought.narrative || "—";
  const steps = thought.steps || [];
  stepsEl.innerHTML = steps.length
    ? steps.map((s) => `<li>${s}</li>`).join("")
    : `<li>${thought.narrative || "—"}</li>`;
}

async function refreshAgentLive() {
  try {
    const live = await api("/api/agent/live?limit=50");
    $("a-mode").textContent = `${live.execution_mode} / ${live.broker}`;
    $("a-price").textContent = formatPrice(live.agent?.last_mark_price);
    const m = live.metrics || live.agent?.metrics || {};
    $("a-fills").textContent = String(m.orders_filled ?? 0);
    $("a-blocks").textContent = String(m.risk_blocks ?? 0);
    const perf = live.performance || live.agent?.performance;
    updateStats(m, perf);
    renderThinking(live.thinking || live.agent?.thinking);

    // Chosen-pair banner (top of main)
    const banner = $("agent-banner");
    const pickB = live.agent?.picked || live.picked;
    const activeSym =
      live.agent?.selected_symbol || live.selected_symbol || currentSymbol();
    const universeOn = !!(
      live.agent?.universe_enabled ?? live.universe_enabled ?? true
    );
    if (banner) {
      const sym = $("ab-symbol");
      const sc = $("ab-score");
      const mc = $("ab-micro");
      const stt = $("ab-status");
      const rs = $("ab-reason");
      const pr = parsePair(activeSym);
      const pairLabel = pr.quote ? `${pr.base}/${pr.quote}` : activeSym;
      if (pickB?.symbol) {
        banner.classList.remove("empty");
        sym.textContent = `${pickB.symbol} (${pairLabel})`;
        sc.textContent = Number(pickB.score ?? 0).toFixed(1);
        mc.textContent = `${pickB.micro_return_pct ?? "—"}%`;
        mc.classList.toggle("neg", Number(pickB.micro_return_pct) < 0);
        stt.textContent = "edge encontrado · operando";
        rs.textContent =
          pickB.reason ||
          `Seletivo micro-BT>0 · score mín ${live.min_pick_score ?? 55}`;
      } else if (activeSym) {
        banner.classList.remove("empty");
        sym.textContent = `${activeSym} (${pairLabel})`;
        sc.textContent = "—";
        mc.textContent = "—";
        mc.classList.remove("neg");
        stt.textContent = live.agent?.running ? "monitorando" : "par configurado";
        rs.textContent = universeOn
          ? `Universo automático ativo — varre e troca para o par com edge (micro-BT>0).`
          : `Par travado (universo desligado): bot opera só ${activeSym}. Sem dinheiro real.`;
      } else {
        banner.classList.add("empty");
        sym.textContent = "—";
        sc.textContent = "—";
        mc.textContent = "—";
        stt.textContent = "sem par";
        rs.textContent = "Nenhum par configurado.";
      }
    }

    const sig = live.agent?.last_signal;
    if ($("last-signal")) {
      if (sig) {
        $("last-signal").textContent = [
          `${sig.action} · ${sig.strength || ""}`,
          `price ${sig.price}`,
          sig.reason || "",
        ].join("\n");
      } else {
        $("last-signal").textContent = "Nenhum sinal ainda — Start o agente";
      }
    }

    const pick = live.agent?.picked || live.picked;
    const top = live.agent?.universe_top || live.universe_top || [];
    if ($("universe-pick")) {
      if (pick?.symbol) {
        $("universe-pick").textContent =
          `Escolhido: ${pick.symbol} · score ${pick.score ?? "—"} · micro ${pick.micro_return_pct ?? "—"}%`;
      } else if (pick?.reason) {
        $("universe-pick").textContent = `Universo: ${pick.reason}`;
      } else {
        $("universe-pick").textContent = "Universo: aguardando scan…";
      }
    }
    if ($("universe-rank")) {
      if (!top.length) {
        $("universe-rank").textContent = "—";
      } else {
        $("universe-rank").innerHTML = top
          .slice(0, 8)
          .map((r) => {
            const ok = r.eligible ? "✓" : "·";
            const bad = Number(r.micro_return_pct) < 0;
            return `<div><span class="k">${ok} ${r.symbol}</span><span class="v${bad ? " neg" : ""}">${Number(r.score || 0).toFixed(1)} · ${r.micro_return_pct}%</span></div>`;
          })
          .join("");
      }
    }

    const feed = $("agent-feed");
    if (!live.live_feed?.length) {
      feed.innerHTML = `<li class="dim">${live.hint || "Start o agente para ver o feed"}</li>`;
      return;
    }
    feed.innerHTML = live.live_feed
      .map((e) => {
        const ts = (e.ts || "").replace("T", " ").slice(11, 19);
        const detail =
          e.reason || e.message || e.action || e.side || e.price || e.strength || e.decision || "";
        let evClass = "ev";
        if (e.event === "fill" || e.event === "stop_exit") evClass = "ev fill";
        else if (e.event === "thinking") evClass = "ev";
        else if (["risk", "filtered", "skip_duplicate"].includes(e.event)) evClass = "ev risk";
        else if (["error", "order_reject"].includes(e.event)) evClass = "ev error";
        else if (e.event === "universe_pick" || e.event === "universe") evClass = "ev fill";
        return `<li><span class="ts">${ts}</span><span class="${evClass}">${e.event}</span>${detail}</li>`;
      })
      .join("");
  } catch {
    /* soft fail */
  }
}

async function loadBotConfig() {
  try {
    const c = await api("/api/bot/config");
    if ($("cfg-ema-fast")) $("cfg-ema-fast").value = c.ema_fast ?? 3;
    if ($("cfg-ema-slow")) $("cfg-ema-slow").value = c.ema_slow ?? 5;
    if ($("cfg-trend")) $("cfg-trend").value = c.trend_period ?? 20;
    if ($("cfg-poll")) $("cfg-poll").value = c.poll_seconds ?? 2;
    if ($("cfg-pos")) $("cfg-pos").value = c.max_position_percent ?? "0.50";
    if ($("cfg-sl")) $("cfg-sl").value = c.stop_loss_percent ?? "0.004";
    if ($("cfg-tp")) $("cfg-tp").value = c.take_profit_percent ?? "0.006";
    if ($("cfg-strength")) $("cfg-strength").value = c.min_signal_strength || "WEAK";
    if ($("cfg-confirm")) $("cfg-confirm").checked = c.use_confirmations === true;
    if ($("agent-pair-label")) {
      $("agent-pair-label").textContent = `${c.symbol} · ${c.interval}`;
    }
    if ($("cfg-hint")) $("cfg-hint").textContent = c.note || "";
    // Chart follows the bot's configured pair on load (so it shows what the bot is on)
    if (c.symbol && c.symbol.toUpperCase() !== currentSymbol()) {
      setSelectedSymbol(c.symbol.toUpperCase(), { reloadChart: true });
    }
  } catch (e) {
    if ($("cfg-hint")) $("cfg-hint").textContent = e.message;
  }
}

function readConfigBody(extra = {}) {
  return {
    ema_fast: Number($("cfg-ema-fast")?.value || 3),
    ema_slow: Number($("cfg-ema-slow")?.value || 5),
    trend_period: Number($("cfg-trend")?.value || 20),
    poll_seconds: Number($("cfg-poll")?.value || 2),
    max_position_percent: String($("cfg-pos")?.value || "0.50"),
    stop_loss_percent: String($("cfg-sl")?.value || "0.004"),
    take_profit_percent: String($("cfg-tp")?.value || "0.006"),
    min_signal_strength: $("cfg-strength")?.value || "WEAK",
    use_confirmations: !!$("cfg-confirm")?.checked,
    ...extra,
  };
}

async function saveBotConfig(extra = {}) {
  const body = readConfigBody(extra);
  const r = await api("/api/bot/config", {
    method: "POST",
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(r.error || "Falha ao salvar config");
  return r;
}

async function applyChartPairToAgent() {
  const symbol = currentSymbol();
  const interval = $("interval").value;
  const r = await saveBotConfig({ symbol, interval });
  $("agent-pair-label").textContent = `${symbol} · ${interval}`;
  $("market-out").textContent = JSON.stringify(
    { ok: true, applied: r.applied, tip: "Agente agora usa o par do gráfico" },
    null,
    2
  );
  await refreshBot();
}

async function refreshPositions() {
  try {
    const data = await api("/api/positions");
    const body = $("positions-body");
    if (!data.positions?.length) {
      body.innerHTML = '<tr><td colspan="5" class="dim">Nenhuma</td></tr>';
      return;
    }
    body.innerHTML = data.positions
      .map(
        (p) => `<tr>
          <td>${p.symbol}</td>
          <td>${money(p.quantity, 6)}</td>
          <td>${money(p.entry_price)}</td>
          <td>${money(p.mark_price)}</td>
          <td>${money(p.unrealized_pnl)}</td>
        </tr>`
      )
      .join("");
  } catch (e) {
    $("positions-body").innerHTML = `<tr><td colspan="5">${e.message}</td></tr>`;
  }
}

async function refreshOrders() {
  try {
    const data = await api("/api/orders?limit=20");
    const body = $("orders-body");
    if (!data.orders?.length) {
      body.innerHTML = '<tr><td colspan="5" class="dim">Nenhuma</td></tr>';
      return;
    }
    body.innerHTML = data.orders
      .map(
        (o) => `<tr>
          <td>${(o.client_order_id || "").slice(0, 6)}</td>
          <td>${o.side}</td>
          <td>${o.status}</td>
          <td>${money(o.quantity, 6)}</td>
          <td>${money(o.filled_price)}</td>
        </tr>`
      )
      .join("");
  } catch (e) {
    $("orders-body").innerHTML = `<tr><td colspan="5">${e.message}</td></tr>`;
  }
}

let equityChart = null;
let equitySeries = null;

function fmtDuration(sec) {
  if (sec == null) return "—";
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return m > 0 ? `${m}m ${s}s` : `${s}s`;
}

async function refreshHistory() {
  try {
    const data = await api("/api/positions/history?limit=50");
    const body = $("history-body");
    if (!data.trades?.length) {
      body.innerHTML = '<tr><td colspan="6" class="dim">Nenhum trade fechado</td></tr>';
    } else {
      body.innerHTML = data.trades
        .map((t) => {
          const n = Number(t.realized_pnl);
          const cls = n > 0 ? "pos" : n < 0 ? "neg" : "";
          return `<tr>
            <td>${t.symbol}</td>
            <td>${money(t.entry_price)}</td>
            <td>${money(t.exit_price)}</td>
            <td class="${cls}">${money(t.realized_pnl)}</td>
            <td class="${cls}">${t.pnl_pct ?? "—"}%</td>
            <td>${fmtDuration(t.duration_seconds)}</td>
          </tr>`;
        })
        .join("");
    }
    const total = $("history-total");
    if (total) {
      const cls = Number(data.total_pnl) > 0 ? "pos" : Number(data.total_pnl) < 0 ? "neg" : "";
      total.textContent = `Total ${data.count} trades · PnL ${money(data.total_pnl)} · WR ${data.win_rate_pct ?? "—"}% (${data.wins}W/${data.losses}L)`;
      total.classList.remove("pos", "neg");
      if (cls) total.classList.add(cls);
    }
  } catch (e) {
    $("history-body").innerHTML = `<tr><td colspan="6">${e.message}</td></tr>`;
  }
}

async function refreshEquity() {
  try {
    const data = await api("/api/positions/equity?limit=200");
    const points = (data.points || [])
      .filter((p) => p.balance != null)
      .map((p) => ({ time: p.time, value: Number(p.balance) }));
    const host = $("equity-chart");
    if (!host) return;
    if (!equityChart) {
      equityChart = LightweightCharts.createChart(host, {
        height: 260,
        layout: { background: { color: "transparent" }, textColor: "#9aa7b8" },
        grid: { vertLines: { color: "#1c2333" }, horzLines: { color: "#1c2333" } },
        rightPriceScale: { borderColor: "#2a3245" },
        timeScale: { borderColor: "#2a3245" },
      });
      equitySeries = equityChart.addLineSeries({
        color: "#22c55e",
        lineWidth: 2,
        priceLineVisible: false,
      });
    }
    if (points.length) {
      equitySeries.setData(points);
      equityChart.timeScale().fitContent();
    }
    const sum = $("equity-summary");
    if (sum && points.length) {
      const first = points[0].value;
      const last = points[points.length - 1].value;
      const delta = last - first;
      const cls = delta > 0 ? "pos" : delta < 0 ? "neg" : "";
      sum.textContent = `${money(first)} → ${money(last)} (${delta >= 0 ? "+" : ""}${delta.toFixed(4)} USDT)`;
      sum.classList.remove("pos", "neg");
      if (cls) sum.classList.add(cls);
    }
  } catch {
    /* equity chart is secondary */
  }
}

async function refreshAll() {
  if (fullRefreshBusy) return;
  fullRefreshBusy = true;
  try {
    await Promise.allSettled([
      refreshHealth(),
      refreshBalances(),
      refreshAccount(),
      refreshMarket(),
      refreshBot(),
      refreshAgentLive(),
      refreshPositions(),
      refreshOrders(),
      refreshHistory(),
      refreshEquity(),
    ]);
  } finally {
    fullRefreshBusy = false;
  }
}

$("btn-collect").addEventListener("click", async () => {
  const symbol = currentSymbol();
  const interval = $("interval").value;
  $("market-out").textContent = "Coletando…";
  try {
    const data = await api("/api/market/collect", {
      method: "POST",
      body: JSON.stringify({ symbol, interval, limit: 300 }),
    });
    $("market-out").textContent = JSON.stringify(data, null, 2);
    await refreshChart(true);
  } catch (e) {
    $("market-out").textContent = e.message;
  }
});

$("btn-refresh-chart").addEventListener("click", () => refreshChart(true));
$("btn-reset-zoom").addEventListener("click", () => {
  if (lwChart) lwChart.timeScale().fitContent();
});
$("symbol").addEventListener("change", () => {
  setSelectedSymbol(currentSymbol(), { reloadChart: true });
});
$("symbol").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    setSelectedSymbol(currentSymbol(), { reloadChart: true });
  }
});
$("symbol-select").addEventListener("change", () => {
  setSelectedSymbol($("symbol-select").value, { reloadChart: true });
});
$("quote-filter").addEventListener("change", () => {
  selectPopulateKey = "";
  refreshMarkets({ autoSwitch: true });
});
$("pair-search").addEventListener("input", () => {
  selectPopulateKey = "";
  clearTimeout($("pair-search")._t);
  $("pair-search")._t = setTimeout(() => refreshMarkets({ autoSwitch: false }), 200);
});
$("markets-body").addEventListener("click", (e) => {
  const tr = e.target.closest("tr[data-symbol]");
  if (!tr) return;
  e.preventDefault();
  setSelectedSymbol(tr.dataset.symbol, { reloadChart: true });
});
$("interval").addEventListener("change", () => {
  chartGen += 1;
  refreshChart(true);
});

$("btn-signal").addEventListener("click", async () => {
  const symbol = currentSymbol();
  const interval = $("interval").value;
  $("market-out").textContent = "Sinal…";
  try {
    const data = await api(
      `/api/signals/latest?symbol=${encodeURIComponent(symbol)}&interval=${encodeURIComponent(interval)}`
    );
    $("market-out").textContent = JSON.stringify(data, null, 2);
    if ($("last-signal") && data.signal) {
      $("last-signal").textContent = [
        `${data.signal.action} · ${data.signal.strength || ""}`,
        data.signal.reason || "",
      ].join("\n");
    }
  } catch (e) {
    $("market-out").textContent = e.message;
  }
});

$("btn-backtest").addEventListener("click", async () => {
  const symbol = currentSymbol();
  const interval = $("interval").value;
  const fast = Number($("cfg-ema-fast")?.value || 3);
  const slow = Number($("cfg-ema-slow")?.value || 5);
  $("market-out").textContent = "Backtest…";
  try {
    // Collect first so backtest has data
    await api("/api/market/collect", {
      method: "POST",
      body: JSON.stringify({ symbol, interval, limit: 400 }),
    });
    const data = await api("/api/backtests/run", {
      method: "POST",
      body: JSON.stringify({ symbol, interval, limit: 400, fast, slow }),
    });
    $("market-out").textContent = JSON.stringify(
      {
        metrics: data.metrics,
        trades: data.trades?.length,
        final_equity: data.final_equity,
        tip: "Backtest ≠ lucro futuro. Use para filtrar parâmetros ruins.",
      },
      null,
      2
    );
  } catch (e) {
    $("market-out").textContent = e.message;
  }
});

if ($("btn-apply-pair")) {
  $("btn-apply-pair").addEventListener("click", async () => {
    try {
      await applyChartPairToAgent();
    } catch (e) {
      alert(e.message);
    }
  });
}

if ($("btn-save-config")) {
  $("btn-save-config").addEventListener("click", async () => {
    try {
      const r = await saveBotConfig({
        symbol: currentSymbol(),
        interval: $("interval").value,
      });
      $("market-out").textContent = JSON.stringify(r, null, 2);
      $("cfg-hint").textContent = "Config salva. Stop → Start para aplicar no loop se já estiver rodando.";
      await refreshBot();
    } catch (e) {
      alert(e.message);
    }
  });
}

if ($("btn-scan-universe")) {
  $("btn-scan-universe").addEventListener("click", async () => {
    const btn = $("btn-scan-universe");
    const old = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Scanning… (pode levar ~10s)";
    try {
      $("market-out").textContent = "Scanning top 20 USDT…";
      const r = await api("/api/agent/universe?force=true");
      const n = (r.ranking || []).length;
      const elig = (r.ranking || []).filter((x) => x.eligible).length;
      const sel = r.selected_symbol;
      $("market-out").textContent =
        `Scan: ${n} pares · ${elig} elegíveis (micro-BT>0) · escolhido ${sel}\n\n` +
        JSON.stringify(r, null, 2);
      await refreshAgentLive();
    } catch (e) {
      alert(e.message);
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  });
}

$("btn-start").addEventListener("click", async () => {
  try {
    // Interval only — universe scanner picks symbol (selective micro-BT > 0)
    await saveBotConfig({
      interval: $("interval").value,
    });
    const r = await api("/api/bot/start-paper", {
      method: "POST",
      body: JSON.stringify({
        interval: $("interval").value,
      }),
    });
    $("market-out").textContent = JSON.stringify(
      {
        ...r,
        reality: "Testnet/paper only — no guaranteed profit, no real money.",
      },
      null,
      2
    );
    try {
      await api("/api/agent/universe?force=true");
    } catch {
      /* scan soft-fail */
    }
    await refreshAll();
  } catch (e) {
    alert(e.message);
  }
});

$("btn-stop").addEventListener("click", async () => {
  try {
    await api("/api/bot/stop", { method: "POST" });
    await refreshAll();
  } catch (e) {
    alert(e.message);
  }
});

$("btn-tick").addEventListener("click", async () => {
  $("market-out").textContent = "Tick…";
  try {
    await saveBotConfig({
      symbol: currentSymbol(),
      interval: $("interval").value,
    });
    const data = await api("/api/bot/tick", { method: "POST" });
    $("market-out").textContent = JSON.stringify(data, null, 2);
    await refreshAll();
  } catch (e) {
    $("market-out").textContent = e.message;
  }
});

$("btn-kill").addEventListener("click", async () => {
  if (!confirm("Emergency stop?")) return;
  try {
    await api("/api/bot/emergency-stop", {
      method: "POST",
      body: JSON.stringify({ reason: "Dashboard emergency" }),
    });
    await refreshAll();
  } catch (e) {
    alert(e.message);
  }
});

$("btn-reset-kill").addEventListener("click", async () => {
  try {
    await api("/api/bot/reset-emergency-stop", { method: "POST" });
    await refreshAll();
  } catch (e) {
    alert(e.message);
  }
});

function toggleLiveFields() {
  const live = $("conn-mode")?.value === "live";
  document.querySelectorAll(".live-only").forEach((el) => {
    el.style.display = live ? "" : "none";
  });
}

async function refreshConnection() {
  try {
    const c = await api("/api/account/connection");
    if ($("conn-status")) {
      $("conn-status").textContent = [
        `Modo: ${c.mode}`,
        c.live_orders_armed ? "ORDENS LIVE ARMADAS" : c.mode === "live" ? "live read-only" : "ok",
        c.bot_realtime ? "realtime" : "poll",
        `${c.bot_symbol} ${c.bot_interval}`,
      ].join(" · ");
    }
    if ($("conn-mode") && !$("conn-mode").dataset.touched) {
      $("conn-mode").value = c.mode || "testnet";
      toggleLiveFields();
    }
    const banner = $("money-banner");
    const title = $("money-banner-title");
    const text = $("money-banner-text");
    if (c.mode === "live") {
      banner?.classList.add("live-danger");
      if (title) title.textContent = "DINHEIRO REAL (mainnet)";
      if (text) {
        text.textContent = c.live_orders_armed
          ? "Ordens LIVE armadas. Perdas são reais e permanentes."
          : "Conta live conectada — ordens só com trading+ack armados.";
      }
    } else {
      banner?.classList.remove("live-danger");
      if (title) title.textContent = c.mode === "testnet" ? "Testnet (fake funds)" : "Paper local";
      if (text) text.textContent = "Sem dinheiro real neste modo. Nenhum bot garante lucro.";
    }
    if ($("side-mode")) {
      $("side-mode").innerHTML = `${c.mode}${
        c.bot_realtime ? ' <span class="rt-badge">RT</span>' : ""
      }`;
    }
  } catch (e) {
    if ($("conn-status")) $("conn-status").textContent = e.message;
  }
}

if ($("conn-mode")) {
  $("conn-mode").addEventListener("change", () => {
    $("conn-mode").dataset.touched = "1";
    toggleLiveFields();
  });
  toggleLiveFields();
}

if ($("btn-connect")) {
  $("btn-connect").addEventListener("click", async () => {
    try {
      const body = {
        mode: $("conn-mode").value,
        api_key: $("conn-key").value.trim(),
        api_secret: $("conn-secret").value.trim(),
        trading_enabled: !!$("conn-trade")?.checked,
        real_trading_enabled: !!$("conn-real")?.checked,
        live_trading_ack: ($("conn-ack")?.value || "").trim(),
        persist_env: !!$("conn-persist")?.checked,
        quote_asset: "USDT",
      };
      if (body.mode === "live") {
        if (
          !confirm(
            "ATENÇÃO: modo LIVE usa DINHEIRO REAL na Binance mainnet.\n\n" +
              "Você pode perder dinheiro de verdade.\nContinuar?"
          )
        ) {
          return;
        }
      }
      $("conn-status").textContent = "Conectando…";
      const r = await api("/api/account/connect", {
        method: "POST",
        body: JSON.stringify(body),
      });
      $("market-out").textContent = JSON.stringify(r, null, 2);
      $("conn-status").textContent = r.message || (r.ok ? "ok" : r.error || "falha");
      if (r.ok) {
        $("conn-secret").value = "";
        await refreshConnection();
        await refreshAll();
      } else {
        alert(r.message || "Falha ao conectar");
      }
    } catch (e) {
      alert(e.message);
    }
  });
}

loadBotConfig();
refreshConnection();
refreshAll();
refreshMarkets({ autoSwitch: false });
refreshChart(true);
setInterval(refreshAll, POLL_MS);
setInterval(() => refreshChart(false), POLL_MS);
setInterval(() => refreshMarkets({ autoSwitch: false }), MARKETS_POLL_MS);
setInterval(refreshConnection, 10000);
