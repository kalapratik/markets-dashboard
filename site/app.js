const MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];

const TAPE = ["SPY", "QQQ", "IWM", "VIX", "DXY", "BTC", "US2Y", "US10Y"];

const FLOW_KEYS = [
  ["d1", "1D"],
  ["w1", "1W"],
  ["m1", "1M"],
  ["m3", "3M"],
  ["ytd", "YTD"],
  ["y1", "12M"],
];

const SECTOR_COLOR = {
  XLK: "#7ecbff",
  XLF: "#e2b340",
  XLV: "#3dd68c",
  XLE: "#ff6b78",
  XLI: "#c084fc",
  XLY: "#fb923c",
  XLP: "#f472b6",
  XLU: "#67e8f9",
  XLB: "#c3e88d",
  XLRE: "#fde047",
  XLC: "#a5b4fc",
};

let tab = "main";
let marketsData = null;
let dramData = null;
let flowsData = null;
let dramState = "idle";
let flowsState = "idle";
let flowHorizon = "cum3m";

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function fmtDate(iso) {
  if (!iso) return "—";
  const [y, m, d] = iso.split("-").map(Number);
  if (!m) return iso;
  return `${String(d).padStart(2, "0")} ${MONTHS[m - 1]} ${y}`;
}

function fmtStamp(iso) {
  if (!iso) return "";
  const date = iso.slice(0, 10);
  const time = iso.slice(11, 16);
  return `${fmtDate(date)} ${time} UTC`;
}

