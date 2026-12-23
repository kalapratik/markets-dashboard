#!/usr/bin/env python3
"""iShares Semiconductor ETF (SOXX) holdings and USD returns.

Primary source is the issuer CSV, which answers a plain GET with no cookie:

    https://www.ishares.com/us/products/239705/x/latest-holdings.csv

The older `.ajax?fileType=csv` URLs return an HTML page, so they are not used.
If the issuer file cannot be read, the ETFIQ holdings book is the fallback:

    https://etfiq.com/data/books/soxx.json

Equities are priced on Yahoo. Money-market, futures, collateral, and cash
lines stay unpriced under the equities. T-bills are omitted.

A missing or unreadable holdings file leaves site/data/soxx.json in place.
"""

from __future__ import annotations

import csv
import io
import json
import sys
import time
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from fetch_dram import pin_price_date, prior_weekday  # noqa: E402
from fetch_markets import (  # noqa: E402
    NY,
    attach_sma,
    breadth,
    clean,
    fetch_yahoo,
    make_opener,
    metrics,
    ny_session_closed,
    to_json,
    trim_partial_cash,
)

OUTPUT = ROOT / "site" / "data" / "soxx.json"
ISHARES_URL = "https://www.ishares.com/us/products/239705/x/latest-holdings.csv"
ETFIQ_URL = "https://etfiq.com/data/books/soxx.json"
FUND_PAGE = "https://www.ishares.com/us/products/239705/ishares-semiconductor-etf"
UA = "Mozilla/5.0 (compatible; markets-dashboard/1.0; +https://github.com/kalapratik/markets-dashboard)"


def parse_number(raw) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip().strip('"').replace(",", "").replace("%", "")
    if text in {"", "-", "--"}:
        return None
    return float(text)


def yahoo_symbol(ticker: str) -> str:
    return ticker.strip().upper().replace(".", "-").replace("/", "-")


def is_bill(ticker: str, name: str) -> bool:
    upper = (ticker or "").upper()
    upper_name = (name or "").upper()
    if upper.startswith("912"):
        return True
    return "TREASURY BILL" in upper_name or "T-BILL" in upper_name


def classify(ticker: str, name: str, asset: str) -> dict:
    ticker = (ticker or "").strip()
    name = (name or "").strip()
    asset_u = (asset or "").strip().upper()
    name_u = name.upper()
    if is_bill(ticker, name):
        return {"id": ticker[:12] or "BILL", "name": name or "T-Bill", "line": "bill"}
    if asset_u == "EQUITY" or (not asset_u and ticker and ticker not in {"-", "USD"}):
        symbol = yahoo_symbol(ticker)
        return {
            "id": ticker.upper() or symbol,
            "name": name or ticker,
            "line": "equity",
            "symbol": symbol,
            "ccy": "USD",
        }
    if "MONEY MARKET" in asset_u or "CSH FND" in name_u or "MONEY MARKET" in name_u:
        return {"id": ticker.upper() or "MMF", "name": name or "Money market", "line": "mmf"}
    if "FUTURE" in asset_u:
        return {"id": ticker.upper() or "FUT", "name": name or "Futures", "line": "futures"}
    if asset_u in {"CASH", "CASH COLLATERAL AND MARGINS"} or "CASH" in name_u or ticker.upper() == "USD":
        ident = "CASH" if ticker.upper() in {"", "USD", "-"} and "COLLATERAL" not in name_u else (ticker.upper() or "CASH")
        if "COLLATERAL" in name_u and ticker:
            ident = f"{ticker.upper()} CASH"
        return {"id": ident, "name": name or "Cash", "line": "cash"}
    if ticker.upper() in {"", "-"}:
        return {"id": "OTHER", "name": name or "Other", "line": "other"}
    return {"id": ticker.upper()[:16], "name": name or ticker, "line": "other"}


def sort_rows(rows: list) -> list:
    equities = [row for row in rows if row.get("line") == "equity"]
    tail = [row for row in rows if row.get("line") != "equity"]
    equities.sort(key=lambda item: (-(item["weight"] if item["weight"] is not None else -10**9), item["id"]))
    tail.sort(key=lambda item: (-(item["weight"] if item["weight"] is not None else -10**9), item["id"]))
    return equities + tail


