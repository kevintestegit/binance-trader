/* Dashboard — Phase 4 API surface (paper only) */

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

function money(v) {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  if (Number.isNaN(n)) return String(v);
  return n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 8 });
}

async function refreshHealth() {
  try {
    const h = await api("/health");
    const badge = $("health-badge");
    badge.textContent = `${h.status.toUpperCase()} · ${h.env}`;
    badge.className = "badge badge-ok";
  } catch (e) {
    const badge = $("health-badge");
    badge.textContent = "OFFLINE";
    badge.className = "badge badge-err";
  }
}

async function refreshAccount() {
  try {
    const a = await api("/api/positions/account");
    $("m-balance").textContent = `${money(a.quote_balance)} ${a.quote_asset || "USDT"}`;
    $("m-equity").textContent = money(a.equity);
    $("m-pnl").textContent = money(a.daily_pnl);
    $("m-open").textContent = String(a.open_positions ?? 0);
  } catch (e) {
    try {
      const p = await api("/api/positions");
      $("m-balance").textContent = money(p.balance);
      $("m-equity").textContent = money(p.equity);
      $("m-open").textContent = String(p.count ?? 0);
    } catch {
      $("m-balance").textContent = "erro";
    }
  }
}

async function refreshBot() {
  try {
    const s = await api("/api/bot/status");
    $("bot-status").textContent = [
      `running: ${s.running}`,
      `mode: ${s.mode || "paper"}`,
      `symbol: ${s.symbol} @ ${s.interval}`,
      `iterations: ${s.iterations}`,
      `emergency_stop: ${s.emergency_stop || s.kill_switch?.active || s.kill_switch?.engaged ? "ON" : "off"}`,
      `trading_enabled: ${s.trading_enabled}`,
      `last_error: ${s.last_error || "none"}`,
    ].join("\n");
  } catch (e) {
    $("bot-status").textContent = "Erro: " + e.message;
  }
}

async function refreshPositions() {
  try {
    const data = await api("/api/positions");
    const body = $("positions-body");
    if (!data.positions?.length) {
      body.innerHTML = '<tr><td colspan="6" class="muted">Nenhuma posição</td></tr>';
      return;
    }
    body.innerHTML = data.positions
      .map(
        (p) => `<tr>
          <td>${p.symbol}</td>
          <td>${money(p.quantity)}</td>
          <td>${money(p.entry_price)}</td>
          <td>${money(p.mark_price)}</td>
          <td>${money(p.unrealized_pnl)}</td>
          <td>${money(p.stop_loss)} / ${money(p.take_profit)}</td>
        </tr>`
      )
      .join("");
  } catch (e) {
    $("positions-body").innerHTML = `<tr><td colspan="6">${e.message}</td></tr>`;
  }
}

async function refreshOrders() {
  try {
    const data = await api("/api/orders?limit=30");
    const body = $("orders-body");
    if (!data.orders?.length) {
      body.innerHTML = '<tr><td colspan="6" class="muted">Nenhuma ordem</td></tr>';
      return;
    }
    body.innerHTML = data.orders
      .map(
        (o) => `<tr>
          <td>${(o.client_order_id || "").slice(0, 8)}…</td>
          <td>${o.symbol}</td>
          <td>${o.side}</td>
          <td>${o.status}</td>
          <td>${money(o.quantity)}</td>
          <td>${money(o.filled_price)}</td>
        </tr>`
      )
      .join("");
  } catch (e) {
    $("orders-body").innerHTML = `<tr><td colspan="6">${e.message}</td></tr>`;
  }
}

async function refreshLogs() {
  try {
    const data = await api("/api/positions/logs?limit=30");
    const list = $("logs-list");
    if (!data.logs?.length) {
      list.innerHTML = '<li class="muted">Sem eventos</li>';
      return;
    }
    list.innerHTML = data.logs
      .map(
        (l) =>
          `<li><span class="ts">${l.created_at || ""}</span><strong>${l.event_type}</strong> · ${l.symbol} — ${l.message}</li>`
      )
      .join("");
  } catch (e) {
    $("logs-list").innerHTML = `<li>${e.message}</li>`;
  }
}