function fmtLast(value, decimals) {
  if (value == null || Number.isNaN(value)) return "—";
  return value.toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

function fmtMove(value, kind) {
  if (value == null || Number.isNaN(value)) return { text: "—", cls: "flat" };
  const eps = kind === "yield" ? 0.05 : 0.005;
  if (Math.abs(value) < eps) {
    return { text: kind === "yield" ? "0bp" : "0.00%", cls: "flat" };
  }
  const sign = value > 0 ? "+" : "";
  if (kind === "yield") {
    const digits = Math.abs(value - Math.round(value)) < 0.05 ? 0 : 1;
    return { text: `${sign}${value.toFixed(digits)}bp`, cls: value > 0 ? "up" : "down" };
  }
  return { text: `${sign}${value.toFixed(2)}%`, cls: value > 0 ? "up" : "down" };
}

function fmtPp(value) {
  if (value == null || Number.isNaN(value)) return null;
  if (Math.abs(value) < 0.005) return { text: "0.00pp", cls: "flat" };
  const sign = value > 0 ? "+" : "";
  return { text: `${sign}${value.toFixed(2)}pp`, cls: value > 0 ? "up" : "down" };
}

function fmtUsd(value) {
  if (value == null || Number.isNaN(value)) return "—";
  const sign = value < 0 ? "-" : value > 0 ? "+" : "";
  const abs = Math.abs(value);
  let body;
  if (abs >= 1e9) body = `${(abs / 1e9).toFixed(2)}bn`;
  else if (abs >= 1e6) body = `${(abs / 1e6).toFixed(1)}m`;
  else if (abs >= 1e3) body = `${(abs / 1e3).toFixed(0)}k`;
  else body = abs.toFixed(0);
  return `${sign}$${body}`;
}

function fmtPct(value) {
  if (value == null || Number.isNaN(value)) return "—";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(2)}%`;
}

function fmtAum(value) {
  if (value == null || Number.isNaN(value)) return "—";
  const abs = Math.abs(value);
  if (abs >= 1e9) return `$${(abs / 1e9).toFixed(1)}bn`;
  if (abs >= 1e6) return `$${(abs / 1e6).toFixed(0)}m`;
  return `$${Math.round(abs).toLocaleString("en-US")}`;
}

function fmtWeight(value) {
  if (value == null || Number.isNaN(value)) return "—";
  return `${value.toFixed(2)}%`;
}

function indexRows(data) {
  const map = new Map();
  const prices = [];
  for (const group of data.groups || []) {
    for (const row of group.rows) {
      map.set(row.id, row);
      if (row.kind !== "yield") prices.push(row);
    }
  }
  return { map, prices };
}

function vixTag(level) {
  if (level == null) return "";
  if (level >= 30) return "STRESS";
  if (level >= 20) return "ELEVATED";
  if (level < 14) return "LOW";
  return "";
}

function addItem(line, label, lastText, move, tag) {
  const item = el("span", "item");
  item.append(el("span", "dot", "·"));
  item.append(el("span", "sym", label));
  if (lastText) item.append(el("span", "px", lastText));
  if (move) item.append(el("span", `chg ${move.cls}`, move.text));
  if (tag) item.append(el("span", "tag", tag));
  line.append(item);
}

function tabFromHash() {
  const name = (location.hash || "#main").replace("#", "");
  if (name === "dram" || name === "flows") return name;
  return "main";
}

function renderHeader(data) {
  const header = document.getElementById("top");
  header.replaceChildren();
  const brand = el("h1", "brand", "MARKETS");
  brand.append(el("span", null, "EOD DESK"));
  const asof = el("div", "asof");
  asof.append(el("div", "date", fmtDate(data.asOf)));
  asof.append(el("div", "sub", `US CASH CLOSE · UPDATED ${fmtStamp(data.generatedAt)}`));
  header.append(brand, asof);
  const titles = { main: "MARKETS", dram: "MARKETS · DRAM", flows: "MARKETS · ETF FLOWS" };
  document.title = `${titles[tab] || "MARKETS"} · ${fmtDate(data.asOf)}`;
}

function renderStrip(data) {
  const strip = document.getElementById("strip");
  const { map, prices } = indexRows(data);
  strip.hidden = false;
  strip.replaceChildren();

  const tape = el("div", "line");
  tape.append(el("span", "k", "TAPE"));
  for (const id of TAPE) {
    const row = map.get(id);
    if (!row) continue;
    const last = row.kind === "yield"
      ? `${fmtLast(row.last, row.decimals)}%`
      : fmtLast(row.last, row.decimals);
    const move = fmtMove(row.chg && row.chg.d1, row.kind);
    const tag = id === "VIX" ? vixTag(row.last) : "";
    addItem(tape, row.id, last, move, tag);
  }
  const y2 = map.get("US2Y");
  const y10 = map.get("US10Y");
  if (y2 && y10 && y2.last != null && y10.last != null) {
    addItem(tape, "2s10s", null, fmtMove((y10.last - y2.last) * 100, "yield"), "");
  }
  const spy = map.get("SPY");
  const rsp = map.get("RSP");
  if (spy && rsp && spy.chg && rsp.chg && spy.chg.d1 != null && rsp.chg.d1 != null) {
    addItem(tape, "RSP-SPY", null, fmtPp(rsp.chg.d1 - spy.chg.d1), "");
  }
  strip.append(tape);

  const ranked = prices
    .filter((row) => row.chg && row.chg.d1 != null)
    .sort((a, b) => b.chg.d1 - a.chg.d1);
  if (ranked.length) {
    const moves = el("div", "line");
    moves.append(el("span", "k", "1D"));
    moves.append(el("span", "k up", "UP"));
    for (const row of ranked.slice(0, 3)) {
      addItem(moves, row.id, null, fmtMove(row.chg.d1, "price"), "");
    }
    moves.append(el("span", "k down", "DN"));
    for (const row of ranked.slice(-3).reverse()) {
      addItem(moves, row.id, null, fmtMove(row.chg.d1, "price"), "");
    }
    strip.append(moves);
  }
}

function rangeCell(row) {
  const td = el("td");
  const wrap = el("span", "rng");
  const track = el("span", "track");
  const mark = document.createElement("i");
  let pos = 50;
  if (row.low52 != null && row.high52 != null && row.high52 > row.low52 && row.last != null) {
    pos = ((row.last - row.low52) / (row.high52 - row.low52)) * 100;
    pos = Math.max(0, Math.min(100, pos));
  }
  mark.style.left = `${pos}%`;
  track.append(mark);
  wrap.append(track, el("span", "pos", String(Math.round(pos))));
  const low = fmtLast(row.low52, row.decimals);
  const high = fmtLast(row.high52, row.decimals);
  wrap.title = `52w close range ${low} – ${high} · ${Math.round(pos)}%`;
  td.append(wrap);
  return td;
}

function sparkCell(values) {
  const td = el("td");
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 84 18");
  svg.setAttribute("class", "spark");
  svg.setAttribute("aria-hidden", "true");
  if (values && values.length >= 2) {
    const min = Math.min(...values);
    const max = Math.max(...values);
    const span = max - min || 1;
    const up = values[values.length - 1] >= values[0];
    svg.classList.add(up ? "up" : "down");
    const points = values.map((value, i) => {
      const x = (i / (values.length - 1)) * 84;
      const y = 16.5 - ((value - min) / span) * 15;
      return `${x.toFixed(2)},${y.toFixed(2)}`;
    }).join(" ");
    const line = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    line.setAttribute("points", points);
    svg.append(line);
  }
  td.append(svg);
  return td;
}

function renderTable(group, asOf) {
  const table = document.createElement("table");
  const head = document.createElement("thead");
  const hr = document.createElement("tr");
  for (const label of ["NAME", "LAST", "1D", "1W", "1M", "YTD", "52W", "3M"]) {
    hr.append(el("th", null, label));
  }
  head.append(hr);
  const body = document.createElement("tbody");
  for (const row of group.rows) {
    const tr = document.createElement("tr");
    const name = el("td", "name");
    name.append(el("span", "sym", row.id));
    name.append(el("span", "lbl", row.name));
    if (row.lastDate && row.lastDate !== asOf) {
      const stale = el("span", "stale", fmtDate(row.lastDate).slice(0, 6));
      stale.title = `Last print ${fmtDate(row.lastDate)}`;
      name.append(stale);
    }
    name.title = [row.name, row.symbol, row.source, row.lastDate].filter(Boolean).join(" · ");
    tr.append(name);

    const last = el("td", null, row.kind === "yield"
      ? `${fmtLast(row.last, row.decimals)}%`
      : fmtLast(row.last, row.decimals));
    tr.append(last);

    for (const key of ["d1", "w1", "m1", "ytd"]) {
      const move = fmtMove(row.chg ? row.chg[key] : null, row.kind);
      tr.append(el("td", move.cls, move.text));
    }
    tr.append(rangeCell(row), sparkCell(row.spark));
    body.append(tr);
  }
  table.append(head, body);
  return table;
}

function renderGrid(data) {
  const grid = document.getElementById("grid");
  grid.replaceChildren();
  const columns = [el("div", "col"), el("div", "col")];
  for (const group of data.groups || []) {
    const panel = el("section", "panel");
    const title = el("h2", null, group.label);
    if (group.note) title.append(el("span", "note", group.note));
    const scroller = el("div", "scroller");
    scroller.append(renderTable(group, data.asOf));
    panel.append(title, scroller);
    const index = Math.max(0, Math.min(1, (group.column || 1) - 1));
    columns[index].append(panel);
  }
  grid.append(...columns.filter((col) => col.childElementCount));
}

function renderStatus(message, host) {
  const node = host || document.getElementById("grid");
  node.replaceChildren(el("div", null, message));
  node.firstChild.id = "status";
}

function renderFooter(data) {
  const foot = document.getElementById("foot");
  foot.replaceChildren();
  if (data.failures && data.failures.length) {
    const miss = el("div", "miss");
    miss.textContent = `MISSING · ${data.failures.map((item) => `${item.id} (${item.error})`).join(" · ")}`;
    foot.append(miss);
  }
  foot.append(el(
    "div",
    null,
    "EOD aligned to the US cash session · Yahoo Finance chart · US Treasury par curve · currency-api USD/CNH · FRED / CoinGecko fallback · index rows are price levels · EEM and ACWX are ETF total return · front-month futures carry roll gaps · not a live feed",
  ));
}

function renderDramFooter(data) {
  const foot = document.getElementById("foot");
  foot.replaceChildren();
  if (data.unmapped && data.unmapped.length) {
    foot.append(el("div", "miss", `UNMAPPED SWAP · ${data.unmapped.map((item) => `${item.ticker} ${item.name}`).join(" · ")}`));
  }
  if (data.failures && data.failures.length) {
    foot.append(el("div", "miss", `MISSING · ${data.failures.map((item) => `${item.id} (${item.error})`).join(" · ")}`));
  }
  const line = el("div");
  line.append("Weights: ");
  const file = el("a", null, "Roundhill daily holdings");
  file.href = data.source;
  file.target = "_blank";
  file.rel = "noopener";
  line.append(file);
  line.append(`, as of ${fmtDate(data.asOf)}. Returns: Yahoo chart, local currency. Swaps are folded into the underlying. Money-market, FX and cash are unpriced. `);
  const page = el("a", null, "Roundhill Memory ETF");
  page.href = data.fundPage;
  page.target = "_blank";
  page.rel = "noopener";
  line.append(page);
  line.append(".");
  foot.append(line);
}

function renderFlowsFooter(data) {
  const foot = document.getElementById("foot");
  foot.replaceChildren();
  for (const note of data.notes || []) {
    const warn = note.startsWith("†") || note.startsWith("AUM");
    foot.append(el("div", warn ? "miss" : null, note));
  }
  if (data.failures && data.failures.length) {
    foot.append(el("div", "miss", `MISSING · ${data.failures.map((item) => `${item.ticker} (${item.error})`).join(" · ")}`));
  }
  const line = el("div");
  line.append("Creations/redemptions, not secondary volume. Flow dated D struck on D-1. Flows computed by ");
  const link = el("a", null, "ETFIQ");
  link.href = data.page || "https://etfiq.com/flows/";
  link.target = "_blank";
  link.rel = "noopener";
  line.append(link);
  line.append(`, as of ${fmtDate(data.asOf)}.`);
  foot.append(line);
}

function paintFooter() {
  if (tab === "flows" && flowsData) renderFlowsFooter(flowsData);
  else if (tab === "dram" && dramData) renderDramFooter(dramData);
  else if (tab === "main" && marketsData) renderFooter(marketsData);
  else document.getElementById("foot").replaceChildren();
}

function showTab(name) {
  tab = name;
  for (const id of ["main", "dram", "flows"]) {
    document.getElementById(`view-${id}`).hidden = id !== name;
    const link = document.querySelector(`#tabs a[data-tab="${id}"]`);
    if (link) link.classList.toggle("on", id === name);
  }
  if (name === "main" && marketsData) {
    renderStrip(marketsData);
    renderGrid(marketsData);
  }
  if (name === "dram") loadDram();
  if (name === "flows") loadFlows();
  if (marketsData) renderHeader(marketsData);
  paintFooter();
}