def parse_ishares(text: str) -> tuple[list, dict]:
    if "Fund Holdings as of" not in text or "Ticker,Name," not in text:
        raise RuntimeError("not an iShares holdings csv")
    as_of = None
    shares = None
    for line in text.splitlines()[:12]:
        if line.startswith("Fund Holdings as of"):
            raw = line.split(",", 1)[1].strip().strip('"')
            as_of = datetime.strptime(raw, "%b %d, %Y").date()
        elif line.startswith("Shares Outstanding"):
            shares = parse_number(line.split(",", 1)[1])
    if as_of is None:
        raise RuntimeError("iShares csv has no holdings date")
    start = text.index("Ticker,Name,")
    body = text[start:]
    reader = csv.DictReader(io.StringIO(body))
    rows = []
    market_sum = 0.0
    for raw in reader:
        ticker = (raw.get("Ticker") or "").strip()
        name = (raw.get("Name") or "").strip()
        if not ticker and not name:
            continue
        if ticker.startswith("The content") or name.startswith("The content"):
            break
        asset = (raw.get("Asset Class") or "").strip()
        if not asset and not raw.get("Weight (%)"):
            break
        weight = parse_number(raw.get("Weight (%)"))
        market = parse_number(raw.get("Market Value"))
        if market is not None:
            market_sum += market
        info = classify(ticker, name, asset)
        if info["line"] == "bill":
            continue
        info.update(
            {
                "ticker": ticker,
                "weight": None if weight is None else round(weight, 4),
                "marketValue": clean(market, 2),
                "filePrice": clean(parse_number(raw.get("Price")), 6),
                "cusip": None,
            }
        )
        rows.append(info)
    if not any(row["line"] == "equity" for row in rows):
        raise RuntimeError("iShares csv has no equity holdings")
    return sort_rows(rows), {
        "fileDate": as_of,
        "netAssets": round(market_sum, 2) if market_sum else None,
        "sharesOutstanding": shares,
        "source": ISHARES_URL,
        "sourceLabel": "iShares daily holdings",
    }


def parse_etfiq(payload: dict) -> tuple[list, dict]:
    holdings = payload.get("h")
    if not isinstance(holdings, list) or not holdings:
        raise RuntimeError("ETFIQ book has no holdings")
    as_of = datetime.strptime(payload["asOf"], "%Y-%m-%d").date()
    rows = []
    for item in holdings:
        name = str(item[0] or "").strip()
        ticker = str(item[1] or "").strip()
        weight = item[3] if len(item) > 3 else None
        flag = str(item[4]).upper() if len(item) > 4 else ""
        asset = "Cash" if flag == "CASH" else ("Futures" if not ticker else "Equity")
        info = classify(ticker, name, asset)
        if info["line"] == "bill":
            continue
        info.update(
            {
                "ticker": ticker,
                "weight": None if weight is None else round(float(weight), 4),
                "marketValue": None,
                "filePrice": None,
                "cusip": None,
            }
        )
        rows.append(info)
    if not any(row["line"] == "equity" for row in rows):
        raise RuntimeError("ETFIQ book has no equity holdings")
    aum = payload.get("aum")
    return sort_rows(rows), {
        "fileDate": as_of,
        "netAssets": None if aum is None else round(float(aum), 2),
        "sharesOutstanding": None,
        "source": ETFIQ_URL,
        "sourceLabel": "ETFIQ SOXX holdings",
    }


def download() -> tuple[list, dict]:
    errors = []
    try:
        req = urllib.request.Request(ISHARES_URL, headers={"User-Agent": UA, "Accept": "text/csv,*/*"})
        with urllib.request.urlopen(req, timeout=40) as resp:
            text = resp.read().decode("utf-8-sig", "replace")
        if text.lstrip().startswith("<"):
            raise RuntimeError("iShares returned HTML")
        rows, meta = parse_ishares(text)
        return rows, meta
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ishares: {exc}")
        print(f"ishares holdings failed, trying ETFIQ: {exc}", file=sys.stderr, flush=True)
    try:
        req = urllib.request.Request(ETFIQ_URL, headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=40) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        rows, meta = parse_etfiq(payload)
        return rows, meta
    except Exception as exc:  # noqa: BLE001
        errors.append(f"etfiq: {exc}")
    raise RuntimeError("no SOXX holdings (" + "; ".join(errors) + ")")


