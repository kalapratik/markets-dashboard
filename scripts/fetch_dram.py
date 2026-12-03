#!/usr/bin/env python3
"""Roundhill Memory ETF (DRAM) holdings and local-currency returns.

The issuer posts one daily Filepoint CSV for every Roundhill fund:

    https://www.roundhillinvestments.com/assets/data/FilepointRoundhill.40RU.RU_Holdings_MMDDYYYY.csv

This script keeps the DRAM account. Total-return swaps are restated as the
underlying stock and merged with a direct holding of that name, weights
added. T-bills are dropped. Listed equities are priced on Yahoo in the local
listing currency. Money-market funds, FX, and cash stay unpriced, under the
equities. An unmapped swap is kept and logged.

A missing or unreadable holdings file leaves site/data/dram.json in place.
"""

from __future__ import annotations

import csv
import io
import re
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from fetch_markets import (  # noqa: E402
    NY,
    clean,
    fetch_yahoo,
    make_opener,
    metrics,
    ny_session_closed,
    to_json,
    trim_partial_cash,
)

OUTPUT = ROOT / "site" / "data" / "dram.json"
CSV_URL = (
    "https://www.roundhillinvestments.com/assets/data/"
    "FilepointRoundhill.40RU.RU_Holdings_{stamp}.csv"
)
FUND_PAGE = "https://www.roundhillinvestments.com/etf/dram/"
UA = "markets-dashboard/1.0 (+https://github.com/kalapratik/markets-dashboard; dram holdings)"
LOOKBACK_DAYS = 16

CURRENCIES = {"USD", "KRW", "TWD", "CNY", "JPY", "HKD", "EUR", "GBP"}
MMF_TICKERS = {"FGXXX", "SPAXX", "VMFXX", "SNAXX"}
SUFFIX = {
    "KS": (".KS", "KRW", 6),
    "KP": (".KS", "KRW", 6),
    "TT": (".TW", "TWD", 4),
    "JP": (".T", "JPY", 4),
    "C1": (".SS", "CNY", 6),
    "CG": (".SS", "CNY", 6),
    "CH": (".SS", "CNY", 6),
    "C2": (".SZ", "CNY", 6),
    "CS": (".SZ", "CNY", 6),
    "HK": (".HK", "HKD", 4),
}
DECIMALS = {"KRW": 0, "JPY": 0, "TWD": 2, "CNY": 2, "HKD": 2, "USD": 2}
# Filepoint names swaps by CUSIP or SEDOL. First matching key wins.
SWAP_UNDERLYINGS = (
    {"keys": ("MICRON", "595112103"), "id": "MU", "name": "Micron Technology", "symbol": "MU", "ccy": "USD"},
    {"keys": ("SAMSUNG", "6771720"), "id": "005930", "name": "Samsung Electronics", "symbol": "005930.KS", "ccy": "KRW"},
    {"keys": ("HYNIX", "6450267"), "id": "000660", "name": "SK hynix", "symbol": "000660.KS", "ccy": "KRW"},
    {"keys": ("CXMT", "CHANGXIN", "BTMTQT8"), "id": "688825", "name": "CXMT", "symbol": "688825.SS", "ccy": "CNY"},
)
SWAP_TOKENS = {"TRS", "SWAP", "SWP"}
SWAP_NOISE = SWAP_TOKENS | {"NM", "GS", "NMRA", "GOLD", "L", "INC", "CORP", "CORPORATION", "CO", "LTD", "THE"}


def prior_weekday(day: date) -> date:
    cursor = day - timedelta(days=1)
    while cursor.weekday() >= 5:
        cursor -= timedelta(days=1)
    return cursor


def parse_weight(raw: str, market_value: str, net_assets: str):
    text = (raw or "").strip().replace(",", "")
    if text.endswith("%"):
        return float(text[:-1])
    if net_assets not in ("", "0", "0.00"):
        nav = float(net_assets)
        if nav:
            return float(market_value) / nav * 100.0
    if text:
        return float(text)
    return None


