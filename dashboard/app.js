"use strict";
const NY = "America/New_York";
const STRATEGY = { S1: "1 · Bias + FVG", S2: "2 · Key candle sweep", S3: "3 · Session sweep" };
const $ = (id) => document.getElementById(id);

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const fmtTime = (iso) => !iso ? "-" : new Date(iso).toLocaleString("en-GB", {
  timeZone: NY, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
const money = (n) => n == null ? "-" : (n < 0 ? "-$" : "$") + Math.abs(n).toFixed(2);
const price = (n) => n == null ? "-" : Number(n).toFixed(2);
const ago = (s) => s == null ? "unknown" : s < 90 ? s + "s ago" : s < 5400 ? Math.round(s / 60) + " min ago" : Math.round(s / 3600) + " h ago";

function el(tag, props, ...kids) {
  const e = document.createElement(tag);
  Object.assign(e, props || {});
  kids.flat().forEach((k) => e.append(k instanceof Node ? k : document.createTextNode(k)));
  return e;
}
async function get(path) {
  // Absolute URL from the origin: a page opened as https://user:pass@host/ would otherwise make fetch() throw.
  const r = await fetch(location.origin + path, { cache: "no-store", credentials: "include" });
  if (!r.ok) throw new Error(path + " " + r.status);
  return r.json();
}

/* ---------------------------------------------------------------- status */
function renderStatus(st) {
  const b = $("banner");
  const mode = $("mode");
  mode.textContent = st.mode === "demo-orders" ? "DEMO · fake money" : st.mode === "dry-run" ? "DRY RUN · no orders" : "…";
  mode.className = "chip " + (st.mode === "demo-orders" ? "demo" : "dry");
  b.textContent = "";
  if (!st.alive) {
    b.className = "banner bad";
    b.append(st.age_seconds == null ? "Bot has not reported yet" : "Bot is NOT responding", el("small", {},
      st.age_seconds == null ? (st.note || "") : "Last seen " + ago(st.age_seconds) + ". Tell the server person."));
    return;
  }
  if (st.halted) {
    b.className = "banner warn";
    b.append("Stopped for today: daily loss limit reached", el("small", {}, "Trading resumes at 18:00 New York time."));
  } else {
    b.className = "banner ok";
    b.append(st.in_trade ? "Bot is running · trade is open" : "Bot is running · watching the market",
      el("small", {}, "Last check " + ago(st.age_seconds) + " · " + (st.note || "")));
  }
  if (st.last_error) b.append(el("small", { className: "neg" }, "Last error: " + st.last_error));
}

function card(label, value, cls) {
  return el("div", { className: "card" }, el("div", { className: "l" }, label), el("div", { className: "v " + (cls || "") }, value));
}
function renderCards(st, sm) {
  const c = $("cards");
  c.textContent = "";
  const cls = (n) => n > 0 ? "pos" : n < 0 ? "neg" : "";
  c.append(
    card("Gold price", price(st.price)),
    card("Balance (virtual)", money(st.balance)),
    card("Today's profit", money(sm.today_pnl), cls(sm.today_pnl)),
    card("Total profit", money(sm.total_pnl), cls(sm.total_pnl)),
    card("Trades today", st.trades_today != null ? st.trades_today + " / " + st.max_trades : "-"),
    card("Win rate", sm.win_rate == null ? "-" : sm.win_rate + "%"),
    card("Closed trades", String(sm.trades_closed) + (sm.trades_total > sm.trades_closed ? " (+" + (sm.trades_total - sm.trades_closed) + " open/paper)" : "")),
    card("Avg planned RR", sm.avg_planned_rr == null ? "-" : "1 : " + sm.avg_planned_rr),
  );
}

/* ---------------------------------------------------------------- tables */
function renderStrategies(sm) {
  const tb = document.querySelector("#strategies tbody");
  tb.textContent = "";
  Object.keys(STRATEGY).forEach((k) => {
    const s = sm.by_strategy[k] || { trades: 0, wins: 0, pnl: 0 };
    tb.append(el("tr", {}, el("td", {}, STRATEGY[k]), el("td", {}, String(s.trades)), el("td", {}, String(s.wins)),
      el("td", { className: s.pnl > 0 ? "pos" : s.pnl < 0 ? "neg" : "" }, money(s.pnl))));
  });
}

function resultOf(t) {
  if (t.dry_run) return "Paper signal";
  if (t.pnl == null) return "Open";
  return t.outcome || "Closed";
}
function renderTrades(trades) {
  const tb = document.querySelector("#trades tbody");
  tb.textContent = "";
  $("trades-empty").hidden = trades.length > 0;
  trades.forEach((t) => {
    const tr = el("tr", { className: "click" },
      el("td", {}, fmtTime(t.time)), el("td", {}, STRATEGY[t.strategy] || t.strategy),
      el("td", { className: t.direction }, t.direction.toUpperCase()),
      el("td", {}, price(t.entry)), el("td", {}, price(t.sl)), el("td", {}, price(t.tp)),
      el("td", {}, "1:" + t.rr), el("td", {}, resultOf(t)),
      el("td", { className: t.pnl > 0 ? "pos" : t.pnl < 0 ? "neg" : "" }, t.pnl == null ? "-" : money(t.pnl)));
    tr.addEventListener("click", () => openTrade(t));
    tb.append(tr);
  });
}

function renderEvents(events) {
  const ul = $("events");
  ul.textContent = "";
  $("events-empty").hidden = events.length > 0;
  events.forEach((e) => ul.append(el("li", {}, el("span", { className: "t" }, fmtTime(e.time) + " · " + e.kind),
    el("span", { className: e.kind }, e.message))));
}

/* ---------------------------------------------------------------- charts */
function setupCanvas(canvas) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = Number(canvas.getAttribute("height"));
  canvas.width = w * dpr; canvas.height = h * dpr;
  const g = canvas.getContext("2d");
  g.scale(dpr, dpr);
  g.clearRect(0, 0, w, h);
  return { g, w, h };
}

function drawEquity(curve) {
  const canvas = $("equity");
  $("equity-empty").hidden = curve.length > 0;
  canvas.hidden = curve.length === 0;
  if (!curve.length) return;
  const { g, w, h } = setupCanvas(canvas);
  const vals = [0, ...curve.map((p) => p.pnl)];
  const lo = Math.min(...vals), hi = Math.max(...vals), pad = 24;
  const span = hi - lo || 1;
  const x = (i) => pad + (i / Math.max(vals.length - 1, 1)) * (w - pad * 2);
  const y = (v) => h - pad - ((v - lo) / span) * (h - pad * 2);
  g.strokeStyle = css("--line"); g.beginPath(); g.moveTo(pad, y(0)); g.lineTo(w - pad, y(0)); g.stroke();
  g.fillStyle = css("--muted"); g.font = "11px system-ui";
  g.fillText(money(hi), 4, 12); g.fillText(money(lo), 4, h - 4);
  g.strokeStyle = vals[vals.length - 1] >= 0 ? css("--good") : css("--bad"); g.lineWidth = 2; g.beginPath();
  vals.forEach((v, i) => (i ? g.lineTo(x(i), y(v)) : g.moveTo(x(i), y(v))));
  g.stroke();
}

function drawTradeChart(canvas, ch) {
  const { g, w, h } = setupCanvas(canvas);
  const cs = ch.candles;
  if (!cs || !cs.length) return;
  const levels = [ch.entry, ch.sl, ch.tp, ch.invalidation].filter((v) => v != null);
  const lows = cs.map((c) => c[3]).concat(levels), highs = cs.map((c) => c[2]).concat(levels);
  let lo = Math.min(...lows), hi = Math.max(...highs);
  const m = (hi - lo) * 0.05 || 1; lo -= m; hi += m;
  const left = 8, right = 56, top = 8, bottom = 8;
  const y = (v) => top + (1 - (v - lo) / (hi - lo)) * (h - top - bottom);
  const cw = (w - left - right) / cs.length;
  const x = (i) => left + i * cw + cw / 2;

  if (ch.zone) { // zone first, so candles draw over it
    g.fillStyle = "rgba(217,164,0,.22)";
    g.fillRect(left, y(ch.zone.high), w - left - right, Math.max(y(ch.zone.low) - y(ch.zone.high), 2));
  }
  cs.forEach((c, i) => {
    const up = c[4] >= c[1];
    g.strokeStyle = g.fillStyle = up ? css("--good") : css("--bad");
    g.beginPath(); g.moveTo(x(i), y(c[2])); g.lineTo(x(i), y(c[3])); g.stroke();
    const top1 = y(Math.max(c[1], c[4])), hgt = Math.max(Math.abs(y(c[1]) - y(c[4])), 1);
    g.fillRect(x(i) - cw * 0.35, top1, cw * 0.7, hgt);
  });
  const line = (v, color, label, dash) => {
    if (v == null) return;
    g.strokeStyle = color; g.fillStyle = color; g.lineWidth = 1.5; g.setLineDash(dash || []);
    g.beginPath(); g.moveTo(left, y(v)); g.lineTo(w - right, y(v)); g.stroke(); g.setLineDash([]);
    g.font = "11px system-ui"; g.fillText(label + " " + v.toFixed(1), w - right + 4, y(v) + 4);
  };
  line(ch.invalidation, "#8b95a1", "lvl", [3, 3]);
  line(ch.tp, "#16794c", "TP"); line(ch.sl, "#c0352b", "SL"); line(ch.entry, "#2457c5", "in");
}

/* ----------------------------------------------------------------- modal */
function openTrade(t) {
  $("m-title").textContent = (STRATEGY[t.strategy] || t.strategy) + " · " + t.direction.toUpperCase() + " · " + fmtTime(t.time);
  $("m-reason").textContent = t.reason || "";
  const facts = $("m-facts");
  facts.textContent = "";
  const rows = [
    ["Result", resultOf(t) + (t.pnl != null ? " (" + money(t.pnl) + ")" : "")],
    ["Entry / Stop / Target", price(t.entry) + " / " + price(t.sl) + " / " + price(t.tp)],
    ["Risk : reward", "1 : " + t.rr + " (target " + t.tp_pct + "% of balance)"],
    ["Money at stake", "stop " + money(t.sl_usd) + " · target " + money(t.tp_usd)],
    ["Size", t.lot + " lot"],
  ];
  if (t.exit != null) rows.splice(2, 0, ["Exit price", price(t.exit)]);
  rows.forEach(([k, v]) => facts.append(el("dt", {}, k), el("dd", {}, v)));
  $("modal").hidden = false;
  drawTradeChart($("m-chart"), t.chart || {});
}
$("close").addEventListener("click", () => ($("modal").hidden = true));
$("modal").addEventListener("click", (e) => { if (e.target.id === "modal") $("modal").hidden = true; });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("modal").hidden = true; });

/* ------------------------------------------------------------------ main */
async function refresh() {
  try {
    const [st, sm, trades, events] = await Promise.all([get("/api/status"), get("/api/summary"), get("/api/trades"), get("/api/events")]);
    renderStatus(st); renderCards(st, sm); renderStrategies(sm); drawEquity(sm.equity_curve);
    renderTrades(trades); renderEvents(events);
    $("updated").textContent = "Updated " + new Date().toLocaleTimeString("en-GB", { timeZone: NY }) + " NY.";
  } catch (err) {
    const b = $("banner");
    b.className = "banner bad"; b.textContent = "Cannot reach the dashboard server (" + err.message + ")";
  }
}
refresh();
setInterval(refresh, 15000);
window.addEventListener("resize", () => { if ($("modal").hidden) refresh(); });