function bookRow(row, bench) {
  const tr = document.createElement("tr");
  if (row.line === "fund") tr.className = "fund";
  const name = el("td", "name");
  name.append(el("span", "sym", row.id));
  if (row.ccy && row.ccy !== "USD" && row.line === "equity") name.append(el("span", "ccy", row.ccy));
  if (row.line && row.line !== "equity" && row.line !== "fund") {
    name.append(el("span", "kind", row.line.toUpperCase()));
  }
  name.append(el("span", "lbl", row.name));
  if (row.viaSwap) {
    const mark = el("span", "via", "SWP");
    mark.title = row.swapWeight != null
      ? `Swap ${fmtWeight(row.swapWeight)} of ${fmtWeight(row.weight)}`
      : "Part of this weight is a total-return swap";
    name.append(mark);
  }
  if (row.lastDate && bench && row.lastDate !== bench) {
    const stale = el("span", "stale", fmtDate(row.lastDate).slice(0, 6));
    stale.title = `Last print ${fmtDate(row.lastDate)}`;
    name.append(stale);
  }
  name.title = [row.name, row.ticker, row.symbol, row.cusip, row.ccy, row.lastDate].filter(Boolean).join(" · ");
  tr.append(name);
  tr.append(el("td", row.weight != null && row.weight < 0 ? "flat" : null, fmtWeight(row.weight)));
  tr.append(el("td", null, fmtLast(row.last, row.decimals == null ? 2 : row.decimals)));
  for (const key of ["d1", "w1", "m1", "ytd"]) {
    const move = fmtMove(row.chg ? row.chg[key] : null, "price");
    tr.append(el("td", move.cls, move.text));
  }
  tr.append(rangeCell(row), sparkCell(row.spark));
  return tr;
}