def map_listing(ticker: str):
    """Bloomberg-style Filepoint ticker to a Yahoo symbol and currency."""
    parts = ticker.replace("/", " ").split()
    if len(parts) >= 2 and parts[1].upper() in SUFFIX:
        suffix, ccy, width = SUFFIX[parts[1].upper()]
        code = parts[0]
        if code.isdigit():
            code = code.zfill(width)
        return code + suffix, ccy, code
    if len(parts) == 1 and re.fullmatch(r"[A-Z]{1,5}(?:\.[A-Z])?", parts[0]):
        return parts[0], "USD", parts[0]
    return None


def is_swap_line(ticker: str, name: str) -> bool:
    tokens = set(re.split(r"[\s\-/.,]+", f"{ticker} {name}".upper()))
    return bool(tokens & SWAP_TOKENS)


def is_bill_line(ticker: str, name: str) -> bool:
    upper = ticker.upper().strip()
    upper_name = name.upper()
    if upper.startswith("912") or upper.startswith("912796") or upper.startswith("912797"):
        return True
    return "TREASURY BILL" in upper_name or "T-BILL" in upper_name or upper_name.startswith("UNITED STATES TREASURY")


def resolve_swap(ticker: str, name: str):
    """Underlying listing for a total-return swap, or None when it cannot be named."""
    blob = f"{ticker} {name}".upper()
    for spec in SWAP_UNDERLYINGS:
        if any(key in blob for key in spec["keys"]):
            return {key: spec[key] for key in ("id", "name", "symbol", "ccy")}
    kept = []
    for token in ticker.replace("/", " ").split():
        if token.upper() in SWAP_NOISE or re.fullmatch(r"\d{6}", token):
            continue
        kept.append(token)
    candidate = " ".join(kept[:2])
    mapped = map_listing(candidate) if candidate else None
    if mapped is None and len(kept) == 1:
        mapped = map_listing(kept[0])
    if mapped is None:
        return None
    symbol, ccy, code = mapped
    label = re.split(r"[-/]", name, maxsplit=1)[0].strip() or code
    return {"id": code, "name": label, "symbol": symbol, "ccy": ccy}


def classify_line(ticker: str, name: str, money_market: str) -> dict:
    ticker = (ticker or "").strip()
    name = (name or "").strip()
    upper = ticker.upper()
    upper_name = name.upper()
    if upper in CURRENCIES:
        return {"id": upper, "name": name or upper, "line": "fx"}
    if upper in {"CASH&OTHER", "CASH"} or upper_name in {"CASH & OTHER", "CASH"}:
        return {"id": "CASH", "name": "Cash & other", "line": "cash"}
    if (
        upper in MMF_TICKERS
        or "GOVERNMENT OBLIGATIONS" in upper_name
        or "MONEY MARKET" in upper_name
    ):
        return {"id": "MMF", "name": "First American Govt MMF" if "FIRST AMERICAN" in upper_name else (name or "Money market"), "line": "mmf"}
    if is_swap_line(ticker, name):
        return {"id": (upper[:18] or "SWAP"), "name": name or ticker or "Swap", "line": "swap"}
    if is_bill_line(ticker, name):
        return {"id": upper[:12] or "BILL", "name": name or "T-Bill", "line": "bill"}
    mapped = map_listing(ticker)
    if mapped and money_market != "Y":
        symbol, ccy, code = mapped
        return {
            "id": code,
            "name": name or code,
            "line": "equity",
            "symbol": symbol,
            "ccy": ccy,
        }
    if money_market == "Y":
        return {"id": upper[:12] or "CASH", "name": name or "Cash", "line": "cash"}
    return {"id": (upper[:16] or "OTHER"), "name": name or ticker or "Other", "line": "other"}


def uniquify(rows: list) -> None:
    seen: dict[str, int] = {}
    for row in rows:
        ident = row["id"]
        seen[ident] = seen.get(ident, 0) + 1
        if seen[ident] > 1:
            row["id"] = f"{ident} {seen[ident]}"


