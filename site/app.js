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

let tab = "morning";
let morningData = null;
let morningState = "idle";
let marketsData = null;
let flowsData = null;
let flowsState = "idle";
const BOOKS = {
  dram: { file: "data/dram.json", title: "DRAM · ROUNDHILL MEMORY", data: null, state: "idle" },
  ncld: { file: "data/ncld.json", title: "NCLD · ROUNDHILL NEOCLOUD", data: null, state: "idle" },
  soxx: { file: "data/soxx.json", title: "SOXX · ISHARES SEMICONDUCTOR", data: null, state: "idle" },
};
const VIEW_TABS = ["morning", "main", "dram", "ncld", "soxx", "flows"];
let flowHorizon = "cum3m";
let netWindow = "w1";
const SVGNS = "http://www.w3.org/2000/svg";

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
  const name = (location.hash || "#morning").replace("#", "");
  if (name === "main" || name === "dram" || name === "ncld" || name === "soxx" || name === "flows") return name;
  return "morning";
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
  const titles = {
    morning: "MARKETS · MORNING",
    main: "MARKETS",
    dram: "MARKETS · DRAM",
    ncld: "MARKETS · NCLD",
    soxx: "MARKETS · SOXX",
    flows: "MARKETS · ETF FLOWS",
  };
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

function renderBookFooter(data) {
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
  const file = el("a", null, data.sourceLabel || "Holdings file");
  file.href = data.source;
  file.target = "_blank";
  file.rel = "noopener";
  line.append(file);
  const note = data.footerNote ? ` ${data.footerNote}` : "";
  line.append(`, as of ${fmtDate(data.asOf)}. Returns: Yahoo chart, local currency.${note} `);
  const page = el("a", null, data.pageLabel || data.name || "Fund");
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
  else if (BOOKS[tab] && BOOKS[tab].data) renderBookFooter(BOOKS[tab].data);
  else if (tab === "main" && marketsData) renderFooter(marketsData);
  else document.getElementById("foot").replaceChildren();
}

function showTab(name) {
  tab = name;
  for (const id of VIEW_TABS) {
    document.getElementById(`view-${id}`).hidden = id !== name;
    const link = document.querySelector(`#tabs a[data-tab="${id}"]`);
    if (link) link.classList.toggle("on", id === name);
  }
  if (name === "main" && marketsData) {
    renderStrip(marketsData);
    renderGrid(marketsData);
  }
  if (name === "morning") loadMorning();
  if (BOOKS[name]) loadBook(name);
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
  tr.append(smaCell(row));
  return tr;
}

function fmtBreadthPct(value) {
  if (value == null || Number.isNaN(value)) return "—";
  return `${value.toFixed(0)}%`;
}

function smaBadge(label, flag, decimals) {
  const badge = el("span", "sma");
  if (!flag) {
    badge.classList.add("na");
    badge.textContent = label;
    badge.title = `${label} SMA unavailable`;
    return badge;
  }
  badge.classList.add(flag.above ? "up" : "down");
  badge.textContent = label;
  const dist = flag.dist == null ? "—" : fmtPct(flag.dist);
  badge.title = `${label} SMA ${fmtLast(flag.value, decimals)} · ${dist} from SMA`;
  return badge;
}

function smaCell(row) {
  const td = el("td", "smas");
  if (row.line !== "equity") {
    td.append(el("span", "flat", "—"));
    return td;
  }
  const decimals = row.decimals == null ? 2 : row.decimals;
  td.append(smaBadge("50D", row.sma50, decimals), smaBadge("200D", row.sma200, decimals));
  return td;
}

const REGIME_TIP = "IC breadth rule (PTJ MA defense + Druckenmiller EQ/WGT alignment): Bullish ≥60% both, Bearish <50% both & <40% either, else Neutral";

function breadthRegime(equal, weight) {
  const eligible = equal && equal.eligible;
  const eq = equal && equal.pct;
  const wgt = weight && weight.pct;
  if (!eligible || eq == null || wgt == null || Number.isNaN(eq) || Number.isNaN(wgt)) return null;
  if (eq >= 60 && wgt >= 60) return "BULLISH";
  if ((eq < 40 && wgt < 50) || (wgt < 40 && eq < 50)) return "BEARISH";
  return "NEUTRAL";
}

function regimeMark(label) {
  const mark = el("span", "regime");
  if (!label) {
    mark.classList.add("flat");
    mark.textContent = "—";
    mark.title = "No eligible names for this average";
    return mark;
  }
  mark.classList.add(label === "BULLISH" ? "up" : label === "BEARISH" ? "down" : "neut");
  mark.textContent = label;
  mark.title = REGIME_TIP;
  return mark;
}