def blank_row(info: dict) -> dict:
    return {
        "id": info["id"],
        "name": info["name"],
        "line": info["line"],
        "kind": "price",
        "decimals": 2,
        "weight": info.get("weight"),
        "ccy": info.get("ccy"),
        "symbol": info.get("symbol"),
        "ticker": info.get("ticker"),
        "cusip": info.get("cusip"),
        "last": None,
        "lastDate": None,
        "chg": {"d1": None, "w1": None, "m1": None, "ytd": None},
        "low52": None,
        "high52": None,
        "spark": [],
        "sma50": None,
        "sma200": None,
    }


def fund_row(bars: list | None) -> dict:
    row = {
        "id": "SOXX",
        "name": "iShares Semiconductor ETF",
        "line": "fund",
        "kind": "price",
        "decimals": 2,
        "weight": None,
        "ccy": "USD",
        "symbol": "SOXX",
        "issuer": "iShares",
        "exchange": "NASDAQ",
        "last": None,
        "lastDate": None,
        "chg": {"d1": None, "w1": None, "m1": None, "ytd": None},
        "low52": None,
        "high52": None,
        "spark": [],
    }
    if not bars:
        return row
    stats = metrics(bars, bars[-1][0], "price")
    row.update(
        {
            "source": "yahoo",
            "last": clean(stats["last"]),
            "lastDate": stats["lastDate"],
            "chg": {key: clean(value, 4) for key, value in stats["chg"].items()},
            "low52": clean(stats["low52"]),
            "high52": clean(stats["high52"]),
            "spark": [clean(value) for value in stats["spark"]],
        }
    )
    return row


def price_rows(rows: list) -> tuple[list, list, dict]:
    opener = make_opener()
    crumb: dict = {}
    closed = ny_session_closed(datetime.now(NY))
    today = datetime.now(NY).date()
    series: dict[str, list] = {}
    failures = []
    fund_bars = None
    jobs = [(row["id"], row["symbol"], False) for row in rows if row.get("line") == "equity" and row.get("symbol")]
    jobs.append(("SOXX", "SOXX", True))
    for ident, symbol, is_fund in jobs:
        try:
            bars = fetch_yahoo(opener, symbol, crumb)
            if is_fund:
                bars = trim_partial_cash(bars, today, closed)
            if len(bars) < 2:
                raise RuntimeError("not enough bars")
            if is_fund:
                fund_bars = bars
            else:
                series[ident] = bars
            last = bars[-1]
            print(f"OK  {ident:<12} {symbol:<14} {last[0]}  {last[1]:.4f}", flush=True)
        except Exception as exc:  # noqa: BLE001
            failures.append({"id": ident, "symbol": symbol, "error": str(exc)[:200]})
            print(f"FAIL {ident:<12} {exc}", file=sys.stderr, flush=True)
        time.sleep(0.05)
    priced = []
    for info in rows:
        row = blank_row(info)
        bars = series.get(info["id"])
        if bars:
            stats = metrics(bars, bars[-1][0], "price")
            row.update(
                {
                    "source": "yahoo",
                    "last": clean(stats["last"]),
                    "lastDate": stats["lastDate"],
                    "chg": {key: clean(value, 4) for key, value in stats["chg"].items()},
                    "low52": clean(stats["low52"]),
                    "high52": clean(stats["high52"]),
                    "spark": [clean(value) for value in stats["spark"]],
                }
            )
            attach_sma(row, bars)
        priced.append(row)
    return priced, failures, {"bars": fund_bars, "series": series}


def build() -> dict:
    holdings, meta = download()
    rows, failures, priced = price_rows(holdings)
    matched, source = pin_price_date(holdings, priced.get("series") or {}, meta["fileDate"])
    if matched is None:
        as_of = meta["fileDate"] if meta["fileDate"].weekday() < 5 else prior_weekday(meta["fileDate"])
        as_of_source = "holdings-date"
    else:
        as_of = matched
        as_of_source = source
    return {
        "asOf": as_of.isoformat(),
        "asOfSource": as_of_source,
        "fileDate": meta["fileDate"].isoformat(),
        "generatedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "fund": fund_row(priced.get("bars")),
        "issuer": "iShares",
        "name": "iShares Semiconductor ETF",
        "exchange": "NASDAQ",
        "netAssets": meta.get("netAssets"),
        "sharesOutstanding": meta.get("sharesOutstanding"),
        "count": len(rows),
        "source": meta["source"],
        "sourceLabel": meta["sourceLabel"],
        "fundPage": FUND_PAGE,
        "pageLabel": "iShares Semiconductor ETF",
        "footerNote": "Money-market, futures, collateral and cash are unpriced.",
        "rows": rows,
        "breadth": breadth(rows),
        "unmapped": [],
        "failures": failures,
    }