def collapse(rows: list) -> tuple[list, list]:
    """Fold swaps into the underlying, drop T-bills, then equities above cash."""
    equities: dict[str, dict] = {}
    order: list[str] = []
    tail: list[dict] = []
    unmapped: list[dict] = []
    for row in rows:
        if row.get("line") == "bill":
            continue
        if row.get("line") == "swap":
            ticker = row.get("ticker") or ""
            security = row.get("securityName") or row.get("name") or ""
            underlying = resolve_swap(ticker, security)
            if underlying is None:
                unmapped.append({"ticker": ticker, "name": security, "weight": row.get("weight")})
                print(f"UNMAPPED swap {ticker} {security}", file=sys.stderr, flush=True)
                tail.append(row)
                continue
            row = {
                **row,
                "id": underlying["id"],
                "name": underlying["name"],
                "line": "equity",
                "symbol": underlying["symbol"],
                "ccy": underlying["ccy"],
                "viaSwap": True,
            }
        if row.get("line") == "equity":
            dest = equities.get(row["id"])
            if dest is None:
                dest = {
                    **row,
                    "weight": 0.0,
                    "marketValue": 0.0,
                    "viaSwap": False,
                    "swapWeight": 0.0,
                    "_cashName": None,
                    "_cashPrice": None,
                }
                equities[row["id"]] = dest
                order.append(row["id"])
            weight = row.get("weight") or 0.0
            dest["weight"] += weight
            dest["marketValue"] = (dest.get("marketValue") or 0.0) + (row.get("marketValue") or 0.0)
            if row.get("viaSwap"):
                dest["viaSwap"] = True
                dest["swapWeight"] += weight
            else:
                dest["_cashName"] = row.get("securityName") or row.get("name")
                dest["_cashPrice"] = row.get("filePrice")
                if row.get("ticker"):
                    dest["ticker"] = row["ticker"]
                if row.get("cusip"):
                    dest["cusip"] = row["cusip"]
                if row.get("symbol"):
                    dest["symbol"] = row["symbol"]
                    dest["ccy"] = row.get("ccy")
                    dest["name"] = row.get("name") or dest["name"]
            continue
        tail.append(row)
    booked = []
    for key in order:
        row = equities[key]
        if row.get("_cashName"):
            row["name"] = row["_cashName"]
        if row.get("_cashPrice") is not None:
            row["filePrice"] = row["_cashPrice"]
        elif row.get("ccy") != "USD":
            row["filePrice"] = None
        row["weight"] = round(row["weight"], 4)
        row["swapWeight"] = round(row.get("swapWeight") or 0.0, 4)
        row["marketValue"] = clean(row.get("marketValue"), 2)
        if not row.get("viaSwap"):
            row.pop("swapWeight", None)
        row.pop("_cashName", None)
        row.pop("_cashPrice", None)
        booked.append(row)
    booked.sort(key=lambda item: (-(item["weight"] if item["weight"] is not None else -10**9), item["id"]))
    uniquify(tail)
    tail.sort(key=lambda item: (-(item["weight"] if item["weight"] is not None else -10**9), item["id"]))
    return booked + tail, unmapped


def stamp_for(day: date) -> str:
    return f"{day.month:02d}{day.day:02d}{day.year:04d}"