function breadthStrip(data) {
  const strip = el("div", "breadth");
  const book = data.breadth || {};
  for (const [key, label] of [["d50", "> 50D SMA"], ["d200", "> 200D SMA"]]) {
    const line = el("div", "line");
    line.append(el("span", "k", label));
    const block = book[key] || {};
    const equal = block.equal || {};
    const weight = block.weight || {};
    const eq = el("span", "item");
    eq.append(el("span", "sym", "EQ"));
    const count = equal.eligible ? `${equal.above}/${equal.eligible}` : "—";
    eq.append(el("span", "px", count));
    eq.append(el("span", "chg", fmtBreadthPct(equal.pct)));
    const wt = el("span", "item");
    wt.append(el("span", "sym", "WGT"));
    wt.append(el("span", "chg", fmtBreadthPct(weight.pct)));
    line.append(eq, wt, regimeMark(breadthRegime(equal, weight)));
    strip.append(line);
  }
  return strip;
}

function renderBook(name, data) {
  const host = document.getElementById(`view-${name}`);
  host.replaceChildren();
  const panel = el("section", "panel");
  const title = el("h2", null, BOOKS[name].title);
  const bits = [`${data.count} LINES`, fmtAum(data.netAssets), `WEIGHTS ${fmtDate(data.asOf)}`];
  title.append(el("span", "note", bits.join(" · ")));
  const scroller = el("div", "scroller");
  const table = document.createElement("table");
  const head = document.createElement("thead");
  const hr = document.createElement("tr");
  for (const label of ["NAME", "WGT", "LAST", "1D", "1W", "1M", "YTD", "52W", "3M", "SMA"]) {
    hr.append(el("th", null, label));
  }
  head.append(hr);
  const body = document.createElement("tbody");
  const bench = data.fund && data.fund.lastDate;
  if (data.fund) body.append(bookRow(data.fund, bench));
  for (const row of data.rows || []) body.append(bookRow(row, bench));
  table.append(head, body);
  scroller.append(table);
  panel.append(title, breadthStrip(data), scroller);
  host.append(panel);
}