def write_output(payload: dict) -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUTPUT.with_suffix(".json.tmp")
    tmp.write_text(to_json(payload) + "\n")
    tmp.replace(OUTPUT)


SAMPLE = '''iShares Semiconductor ETF
Fund Holdings as of,"Dec 21, 2026"
Inception Date,"Jul 10, 2001"
Shares Outstanding,"299,700,000.00"

Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Notional Value,Quantity,Price,Location,Exchange,Currency,FX Rate,Market Currency,Accrual Date
"AVGO","BROADCOM INC","Information Technology","Equity","100.00","9.21","100.00","1.00","399.79","United States","NASDAQ","USD","1.00","USD","-"
"MU","MICRON TECHNOLOGY INC","Information Technology","Equity","90.00","8.66","90.00","1.00","800.00","United States","NASDAQ","USD","1.00","USD","-"
"XTSLA","BLK CSH FND TREASURY SL AGENCY","Cash and/or Derivatives","Money Market","3.00","0.27","3.00","3.00","1.00","United States","-","USD","1.00","USD","-"
"GS","CASH COLLATERAL USD GS","Cash and/or Derivatives","Cash Collateral and Margins","1.00","0.00","1.00","1.00","100.00","United States","-","USD","1.00","USD","-"
"IXTH7","EMINI TECHNOLOGY SELECT SECTOR MAR","Cash and/or Derivatives","Futures","0.00","0.00","10.00","1.00","3433.00","-","Chicago Mercantile Exchange","USD","1.00","USD","-"
"912797WD5","UNITED STATES TREASURY BILL","Cash and/or Derivatives","Cash","5.00","1.00","5.00","5.00","99.00","United States","-","USD","1.00","USD","-"
"USD","USD CASH","Cash and/or Derivatives","Cash","-2.00","-0.24","-2.00","-2.00","100.00","United States","-","USD","1.00","USD","-"
'''


def self_test() -> None:
    rows, meta = parse_ishares(SAMPLE)
    by_id = {row["id"]: row for row in rows}
    assert meta["fileDate"] == date(2026, 12, 21)
    assert meta["sharesOutstanding"] == 299700000
    assert by_id["AVGO"]["line"] == "equity" and by_id["AVGO"]["symbol"] == "AVGO"
    assert by_id["XTSLA"]["line"] == "mmf"
    assert by_id["GS CASH"]["line"] == "cash"
    assert "GS" not in by_id
    assert by_id["IXTH7"]["line"] == "futures"
    assert "912797WD5" not in by_id
    assert by_id["CASH"]["line"] == "cash"
    ids = [row["id"] for row in rows]
    assert ids[0] == "AVGO" and ids[1] == "MU"
    assert ids.index("MU") < ids.index("XTSLA")
    book = {
        "asOf": "2026-12-17",
        "aum": 1000,
        "h": [
            ["BROADCOM INC", "AVGO", "", 9.5],
            ["USD CASH", "USD", "", -0.2, "CASH"],
            ["EMINI TECHNOLOGY SELECT SECTOR MAR", "", "", 0.0],
        ],
    }
    fallback, fallback_meta = parse_etfiq(book)
    assert fallback_meta["fileDate"] == date(2026, 12, 17)
    assert fallback[0]["id"] == "AVGO" and fallback[0]["line"] == "equity"
    assert any(row["line"] == "cash" for row in fallback)
    assert any(row["line"] == "futures" for row in fallback)
    print("soxx self-test ok")


def main() -> None:
    if "--self-test" in sys.argv:
        self_test()
        return
    try:
        payload = build()
    except Exception as exc:  # noqa: BLE001 - leave the last holdings file
        print(f"soxx failed, left the last file: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    if payload["count"] < 1:
        print("soxx: no holdings rows, left the last file", file=sys.stderr)
        raise SystemExit(1)
    write_output(payload)
    print(
        f"wrote {OUTPUT.relative_to(ROOT)} asOf={payload['asOf']} "
        f"fileDate={payload['fileDate']} lines={payload['count']} fail={len(payload['failures'])}"
    )


if __name__ == "__main__":
    main()