def download_holdings() -> tuple[str, str, date]:
    import urllib.request

    today = datetime.now(NY).date()
    errors = []
    for offset in range(LOOKBACK_DAYS):
        day = today - timedelta(days=offset)
        stamp = stamp_for(day)
        url = CSV_URL.format(stamp=stamp)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/csv,*/*"})
            with urllib.request.urlopen(req, timeout=40) as resp:
                text = resp.read().decode("utf-8-sig", "replace")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{stamp}: {exc}")
            continue
        head = text.lstrip()[:80].lower()
        if head.startswith("<") or "date,account," not in text.lower()[:200].replace(" ", ""):
            errors.append(f"{stamp}: not a holdings csv")
            continue
        reader = csv.DictReader(io.StringIO(text))
        rows = [row for row in reader if (row.get("Account") or "").strip() == "DRAM"]
        if not rows:
            errors.append(f"{stamp}: csv has no DRAM account")
            continue
        return text, url, day
    raise RuntimeError("no DRAM holdings file (" + "; ".join(errors[-4:]) + ")")


def parse_holdings(text: str) -> tuple[list, dict]:
    reader = csv.DictReader(io.StringIO(text))
    raw = [row for row in reader if (row.get("Account") or "").strip() == "DRAM"]
    if not raw:
        raise RuntimeError("DRAM account missing")
    file_date = datetime.strptime(raw[0]["Date"].strip(), "%m/%d/%Y").date()
    net_assets = float(raw[0]["NetAssets"])
    shares = float(raw[0]["SharesOutstanding"])
    rows = []
    for raw_row in raw:
        ticker = (raw_row.get("StockTicker") or "").strip()
        name = (raw_row.get("SecurityName") or "").strip()
        flag = (raw_row.get("MoneyMarketFlag") or "").strip().upper()
        weight = parse_weight(raw_row.get("Weightings") or "", raw_row.get("MarketValue") or "0", raw_row.get("NetAssets") or "0")
        info = classify_line(ticker, name, flag)
        info.update(
            {
                "ticker": ticker,
                "securityName": name,
                "weight": None if weight is None else round(weight, 4),
                "marketValue": clean(raw_row.get("MarketValue"), 2),
                "cusip": (raw_row.get("CUSIP") or "").strip(),
                "filePrice": clean(raw_row.get("Price"), 6),
            }
        )
        rows.append(info)
    rows, unmapped = collapse(rows)
    meta = {
        "fileDate": file_date,
        "netAssets": net_assets,
        "sharesOutstanding": shares,
        "unmapped": unmapped,
    }
    return rows, meta


def pin_price_date(rows: list, series: dict) -> tuple[date | None, str]:
    """Match a US holding's file price to a Yahoo close. That close is the weight date."""
    votes = []
    for row in rows:
        if row.get("line") != "equity" or row.get("ccy") != "USD":
            continue
        if row["id"] not in {"MU", "STX", "WDC", "SNDK"}:
            continue
        bars = series.get(row["id"])
        px = row.get("filePrice")
        if not bars or not px:
            continue
        best = None
        for session, value in bars:
            if not value:
                continue
            err = abs(value - px) / abs(px)
            if best is None or err < best[0]:
                best = (err, session)
        if best and best[0] <= 0.0015:
            votes.append(best[1])
    if not votes:
        return None, "prior-weekday"
    chosen, _count = Counter(votes).most_common(1)[0]
    return chosen, "yahoo-price-match"


def blank_row(info: dict) -> dict:
    row = {
        "id": info["id"],
        "name": info["name"],
        "line": info["line"],
        "kind": "price",
        "decimals": DECIMALS.get(info.get("ccy") or "", 2),
        "weight": info.get("weight"),
        "ccy": info.get("ccy"),
        "symbol": info.get("symbol"),
        "ticker": info.get("ticker"),
        "cusip": info.get("cusip") or None,
        "last": None,
        "lastDate": None,
        "chg": {"d1": None, "w1": None, "m1": None, "ytd": None},
        "low52": None,
        "high52": None,
        "spark": [],
    }
    if info.get("viaSwap"):
        row["viaSwap"] = True
        row["swapWeight"] = info.get("swapWeight")
    return row


def fund_row(bars: list | None) -> dict:
    row = {
        "id": "DRAM",
        "name": "Roundhill Memory ETF",
        "line": "fund",
        "kind": "price",
        "decimals": 2,
        "weight": None,
        "ccy": "USD",
        "symbol": "DRAM",
        "issuer": "Roundhill",
        "exchange": "Cboe BZX",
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


def _attach_pin(holdings: list, series: dict, fund_bars: dict, file_date: date) -> None:
    matched, source = pin_price_date(holdings, series)
    if matched is None:
        fund_bars["asOf"] = prior_weekday(file_date)
        fund_bars["asOfSource"] = "prior-weekday"
    else:
        fund_bars["asOf"] = matched
        fund_bars["asOfSource"] = source


def price_rows(rows: list, fund_bars: dict) -> tuple[list, list]:
    opener = make_opener()
    crumb: dict = {}
    closed = ny_session_closed(datetime.now(NY))
    today = datetime.now(NY).date()
    series: dict[str, list] = {}
    failures = []
    jobs = [(row["id"], row["symbol"], False) for row in rows if row.get("line") == "equity" and row.get("symbol")]
    jobs.append(("DRAM", "DRAM", True))
    for ident, symbol, is_fund in jobs:
        try:
            bars = fetch_yahoo(opener, symbol, crumb)
            if is_fund:
                bars = trim_partial_cash(bars, today, closed)
            if len(bars) < 2:
                raise RuntimeError("not enough bars")
            if is_fund:
                fund_bars["bars"] = bars
            else:
                series[ident] = bars
            last = bars[-1]
            print(f"OK  {ident:<12} {symbol:<14} {last[0]}  {last[1]:.4f}", flush=True)
        except Exception as exc:  # noqa: BLE001
            failures.append({"id": ident, "symbol": symbol, "error": str(exc)[:200]})
            print(f"FAIL {ident:<12} {exc}", file=sys.stderr, flush=True)
        time.sleep(0.05)
    fund_bars["series"] = series
    priced = []
    for info in rows:
        row = blank_row(info)
        bars = series.get(info["id"])
        if bars:
            stats = metrics(bars, bars[-1][0], "price")
            row.update(
                {
                    "source": "yahoo",
                    "decimals": DECIMALS.get(info.get("ccy") or "USD", 2),
                    "last": clean(stats["last"]),
                    "lastDate": stats["lastDate"],
                    "chg": {key: clean(value, 4) for key, value in stats["chg"].items()},
                    "low52": clean(stats["low52"]),
                    "high52": clean(stats["high52"]),
                    "spark": [clean(value) for value in stats["spark"]],
                }
            )
        priced.append(row)
    return priced, failures


def build() -> dict:
    text, url, _filename_day = download_holdings()
    holdings, meta = parse_holdings(text)
    fund_bars: dict = {}
    rows, failures = price_rows(holdings, fund_bars)
    _attach_pin(holdings, fund_bars.get("series") or {}, fund_bars, meta["fileDate"])
    return {
        "asOf": fund_bars["asOf"].isoformat(),
        "asOfSource": fund_bars["asOfSource"],
        "fileDate": meta["fileDate"].isoformat(),
        "generatedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "fund": fund_row(fund_bars.get("bars")),
        "issuer": "Roundhill",
        "name": "Roundhill Memory ETF",
        "exchange": "Cboe BZX",
        "netAssets": round(meta["netAssets"], 2),
        "sharesOutstanding": meta["sharesOutstanding"],
        "count": len(rows),
        "source": url,
        "fundPage": FUND_PAGE,
        "rows": rows,
        "unmapped": meta.get("unmapped") or [],
        "failures": failures,
    }


def write_output(payload: dict) -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUTPUT.with_suffix(".json.tmp")
    tmp.write_text(to_json(payload) + "\n")
    tmp.replace(OUTPUT)


def self_test() -> None:
    assert prior_weekday(date(2026, 11, 30)) == date(2026, 11, 27)
    assert prior_weekday(date(2026, 12, 2)) == date(2026, 12, 1)
    assert parse_weight("15.27%", "1", "10") == 15.27
    assert abs(parse_weight("", "1527", "10000") - 15.27) < 1e-9
    assert map_listing("005930 KS") == ("005930.KS", "KRW", "005930")
    assert map_listing("5930 KS") == ("005930.KS", "KRW", "005930")
    assert map_listing("000660 KS")[0] == "000660.KS"
    assert map_listing("2408 TT") == ("2408.TW", "TWD", "2408")
    assert map_listing("285A JP") == ("285A.T", "JPY", "285A")
    assert map_listing("7203 JP")[0] == "7203.T"
    assert map_listing("603986 C1") == ("603986.SS", "CNY", "603986")
    assert map_listing("700 HK")[0] == "0700.HK"
    assert map_listing("MU") == ("MU", "USD", "MU")
    assert classify_line("Cash&Other", "Cash & Other", "Y")["line"] == "cash"
    assert classify_line("KRW", "SOUTH KOREA WON", "")["line"] == "fx"
    assert classify_line("FGXXX", "First American Government Obligations Fund", "Y")["line"] == "mmf"
    equity = classify_line("005930 KS", "Samsung Electronics Co Ltd", "")
    assert equity["line"] == "equity" and equity["symbol"] == "005930.KS" and equity["ccy"] == "KRW"
    assert resolve_swap("595112103 TRS 011928 NM", "MICRON TECHNOLOGY, INC.-SWAP-NMRA-L")["id"] == "MU"
    assert resolve_swap("595112103 TRS 052427 GS", "MICRON TECHNOLOGY, INC.-SWAP-GOLD-L")["symbol"] == "MU"
    assert resolve_swap("6771720 TRS 112431 GS", "SAMSUNG ELECTRONICS -SWAP-GOLD-L")["symbol"] == "005930.KS"
    assert resolve_swap("6450267 TRS 112431 GS", "SK HYNIX INC-SWAP-GOLD-L")["id"] == "000660"
    cxmt = resolve_swap("BTMTQT8 SWP", "BTMTQT8 SWP")
    assert cxmt["symbol"] == "688825.SS" and cxmt["id"] == "688825"
    assert resolve_swap("7203 JP TRS 010101 GS", "TOYOTA MOTOR-SWAP")["symbol"] == "7203.T"
    assert resolve_swap("FOOBAR TRS 010101 GS", "FOOBAR-SWAP") is None
    assert classify_line("912797VA2", "United States Treasury Bill 12/03/2026", "")["line"] == "bill"

    def line(ticker, name, weight, flag=""):
        info = classify_line(ticker, name, flag)
        info.update({"ticker": ticker, "securityName": name, "weight": weight, "marketValue": weight, "filePrice": 731.58 if ticker == "MU" else None})
        return info

    booked, unmapped = collapse([
        line("005930 KS", "Samsung Electronics Co Ltd", 17.80),
        line("595112103 TRS 011928 NM", "MICRON TECHNOLOGY, INC.-SWAP-NMRA-L", 12.17),
        line("595112103 TRS 052427 GS", "MICRON TECHNOLOGY, INC.-SWAP-GOLD-L", 11.84),
        line("MU", "Micron Technology Inc", 2.26),
        line("912797WN3", "United States Treasury Bill 01/05/2027", 10.38),
        line("FGXXX", "First American Government Obligations Fund", 9.17, "Y"),
        line("6771720 TRS 112431 GS", "SAMSUNG ELECTRONICS -SWAP-GOLD-L", 8.55),
        line("BTMTQT8 TRS 112531 GS", "CXMT CORPORATION-SWAP-GOLD-L", 5.29),
        line("BTMTQT8 SWP", "BTMTQT8 SWP", -0.01),
        line("Cash&Other", "Cash & Other", -43.58, "Y"),
        line("ZZZZ TRS 010101 XX", "UNKNOWN ISSUER-SWAP", 1.25),
    ])
    by_id = {row["id"]: row for row in booked}
    assert "912797WN3" not in by_id
    assert abs(by_id["MU"]["weight"] - 26.27) < 1e-9
    assert by_id["MU"]["viaSwap"] is True
    assert by_id["MU"]["name"] == "Micron Technology Inc"
    assert abs(by_id["MU"]["swapWeight"] - (12.17 + 11.84)) < 1e-9
    assert abs(by_id["005930"]["weight"] - 26.35) < 1e-9
    assert by_id["005930"]["symbol"] == "005930.KS"
    assert abs(by_id["688825"]["weight"] - 5.28) < 1e-9
    assert by_id["688825"]["viaSwap"] is True
    assert unmapped == [{"ticker": "ZZZZ TRS 010101 XX", "name": "UNKNOWN ISSUER-SWAP", "weight": 1.25}]
    ids = [row["id"] for row in booked]
    assert ids.index("005930") < ids.index("MU") < ids.index("688825")
    assert ids.index("688825") < ids.index("MMF")
    assert ids[-1] == "CASH"
    assert any(row["line"] == "swap" and row["id"].startswith("ZZZZ") for row in booked)
    print("dram self-test ok")


def main() -> None:
    if "--self-test" in sys.argv:
        self_test()
        return
    try:
        payload = build()
    except Exception as exc:  # noqa: BLE001 - leave the last holdings file
        print(f"dram failed, left the last file: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    if payload["count"] < 1:
        print("dram: no holdings rows, left the last file", file=sys.stderr)
        raise SystemExit(1)
    write_output(payload)
    print(
        f"wrote {OUTPUT.relative_to(ROOT)} asOf={payload['asOf']} "
        f"fileDate={payload['fileDate']} lines={payload['count']} fail={len(payload['failures'])}"
    )


if __name__ == "__main__":
    main()