async function refreshPrice() {
  const symbol = $("symbol").value.trim().toUpperCase() || "BTCUSDT";
  try {
    const p = await api(`/api/market/price/${symbol}`);
    $("price-line").textContent = `Preço ${p.symbol}: ${money(p.price)}`;
  } catch (e) {
    $("price-line").textContent = `Preço: erro (${e.message})`;
  }
}

async function refreshMarketStatus() {
  try {
    const s = await api("/api/market/status");
    $("market-status").textContent = s.binance_reachable
      ? `Mercado: OK (serverTime=${s.server_time_ms})`
      : `Mercado: offline (${s.error || s.status})`;
  } catch (e) {
    $("market-status").textContent = "Mercado: " + e.message;
  }
}

async function refreshAll() {
  await Promise.all([
    refreshHealth(),
    refreshAccount(),
    refreshBot(),
    refreshPositions(),
    refreshOrders(),
    refreshLogs(),
    refreshPrice(),
    refreshMarketStatus(),
  ]);
}

$("collect-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const symbol = $("symbol").value.trim().toUpperCase();
  const interval = $("interval").value;
  $("market-out").textContent = "Coletando…";
  try {
    const data = await api("/api/market/collect", {
      method: "POST",
      body: JSON.stringify({ symbol, interval, limit: 500 }),
    });
    $("market-out").textContent = JSON.stringify(data, null, 2);
    await refreshPrice();
  } catch (e) {
    $("market-out").textContent = e.message;
  }
});

$("btn-signal").addEventListener("click", async () => {
  const symbol = $("symbol").value.trim().toUpperCase();
  const interval = $("interval").value;
  $("market-out").textContent = "Gerando sinal…";
  try {
    const data = await api(
      `/api/signals/latest?symbol=${encodeURIComponent(symbol)}&interval=${encodeURIComponent(interval)}`
    );
    $("market-out").textContent = JSON.stringify(data, null, 2);
  } catch (e) {
    $("market-out").textContent = e.message;
  }
});

$("btn-backtest").addEventListener("click", async () => {
  const symbol = $("symbol").value.trim().toUpperCase();
  const interval = $("interval").value;
  $("market-out").textContent = "Rodando backtest…";
  try {
    const data = await api("/api/backtests/run", {
      method: "POST",
      body: JSON.stringify({ symbol, interval, limit: 500, fast: 9, slow: 21 }),
    });
    const slim = {
      run_id: data.run_id,
      strategy: data.strategy,
      metrics: data.metrics,
      trades: data.trades?.length,
      final_equity: data.final_equity,
    };
    $("market-out").textContent = JSON.stringify(slim, null, 2);
  } catch (e) {
    $("market-out").textContent = e.message;
  }
});

$("btn-start").addEventListener("click", async () => {
  try {
    await api("/api/bot/start-paper", { method: "POST" });
    await refreshBot();
  } catch (e) {
    alert(e.message);
  }
});

$("btn-stop").addEventListener("click", async () => {
  try {
    await api("/api/bot/stop", { method: "POST" });
    await refreshBot();
  } catch (e) {
    alert(e.message);
  }
});

$("btn-tick").addEventListener("click", async () => {
  $("market-out").textContent = "Executando tick paper…";
  try {
    const data = await api("/api/bot/tick", { method: "POST" });
    $("market-out").textContent = JSON.stringify(data, null, 2);
    await refreshAll();
  } catch (e) {
    $("market-out").textContent = e.message;
  }
});

$("btn-kill").addEventListener("click", async () => {
  if (!confirm("Emergency stop? Kill switch + para o bot paper.")) return;
  try {
    await api("/api/bot/emergency-stop", {
      method: "POST",
      body: JSON.stringify({ reason: "Dashboard emergency stop" }),
    });
    await refreshBot();
  } catch (e) {
    alert(e.message);
  }
});

$("btn-reset-kill").addEventListener("click", async () => {
  try {
    await api("/api/bot/reset-emergency-stop", { method: "POST" });
    await refreshBot();
  } catch (e) {
    alert(e.message);
  }
});

refreshAll();
setInterval(refreshAll, 15000);