function renderDram(data) {
  const host = document.getElementById("view-dram");
  host.replaceChildren();
  const panel = el("section", "panel");
  const title = el("h2", null, "DRAM · ROUNDHILL MEMORY");
  const bits = [`${data.count} LINES`, fmtAum(data.netAssets), `WEIGHTS ${fmtDate(data.asOf)}`];
  title.append(el("span", "note", bits.join(" · ")));
  const scroller = el("div", "scroller");
  const table = document.createElement("table");
  const head = document.createElement("thead");
  const hr = document.createElement("tr");
  for (const label of ["NAME", "WGT", "LAST", "1D", "1W", "1M", "YTD", "52W", "3M"]) {
    hr.append(el("th", null, label));
  }
  head.append(hr);
  const body = document.createElement("tbody");
  const bench = data.fund && data.fund.lastDate;
  if (data.fund) body.append(bookRow(data.fund, bench));
  for (const row of data.rows || []) body.append(bookRow(row, bench));
  table.append(head, body);
  scroller.append(table);
  panel.append(title, scroller);
  host.append(panel);
}

async function loadDram() {
  if (dramState === "loading") return;
  if (dramState === "ready" && dramData) {
    renderDram(dramData);
    paintFooter();
    return;
  }
  dramState = "loading";
  renderStatus("LOADING", document.getElementById("view-dram"));
  try {
    const res = await fetch("data/dram.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    dramData = await res.json();
    dramState = "ready";
    if (tab === "dram") {
      renderDram(dramData);
      paintFooter();
    }
  } catch (err) {
    dramState = "error";
    if (tab === "dram") renderStatus(`NO HOLDINGS · ${err.message}`, document.getElementById("view-dram"));
  }
}

function flowCell(cell, partial) {
  const td = el("td", "flow");
  if (!cell || cell.usd == null) {
    td.append(el("span", "usd flat", "—"));
    return td;
  }
  td.classList.add(cell.usd > 0 ? "up" : cell.usd < 0 ? "down" : "flat");
  const pct = el("span", "pct", cell.pct == null ? "" : fmtPct(cell.pct));
  if (partial) pct.append(el("span", "mark", "†"));
  if (cell.basis === "nport" || cell.basis === "trailing") pct.append(el("span", "mark", " N"));
  td.append(el("span", "usd", fmtUsd(cell.usd)), pct);
  if (partial && cell.excluded && cell.excluded.length) {
    td.title = `Excludes ${cell.excluded.join(", ")}. % of full basket AUM.`;
  }
  return td;
}

function etfFlowCell(etf, key) {
  const cell = (etf.flows || {})[key];
  const td = flowCell(cell, false);
  if (key === "y1" && cell && cell.basis && cell.basis !== "daily") {
    const kind = cell.basis === "nport" ? "N-PORT" : "Trailing N-PORT months";
    td.title = `${kind} ${etf.y1From || ""} to ${etf.y1To || ""}. Not in the sector sum.`;
  }
  return td;
}

function extreme(sectors, key) {
  const rows = sectors.filter((sector) => sector.flows[key] && sector.flows[key].usd != null);
  if (!rows.length) return null;
  const sorted = rows.slice().sort((a, b) => a.flows[key].usd - b.flows[key].usd);
  return { low: sorted[0], high: sorted[sorted.length - 1] };
}

function side(line, label, sector, key) {
  line.append(el("span", "k", label));
  if (!sector) {
    line.append(el("span", "flat", "—"));
    return;
  }
  const cell = sector.flows[key];
  const cls = cell.usd > 0 ? "up" : "down";
  line.append(el("span", "sym", sector.short));
  line.append(el("span", `chg ${cls}`, fmtUsd(cell.usd)));
}

function renderRotation(data) {
  const panel = el("section", "panel");
  const title = el("h2", null, "ROTATION");
  const bits = [`AS OF ${fmtDate(data.asOf)}`];
  if (data.struck) bits.push(`STRUCK ${fmtDate(data.struck)}`);
  title.append(el("span", "note", bits.join(" · ")));
  const body = el("div", "rot");
  for (const [key, label] of [["w1", "1W"], ["m1", "1M"]]) {
    const ends = extreme(data.sectors, key);
    const line = el("div", "line");
    line.append(el("span", "k", label));
    side(line, "IN", ends && ends.high.flows[key].usd > 0 ? ends.high : null, key);
    side(line, "OUT", ends && ends.low.flows[key].usd < 0 ? ends.low : null, key);
    body.append(line);
  }
  const gaps = (data.sectors || [])
    .filter((sector) => sector.flows.m1 && sector.flows.m1.pct != null && sector.px1m != null)
    .map((sector) => ({ sector, gap: sector.flows.m1.pct - sector.px1m }))
    .sort((a, b) => b.gap - a.gap);
  if (gaps.length) {
    const line = el("div", "line");
    line.append(el("span", "k", "1M GAP"));
    const picks = gaps.length === 1 ? [gaps[0]] : [gaps[0], gaps[gaps.length - 1]];
    for (const item of picks) {
      const flow = fmtMove(item.sector.flows.m1.pct, "price");
      const px = fmtMove(item.sector.px1m, "price");
      const itemNode = el("span", "item");
      itemNode.append(el("span", "dot", "·"));
      itemNode.append(el("span", "sym", item.sector.short));
      itemNode.append(el("span", "lbl", " flow "));
      itemNode.append(el("span", flow.cls, flow.text));
      itemNode.append(el("span", "lbl", " px "));
      itemNode.append(el("span", px.cls, px.text));
      line.append(itemNode);
    }
    body.append(line);
  }
  panel.append(title, body);
  return panel;
}

function drawChart(svg, sectors, horizon) {
  const width = 720;
  const height = 240;
  const left = 58;
  const right = 12;
  const top = 12;
  const bottom = 22;
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("class", "chart");
  svg.replaceChildren();
  const series = sectors
    .map((sector) => ({ sector, points: sector[horizon] || [] }))
    .filter((item) => item.points.length >= 2);
  if (!series.length) return;
  let min = 0;
  let max = 0;
  let t0 = Infinity;
  let t1 = -Infinity;
  for (const item of series) {
    for (const point of item.points) {
      min = Math.min(min, point[1]);
      max = Math.max(max, point[1]);
      const time = Date.parse(point[0]);
      t0 = Math.min(t0, time);
      t1 = Math.max(t1, time);
    }
  }
  if (min === max) {
    min -= 1;
    max += 1;
  }
  const pad = (max - min) * 0.08;
  min -= pad;
  max += pad;
  const xOf = (iso) => left + ((Date.parse(iso) - t0) / (t1 - t0 || 1)) * (width - left - right);
  const yOf = (value) => top + (1 - (value - min) / (max - min)) * (height - top - bottom);
  const zero = document.createElementNS("http://www.w3.org/2000/svg", "line");
  zero.setAttribute("class", "zero");
  zero.setAttribute("x1", String(left));
  zero.setAttribute("x2", String(width - right));
  zero.setAttribute("y1", yOf(0).toFixed(2));
  zero.setAttribute("y2", yOf(0).toFixed(2));
  svg.append(zero);
  for (const value of [max, 0, min]) {
    const label = document.createElementNS("http://www.w3.org/2000/svg", "text");
    label.setAttribute("x", "4");
    label.setAttribute("y", String(yOf(value) + 3));
    label.textContent = fmtUsd(value);
    svg.append(label);
  }
  const first = new Date(t0).toISOString().slice(0, 10);
  const last = new Date(t1).toISOString().slice(0, 10);
  for (const [iso, anchor] of [[first, "start"], [last, "end"]]) {
    const label = document.createElementNS("http://www.w3.org/2000/svg", "text");
    label.setAttribute("x", anchor === "start" ? String(left) : String(width - right));
    label.setAttribute("y", String(height - 6));
    label.setAttribute("text-anchor", anchor === "start" ? "start" : "end");
    label.textContent = fmtDate(iso);
    svg.append(label);
  }
  for (const item of series) {
    const poly = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    poly.setAttribute("fill", "none");
    poly.setAttribute("stroke", SECTOR_COLOR[item.sector.id] || "#d7dee6");
    poly.setAttribute("stroke-width", "1.6");
    poly.setAttribute("points", item.points.map((point) => `${xOf(point[0]).toFixed(2)},${yOf(point[1]).toFixed(2)}`).join(" "));
    const end = item.points[item.points.length - 1];
    poly.setAttribute("title", `${item.sector.short} ${fmtUsd(end[1])}`);
    svg.append(poly);
  }
}

function drawLegend(host, sectors, horizon) {
  host.replaceChildren();
  const partialKey = horizon === "cum3m" ? "partial3m" : "partial12m";
  for (const sector of sectors) {
    const points = sector[horizon] || [];
    const end = points.length ? points[points.length - 1][1] : null;
    const item = el("span");
    const swatch = el("i", "swatch");
    swatch.style.background = SECTOR_COLOR[sector.id] || "#d7dee6";
    item.append(swatch, document.createTextNode(`${sector.short} ${fmtUsd(end)}`));
    if (sector[partialKey]) item.append(el("span", "mark", "†"));
    host.append(item);
  }
}

function renderFlows(data) {
  const host = document.getElementById("view-flows");
  host.replaceChildren();
  host.append(renderRotation(data));

  const chartPanel = el("section", "panel");
  const chartTitle = el("h2", null, "CUMULATIVE NET FLOW");
  const wins = el("span", "wins");
  const m3 = el("button", "win", "3M");
  const yBtn = el("button", "win", "12M");
  m3.type = "button";
  yBtn.type = "button";
  wins.append(m3, yBtn);
  chartTitle.append(wins);
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "Cumulative net creation by sector");
  const legend = el("div", "legend");
  const caption = el("div", "rot");
  function paint() {
    drawChart(svg, data.sectors, flowHorizon);
    drawLegend(legend, data.sectors, flowHorizon);
    m3.classList.toggle("on", flowHorizon === "cum3m");
    yBtn.classList.toggle("on", flowHorizon === "cum12m");
    const winKey = flowHorizon === "cum3m" ? "3M" : "1Y";
    const spec = data.windows && data.windows[winKey];
    caption.textContent = spec ? `${winKey === "1Y" ? "12M" : "3M"} ${fmtDate(spec.from)} – ${fmtDate(spec.to)}` : "";
  }
  m3.addEventListener("click", () => { flowHorizon = "cum3m"; paint(); });
  yBtn.addEventListener("click", () => { flowHorizon = "cum12m"; paint(); });
  chartPanel.append(chartTitle, svg, legend, caption);
  paint();
  host.append(chartPanel);

  const tablePanel = el("section", "panel");
  const tableTitle = el("h2", null, "SECTOR FLOWS");
  tableTitle.append(el("span", "note", "RANKED 1M"));
  const scroller = el("div", "scroller");
  const table = document.createElement("table");
  const head = document.createElement("thead");
  const hr = document.createElement("tr");
  hr.append(el("th", null, "SECTOR"), el("th", null, "AUM"));
  for (const [, label] of FLOW_KEYS) hr.append(el("th", null, label));
  hr.append(el("th", null, "PX 1M"));
  head.append(hr);
  const body = document.createElement("tbody");
  const ranked = (data.sectors || []).slice().sort((a, b) => {
    const au = a.flows.m1 ? a.flows.m1.usd : null;
    const bu = b.flows.m1 ? b.flows.m1.usd : null;
    if (au == null && bu == null) return 0;
    if (au == null) return 1;
    if (bu == null) return -1;
    return bu - au;
  });
  ranked.forEach((sector, index) => {
    const tr = document.createElement("tr");
    const name = el("td", "name");
    const btn = el("button", "exp");
    btn.type = "button";
    btn.append(el("span", "caret", "▸"));
    btn.append(el("span", "rank", String(index + 1).padStart(2, "0")));
    btn.append(el("span", "sym", sector.short));
    btn.append(el("span", "lbl", sector.label));
    name.append(btn);
    tr.append(name);
    const aum = el("td", null, fmtAum(sector.aum));
    aum.title = sector.etfs.map((etf) => `${etf.ticker} ${fmtAum(etf.aum)} ${etf.aumAsOf || ""}`).join(" · ");
    tr.append(aum);
    for (const [key] of FLOW_KEYS) tr.append(flowCell(sector.flows[key], sector.flows[key] && sector.flows[key].partial));
    const px = fmtMove(sector.px1m, "price");
    const pxTd = el("td", px.cls, px.text);
    pxTd.title = sector.px1mDate ? `${sector.price} through ${fmtDate(sector.px1mDate)}` : sector.price;
    tr.append(pxTd);
    tr.className = "sector";
    body.append(tr);

    const detail = document.createElement("tr");
    detail.className = "detail";
    detail.hidden = true;
    const cell = el("td");
    cell.colSpan = 9;
    const inner = document.createElement("table");
    const ihead = document.createElement("thead");
    const ihr = document.createElement("tr");
    ihr.append(el("th", null, "ETF"), el("th", null, "AUM"));
    for (const [, label] of FLOW_KEYS) ihr.append(el("th", null, label));
    ihead.append(ihr);
    const ibody = document.createElement("tbody");
    for (const etf of sector.etfs) {
      const row = document.createElement("tr");
      const ename = el("td", "name");
      ename.append(el("span", "sym", etf.ticker));
      ename.append(el("span", "lbl", etf.name || ""));
      if (etf.coverage) ename.append(el("span", "kind", etf.coverage === "daily" ? "DLY" : "MO"));
      ename.title = [etf.name, etf.issuer, etf.page, etf.aumAsOf].filter(Boolean).join(" · ");
      row.append(ename);
      const ea = el("td", null, fmtAum(etf.aum));
      ea.title = etf.aumAsOf ? `Net assets ${fmtDate(etf.aumAsOf)}` : "";
      row.append(ea);
      for (const [key] of FLOW_KEYS) row.append(etfFlowCell(etf, key));
      ibody.append(row);
    }
    inner.append(ihead, ibody);
    cell.append(inner);
    detail.append(cell);
    body.append(detail);
    tr.addEventListener("click", () => {
      detail.hidden = !detail.hidden;
      btn.querySelector(".caret").textContent = detail.hidden ? "▸" : "▾";
    });
  });
  table.append(head, body);
  scroller.append(table);
  tablePanel.append(tableTitle, scroller);
  host.append(tablePanel);
}

