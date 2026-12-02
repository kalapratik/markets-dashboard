#!/usr/bin/env python3
"""US GICS sector ETF creations and redemptions from ETFIQ.

Flow = change in shares outstanding times the prior session NAV. A print
dated D was struck on D-1. ETFIQ computes the figures. The licence requires
attribution and a link: https://etfiq.com/license/

A 1D cell is left empty when the print covers more than one session.
Monthly N-PORT totals are kept on the ETF row and are not added to a daily sum.
If the basket cannot be read, site/data/flows.json is left in place.

Raw responses cache under scripts/.cache/etfiq for 18 hours.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from fetch_markets import clean, fetch_yahoo, make_opener  # noqa: E402

BASKET = ROOT / "flows_basket.json"
OUTPUT = ROOT / "site" / "data" / "flows.json"
CACHE = ROOT / "scripts" / ".cache" / "etfiq"
INDEX_URL = "https://etfiq.com/data/flows/index.json"
UA = "markets-dashboard/1.0 (+https://github.com/kalapratik/markets-dashboard; etfiq sector flows)"
WINDOW_KEYS = (
    ("d1", "1D"),
    ("w1", "1W"),
    ("m1", "1M"),
    ("m3", "3M"),
    ("ytd", "YTD"),
    ("y1", "1Y"),
)
CACHE_TTL = 18 * 3600


def parse_money(text) -> float | None:
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    raw = str(text).strip().replace("$", "").replace(",", "").lower()
    if not raw or raw in {"—", "-", "n/a"}:
        return None
    mult = 1.0
    for suffix, factor in (("bn", 1e9), ("mn", 1e6), ("m", 1e6), ("k", 1e3)):
        if raw.endswith(suffix):
            mult = factor
            raw = raw[: -len(suffix)].strip()
            break
    return float(raw) * mult


def session_gap(daily: list) -> int | None:
    days = sorted({point.get("d") for point in daily if point.get("d")})
    if len(days) < 2:
        return None
    return (date.fromisoformat(days[-1]) - date.fromisoformat(days[-2])).days


def complete_window(block: dict | None, key: str, calendar: dict | None) -> bool:
    if not block or block.get("flow") is None:
        return False
    days, total = block.get("days"), block.get("of")
    if not isinstance(days, int) or days != total or days < 1:
        return False
    if key == "1D" and days != 1:
        return False
    if calendar and (block.get("from") != calendar.get("from") or block.get("to") != calendar.get("to")):
        return False
    return True


def daily_flow(fund: dict, key: str, calendar: dict | None):
    """ETFIQ window flow, or None when the print is not that window."""
    if key == "1D":
        gap = session_gap(fund.get("daily") or [])
        if gap is None or gap > 4:
            return None
        if calendar and fund.get("asOf") and fund.get("asOf") != calendar.get("to"):
            return None
    block = (fund.get("windows") or {}).get(key)
    if not complete_window(block, key, calendar):
        return None
    return float(block["flow"])


def monthly_12m(fund: dict) -> dict | None:
    nport = fund.get("nport12") or {}
    if nport.get("flow") is not None and nport.get("months") and nport.get("months") == nport.get("of"):
        return {
            "usd": float(nport["flow"]),
            "from": nport.get("from"),
            "to": nport.get("end"),
            "months": nport.get("months"),
            "basis": "nport",
        }
    trailing = ((fund.get("trailing") or {}).get("Y1")) or {}
    if trailing.get("flow") is not None and (trailing.get("months") or 0) >= 12:
        return {
            "usd": float(trailing["flow"]),
            "from": trailing.get("firstMonth") or trailing.get("from"),
            "to": trailing.get("lastMonth") or trailing.get("to"),
            "months": trailing.get("months"),
            "basis": "trailing",
        }
    return None


def aggregate(etfs: list, full_aum: float | None) -> dict:
    """Sum daily window flows. % is that sum over the full basket AUM."""
    out = {}
    for short_key, _label in WINDOW_KEYS:
        included = [etf for etf in etfs if etf["flows"].get(short_key) is not None]
        excluded = [etf["ticker"] for etf in etfs if etf["flows"].get(short_key) is None]
        usd = sum(etf["flows"][short_key] for etf in included) if included else None
        base = sum(etf["aum"] for etf in included if etf.get("aum")) if included else None
        denom = full_aum if full_aum else base
        pct = None if usd is None or not denom else usd / denom * 100.0
        out[short_key] = {
            "usd": None if usd is None else round(usd, 2),
            "pct": None if pct is None else round(pct, 4),
            "partial": bool(excluded),
            "excluded": excluded,
            "baseAum": None if not base else round(base, 2),
        }
    return out


def cumulative(points_by_ticker: dict, start: str, end: str) -> list:
    days = sorted({day for series in points_by_ticker.values() for day in series if start <= day <= end})
    running = 0.0
    out = []
    for day in days:
        running += sum(series.get(day, 0.0) for series in points_by_ticker.values())
        out.append([day, int(round(running))])
    if out and out[0][0] != start:
        out.insert(0, [start, 0])
    return out


def price_return(bars: list, start: str, end: str):
    """Total return from the session before `start` through `end`."""
    start_d = date.fromisoformat(start)
    end_d = date.fromisoformat(end)
    usable = [(day, value) for day, value in bars if day <= end_d]
    if len(usable) < 2:
        return None
    last_d, last = usable[-1]
    base = None
    for day, value in usable:
        if day < start_d:
            base = value
        else:
            break
    if base in (None, 0) or last_d < start_d:
        return None
    return round((last / base - 1.0) * 100.0, 4), last_d.isoformat()


def aum_from_assets(payload: dict | None):
    if not payload:
        return None, None
    points = [point for point in (payload.get("points") or []) if point and point[0] and point[1] is not None]
    if not points:
        return None, None
    points.sort(key=lambda point: point[0])
    return points[-1][0], float(points[-1][1])


def aum_from_page(payload: dict | None):
    if not payload:
        return None, None
    for fact in payload.get("key_facts") or []:
        if fact.get("key") == "net_assets":
            return fact.get("as_of"), parse_money(fact.get("value"))
    return None, None


def calendar_from_fund(fund: dict) -> dict:
    out = {}
    for _short, key in WINDOW_KEYS:
        block = (fund.get("windows") or {}).get(key)
        if block and block.get("from") and block.get("to"):
            out[key] = {"from": block["from"], "to": block["to"], "days": block.get("days")}
    return out


def get_json(url: str, cache_name: str, use_cache: bool):
    path = CACHE / cache_name
    if use_cache and path.exists() and time.time() - path.stat().st_mtime < CACHE_TTL:
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError:
            pass
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    payload = None
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=45) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
            time.sleep(0.8 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last = exc
            if attempt == 2:
                raise RuntimeError(str(exc)) from exc
            time.sleep(0.8 * (attempt + 1))
    if payload is None:
        raise RuntimeError(str(last))
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))
    return payload


def load_basket() -> list:
    cfg = json.loads(BASKET.read_text())
    sectors = cfg.get("sectors") or []
    if not sectors:
        raise RuntimeError("flows basket is empty")
    return sectors


def fetch_funds(tickers: list, use_cache: bool) -> tuple[dict, list]:
    year = date.today().year
    found = {}
    failures = []

    def one(ticker: str):
        flow = get_json(
            f"https://etfiq.com/data/flows/funds/{ticker.lower()}.json",
            f"flows_{ticker.lower()}.json",
            use_cache,
        )
        assets = None
        asset_error = None
        try:
            assets = get_json(
                f"https://etfiq.com/data/flows/assets/{ticker.lower()}/{year}.json",
                f"assets_{ticker.lower()}_{year}.json",
                use_cache,
            )
        except Exception as exc:  # noqa: BLE001
            asset_error = str(exc)[:160]
        return flow, assets, asset_error

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(one, ticker): ticker for ticker in tickers}
        for future in as_completed(futures):
            ticker = futures[future]
            try:
                flow, assets, asset_error = future.result()
                found[ticker] = (flow, assets)
                if asset_error:
                    print(f"assets {ticker} skipped: {asset_error}", file=sys.stderr)
                print(f"OK  flow {ticker:<6} {flow.get('coverage'):<8} asOf={flow.get('asOf')}", flush=True)
            except Exception as exc:  # noqa: BLE001
                failures.append({"ticker": ticker, "error": str(exc)[:200]})
                print(f"FAIL flow {ticker} {exc}", file=sys.stderr, flush=True)
    return found, failures


def refresh_stale_aum(etfs: list, as_of: str | None, use_cache: bool) -> None:
    if not as_of:
        return
    stale = []
    for etf in etfs:
        if not etf.get("aumAsOf"):
            stale.append(etf)
            continue
        lag = (date.fromisoformat(as_of) - date.fromisoformat(etf["aumAsOf"])).days
        if lag > 15:
            stale.append(etf)
    if not stale:
        return

    def one(etf: dict):
        ticker = etf["ticker"]
        page = get_json(
            f"https://etfiq.com/funds/{ticker.lower()}.json",
            f"fund_{ticker.lower()}.json",
            use_cache,
        )
        return ticker, aum_from_page(page)

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(one, etf) for etf in stale]
        pages = {}
        for future in as_completed(futures):
            try:
                ticker, (page_date, page_aum) = future.result()
                pages[ticker] = (page_date, page_aum)
            except Exception as exc:  # noqa: BLE001
                print(f"fund page skipped: {exc}", file=sys.stderr)
    for etf in stale:
        page_date, page_aum = pages.get(etf["ticker"], (None, None))
        if page_aum is None or not page_date:
            continue
        if etf.get("aumAsOf") is None or page_date > etf["aumAsOf"]:
            etf["aum"] = round(page_aum, 2)
            etf["aumAsOf"] = page_date
            etf["aumSource"] = "etfiq-fund-page"


def etf_record(ticker: str, fund: dict, assets: dict | None, calendar: dict) -> dict:
    aum_date, aum = aum_from_assets(assets)
    flows = {}
    for short_key, key in WINDOW_KEYS:
        value = daily_flow(fund, key, calendar.get(key))
        flows[short_key] = None if value is None else round(value, 2)
    monthly = monthly_12m(fund)
    if flows["y1"] is not None:
        block = (fund.get("windows") or {}).get("1Y") or {}
        y1_basis = "daily"
        y1_from, y1_to = block.get("from"), block.get("to")
    elif monthly:
        y1_basis = monthly["basis"]
        y1_from, y1_to = monthly.get("from"), monthly.get("to")
    else:
        y1_basis, y1_from, y1_to = None, None, None
    points = {}
    for point in fund.get("daily") or []:
        if point.get("d") and point.get("flow") is not None:
            points[point["d"]] = float(point["flow"])
    record = {
        "ticker": ticker,
        "name": fund.get("name") or ticker,
        "issuer": fund.get("issuer"),
        "coverage": fund.get("coverage"),
        "asOf": fund.get("asOf"),
        "dailyFrom": (fund.get("daily") or [{}])[0].get("d") if fund.get("daily") else None,
        "aum": None if aum is None else round(aum, 2),
        "aumAsOf": aum_date,
        "aumSource": None if aum is None else "etfiq-assets",
        "flows": flows,
        "y1Basis": y1_basis,
        "y1From": y1_from,
        "y1To": y1_to,
        "monthly12": None if not monthly or y1_basis == "daily" else monthly,
        "page": f"https://etfiq.com/funds/{ticker.lower()}",
    }
    record["_points"] = points
    return record


def apply_aum_pct(record: dict) -> None:
    aum = record.get("aum")
    flows = {}
    for short_key, _key in WINDOW_KEYS:
        usd = record["flows"].get(short_key)
        basis = "daily" if usd is not None else None
        if short_key == "y1" and usd is None and record.get("monthly12"):
            usd = round(record["monthly12"]["usd"], 2)
            basis = record["monthly12"]["basis"]
        pct = None if usd is None or not aum else round(usd / aum * 100.0, 4)
        flows[short_key] = {"usd": usd, "pct": pct, "basis": basis}
    record["flowCells"] = flows


def sector_notes(sectors: list) -> list:
    notes = []
    grouped = []
    for short_key, label in WINDOW_KEYS:
        parts = []
        for sector in sectors:
            excluded = sector["flows"][short_key].get("excluded") or []
            if excluded:
                parts.append(f"{sector['short']} excl {', '.join(excluded)}")
        grouped.append((label, tuple(parts)))
    unique = {parts for _label, parts in grouped}
    if len(unique) == 1:
        parts = next(iter(unique))
        if parts:
            notes.append(
                "† 1D, 1W, 1M, 3M, YTD and 12M sums use daily prints only. "
                + "; ".join(parts)
                + ". % is that $ divided by full basket AUM. "
                "An ETF 12M marked N is Form N-PORT and is not in the sector sum."
            )
    else:
        for label, parts in grouped:
            if parts:
                notes.append(f"† {label}: " + "; ".join(parts) + ". % is that $ divided by full basket AUM.")
        if any(parts for _label, parts in grouped):
            notes.append("An ETF 12M marked N is Form N-PORT and is not in the sector sum.")
    stale = []
    as_of = None
    for sector in sectors:
        for etf in sector["etfs"]:
            if etf.get("aumAsOf") and sector.get("asOf") and etf["aumAsOf"] < sector["asOf"]:
                stale.append(f"{etf['ticker']} {etf['aumAsOf']}")
            as_of = sector.get("asOf") or as_of
    if stale:
        # unique, stable
        seen = []
        for item in stale:
            if item not in seen:
                seen.append(item)
        notes.append("AUM before the flow date: " + ", ".join(seen) + ".")
    notes.append(
        "PX 1M is the sector ETF total return over the flow 1M window, prior close to the window end. Real estate uses XLRE."
    )
    for sector in sectors:
        points = sector.get("cum12m") or []
        jumps = []
        for index in range(1, len(points)):
            jump = points[index][1] - points[index - 1][1]
            if abs(jump) >= 5_000_000_000:
                jumps.append(f"{points[index][0]} {jump / 1e9:+.1f}bn")
        if jumps:
            notes.append(
                f"{sector['short']} 12M path {', '.join(jumps)}. "
                "Round-trip sized prints. The 12M total is the net."
            )
    return notes


def build(use_cache: bool) -> dict | None:
    sectors_cfg = load_basket()
    tickers = []
    for sector in sectors_cfg:
        for ticker in sector["etfs"]:
            if ticker not in tickers:
                tickers.append(ticker)
    index = None
    try:
        index = get_json(INDEX_URL, "index.json", use_cache)
    except Exception as exc:  # noqa: BLE001
        print(f"index failed, windows come from the fund files: {exc}", file=sys.stderr)
    found, failures = fetch_funds(tickers, use_cache)
    if len(found) < max(1, len(tickers) // 2):
        print(f"flows: only {len(found)}/{len(tickers)} funds, leaving the last file", file=sys.stderr)
        return None
    calendar = (index or {}).get("windows") or {}
    calendar = {key: value for key, value in calendar.items() if key in {item[1] for item in WINDOW_KEYS}}
    if len(calendar) < 6:
        for ticker, (fund, _assets) in found.items():
            if fund.get("coverage") == "daily":
                calendar = calendar_from_fund(fund)
                break
    as_ofs = [fund.get("asOf") for fund, _assets in found.values() if fund.get("coverage") == "daily" and fund.get("asOf")]
    as_of = max(as_ofs) if as_ofs else None
    struck = None
    for fund, _assets in found.values():
        if fund.get("asOf") != as_of:
            continue
        daily = fund.get("daily") or []
        if not daily:
            continue
        last = max(daily, key=lambda point: point.get("d") or "")
        if last.get("d") == as_of and last.get("navDate"):
            struck = last["navDate"]
            break

    draft = []
    for ticker, (fund, assets) in found.items():
        draft.append(etf_record(ticker, fund, assets, calendar))
    refresh_stale_aum(draft, as_of, use_cache)
    by_ticker = {record["ticker"]: record for record in draft}

    m1 = calendar.get("1M") or {}
    m3 = calendar.get("3M") or {}
    y1 = calendar.get("1Y") or {}
    price_bars = {}
    if m1.get("from") and m1.get("to"):
        opener = make_opener()
        crumb: dict = {}
        for symbol in dict.fromkeys(sector["price"] for sector in sectors_cfg):
            try:
                price_bars[symbol] = fetch_yahoo(opener, symbol, crumb)
                print(f"OK  px {symbol}", flush=True)
            except Exception as exc:  # noqa: BLE001
                failures.append({"ticker": symbol, "error": f"price: {exc}"[:200]})
                print(f"FAIL px {symbol} {exc}", file=sys.stderr, flush=True)
            time.sleep(0.05)

    sectors_out = []
    for sector in sectors_cfg:
        members = []
        for ticker in sector["etfs"]:
            record = by_ticker.get(ticker)
            if record:
                members.append(record)
            elif not any(item.get("ticker") == ticker for item in failures):
                failures.append({"ticker": ticker, "error": "missing from ETFIQ"})
        if not members:
            continue
        aums = [record["aum"] for record in members if record.get("aum")]
        full_aum = round(sum(aums), 2) if aums and len(aums) == len(members) else (round(sum(aums), 2) if aums else None)
        simple = []
        for record in members:
            simple.append(
                {
                    "ticker": record["ticker"],
                    "aum": record.get("aum"),
                    "flows": record["flows"],
                }
            )
        flows = aggregate(simple, full_aum)
        cum3 = {}
        cum12 = {}
        for record in members:
            if record.get("coverage") != "daily":
                continue
            if m3.get("from") and record["flows"].get("m3") is not None:
                cum3[record["ticker"]] = record["_points"]
            if y1.get("from") and record["flows"].get("y1") is not None and record.get("y1Basis") == "daily":
                cum12[record["ticker"]] = record["_points"]
        px = None
        px_date = None
        bars = price_bars.get(sector["price"])
        if bars and m1.get("from") and m1.get("to"):
            returned = price_return(bars, m1["from"], m1["to"])
            if returned:
                px, px_date = returned
        etfs_out = []
        for record in members:
            apply_aum_pct(record)
            etfs_out.append(
                {
                    "ticker": record["ticker"],
                    "name": record["name"],
                    "issuer": record["issuer"],
                    "coverage": record["coverage"],
                    "asOf": record["asOf"],
                    "aum": record["aum"],
                    "aumAsOf": record["aumAsOf"],
                    "aumSource": record["aumSource"],
                    "flows": record["flowCells"],
                    "y1Basis": record["y1Basis"],
                    "y1From": record["y1From"],
                    "y1To": record["y1To"],
                    "page": record["page"],
                }
            )
        sectors_out.append(
            {
                "id": sector["id"],
                "label": sector["label"],
                "short": sector["short"],
                "price": sector["price"],
                "asOf": as_of,
                "aum": full_aum,
                "px1m": px,
                "px1mDate": px_date,
                "flows": flows,
                "partial3m": flows["m3"]["partial"],
                "partial12m": flows["y1"]["partial"],
                "cum3m": cumulative(cum3, m3["from"], m3["to"]) if m3.get("from") and cum3 else [],
                "cum12m": cumulative(cum12, y1["from"], y1["to"]) if y1.get("from") and cum12 else [],
                "etfs": etfs_out,
            }
        )
    if not sectors_out:
        return None
    payload = {
        "asOf": as_of,
        "struck": struck,
        "generatedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "page": "https://etfiq.com/flows/",
        "license": "https://etfiq.com/license/",
        "method": "https://etfiq.com/methodology/flows",
        "windows": {key: calendar.get(key) for _short, key in WINDOW_KEYS},
        "sectors": sectors_out,
        "notes": sector_notes(sectors_out),
        "failures": failures,
    }
    _log_summary(payload)
    _check_cumulative(sectors_out)
    return payload


def _log_summary(payload: dict) -> None:
    for short_key, label in (("d1", "1D"), ("w1", "1W"), ("m1", "1M"), ("y1", "12M")):
        rows = []
        for sector in payload["sectors"]:
            cell = sector["flows"][short_key]
            if cell.get("usd") is None:
                continue
            rows.append((cell["usd"], sector["short"], cell.get("pct"), cell.get("partial")))
        if not rows:
            print(f"{label}: no sector sums", flush=True)
            continue
        rows.sort()
        low, high = rows[0], rows[-1]
        print(
            f"{label} IN {high[1]} {high[0]:.0f} ({high[2]}%) partial={high[3]} "
            f"OUT {low[1]} {low[0]:.0f} ({low[2]}%) partial={low[3]}",
            flush=True,
        )


def _check_cumulative(sectors: list) -> None:
    for sector in sectors:
        for key, series_key in (("m3", "cum3m"), ("y1", "cum12m")):
            series = sector.get(series_key) or []
            usd = (sector["flows"].get(key) or {}).get("usd")
            if not series or usd is None:
                continue
            end = series[-1][1]
            if abs(end - usd) > 2:
                print(
                    f"WARN {sector['short']} {key} cum {end} != window {usd}",
                    file=sys.stderr,
                    flush=True,
                )


def to_json(obj, level: int = 0) -> str:
    pad = "  " * level
    if isinstance(obj, dict):
        lines = [f"{pad}  {json.dumps(key)}: {to_json(value, level + 1)}" for key, value in obj.items()]
        return "{\n" + ",\n".join(lines) + f"\n{pad}}}"
    if isinstance(obj, list):
        if all(isinstance(item, (int, float)) or item is None for item in obj):
            return json.dumps(obj)
        if obj and all(
            isinstance(item, list) and len(item) == 2 and isinstance(item[0], str) and isinstance(item[1], (int, float))
            for item in obj
        ):
            return json.dumps(obj, separators=(",", ":"))
        inner = ",\n".join("  " * (level + 1) + to_json(item, level + 1) for item in obj)
        return "[\n" + inner + f"\n{pad}]"
    return json.dumps(obj)


def write_output(payload: dict) -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUTPUT.with_suffix(".json.tmp")
    tmp.write_text(to_json(payload) + "\n")
    tmp.replace(OUTPUT)


def self_test() -> None:
    assert parse_money("$145.1bn") == 145.1e9
    assert parse_money("$568m") == 568e6
    assert parse_money("$110.1bn") == 110.1e9
    assert session_gap([{"d": "2026-11-27"}, {"d": "2026-11-30"}]) == 3
    assert session_gap([{"d": "2026-11-20"}, {"d": "2026-11-30"}]) == 10
    calendar = {"from": "2026-11-30", "to": "2026-11-30", "days": 1}
    assert complete_window({"flow": 5, "days": 1, "of": 1, "from": "2026-11-30", "to": "2026-11-30"}, "1D", calendar)
    assert not complete_window({"flow": 5, "days": 3, "of": 3, "from": "2026-11-30", "to": "2026-11-30"}, "1D", calendar)
    fund = {
        "asOf": "2026-11-30",
        "daily": [{"d": "2026-11-27", "flow": 1}, {"d": "2026-11-30", "flow": 5}],
        "windows": {
            "1D": {"flow": 5, "days": 1, "of": 1, "from": "2026-11-30", "to": "2026-11-30"},
            "1W": {"flow": 9, "days": 5, "of": 5, "from": "2026-11-23", "to": "2026-11-30"},
        },
    }
    lumpy = {
        "asOf": "2026-11-30",
        "daily": [{"d": "2026-11-20", "flow": 1}, {"d": "2026-11-30", "flow": 5}],
        "windows": {"1D": {"flow": 5, "days": 1, "of": 1, "from": "2026-11-30", "to": "2026-11-30"}},
    }
    assert daily_flow(fund, "1D", calendar) == 5
    assert daily_flow(lumpy, "1D", calendar) is None
    assert daily_flow(fund, "1W", {"from": "2026-11-23", "to": "2026-11-30"}) == 9
    etfs = []
    for ticker, aum, flow in (("XLK", 100.0, 10.0), ("VGT", 50.0, None)):
        flows = {key: flow for key, _label in WINDOW_KEYS}
        etfs.append({"ticker": ticker, "aum": aum, "flows": flows})
    agg = aggregate(etfs, 150.0)
    assert agg["d1"]["usd"] == 10
    assert agg["d1"]["partial"] is True
    assert agg["d1"]["excluded"] == ["VGT"]
    assert agg["d1"]["pct"] == round(10 / 150 * 100, 4)
    series = cumulative({"XLK": {"2026-11-02": 2.2, "2026-11-03": 1.4}, "IYW": {"2026-11-03": -0.6}}, "2026-11-02", "2026-11-03")
    assert series[0] == ["2026-11-02", 2]
    assert series[-1][1] == 3
    bars = [(date(2026, 10, 30), 100.0), (date(2026, 11, 2), 110.0), (date(2026, 11, 30), 90.0), (date(2026, 12, 2), 80.0)]
    ret, ret_date = price_return(bars, "2026-11-02", "2026-11-30")
    assert ret_date == "2026-11-30"
    assert abs(ret - (-10.0)) < 1e-9
    monthly = monthly_12m({"nport12": {"flow": 7, "months": 12, "of": 12, "from": "2025-09", "end": "2026-08"}})
    assert monthly["basis"] == "nport" and monthly["usd"] == 7
    print("flows self-test ok")


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch ETFIQ sector flows into site/data/flows.json")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    try:
        payload = build(use_cache=not args.no_cache)
    except Exception as exc:  # noqa: BLE001
        print(f"flows failed, left the last file: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    if not payload:
        raise SystemExit(1)
    write_output(payload)
    print(
        f"wrote {OUTPUT.relative_to(ROOT)} asOf={payload['asOf']} "
        f"sectors={len(payload['sectors'])} fail={len(payload['failures'])}"
    )


if __name__ == "__main__":
    main()