async function loadBook(name) {
  const book = BOOKS[name];
  if (!book || book.state === "loading") return;
  if (book.state === "ready" && book.data) {
    renderBook(name, book.data);
    paintFooter();
    return;
  }
  book.state = "loading";
  renderStatus("LOADING", document.getElementById(`view-${name}`));
  try {
    const res = await fetch(book.file, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    book.data = await res.json();
    book.state = "ready";
    if (tab === name) {
      renderBook(name, book.data);
      paintFooter();
    }
  } catch (err) {
    book.state = "error";
    if (tab === name) renderStatus(`NO HOLDINGS · ${err.message}`, document.getElementById(`view-${name}`));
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

function svgEl(tag, attrs) {
  const node = document.createElementNS(SVGNS, tag);
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  }
  return node;
}

const SECTOR_ICON = {
  XLK: "M5 5h6v6H5zM8 5V3M8 11v2M5 8H3M11 8h2",
  XLF: "M2 8h12L8 4zM4 8v5M8 8v5M12 8v5M3 13h10",
  XLV: "M8 3v10M3 8h10",
  XLE: "M9 2L4 9h4l-1 5 6-8H8z",
  XLI: "M2 14h12M3 14V9l3 2V8l3 2V6h4v8",
  XLY: "M4 7h8l-1 7H5zM6 7V5a2 2 0 0 1 4 0v2",
  XLP: "M3 7h10l-1 7H4zM6 7V4M10 7V4",
  XLU: "M6 2v4M10 2v4M4 6h8v3a4 4 0 0 1-8 0z",
  XLB: "M8 2l5 6-5 6L3 8z",
  XLRE: "M2 8l6-5 6 5v6H2zM6 14v-4h4v4",
  XLC: "M2 6c2 2 3 2 5 0s3-2 5 0M2 10c2 2 3 2 5 0s3-2 5 0",
};

function rotationAlloc(sectors, key) {
  const rows = (sectors || []).map((sector) => ({
    sector,
    usd: sector.flows && sector.flows[key] ? sector.flows[key].usd : null,
  }));
  const ins = rows.filter((row) => row.usd > 0);
  const outs = rows.filter((row) => row.usd < 0);
  const inTot = ins.reduce((sum, row) => sum + row.usd, 0);
  const outTot = outs.reduce((sum, row) => sum + Math.abs(row.usd), 0);
  const scale = Math.min(inTot, outTot);
  const links = [];
  if (scale > 0 && inTot > 0 && outTot > 0) {
    for (const out of outs) {
      for (const inn of ins) {
        links.push({
          from: out.sector,
          to: inn.sector,
          usd: scale * (Math.abs(out.usd) / outTot) * (inn.usd / inTot),
        });
      }
    }
  }
  links.sort((a, b) => b.usd - a.usd);
  return links;
}

function renderNetwork(data) {
  const panel = el("section", "panel netpanel");
  const title = el("h2", null, "ROTATION MAP");
  const wins = el("span", "wins");
  const buttons = [];
  for (const [key, label] of FLOW_KEYS) {
    const button = el("button", "win", label);
    button.type = "button";
    button.dataset.key = key;
    buttons.push(button);
    wins.append(button);
  }
  title.append(wins);
  const wrap = el("div", "netwrap");
  const svg = svgEl("svg", { class: "net", viewBox: "0 0 980 860", role: "img" });
  svg.setAttribute("aria-label", "Sector rotation map");
  const tip = el("div", "tip");
  tip.hidden = true;
  wrap.append(svg, tip);
  const note = el("p", "netnote", "Links are a pro-rata rotation estimate from net sector flows, not observed transfers.");
  panel.append(title, wrap, note);

  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const state = { dots: [] };
  const cx = 490;
  const cy = 400;
  const ring = 248;

  function hideTip() { tip.hidden = true; }

  function showTip(clientX, clientY, node) {
    const box = wrap.getBoundingClientRect();
    tip.hidden = false;
    tip.replaceChildren(node);
    let x = clientX - box.left + 14;
    let y = clientY - box.top + 14;
    const tw = tip.offsetWidth;
    const th = tip.offsetHeight;
    if (x + tw > box.width - 6) x = clientX - box.left - tw - 14;
    if (y + th > box.height - 6) y = Math.max(6, clientY - box.top - th - 14);
    tip.style.left = `${Math.max(6, x)}px`;
    tip.style.top = `${Math.max(6, y)}px`;
  }

  function nodeTip(sector, key) {
    const cell = (sector.flows || {})[key] || {};
    const root = el("div");
    const head = el("div", "hd", `${sector.short} · ${FLOW_KEYS.find((item) => item[0] === key)[1]}`);
    root.append(head);
    const flow = el("div", "big");
    const usd = el("span", cell.usd > 0 ? "up" : cell.usd < 0 ? "down" : "flat", fmtUsd(cell.usd));
    flow.append(usd);
    if (cell.pct != null) flow.append(el("span", "sub", `  ${fmtPct(cell.pct)} AUM`));
    if (cell.partial) flow.append(el("span", "mark", " †"));
    root.append(flow);
    const px = fmtMove(sector.px1m, "price");
    root.append(el("div", "sub", `PX 1M ${px.text}`));
    for (const etf of sector.etfs || []) {
      const etfCell = etf.flows && etf.flows[key];
      const row = el("div", "trow");
      row.append(el("span", null, etf.ticker));
      const value = el("span", etfCell && etfCell.usd > 0 ? "up" : etfCell && etfCell.usd < 0 ? "down" : "flat", etfCell ? fmtUsd(etfCell.usd) : "—");
      if (etfCell && etfCell.basis && etfCell.basis !== "daily") value.append(el("span", "mark", " N"));
      row.append(value);
      root.append(row);
    }
    return root;
  }

  function linkTip(link) {
    const root = el("div");
    root.append(el("div", "hd", `${link.from.short} → ${link.to.short}`));
    root.append(el("div", "big up", fmtUsd(link.usd).replace(/^\+/, "")));
    root.append(el("div", "sub", "Pro-rata estimate"));
    return root;
  }

  function paint() {
    for (const button of buttons) button.classList.toggle("on", button.dataset.key === netWindow);
    svg.replaceChildren();
    state.dots = [];
    const sectors = data.sectors || [];
    const key = netWindow;
    const flows = sectors.map((sector) => Math.abs((sector.flows && sector.flows[key] && sector.flows[key].usd) || 0));
    const maxFlow = Math.max(1, ...flows);
    const nodes = sectors.map((sector, index) => {
      const angle = -Math.PI / 2 + (index / Math.max(sectors.length, 1)) * Math.PI * 2;
      const cell = (sector.flows || {})[key] || {};
      const mag = Math.abs(cell.usd || 0);
      const radius = 15 + Math.sqrt(mag / maxFlow) * 20;
      return {
        sector,
        cell,
        x: cx + Math.cos(angle) * ring,
        y: cy + Math.sin(angle) * ring,
        r: radius,
        color: SECTOR_COLOR[sector.id] || "#d7dee6",
      };
    });
    const byId = new Map(nodes.map((node) => [node.sector.id, node]));
    const links = rotationAlloc(sectors, key);
    const pair = new Map(links.map((link) => [`${link.from.id}>${link.to.id}`, link]));
    const dominant = links[0];

    for (let i = 0; i < nodes.length; i += 1) {
      for (let j = i + 1; j < nodes.length; j += 1) {
        const a = nodes[i];
        const b = nodes[j];
        const forward = pair.get(`${a.sector.id}>${b.sector.id}`) || pair.get(`${b.sector.id}>${a.sector.id}`);
        const line = svgEl("line", {
          x1: a.x, y1: a.y, x2: b.x, y2: b.y,
          class: "netlink",
        });
        if (forward && dominant && forward === dominant) {
          line.setAttribute("class", "netlink dom");
          line.style.stroke = byId.get(forward.to.id).color;
        }
        svg.append(line);
        if (forward) {
          const hit = svgEl("line", {
            x1: a.x, y1: a.y, x2: b.x, y2: b.y,
            class: "nethit",
          });
          hit.addEventListener("pointerenter", (ev) => showTip(ev.clientX, ev.clientY, linkTip(forward)));
          hit.addEventListener("pointerdown", (ev) => showTip(ev.clientX, ev.clientY, linkTip(forward)));
          svg.append(hit);
        }
      }
    }

    const maxUsd = links.length ? links[0].usd : 1;
    if (!reduce) {
      for (const link of links) {
        const a = byId.get(link.from.id);
        const b = byId.get(link.to.id);
        const count = Math.max(1, Math.round(7 * (link.usd / maxUsd)));
        const speed = 0.0016 + 0.0055 * (link.usd / maxUsd);
        for (let n = 0; n < count; n += 1) {
          const dot = svgEl("circle", { r: 2.15, fill: b.color, class: "dot" });
          svg.append(dot);
          state.dots.push({ el: dot, a, b, t: n / count, speed });
        }
      }
    } else if (dominant) {
      const a = byId.get(dominant.from.id);
      const b = byId.get(dominant.to.id);
      for (const t of [0.35, 0.62]) {
        const p = { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t };
        svg.append(svgEl("circle", { cx: p.x, cy: p.y, r: 2.15, fill: b.color, class: "dot" }));
      }
    }

    for (const node of nodes) {
      const group = svgEl("g", { class: "node" });
      group.append(svgEl("circle", {
        cx: node.x, cy: node.y, r: node.r + 5,
        fill: node.color, "fill-opacity": "0.1",
      }));
      group.append(svgEl("circle", {
        cx: node.x, cy: node.y, r: node.r,
        fill: node.color, "fill-opacity": "0.22",
        stroke: node.color, "stroke-width": "1.5",
      }));
      const icon = svgEl("path", {
        d: SECTOR_ICON[node.sector.id] || "M8 3v10M3 8h10",
        transform: `translate(${node.x - 8} ${node.y - 8})`,
        fill: "none",
        stroke: node.color,
        "stroke-width": "1.4",
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
      });
      group.append(icon);
      const ux = (node.x - cx) / ring;
      const uy = (node.y - cy) / ring;
      const anchor = ux < -0.4 ? "end" : ux > 0.4 ? "start" : "middle";
      const nameX = node.x + ux * (node.r + 10);
      const nameY = node.y + uy * (node.r + 18);
      const name = svgEl("text", {
        x: nameX, y: nameY, "text-anchor": anchor, class: "netname",
      });
      name.textContent = node.sector.label;
      const flow = svgEl("text", {
        x: nameX, y: nameY + 14, "text-anchor": anchor,
        class: `netflow ${node.cell.usd > 0 ? "up" : node.cell.usd < 0 ? "down" : "flat"}`,
      });
      flow.textContent = fmtUsd(node.cell.usd) + (node.cell.partial ? " †" : "");
      group.append(name, flow);
      group.addEventListener("pointerenter", (ev) => showTip(ev.clientX, ev.clientY, nodeTip(node.sector, key)));
      group.addEventListener("pointerdown", (ev) => showTip(ev.clientX, ev.clientY, nodeTip(node.sector, key)));
      svg.append(group);
    }
  }

  svg.addEventListener("pointerleave", (ev) => {
    if (ev.pointerType === "touch") return;
    hideTip();
  });

  for (const button of buttons) {
    button.addEventListener("click", () => {
      netWindow = button.dataset.key;
      hideTip();
      paint();
    });
  }
  paint();
  if (!reduce) {
    const loop = () => {
      if (!svg.isConnected) return;
      const hidden = svg.closest("[hidden]");
      if (!hidden) {
        for (const dot of state.dots) {
          dot.t += dot.speed;
          if (dot.t > 1) dot.t -= 1;
          const x = dot.a.x + (dot.b.x - dot.a.x) * dot.t;
          const y = dot.a.y + (dot.b.y - dot.a.y) * dot.t;
          dot.el.setAttribute("cx", x.toFixed(2));
          dot.el.setAttribute("cy", y.toFixed(2));
        }
      }
      requestAnimationFrame(loop);
    };
    requestAnimationFrame(loop);
  }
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
    svg.append(poly);
  }
  const cross = svgEl("line", { class: "cross", x1: left, x2: left, y1: top, y2: height - bottom });
  cross.setAttribute("visibility", "hidden");
  const probes = svgEl("g");
  const hit = svgEl("rect", {
    class: "hit",
    x: left,
    y: top,
    width: width - left - right,
    height: height - top - bottom,
    fill: "transparent",
  });
  svg.append(cross, probes, hit);
  const dates = [];
  const seen = new Set();
  for (const item of series) {
    for (const point of item.points) {
      if (!seen.has(point[0])) {
        seen.add(point[0]);
        dates.push(point[0]);
      }
    }
  }
  dates.sort();
  return { series, xOf, yOf, t0, t1, left, right, top, bottom, width, height, cross, probes, dates };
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

function placeTip(tip, wrap, clientX, clientY) {
  const box = wrap.getBoundingClientRect();
  tip.hidden = false;
  let x = clientX - box.left + 14;
  let y = clientY - box.top + 14;
  const tw = tip.offsetWidth;
  const th = tip.offsetHeight;
  if (x + tw > box.width - 6) x = clientX - box.left - tw - 14;
  if (y + th > box.height - 6) y = Math.max(6, clientY - box.top - th - 14);
  tip.style.left = `${Math.max(6, x)}px`;
  tip.style.top = `${Math.max(6, y)}px`;
}

function renderFlows(data) {
  const host = document.getElementById("view-flows");
  host.replaceChildren();
  host.append(renderNetwork(data));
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
  const wrap = el("div", "chartwrap");
  const svg = document.createElementNS(SVGNS, "svg");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "Cumulative net creation by sector");
  const tip = el("div", "tip");
  tip.hidden = true;
  wrap.append(svg, tip);
  const legend = el("div", "legend");
  const caption = el("div", "rot");
  function hideChart() {
    tip.hidden = true;
    if (svg._model && svg._model.cross) svg._model.cross.setAttribute("visibility", "hidden");
    if (svg._model && svg._model.probes) svg._model.probes.replaceChildren();
  }
  function readChart(ev) {
    const model = svg._model;
    if (!model || !model.dates.length) return;
    const point = svg.createSVGPoint();
    point.x = ev.clientX;
    point.y = ev.clientY;
    const ctm = svg.getScreenCTM();
    if (!ctm) return;
    const loc = point.matrixTransform(ctm.inverse());
    if (loc.x < model.left || loc.x > model.width - model.right) {
      if (ev.pointerType !== "touch") hideChart();
      return;
    }
    const span = (model.width - model.left - model.right) || 1;
    const time = model.t0 + ((loc.x - model.left) / span) * (model.t1 - model.t0);
    let day = model.dates[0];
    let best = Infinity;
    for (const candidate of model.dates) {
      const diff = Math.abs(Date.parse(candidate) - time);
      if (diff < best) {
        best = diff;
        day = candidate;
      }
    }
    const x = model.xOf(day);
    model.cross.setAttribute("visibility", "visible");
    model.cross.setAttribute("x1", x.toFixed(2));
    model.cross.setAttribute("x2", x.toFixed(2));
    model.probes.replaceChildren();
    const drawn = new Map(model.series.map((item) => [item.sector.id, item]));
    const rows = (data.sectors || []).map((sector) => {
      const item = drawn.get(sector.id);
      let value = null;
      if (item) {
        for (const sample of item.points) {
          if (sample[0] <= day) value = sample[1];
          else break;
        }
      }
      if (value != null) {
        model.probes.append(svgEl("circle", {
          cx: x.toFixed(2),
          cy: model.yOf(value).toFixed(2),
          r: 2.6,
          fill: SECTOR_COLOR[sector.id] || "#fff",
          stroke: "#08090b",
          "stroke-width": "0.6",
        }));
      }
      return { sector, value };
    });
    rows.sort((a, b) => {
      if (a.value == null) return 1;
      if (b.value == null) return -1;
      return b.value - a.value;
    });
    const body = el("div");
    body.append(el("div", "hd", fmtDate(day)));
    for (const row of rows) {
      const line = el("div", "trow");
      const swatch = el("i", "swatch");
      swatch.style.background = SECTOR_COLOR[row.sector.id] || "#d7dee6";
      const cls = row.value > 0 ? "up" : row.value < 0 ? "down" : "flat";
      line.append(swatch, el("span", null, row.sector.short), el("span", cls, fmtUsd(row.value)));
      body.append(line);
    }
    tip.replaceChildren(body);
    placeTip(tip, wrap, ev.clientX, ev.clientY);
  }
  function paint() {
    svg._model = drawChart(svg, data.sectors, flowHorizon);
    drawLegend(legend, data.sectors, flowHorizon);
    m3.classList.toggle("on", flowHorizon === "cum3m");
    yBtn.classList.toggle("on", flowHorizon === "cum12m");
    const winKey = flowHorizon === "cum3m" ? "3M" : "1Y";
    const spec = data.windows && data.windows[winKey];
    caption.textContent = spec ? `${winKey === "1Y" ? "12M" : "3M"} ${fmtDate(spec.from)} – ${fmtDate(spec.to)}` : "";
    hideChart();
  }
  m3.addEventListener("click", () => { flowHorizon = "cum3m"; paint(); });
  yBtn.addEventListener("click", () => { flowHorizon = "cum12m"; paint(); });
  svg.addEventListener("pointermove", readChart);
  svg.addEventListener("pointerdown", readChart);
  svg.addEventListener("pointerleave", (ev) => {
    if (ev.pointerType === "touch") return;
    hideChart();
  });
  chartPanel.append(chartTitle, wrap, legend, caption);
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

function na(value) {
  return value == null || Number.isNaN(value) ? "n/a" : value;
}

function voteClass(vote) {
  if (vote === 1) return "up";
  if (vote === -1) return "down";
  if (vote === 0) return "neut";
  return "flat";
}

function morningTable(headers, rows) {
  const table = document.createElement("table");
  const head = document.createElement("thead");
  const hr = document.createElement("tr");
  for (const label of headers) hr.append(el("th", null, label));
  head.append(hr);
  const body = document.createElement("tbody");
  for (const cells of rows) {
    const tr = document.createElement("tr");
    for (const cell of cells) tr.append(cell);
    body.append(tr);
  }
  table.append(head, body);
  const scroller = el("div", "scroller");
  scroller.append(table);
  return scroller;
}

function td(text, className) {
  return el("td", className || null, text);
}

function fmtMeeting(iso) {
  if (!iso) return "n/a";
  const [y, m, d] = iso.split("-").map(Number);
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return `${d} ${months[m - 1]} ${y}`;
}

function px(value, digits) {
  if (value == null || Number.isNaN(value)) return "n/a";
  return Number(value).toFixed(digits == null ? 2 : digits);
}

function signed(value, suffix) {
  if (value == null || Number.isNaN(value)) return "n/a";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value}${suffix}`;
}

function renderMorning(data) {
  const host = document.getElementById("view-morning");
  host.replaceChildren();
  const meta = el("div", "morning-meta", `US CLOSE ${fmtDate(data.session)} · GENERATED ${data.generatedAtSydney || "n/a"}`);
  host.append(meta);

  const regime = data.regime || {};
  const banner = el("section", `panel regime-banner ${regime.colour || "grey"}`);
  const lean = regime.lean || "NO READ";
  const score = regime.score == null ? "n/a" : regime.score;
  const title = el("h2", regime.colour === "green" ? "up" : regime.colour === "red" ? "down" : regime.colour === "amber" ? "neut" : null, `${lean}, score ${score}`);
  title.title = "Banner colour is the Druckenmiller framework lean.";
  banner.append(title);
  const fed = regime.fed || {};
  const oddsBits = [];
  if (fed.cut) oddsBits.push(`cut ${fed.cut}%`);
  if (fed.hold) oddsBits.push(`hold ${fed.hold}%`);
  if (fed.hike25) oddsBits.push(`hike ${fed.hike25}%`);
  if (fed.hike50) oddsBits.push(`hike 50bp ${fed.hike50}%`);
  if (fed.cut25 && !fed.cut) oddsBits.push(`cut ${fed.cut25}%`);
  const fedValue = fed.cut == null
    ? "n/a"
    : `${oddsBits.join(" / ")}${fed.moveBp == null ? "" : ` · implied ${signed(fed.moveBp, " bp")}`}${fed.meeting ? ` · ${fmtMeeting(fed.meeting)}` : ""}`;
  const regimeRows = [];
  const addRegime = (label, value, d1, w1, longer, vote, asOf, tip) => {
    const name = td(label, "name");
    if (tip) name.title = tip;
    const val = td(value, vote === 1 ? "up" : vote === -1 ? "down" : vote === 0 ? "neut" : null);
    if (tip) val.title = tip;
    regimeRows.push([name, val, td(d1), td(w1), td(longer), td(vote == null ? "—" : String(vote)), td(asOf ? fmtDate(asOf) : "n/a", "date")]);
  };
  addRegime("Fed odds", fedValue, "n/a", "n/a", "n/a", regime.votes && regime.votes.policy, fed.asOf, fed.label || "Our estimate from fed funds futures, not CME FedWatch");
  const two = regime.twoYear || {};
  addRegime("2y", two.value == null ? "n/a" : `${px(two.value)}%`, signed(two.d1Bp, " bp"), signed(two.w1Bp, " bp"), signed(two.change20dBp, " bp"), regime.votes && regime.votes.policy, two.asOf);
  const ten = regime.tenYear || {};
  addRegime("10y", ten.value == null ? "n/a" : `${px(ten.value)}%`, signed(ten.d1Bp, " bp"), signed(ten.w1Bp, " bp"), signed(ten.change20dBp, " bp"), null, ten.asOf);
  const spreadMove = regime.spreadChanges || {};
  addRegime("2s10s", regime.spreadBp == null ? "n/a" : `${regime.spreadBp} bp`, signed(spreadMove.d1Bp, " bp"), signed(spreadMove.w1Bp, " bp"), signed(spreadMove.change20dBp, " bp"), null, ten.asOf);
  const real = regime.real || {};
  addRegime("10y real", real.value == null ? "n/a" : `${px(real.value)}%`, signed(real.d1Bp, " bp"), signed(real.w1Bp, " bp"), signed(real.change20dBp, " bp"), regime.votes && regime.votes.real, real.asOf);
  const dollar = regime.dollar || {};
  addRegime("Dollar", dollar.value == null ? "n/a" : px(dollar.value), signed(dollar.d1Pct, "%"), signed(dollar.w1Pct, "%"), signed(dollar.change20dPct, "%"), regime.votes && regime.votes.dollar, dollar.asOf);
  const liq = regime.liquidity || {};
  addRegime("Net liquidity", liq.millions == null ? "n/a" : `${(liq.millions / 1000).toFixed(0)}bn`, "n/a", signed(liq.change1wPct, "%"), `${liq.change4wPct == null ? "n/a" : `4w ${signed(liq.change4wPct, "%")}`} · ${liq.change13wPct == null ? "n/a" : `13w ${signed(liq.change13wPct, "%")}`}`, regime.votes && regime.votes.liquidity, liq.asOf, "1W is the one-week change. 4-week and 13-week changes are labeled in the 20D column.");
  const hy = regime.hy || {};
  addRegime("HY spread", hy.value == null ? "n/a" : `${px(hy.value)}%`, signed(hy.d1Bp, " bp"), signed(hy.w1Bp, " bp"), signed(hy.change20dBp, " bp"), regime.votes && regime.votes.credit, hy.asOf);
  const breadthInfo = (data.trend && data.trend.breadth) || {};
  addRegime("NDX > 200D", regime.breadthPct == null ? "n/a" : `${regime.breadthPct}%`, "n/a", "n/a", "n/a", regime.votes && regime.votes.breadth, regime.breadthAsOf, `Price date ${regime.breadthAsOf || "n/a"}. Constituent list ${breadthInfo.listAsOf || "n/a"}.`);
  const regimeTable = morningTable(["INPUT", "VALUE", "1D", "1W", "20D", "VOTE", "DATE"], regimeRows);
  regimeTable.querySelectorAll("th").forEach((th, index) => {
    if (index === 2) th.classList.add("hide-sm");
    if (index === 6) th.classList.add("date");
  });
  regimeRows.forEach((cells) => {
    cells[2].classList.add("hide-sm");
  });
  banner.append(regimeTable);
  banner.append(el("div", "morning-note", fed.label || "Our estimate from fed funds futures, not CME FedWatch"));
  if (fed.check && fed.check.mismatch) banner.append(el("div", "morning-note", `Futures cross-check mismatch ${fed.check.gapBp} bp`));
  host.append(banner);

  const trend = el("section", "panel");
  trend.append(el("h2", null, "TREND"));
  const trendRows = [];
  for (const row of (data.trend && data.trend.rows) || []) {
    const vs50 = row.kind === "yield" ? signed(row.vs50bp, " bp") : signed(row.vs50pct, "%");
    const vs200 = row.kind === "yield" ? signed(row.vs200bp, " bp") : signed(row.vs200pct, "%");
    const slope50 = row.rising50 == null ? "n/a" : row.rising50 ? "rising" : "falling";
    const slope200 = row.rising200 == null ? "n/a" : row.rising200 ? "rising" : "falling";
    const name = td(row.name, "name");
    if (row.closeNote) name.title = row.closeNote;
    const above50 = row.sma50 == null || row.last == null ? null : row.last > row.sma50;
    const above200 = row.sma200 == null || row.last == null ? null : row.last > row.sma200;
    trendRows.push([
      name,
      td(px(row.last, 2)),
      td(row.asOf ? fmtDate(row.asOf) : "n/a", "date"),
      td(vs50, above50 == null ? null : above50 ? "up" : "down"),
      td(vs200, above200 == null ? null : above200 ? "up" : "down"),
      td(slope50),
      td(slope200),
    ]);
  }
  const trendTable = morningTable(["NAME", "LAST", "DATE", "VS 50D", "VS 200D", "50D", "200D"], trendRows);
  trendTable.querySelectorAll("th")[2].classList.add("date");
  trendTable.querySelectorAll("th")[5].classList.add("hide-sm");
  trendTable.querySelectorAll("th")[6].classList.add("hide-sm");
  trendRows.forEach((cells) => {
    cells[5].classList.add("hide-sm");
    cells[6].classList.add("hide-sm");
  });
  trend.append(trendTable);
  const breadth = (data.trend && data.trend.breadth) || {};
  const breadthLine = el("div", "morning-note", breadth.pct == null
    ? "Nasdaq-100 above 200D: n/a"
    : `Nasdaq-100 above 200D: ${breadth.above}/${breadth.eligible} · ${breadth.pct}% · short ${breadth.short || 0} · ${fmtDate(breadth.asOf)}`);
  breadthLine.title = `Price date ${breadth.asOf || "n/a"}. Constituent list ${breadth.listAsOf || "n/a"}. Slope is today's average minus its value ${data.slopeSessions || 20} trading days ago.`;
  trend.append(breadthLine);
  host.append(trend);

  const book = data.book || {};
  const bookPanel = el("section", "panel");
  bookPanel.append(el("h2", null, "BOOK"));
  const bookRows = [];
  for (const row of book.holdings || []) {
    const state = td(row.state || "n/a", row.state === "BREACHED" ? "down" : row.state === "NEAR EXIT" ? "neut" : null);
    bookRows.push([
      td(row.ticker, "name"),
      td(row.weight == null ? "n/a" : `${row.weight}%`),
      td(px(row.last, 2)),
      td(row.asOf ? fmtDate(row.asOf) : "n/a", "date"),
      td(px(row.exit, 2)),
      td(signed(row.distancePct, "%")),
      state,
    ]);
  }
  const bookTable = morningTable(["TICKER", "WGT", "LAST", "DATE", "EXIT", "DIST", "STATE"], bookRows);
  bookTable.querySelectorAll("th")[3].classList.add("date");
  bookPanel.append(bookTable);
  const triggerRows = [];
  for (const trigger of book.triggers || []) {
    if (trigger.legs && trigger.legs.length > 1) {
      for (const leg of trigger.legs) {
        triggerRows.push([
          td(leg.symbol, "name"),
          td(px(leg.last, 2)),
          td(String(leg.level)),
          td(signed(leg.distancePct, "%")),
          td(leg.met ? "MET" : "NOT MET", leg.met ? "up" : "flat"),
        ]);
      }
      triggerRows.push([
        td(trigger.label, "name"),
        td(""),
        td(""),
        td(""),
        td(trigger.met == null ? "n/a" : trigger.met ? "MET" : "NOT MET", trigger.met ? "up" : "flat"),
      ]);
    } else if (trigger.legs && trigger.legs.length === 1) {
      const leg = trigger.legs[0];
      triggerRows.push([
        td(trigger.label, "name"),
        td(px(leg.last, 2)),
        td(String(leg.level)),
        td(signed(leg.distancePct, "%")),
        td(leg.met ? "MET" : "NOT MET", leg.met ? "up" : "flat"),
      ]);
    } else {
      triggerRows.push([
        td(trigger.label, "name"),
        td(trigger.value == null ? "n/a" : String(trigger.value)),
        td(trigger.level == null ? "n/a" : String(trigger.level)),
        td(signed(trigger.distancePct, "%")),
        td(trigger.met == null ? "n/a" : trigger.met ? "MET" : "NOT MET", trigger.met ? "up" : "flat"),
      ]);
      if (trigger.stop != null) {
        const stopDist = trigger.value == null ? null : Math.round((trigger.value / trigger.stop - 1) * 10000) / 100;
        triggerRows.push([
          td("NVDA/AMD stop", "name"),
          td(trigger.value == null ? "n/a" : String(trigger.value)),
          td(String(trigger.stop)),
          td(signed(stopDist, "%")),
          td(trigger.stopHit ? "STOP HIT" : "ABOVE STOP", trigger.stopHit ? "down" : "up"),
        ]);
      }
    }
  }
  const triggerTable = morningTable(["TRIGGER", "LAST", "LEVEL", "DIST", "STATE"], triggerRows);
  triggerTable.querySelector("table").classList.add("trigger-table");
  triggerTable.querySelectorAll("th")[2].classList.add("hide-sm");
  triggerRows.forEach((cells) => cells[2].classList.add("hide-sm"));
  bookPanel.append(triggerTable);
  bookPanel.append(el("div", "morning-note", book.note || "Exits and triggers are prompts to review, not orders."));
  host.append(bookPanel);

  const committee = data.committee || {};
  const comm = el("section", "panel");
  comm.append(el("h2", null, "COMMITTEE READ"));
  comm.append(el("div", "morning-note", committee.label || ""));
  for (const [key, label] of [["druckenmiller", "Druckenmiller framework"], ["tudor", "Tudor Jones framework"], ["ackman", "Ackman framework"]]) {
    const read = committee[key] || {};
    const line = el("div", "committee-line");
    line.append(el("span", "sym", label));
    const leanMark = el("span", voteClass(read.lean === "BULLISH" ? 1 : read.lean === "DEFENSIVE" ? -1 : read.lean === "NEUTRAL" ? 0 : null), read.lean || "NO READ");
    line.append(leanMark);
    if (key === "druckenmiller" && read.total != null) line.append(el("span", "lbl", `score ${read.total}`));
    if (key === "druckenmiller" && read.votes) {
      line.append(el("span", "lbl", Object.entries(read.votes).map(([name, vote]) => `${name} ${vote == null ? "n/a" : vote}`).join(" · ")));
    }
    if (key === "ackman") line.append(el("span", "lbl", read.text || ""));
    line.append(el("span", "lbl", `Would change it: ${read.change || read.text || "n/a"}`));
    if (key === "tudor") line.append(el("span", "lbl", `Above a rising 200D: ${(read.aboveRising200 && read.aboveRising200.length) ? read.aboveRising200.join(", ") : "none"}`));
    if (read.note) line.append(el("span", "lbl", read.note));
    if (read.upgradePending) line.append(el("span", "tag", read.pendingText || "upgrade pending, needs one more close"));
    if (read.borderline) line.append(el("span", "tag", "BORDERLINE"));
    line.title = JSON.stringify(read);
    comm.append(line);
  }
  const split = committee.disagreement || {};
  comm.append(el("div", "morning-note", split.text || "n/a"));
  host.append(comm);

  const changed = el("section", "panel");
  changed.append(el("h2", null, "WHAT CHANGED"));
  for (const item of (data.changes && data.changes.items) || ["n/a"]) {
    changed.append(el("div", "morning-note", item));
  }
  host.append(changed);
}

async function loadMorning() {
  if (morningState === "loading") return;
  if (morningState === "ready" && morningData) {
    renderMorning(morningData);
    return;
  }
  morningState = "loading";
  renderStatus("LOADING", document.getElementById("view-morning"));
  try {
    const res = await fetch("data/morning.json", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    morningData = await res.json();
    morningState = "ready";
    if (tab === "morning") renderMorning(morningData);
  } catch (err) {
    morningState = "error";
    if (tab === "morning") renderStatus(`NO MORNING · ${err.message}`, document.getElementById("view-morning"));
  }
}

function boot() {
  window.addEventListener("hashchange", () => showTab(tabFromHash()));
  showTab(tabFromHash());
  loadMarkets();
}

boot();