async function loadFlows() {
  if (flowsState === "loading") return;
  if (flowsState === "ready" && flowsData) {
    renderFlows(flowsData);
    paintFooter();
    return;
  }
  flowsState = "loading";
  renderStatus("LOADING", document.getElementById("view-flows"));
  try {
    const res = await fetch("data/flows.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    flowsData = await res.json();
    flowsState = "ready";
    if (tab === "flows") {
      renderFlows(flowsData);
      paintFooter();
    }
  } catch (err) {
    flowsState = "error";
    if (tab === "flows") renderStatus(`NO FLOWS · ${err.message}`, document.getElementById("view-flows"));
  }
}

async function loadMarkets() {
  if (tab === "main") renderStatus("LOADING");
  try {
    const res = await fetch("data/markets.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (!data.groups || !data.groups.length) throw new Error("snapshot has no rows");
    marketsData = data;
    renderHeader(data);
    if (tab === "main") {
      renderStrip(data);
      renderGrid(data);
    }
    paintFooter();
  } catch (err) {
    if (!document.getElementById("top").childElementCount) {
      document.getElementById("top").replaceChildren(el("h1", "brand", "MARKETS"));
    }
    if (tab === "main") renderStatus(`NO SNAPSHOT · ${err.message}`);
  }
}

function boot() {
  window.addEventListener("hashchange", () => showTab(tabFromHash()));
  showTab(tabFromHash());
  loadMarkets();
}

boot();
