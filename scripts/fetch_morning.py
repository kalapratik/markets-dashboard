#!/usr/bin/env python3
"""Morning snapshot: regime, trend, book, and rules-based committee reads.

Writes site/data/morning.json. A failed source keeps its last good block and
its own date. Nothing is invented: a missing input is stored as null.

Fed-funds odds are our estimate from 30-day fed funds futures, not CME FedWatch.
Committee leans use the rules in morning_config.json.
"""

from __future__ import annotations

import calendar
import json
import re
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from fetch_markets import (  # noqa: E402
    NY,
    clean,
    fetch_fred,
    fetch_treasury,
    fetch_yahoo,
    make_opener,
    ny_session_closed,
    sma_flag,
    trim_partial_cash,
)

CONFIG = ROOT / "morning_config.json"
OUTPUT = ROOT / "site" / "data" / "morning.json"
HISTORY = ROOT / "site" / "data" / "morning_history.jsonl"
LEAN_RANK = {"DEFENSIVE": 0, "NEUTRAL": 1, "BULLISH": 2}
PENDING_UPGRADE = "upgrade pending, needs one more close"
SYDNEY = ZoneInfo("Australia/Sydney")
MONTH_CODE = "FGHJKMNQUVXZ"
UA = "Mozilla/5.0 (compatible; markets-dashboard/1.0; +https://github.com/kalapratik/markets-dashboard)"


def load_config() -> dict:
    return json.loads(CONFIG.read_text())


def parse_day(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def stale(as_of: date | None, session: date, limit: int) -> bool:
    if as_of is None:
        return True
    return (session - as_of).days > limit


def last_on_or_before(bars: list, session: date):
    chosen = None
    for day, value in bars:
        if day <= session:
            chosen = (day, value)
        else:
            break
    return chosen


def change_over(bars: list, session: date, sessions: int):
    usable = [(day, value) for day, value in bars if day <= session]
    if len(usable) <= sessions:
        return None
    return usable[-1][1] - usable[-1 - sessions][1]


def pct_change(bars: list, session: date, sessions: int):
    usable = [(day, value) for day, value in bars if day <= session]
    if len(usable) <= sessions or not usable[-1 - sessions][1]:
        return None
    return (usable[-1][1] / usable[-1 - sessions][1] - 1.0) * 100.0


def sma_at(bars: list, session: date, window: int):
    closes = [value for day, value in bars if day <= session and value]
    if len(closes) < window:
        return None
    return sum(closes[-window:]) / window


def slope(bars: list, session: date, window: int, lookback: int):
    usable = [(day, value) for day, value in bars if day <= session]
    if len(usable) < window + lookback:
        return None
    now = sma_at(usable, usable[-1][0], window)
    then = sma_at(usable[:-lookback], usable[-1 - lookback][0], window)
    if now is None or then is None:
        return None
    return now - then


def futures_symbol(year: int, month: int) -> str:
    return f"ZQ{MONTH_CODE[month - 1]}{year % 100:02d}.CBT"


def implied_rate(price: float) -> float:
    return 100.0 - price


def meeting_odds(pre_rate: float, post_rate: float, step_bp: float) -> dict:
    """Split the implied move across hold, 25 bp, and 50 bp outcomes.

    A move inside one step is a mix of hold and one step. A move between one
    and two steps is a mix of those two steps. The cut and hike totals are the
    probability of any cut or any hike, and they are not capped without saying so.
    """
    move_bp = (post_rate - pre_rate) * 100.0
    cut25 = cut50 = hike25 = hike50 = 0.0
    hold = 0.0
    mag = abs(move_bp)
    if mag <= step_bp:
        step = mag / step_bp
        hold = 1.0 - step
        if move_bp >= 0:
            hike25 = step
        else:
            cut25 = step
    elif mag <= 2 * step_bp:
        far = (mag - step_bp) / step_bp
        near = 1.0 - far
        if move_bp >= 0:
            hike25, hike50 = near, far
        else:
            cut25, cut50 = near, far
    elif move_bp > 0:
        hike50 = 1.0
    else:
        cut50 = 1.0
    return {
        "moveBp": round(move_bp, 2),
        "cut": round((cut25 + cut50) * 100.0, 2),
        "hold": round(hold * 100.0, 2),
        "hike": round((hike25 + hike50) * 100.0, 2),
        "cut25": round(cut25 * 100.0, 2),
        "cut50": round(cut50 * 100.0, 2),
        "hike25": round(hike25 * 100.0, 2),
        "hike50": round(hike50 * 100.0, 2),
    }


def contract_check(month_price: float, pre_rate: float, post_rate: float, year: int, month: int, day: int) -> dict:
    """Compare the meeting-month futures average with the day-weighted pre/post rates."""
    days = calendar.monthrange(year, month)[1]
    implied = (day * pre_rate + (days - day) * post_rate) / days
    market = implied_rate(month_price)
    gap_bp = (implied - market) * 100.0
    return {"implied": round(implied, 4), "market": round(market, 4), "gapBp": round(gap_bp, 2), "mismatch": abs(gap_bp) > 3}


def post_meeting_rate(month_price: float, next_price: float | None, pre_rate: float, year: int, month: int, day: int, late_day: int):
    """Implied rate after the meeting.

    The meeting-month contract is the average funds rate. Days through the
    announcement stay at the pre-meeting rate; later days earn the new rate.
    A meeting on or after late_day leaves too few days, so the next month's
    contract is used instead.
    """
    if day >= late_day:
        if next_price is None:
            return None, "next-month"
        return implied_rate(next_price), "next-month"
    days = calendar.monthrange(year, month)[1]
    old_days = day
    new_days = days - day
    if new_days <= 0:
        if next_price is None:
            return None, "next-month"
        return implied_rate(next_price), "next-month"
    average = implied_rate(month_price)
    post = (average * days - old_days * pre_rate) / new_days
    return post, "day-weighted"


def parse_fomc(html: str) -> list[dict]:
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text)
    meetings = []
    for year_match in re.finditer(r"(20\d\d) FOMC Meetings", text):
        year = int(year_match.group(1))
        start = year_match.end()
        nxt = re.search(r"20\d\d FOMC Meetings", text[start:])
        chunk = text[start:start + nxt.start()] if nxt else text[start:start + 2500]
        for item in re.finditer(
            r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})-(\d{1,2})",
            chunk,
        ):
            month = datetime.strptime(item.group(1), "%B").month
            end_day = int(item.group(3))
            meetings.append({"year": year, "month": month, "day": end_day, "date": date(year, month, end_day).isoformat()})
    if len(meetings) < 4:
        raise RuntimeError("FOMC calendar parse found too few meetings")
    return meetings


def next_meeting(meetings: list[dict], session: date) -> dict | None:
    upcoming = [item for item in meetings if parse_day(item["date"]) >= session]
    return upcoming[0] if upcoming else None


def month_had_meeting(meetings: list[dict], year: int, month: int) -> bool:
    return any(item["year"] == year and item["month"] == month for item in meetings)


def vote_policy(cut, hike, two_year_bp, rules) -> int | None:
    bull = False
    bear = False
    seen = False
    if cut is not None or hike is not None:
        seen = True
        if cut is not None and cut >= rules["policyCutOdds"]:
            bull = True
        if hike is not None and hike >= rules["policyHikeOdds"]:
            bear = True
    if two_year_bp is not None:
        seen = True
        if two_year_bp <= -rules["twoYearBp"]:
            bull = True
        if two_year_bp >= rules["twoYearBp"]:
            bear = True
    if not seen:
        return None
    if bull and bear:
        return 0
    if bull:
        return 1
    if bear:
        return -1
    return 0


def vote_liquidity(change_pct, rules):
    if change_pct is None:
        return None
    if change_pct >= rules["liquidityPct"]:
        return 1
    if change_pct <= -rules["liquidityPct"]:
        return -1
    return 0


def vote_hy(change_bp, rules):
    if change_bp is None:
        return None
    if change_bp <= -rules["hyEaseBp"]:
        return 1
    if change_bp >= rules["hyWidenBp"]:
        return -1
    return 0


def vote_real(change_bp, rules):
    if change_bp is None:
        return None
    if change_bp <= -rules["realYieldBp"]:
        return 1
    if change_bp >= rules["realYieldBp"]:
        return -1
    return 0


def vote_dollar(change_pct, rules):
    if change_pct is None:
        return None
    if change_pct <= -rules["dollarPct"]:
        return 1
    if change_pct >= rules["dollarPct"]:
        return -1
    return 0


def vote_breadth(pct, rules):
    if pct is None:
        return None
    if pct >= rules["breadthHigh"]:
        return 1
    if pct <= rules["breadthLow"]:
        return -1
    return 0


def druckenmiller(votes: dict, rules: dict) -> dict:
    credit = votes.get("credit")
    present = [value for value in votes.values() if value is not None]
    if credit is None or len(present) < rules["druckenmillerMinVotes"]:
        missing = "credit" if credit is None else "votes"
        return {"lean": None, "missing": missing, "text": f"No read: {missing} missing", "total": None}
    total = sum(present)
    if total <= rules["druckenmillerBear"] or (credit == -1 and votes.get("breadth") == -1):
        lean = "DEFENSIVE"
        change = "Spreads narrowing and breadth back above 40%."
    elif total >= rules["druckenmillerBull"] and credit != -1:
        lean = "BULLISH"
        change = "Credit spreads widening 50bp in a month, or breadth below 40%."
    else:
        lean = "NEUTRAL"
        change = nearest_vote(votes)
    return {"lean": lean, "missing": None, "text": change, "total": total, "votes": votes}


def nearest_vote(votes: dict) -> str:
    order = ["policy", "liquidity", "credit", "real", "dollar", "breadth"]
    # Nearest vote to flipping: a zero vote is closest to a threshold.
    zeros = [name for name in order if votes.get(name) == 0]
    name = zeros[0] if zeros else next((item for item in order if votes.get(item) is not None), "policy")
    labels = {
        "policy": "Fed hike or cut odds at 60%, or the 2-year yield moving 25bp over 20 days",
        "liquidity": "Net liquidity moving 1% over 13 weeks",
        "credit": "High-yield spread down 25bp or more, or up 50bp or more, over 20 days",
        "real": "10-year real yield moving 25bp over 20 days",
        "dollar": "Dollar index moving 2% over 20 days",
        "breadth": "Nasdaq-100 breadth at 60% or 40%",
    }
    return labels[name] + "."


def tudor(inputs: dict, rules: dict, book_breaches: int | None, use_book: bool) -> dict:
    spx = inputs.get("spx")
    ndx = inputs.get("ndx")
    if not spx or not ndx or spx.get("last") is None or ndx.get("last") is None or spx.get("sma200") is None or ndx.get("sma200") is None:
        return {"lean": None, "text": "No read: index price or 200D missing", "borderline": False, "above": []}
    spx_below = spx["last"] < spx["sma200"]
    ndx_below = ndx["last"] < ndx["sma200"]
    ndx_slope = ndx.get("slope200")
    spx_slope = spx.get("slope200")
    defensive = (spx_below and ndx_below) or (ndx_below and ndx_slope is not None and ndx_slope < 0)
    bullish = (
        spx["last"] > spx["sma200"]
        and ndx["last"] > ndx["sma200"]
        and spx_slope is not None
        and ndx_slope is not None
        and spx_slope > 0
        and ndx_slope > 0
        and ndx.get("sma50") is not None
        and ndx["last"] > ndx["sma50"]
    )
    if defensive:
        lean = "DEFENSIVE"
        change = f"The Nasdaq-100 closing back above {ndx['sma200']:.2f}."
    elif bullish:
        lean = "BULLISH"
        change = f"A close below the 200-day at {ndx['sma200']:.2f}."
    else:
        lean = "NEUTRAL"
        change = "Both indices above rising 200-days, or both below."
    if use_book and book_breaches is not None and book_breaches >= rules["tudorBookBreaches"]:
        lean = {"BULLISH": "NEUTRAL", "NEUTRAL": "DEFENSIVE", "DEFENSIVE": "DEFENSIVE"}[lean]
    border = abs(spx["last"] / spx["sma200"] - 1) * 100 <= rules["tudorBorderPct"] or abs(ndx["last"] / ndx["sma200"] - 1) * 100 <= rules["tudorBorderPct"]
    return {"lean": lean, "text": change, "borderline": border, "missing": None}


def ackman(inputs: dict, rules: dict, use_book: bool) -> dict:
    hy = inputs.get("hy")
    prices = inputs.get("prices") or {}
    exits = inputs.get("exits") or {}
    names = inputs.get("names") or []
    have = [name for name in names if prices.get(name) is not None]
    if hy is None or len(have) < rules["ackmanMinPrices"]:
        missing = "high-yield spread" if hy is None else "holding prices"
        return {"lean": None, "text": f"No read: {missing} missing", "note": "Limited read: no valuation data yet"}
    below = [name for name in names if prices.get(name) is not None and exits.get(name) is not None and prices[name] < exits[name]]
    stress_flags = []
    stress_known = 0
    for key, flag in (
        ("hike", inputs.get("hike")),
        ("real", inputs.get("realUp")),
        ("breadth", inputs.get("breadthLow")),
        ("spx", inputs.get("spxBelow")),
    ):
        if flag is None:
            continue
        stress_known += 1
        if flag:
            stress_flags.append(key)
    defensive_a = use_book and len(below) >= rules["ackmanExitCount"]
    defensive_b = hy <= rules["ackmanCheapHy"] and stress_known >= rules["ackmanMinStressInputs"] and len(stress_flags) >= rules["ackmanStressCount"]
    if defensive_a:
        lean, text = "DEFENSIVE", "Recheck the thesis on " + ", ".join(below) + "."
        change = "Holdings back above their exits."
    elif defensive_b:
        lean, text = "DEFENSIVE", "Hold the businesses and price some protection."
        change = "Stress signals dropping below two."
    elif hy >= rules["ackmanWideHy"] and (not use_book or len(below) <= rules["ackmanBullMaxExits"]):
        lean, text = "BULLISH", "Dislocation: look to add quality at lower prices."
        change = "Spreads back below 5%, or a second holding below its exit."
    else:
        lean, text = "NEUTRAL", "Hold."
        change = "Spreads below 3.50% with two stress signals, or above 5%."
    return {"lean": lean, "text": text, "change": change, "note": "Limited read: no valuation data yet", "below": below, "stress": stress_flags}


def slower_upgrade(displayed, previous_raw, raw):
    """Hold a more bullish lean until two session closes in a row meet it.

    Downgrades are immediate. A missing previous raw lean is a no-read or no
    history, so this session shows its own raw lean. When both closes are above
    the displayed lean, the shown lean is the less bullish of those two closes.
    """
    if raw is None:
        return None, False
    if displayed is None or previous_raw is None:
        return raw, False
    if LEAN_RANK[raw] <= LEAN_RANK[displayed]:
        return raw, False
    if LEAN_RANK[previous_raw] > LEAN_RANK[displayed]:
        shown = previous_raw if LEAN_RANK[previous_raw] <= LEAN_RANK[raw] else raw
        return shown, False
    return displayed, True


def prior_history_row(rows: list, session: str):
    prior = None
    for row in rows:
        if row.get("session") and row["session"] < session:
            prior = row
    return prior


def apply_slow_upgrade(read: dict, prior: dict | None, key: str) -> dict:
    raw = read.get("lean")
    displayed = None if not prior else (prior.get("shown") or {}).get(key)
    previous_raw = None if not prior else (prior.get("raw") or {}).get(key)
    shown, pending = slower_upgrade(displayed, previous_raw, raw)
    updated = dict(read)
    updated["rawLean"] = raw
    updated["lean"] = shown
    updated["upgradePending"] = pending
    if pending:
        updated["pendingText"] = PENDING_UPGRADE
    return updated


def read_history(path: Path = HISTORY) -> list:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def upsert_history(row: dict, path: Path = HISTORY) -> None:
    rows = [item for item in read_history(path) if item.get("session") != row.get("session")]
    rows.append(row)
    rows.sort(key=lambda item: item.get("session") or "")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("".join(json.dumps(item, sort_keys=True) + "\n" for item in rows))
    tmp.replace(path)


def history_row(payload: dict) -> dict:
    regime = payload.get("regime") or {}
    fed = regime.get("fed") or {}
    committee = payload.get("committee") or {}
    druck = committee.get("druckenmiller") or {}
    tudor_read = committee.get("tudor") or {}
    ack = committee.get("ackman") or {}
    return {
        "session": payload.get("session"),
        "fed": {
            "meeting": fed.get("meeting"),
            "asOf": fed.get("asOf"),
            "preRate": fed.get("preRate"),
            "postRate": fed.get("postRate"),
            "cut": fed.get("cut"),
            "hold": fed.get("hold"),
            "hike": fed.get("hike"),
            "moveBp": fed.get("moveBp"),
        },
        "inputs": {
            "twoYear": (regime.get("twoYear") or {}).get("value"),
            "tenYear": (regime.get("tenYear") or {}).get("value"),
            "spreadBp": regime.get("spreadBp"),
            "real": (regime.get("real") or {}).get("value"),
            "dollar": (regime.get("dollar") or {}).get("value"),
            "liquidityMillions": (regime.get("liquidity") or {}).get("millions"),
            "hy": (regime.get("hy") or {}).get("value"),
            "breadthPct": regime.get("breadthPct"),
            "votes": regime.get("votes"),
            "score": regime.get("score"),
        },
        "raw": {
            "druckenmiller": druck.get("rawLean", druck.get("lean")),
            "tudor": tudor_read.get("rawLean", tudor_read.get("lean")),
            "ackman": ack.get("lean"),
        },
        "shown": {
            "druckenmiller": druck.get("lean"),
            "tudor": tudor_read.get("lean"),
            "ackman": ack.get("lean"),
        },
    }


def disagreement(leans: list) -> dict:
    known = [lean for lean in leans if lean]
    counts = {name: known.count(name) for name in ("BULLISH", "NEUTRAL", "DEFENSIVE")}
    text = f"{counts['BULLISH']} bullish, {counts['NEUTRAL']} neutral, {counts['DEFENSIVE']} defensive"
    split = "BULLISH" in known and "DEFENSIVE" in known
    if split:
        text += ". Split: no change to risk on this read alone."
    return {"text": text, "split": split, "counts": counts}


def colour_for_vote(vote):
    if vote == 1:
        return "green"
    if vote == -1:
        return "red"
    if vote == 0:
        return "amber"
    return None


def banner_colour(lean):
    return {"BULLISH": "green", "NEUTRAL": "amber", "DEFENSIVE": "red"}.get(lean, "grey")


def http_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/json"})
    with urllib.request.urlopen(req, timeout=40) as resp:
        return resp.read().decode("utf-8", "replace")


def yahoo_bars(opener, crumb, symbol, session_hint: date | None = None):
    bars = fetch_yahoo(opener, symbol, crumb)
    today = datetime.now(NY).date()
    closed = ny_session_closed(datetime.now(NY))
    # Drop a partial US cash bar. Futures and crypto keep their own last print;
    # the caller trims those to the US session when the series is a US close.
    return bars


def completed_us(bars, session_closed_today: bool):
    today = datetime.now(NY).date()
    return trim_partial_cash(bars, today, session_closed_today)


def completed_before(bars, session: date, crypto: bool = False):
    """Last finished session on or before the US close date.

    Crypto daily closes are UTC days. A UTC day is finished only after that
    day has ended. Other markets drop any bar dated after the US close, and
    drop the US-close bar itself when that session is still open.
    """
    kept = [(day, value) for day, value in bars if day <= session]
    if not kept:
        return []
    last_day = kept[-1][0]
    if crypto:
        if datetime.now(timezone.utc).date() <= last_day:
            kept = kept[:-1]
    elif last_day == datetime.now(NY).date() and not ny_session_closed(datetime.now(NY)):
        kept = kept[:-1]
    return kept


def read_previous() -> dict:
    if not OUTPUT.exists():
        return {}
    try:
        return json.loads(OUTPUT.read_text())
    except json.JSONDecodeError:
        return {}


def keep(previous: dict, key: str, fresh: dict | None, error: str | None) -> dict:
    if fresh is not None:
        fresh["stale"] = False
        fresh["error"] = None
        return fresh
    old = previous.get(key)
    if isinstance(old, dict) and old:
        kept = dict(old)
        kept["stale"] = True
        kept["error"] = error
        return kept
    return {"stale": True, "error": error, "missing": True}


def build_fed(opener, crumb, meetings, session, cfg, bars_cache, dff_bars) -> dict:
    meeting = next_meeting(meetings, session)
    if meeting is None:
        raise RuntimeError("no upcoming FOMC meeting")
    dff = last_on_or_before(dff_bars, session)
    if dff is None:
        raise RuntimeError("no FRED DFF for the pre-meeting rate")
    pre = dff[1]
    meet_symbol = futures_symbol(meeting["year"], meeting["month"])
    next_month = meeting["month"] + 1
    next_year = meeting["year"]
    if next_month == 13:
        next_month = 1
        next_year += 1
    next_symbol = futures_symbol(next_year, next_month)
    prices = {}
    dates = {}
    for symbol in (meet_symbol, next_symbol):
        if symbol not in bars_cache:
            bars_cache[symbol] = completed_before(fetch_yahoo(opener, symbol, crumb), session)
            time.sleep(0.05)
        point = last_on_or_before(bars_cache[symbol], session)
        if point is None:
            raise RuntimeError(f"no futures close for {symbol}")
        dates[symbol] = point[0].isoformat()
        prices[symbol] = point[1]
    post, method = post_meeting_rate(
        prices[meet_symbol],
        prices.get(next_symbol),
        pre,
        meeting["year"],
        meeting["month"],
        meeting["day"],
        cfg["fedFunds"]["lateMeetingDay"],
    )
    if post is None:
        raise RuntimeError("post-meeting rate unavailable")
    odds = meeting_odds(pre, post, cfg["fedFunds"]["stepBp"])
    check = contract_check(prices[meet_symbol], pre, post, meeting["year"], meeting["month"], meeting["day"])
    as_of = min([dff[0].isoformat(), *dates.values()])
    return {
        "meeting": meeting["date"],
        "method": method,
        "preRate": round(pre, 4),
        "preSource": "FRED DFF",
        "preAsOf": dff[0].isoformat(),
        "postRate": round(post, 4),
        "cut": odds["cut"],
        "hold": odds["hold"],
        "hike": odds["hike"],
        "cut25": odds["cut25"],
        "cut50": odds["cut50"],
        "hike25": odds["hike25"],
        "hike50": odds["hike50"],
        "moveBp": odds["moveBp"],
        "check": check,
        "contracts": {symbol: round(prices[symbol], 4) for symbol in prices},
        "asOf": as_of,
        "label": cfg["fedFunds"]["label"],
        "source": cfg["fomcCalendar"],
    }


def wednesday_on_or_before(bars, session: date):
    chosen = None
    for day, value in bars:
        if day <= session and day.weekday() == 2:
            chosen = (day, value)
    return chosen


def build_liquidity(opener, session, cfg) -> dict:
    spec = cfg["liquidity"]
    walcl = fetch_fred(opener, spec["walcl"])
    tga = fetch_fred(opener, spec["tga"])
    rrp = fetch_fred(opener, spec["rrp"])
    walcl_pt = wednesday_on_or_before(walcl, session)
    if walcl_pt is None:
        raise RuntimeError("no Wednesday WALCL")
    day = walcl_pt[0]
    tga_pt = dict(tga).get(day)
    rrp_pt = dict(rrp).get(day)
    if tga_pt is None or rrp_pt is None:
        raise RuntimeError(f"TGA or RRP missing on {day}")
    # WALCL and WDTGAL are millions. RRPONTSYD is billions.
    level = walcl_pt[1] - tga_pt - rrp_pt * 1000.0
    history = []
    tga_map = dict(tga)
    rrp_map = dict(rrp)
    for obs, value in walcl:
        if obs.weekday() != 2 or obs not in tga_map or obs not in rrp_map:
            continue
        history.append((obs, value - tga_map[obs] - rrp_map[obs] * 1000.0))
    change_1w = None
    change_4w = None
    change_13w = None
    if len(history) > 1 and history[-2][1]:
        change_1w = (history[-1][1] / history[-2][1] - 1.0) * 100.0
    if len(history) > cfg["liquidity"]["changeWeeks"]:
        base = history[-1 - cfg["liquidity"]["changeWeeks"]][1]
        change_4w = None if not base else (history[-1][1] / base - 1.0) * 100.0
    if len(history) > cfg["liquidity"]["voteWeeks"]:
        base = history[-1 - cfg["liquidity"]["voteWeeks"]][1]
        change_13w = None if not base else (history[-1][1] / base - 1.0) * 100.0
    return {
        "asOf": day.isoformat(),
        "millions": round(level, 1),
        "walcl": walcl_pt[1],
        "tga": tga_pt,
        "rrpBillions": rrp_pt,
        "change1wPct": None if change_1w is None else round(change_1w, 2),
        "change4wPct": None if change_4w is None else round(change_4w, 2),
        "change13wPct": None if change_13w is None else round(change_13w, 2),
        "units": "WALCL and WDTGAL millions, RRPONTSYD billions, net in millions",
    }


def series_point(bars, session, daily_limit, weekly=False):
    point = last_on_or_before(bars, session)
    if point is None:
        return None
    limit = daily_limit
    return {"asOf": point[0].isoformat(), "value": point[1], "stale": stale(point[0], session, limit)}


def load_ndx(cfg) -> dict:
    try:
        html = http_text(cfg["ndxSource"])
        start = html.find('id="constituents"')
        if start < 0:
            raise RuntimeError("constituents table missing")
        table = html[start:html.find("</table>", start)]
        tickers = []
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S)[1:]:
            cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
            if cells:
                tickers.append(re.sub("<[^>]+>", "", cells[0]).strip())
        if len(tickers) < 90:
            raise RuntimeError("too few Nasdaq-100 tickers")
        return {"tickers": tickers, "asOf": datetime.now(timezone.utc).date().isoformat(), "source": cfg["ndxSource"], "fallback": False}
    except Exception as exc:  # noqa: BLE001
        fallback = json.loads((ROOT / cfg["ndxFallback"]).read_text())
        fallback["fallback"] = True
        fallback["error"] = str(exc)
        return fallback


def trend_row(bars, session, kind, lookback):
    point = last_on_or_before(bars, session)
    if point is None:
        return None
    sma50 = sma_at(bars, session, 50)
    sma200 = sma_at(bars, session, 200)
    slope200 = slope(bars, session, 200, lookback)
    slope50 = slope(bars, session, 50, lookback)
    last = point[1]
    row = {
        "last": clean(last, 4),
        "asOf": point[0].isoformat(),
        "sma50": None if sma50 is None else clean(sma50, 4),
        "sma200": None if sma200 is None else clean(sma200, 4),
        "slope50": None if slope50 is None else clean(slope50, 4),
        "slope200": None if slope200 is None else clean(slope200, 4),
        "rising200": None if slope200 is None else slope200 > 0,
        "rising50": None if slope50 is None else slope50 > 0,
    }
    if kind == "yield":
        row["vs50bp"] = None if sma50 is None else round((last - sma50) * 100.0, 1)
        row["vs200bp"] = None if sma200 is None else round((last - sma200) * 100.0, 1)
    else:
        row["vs50pct"] = None if not sma50 else round((last / sma50 - 1.0) * 100.0, 2)
        row["vs200pct"] = None if not sma200 else round((last / sma200 - 1.0) * 100.0, 2)
    return row


def build_changes(current: dict, previous: dict | None, cfg: dict) -> dict:
    if not previous or not previous.get("session"):
        return {"session": current["session"], "prior": None, "items": ["No prior session snapshot."]}
    if previous.get("session") == current["session"]:
        return previous.get("changes") or {"session": current["session"], "prior": None, "items": ["No prior session snapshot."]}
    items = []
    prev_c = previous.get("committee") or {}
    cur_c = current.get("committee") or {}
    for key in ("druckenmiller", "tudor", "ackman"):
        before = (prev_c.get(key) or {}).get("lean")
        after = (cur_c.get(key) or {}).get("lean")
        if before != after:
            items.append(f"{key} lean {before or 'n/a'} → {after or 'n/a'}")
    if (previous.get("regime") or {}).get("colour") != (current.get("regime") or {}).get("colour"):
        items.append(f"banner {(previous.get('regime') or {}).get('colour')} → {(current.get('regime') or {}).get('colour')}")
    prev_trend = {row["id"]: row for row in (previous.get("trend") or {}).get("rows") or []}
    for row in (current.get("trend") or {}).get("rows") or []:
        old = prev_trend.get(row["id"])
        if not old or row.get("last") is None or old.get("last") is None:
            continue
        for window in ("sma50", "sma200"):
            if row.get(window) is None or old.get(window) is None:
                continue
            was = old["last"] > old[window]
            now = row["last"] > row[window]
            if was != now:
                items.append(f"{row['id']} crossed {window} {'above' if now else 'below'}")
        if row.get("kind") == "yield":
            move = abs(row["last"] - old["last"]) * 100.0
            if move >= cfg["display"]["largeMoveBp"]:
                items.append(f"{row['id']} moved {move:.0f} bp")
        elif old["last"]:
            move = abs(row["last"] / old["last"] - 1.0) * 100.0
            if move >= cfg["display"]["largeMovePct"]:
                items.append(f"{row['id']} moved {move:.1f}%")
    prev_book = {row["ticker"]: row for row in (previous.get("book") or {}).get("holdings") or []}
    for row in (current.get("book") or {}).get("holdings") or []:
        old = prev_book.get(row["ticker"])
        if not old:
            continue
        if row.get("state") == "BREACHED" and old.get("state") != "BREACHED":
            items.append(f"{row['ticker']} exit breached")
        if old.get("state") == "BREACHED" and row.get("state") != "BREACHED":
            items.append(f"{row['ticker']} exit recovered")
    prev_trig = {row["id"]: row for row in (previous.get("book") or {}).get("triggers") or []}
    for row in (current.get("book") or {}).get("triggers") or []:
        old = prev_trig.get(row["id"])
        if old and old.get("met") != row.get("met"):
            items.append(f"trigger {row['id']} {'met' if row.get('met') else 'lost'}")
    if not items:
        items.append("No colour flip, average cross, exit, trigger, or large move.")
    return {"session": current["session"], "prior": previous.get("session"), "items": items}


def snapshot_for_diff(payload: dict) -> dict:
    return {
        "session": payload.get("session"),
        "regime": {"colour": (payload.get("regime") or {}).get("colour")},
        "trend": {"rows": (payload.get("trend") or {}).get("rows") or []},
        "book": {
            "holdings": (payload.get("book") or {}).get("holdings") or [],
            "triggers": (payload.get("book") or {}).get("triggers") or [],
        },
        "committee": payload.get("committee") or {},
        "changes": payload.get("changes") or {},
    }


def spread_changes(two: list, ten: list, session: date) -> dict | None:
    ten_map = dict(ten)
    spreads = []
    for day, value in two:
        if day <= session and day in ten_map:
            spreads.append((day, (ten_map[day] - value) * 100.0))
    if len(spreads) < 2:
        return None
    def delta(sessions):
        if len(spreads) <= sessions:
            return None
        return round(spreads[-1][1] - spreads[-1 - sessions][1], 1)
    return {"d1Bp": delta(1), "w1Bp": delta(5), "change20dBp": delta(20)}


def build() -> dict:
    cfg = load_config()
    previous = read_previous()
    opener = make_opener()
    crumb: dict = {}
    now_ny = datetime.now(NY)
    closed = ny_session_closed(now_ny)
    spy = completed_us(fetch_yahoo(opener, "SPY", crumb), closed)
    session = spy[-1][0]
    errors = {}

    meetings = None
    try:
        meetings = parse_fomc(http_text(cfg["fomcCalendar"]))
    except Exception as exc:  # noqa: BLE001
        errors["fomc"] = str(exc)

    bars_cache = {"SPY": spy}
    fed = None
    dff = []
    try:
        dff = fetch_fred(opener, "DFF")
    except Exception as exc:  # noqa: BLE001
        errors["DFF"] = str(exc)
    if meetings and dff:
        try:
            fed = build_fed(opener, crumb, meetings, session, cfg, bars_cache, dff)
        except Exception as exc:  # noqa: BLE001
            errors["fed"] = str(exc)
    else:
        errors["fed"] = errors.get("fomc")

    treasury = {}
    try:
        treasury = fetch_treasury(opener, ["2 Yr", "10 Yr"])
    except Exception as exc:  # noqa: BLE001
        errors["treasury"] = str(exc)

    def fred_bars(series):
        try:
            return fetch_fred(opener, series)
        except Exception as exc:  # noqa: BLE001
            errors[series] = str(exc)
            return []

    two = treasury.get("2 Yr") or fred_bars("DGS2")
    ten = treasury.get("10 Yr") or fred_bars("DGS10")
    real = fred_bars("DFII10")
    hy = fred_bars("BAMLH0A0HYM2")
    try:
        dxy = completed_before(fetch_yahoo(opener, "DX-Y.NYB", crumb), session)
    except Exception as exc:  # noqa: BLE001
        errors["dxy"] = str(exc)
        dxy = []

    liquidity = None
    try:
        liquidity = build_liquidity(opener, session, cfg)
    except Exception as exc:  # noqa: BLE001
        errors["liquidity"] = str(exc)

    lookback = cfg["slopeSessions"]
    trend_rows = []
    trend_bars = {}
    for spec in cfg["trend"]:
        try:
            if spec["kind"] == "yield":
                bars = ten
            else:
                bars = fetch_yahoo(opener, spec["symbol"], crumb)
                if spec["id"] in {"SPX", "NDX", "SOX"}:
                    bars = completed_us(bars, closed)
                bars = completed_before(bars, session, crypto=spec["id"] in {"BTC", "ETH"})
                time.sleep(0.04)
            trend_bars[spec["id"]] = bars
            row = trend_row(bars, session, spec["kind"], lookback)
            if spec["id"] in {"BTC", "ETH"}:
                row = row or {}
                row["closeNote"] = "Daily close is the finished UTC day."
            if row is None:
                raise RuntimeError("no close")
            row.update({"id": spec["id"], "name": spec["name"], "kind": spec["kind"]})
            trend_rows.append(row)
        except Exception as exc:  # noqa: BLE001
            errors[spec["id"]] = str(exc)
            trend_rows.append({"id": spec["id"], "name": spec["name"], "kind": spec["kind"], "last": None, "asOf": None})

    ndx_list = load_ndx(cfg)
    above = 0
    eligible = 0
    short = 0
    failed = 0
    for ticker in ndx_list["tickers"]:
        symbol = ticker.replace(".", "-")
        try:
            bars = completed_us(fetch_yahoo(opener, symbol, crumb), closed)
            flag = sma_flag([(day, value) for day, value in bars if day <= session], 200)
            if flag is None:
                short += 1
                continue
            eligible += 1
            if flag["above"]:
                above += 1
        except Exception:  # noqa: BLE001
            failed += 1
        time.sleep(0.03)
    breadth_pct = None if not eligible else round(above / eligible * 100.0, 2)

    book_rows = []
    prices = {}
    price_dates = {}
    for holding in cfg["book"]["holdings"]:
        ticker = holding["ticker"]
        try:
            bars = completed_us(fetch_yahoo(opener, ticker, crumb), closed)
            point = last_on_or_before(bars, session)
            if point is None:
                raise RuntimeError("no close")
            prices[ticker] = point[1]
            price_dates[ticker] = point[0].isoformat()
            distance = (point[1] / holding["exit"] - 1.0) * 100.0
            if point[1] < holding["exit"]:
                state = "BREACHED"
            elif distance <= cfg["display"]["bookAmberPct"]:
                state = "NEAR EXIT"
            else:
                state = "OK"
            book_rows.append({
                "ticker": ticker,
                "weight": holding["weight"],
                "exit": holding["exit"],
                "last": clean(point[1], 2),
                "asOf": point[0].isoformat(),
                "distancePct": round(distance, 2),
                "state": state,
            })
        except Exception as exc:  # noqa: BLE001
            errors[ticker] = str(exc)
            book_rows.append({"ticker": ticker, "weight": holding["weight"], "exit": holding["exit"], "last": None, "asOf": None, "distancePct": None, "state": "n/a"})
        time.sleep(0.03)
    book_rows.sort(key=lambda row: (row["distancePct"] is None, row["distancePct"] if row["distancePct"] is not None else 0))

    trigger_rows = []
    for trigger in cfg["book"]["triggers"]:
        try:
            if trigger.get("ratio"):
                left, right = trigger["ratio"]
                vals = []
                for symbol in (left, right):
                    bars = completed_us(fetch_yahoo(opener, symbol, crumb), closed)
                    point = last_on_or_before(bars, session)
                    if point is None:
                        raise RuntimeError(symbol)
                    vals.append(point[1])
                    prices[symbol] = point[1]
                ratio = vals[0] / vals[1]
                trigger_rows.append({
                    "id": trigger["id"],
                    "label": trigger["label"],
                    "value": round(ratio, 4),
                    "level": trigger["level"],
                    "distancePct": round((ratio / trigger["level"] - 1.0) * 100.0, 2),
                    "met": ratio > trigger["level"],
                    "stop": trigger.get("stop"),
                    "stopHit": ratio < trigger["stop"] if trigger.get("stop") else None,
                })
            else:
                legs = []
                met = True
                for leg in trigger["legs"]:
                    bars = trend_bars.get("SOX") if leg["symbol"] == "^SOX" else completed_us(fetch_yahoo(opener, leg["symbol"], crumb), closed)
                    point = last_on_or_before(bars, session)
                    if point is None:
                        raise RuntimeError(leg["symbol"])
                    ok = point[1] > leg["level"]
                    met = met and ok
                    legs.append({"symbol": leg["symbol"].lstrip("^"), "last": clean(point[1], 2), "level": leg["level"], "met": ok, "distancePct": round((point[1] / leg["level"] - 1.0) * 100.0, 2)})
                trigger_rows.append({"id": trigger["id"], "label": trigger["label"], "legs": legs, "met": met})
        except Exception as exc:  # noqa: BLE001
            errors[trigger["id"]] = str(exc)
            trigger_rows.append({"id": trigger["id"], "label": trigger["label"], "met": None, "error": str(exc)})

    rules = cfg["rules"]
    two_pt = last_on_or_before(two, session)
    ten_pt = last_on_or_before(ten, session)
    real_pt = last_on_or_before(real, session)
    hy_pt = last_on_or_before(hy, session)
    dxy_pt = last_on_or_before(dxy, session) if dxy else None
    two_bp = None if change_over(two, session, lookback) is None else change_over(two, session, lookback) * 100.0
    hy_bp = None if change_over(hy, session, lookback) is None else change_over(hy, session, lookback) * 100.0
    real_bp = None if change_over(real, session, lookback) is None else change_over(real, session, lookback) * 100.0
    dxy_pct = pct_change(dxy, session, lookback) if dxy else None

    def usable(point, limit):
        if point is None or stale(point[0], session, limit):
            return None
        return point

    fed_ok = fed and not stale(parse_day(fed["asOf"]), session, cfg["staleDailyDays"])
    votes = {
        "policy": vote_policy(fed["cut"] if fed_ok else None, fed["hike"] if fed_ok else None, two_bp if usable(two_pt, cfg["staleDailyDays"]) else None, rules),
        "liquidity": vote_liquidity(None if not liquidity or stale(parse_day(liquidity["asOf"]), session, cfg["staleWeeklyDays"]) else liquidity.get("change13wPct"), rules),
        "credit": vote_hy(hy_bp if usable(hy_pt, cfg["staleDailyDays"]) else None, rules),
        "real": vote_real(real_bp if usable(real_pt, cfg["staleDailyDays"]) else None, rules),
        "dollar": vote_dollar(dxy_pct if dxy_pt and not stale(dxy_pt[0], session, cfg["staleDailyDays"]) else None, rules),
        "breadth": vote_breadth(breadth_pct, rules),
    }
    druck = druckenmiller(votes, rules)

    def trend_input(ident):
        row = next((item for item in trend_rows if item["id"] == ident), None)
        if not row or row.get("last") is None:
            return None
        return row

    breaches = sum(1 for row in book_rows if row.get("state") == "BREACHED")
    tudor_read = tudor({"spx": trend_input("SPX"), "ndx": trend_input("NDX")}, rules, breaches, True)
    longs = []
    for ident in ("SOX", "BTC", "ETH", "GOLD", "WTI"):
        row = trend_input(ident)
        if row and row.get("sma200") is not None and row.get("rising200"):
            if row["last"] > row["sma200"]:
                longs.append(ident)
    tudor_read["aboveRising200"] = longs

    ack = ackman({
        "hy": None if not usable(hy_pt, cfg["staleDailyDays"]) else hy_pt[1],
        "prices": prices,
        "exits": {item["ticker"]: item["exit"] for item in cfg["book"]["holdings"]},
        "names": cfg["ackmanHoldings"],
        "hike": None if not fed_ok else fed["hike"] >= rules["policyHikeOdds"],
        "realUp": None if real_bp is None or not usable(real_pt, cfg["staleDailyDays"]) else real_bp >= rules["realYieldBp"],
        "breadthLow": None if breadth_pct is None else breadth_pct <= rules["breadthLow"],
        "spxBelow": None if not trend_input("SPX") or trend_input("SPX").get("sma200") is None else trend_input("SPX")["last"] < trend_input("SPX")["sma200"],
    }, rules, True)

    prior_row = prior_history_row(read_history(), session.isoformat())
    druck = apply_slow_upgrade(druck, prior_row, "druckenmiller")
    tudor_read = apply_slow_upgrade(tudor_read, prior_row, "tudor")

    spread = None
    if two_pt and ten_pt:
        spread = round((ten_pt[1] - two_pt[1]) * 100.0, 1)

    def bp_change(bars, sessions):
        raw = change_over(bars, session, sessions)
        return None if raw is None else round(raw * 100.0, 1)

    def pct_sessions(bars, sessions):
        raw = pct_change(bars, session, sessions)
        return None if raw is None else round(raw, 2)

    regime = {
        "colour": banner_colour(druck.get("lean")),
        "lean": druck.get("lean"),
        "score": druck.get("total"),
        "fed": fed,
        "twoYear": None if not two_pt else {"value": two_pt[1], "asOf": two_pt[0].isoformat(), "d1Bp": bp_change(two, 1), "w1Bp": bp_change(two, 5), "change20dBp": None if two_bp is None else round(two_bp, 1), "vote": votes["policy"]},
        "tenYear": None if not ten_pt else {"value": ten_pt[1], "asOf": ten_pt[0].isoformat(), "d1Bp": bp_change(ten, 1), "w1Bp": bp_change(ten, 5), "change20dBp": bp_change(ten, lookback)},
        "spreadBp": spread,
        "spreadChanges": spread_changes(two, ten, session),
        "real": None if not real_pt else {"value": real_pt[1], "asOf": real_pt[0].isoformat(), "d1Bp": bp_change(real, 1), "w1Bp": bp_change(real, 5), "change20dBp": None if real_bp is None else round(real_bp, 1), "vote": votes["real"]},
        "dollar": None if not dxy_pt else {"value": clean(dxy_pt[1], 3), "asOf": dxy_pt[0].isoformat(), "d1Pct": pct_sessions(dxy, 1), "w1Pct": pct_sessions(dxy, 5), "change20dPct": None if dxy_pct is None else round(dxy_pct, 2), "vote": votes["dollar"]},
        "liquidity": liquidity,
        "hy": None if not hy_pt else {"value": hy_pt[1], "asOf": hy_pt[0].isoformat(), "d1Bp": bp_change(hy, 1), "w1Bp": bp_change(hy, 5), "change20dBp": None if hy_bp is None else round(hy_bp, 1), "vote": votes["credit"]},
        "breadthPct": breadth_pct,
        "breadthAsOf": session.isoformat(),
        "votes": votes,
    }

    committee = {
        "label": "Rules we wrote, based on each investor's published approach. These are not their views, and they are not involved.",
        "druckenmiller": druck,
        "tudor": tudor_read,
        "ackman": ack,
        "disagreement": disagreement([druck.get("lean"), tudor_read.get("lean"), ack.get("lean")]),
    }

    generated = datetime.now(timezone.utc).replace(microsecond=0)
    payload = {
        "session": session.isoformat(),
        "generatedAt": generated.isoformat().replace("+00:00", "Z"),
        "generatedAtSydney": generated.astimezone(SYDNEY).strftime("%d %b %Y %H:%M %Z").lstrip("0"),
        "slopeSessions": lookback,
        "regime": regime,
        "trend": {
            "rows": trend_rows,
            "breadth": {
                "above": above,
                "eligible": eligible,
                "short": short,
                "failed": failed,
                "pct": breadth_pct,
                "asOf": session.isoformat(),
                "listAsOf": ndx_list.get("asOf"),
                "source": ndx_list.get("source"),
                "fallback": ndx_list.get("fallback"),
            },
        },
        "book": {"note": cfg["book"]["note"], "amberPct": cfg["display"]["bookAmberPct"], "holdings": book_rows, "triggers": trigger_rows},
        "committee": committee,
        "errors": errors,
        "reserved": ["section3", "section4", "section5", "section6", "section8"],
    }

    # Keep last-good blocks when a source failed on this run.
    if previous:
        if fed is None and (previous.get("regime") or {}).get("fed"):
            payload["regime"]["fed"] = previous["regime"]["fed"]
            payload["regime"]["fed"]["stale"] = True
        if liquidity is None and (previous.get("regime") or {}).get("liquidity"):
            payload["regime"]["liquidity"] = previous["regime"]["liquidity"]
            payload["regime"]["liquidity"]["stale"] = True

    prior = previous.get("priorSnapshot")
    if previous.get("session") and previous.get("session") != payload["session"]:
        prior = snapshot_for_diff(previous)
    elif previous.get("session") == payload["session"]:
        prior = previous.get("priorSnapshot")
    payload["changes"] = build_changes(payload, prior, cfg)
    payload["priorSnapshot"] = prior
    return payload


def write_output(payload: dict) -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUTPUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n")
    tmp.replace(OUTPUT)


def self_test() -> None:
    cfg = load_config()
    rules = cfg["rules"]
    odds = meeting_odds(4.00, 3.75, 25)
    assert odds["cut"] == 100 and odds["hold"] == 0 and odds["hike"] == 0
    odds = meeting_odds(4.00, 4.00, 25)
    assert odds["hold"] == 100
    odds = meeting_odds(4.00, 4.125, 25)
    assert odds["hike"] == 50 and odds["hold"] == 50
    # December 2026 hike left DFF at 4.14. February futures imply about 4.345.
    odds = meeting_odds(4.14, 4.345, 25)
    assert odds["moveBp"] == 20.5
    assert odds["hike"] == 82 and odds["hold"] == 18 and odds["cut"] == 0
    assert odds["hike25"] == 82 and odds["hike50"] == 0
    wide = meeting_odds(4.00, 4.30, 25)
    assert wide["moveBp"] == 30
    assert wide["hike25"] == 80 and wide["hike50"] == 20 and wide["hold"] == 0
    check = contract_check(95.835, 4.14, 4.345, 2027, 1, 27)
    assert check["mismatch"] is False
    assert month_had_meeting([{"year": 2026, "month": 12, "day": 9}], 2026, 12)
    # January 2027 has 31 days. A meeting on the 14th is day-weighted.
    post, method = post_meeting_rate(95.90, 95.80, 4.00, 2027, 1, 14, 20)
    assert method == "day-weighted" and post is not None
    post, method = post_meeting_rate(95.90, 95.70, 4.00, 2027, 1, 27, 20)
    assert method == "next-month" and abs(post - 4.30) < 1e-9
    assert futures_symbol(2027, 1) == "ZQF27.CBT"
    assert futures_symbol(2027, 2) == "ZQG27.CBT"

    votes = {"policy": 1, "liquidity": 1, "credit": 1, "real": 0, "dollar": 0, "breadth": 1}
    assert druckenmiller(votes, rules)["lean"] == "BULLISH"
    votes = {"policy": 1, "liquidity": 1, "credit": 0, "real": 0, "dollar": 0, "breadth": 0}
    assert druckenmiller(votes, rules)["lean"] == "BULLISH"
    votes = {"policy": -1, "liquidity": -1, "credit": 0, "real": 0, "dollar": 0, "breadth": 0}
    assert druckenmiller(votes, rules)["lean"] == "DEFENSIVE"
    votes = {"policy": -1, "liquidity": -1, "credit": -1, "real": 0, "dollar": 0, "breadth": 0}
    assert druckenmiller(votes, rules)["lean"] == "DEFENSIVE"
    votes = {"policy": -1, "liquidity": 0, "credit": -1, "real": 0, "dollar": 0, "breadth": -1}
    assert druckenmiller(votes, rules)["lean"] == "DEFENSIVE"
    votes = {"policy": 1, "liquidity": 1, "credit": -1, "real": 1, "dollar": 0, "breadth": 0}
    assert druckenmiller(votes, rules)["lean"] == "NEUTRAL"
    votes = {"policy": 1, "liquidity": None, "credit": None, "real": 1, "dollar": 1, "breadth": 1}
    assert druckenmiller(votes, rules)["lean"] is None
    votes = {"policy": 1, "liquidity": 1, "credit": 1, "real": None, "dollar": None, "breadth": 1}
    assert druckenmiller(votes, rules)["lean"] == "BULLISH"

    up = {"last": 110, "sma200": 100, "sma50": 105, "slope200": 1}
    assert tudor({"spx": up, "ndx": up}, rules, 0, True)["lean"] == "BULLISH"
    down = {"last": 90, "sma200": 100, "sma50": 95, "slope200": -1}
    assert tudor({"spx": down, "ndx": down}, rules, 0, True)["lean"] == "DEFENSIVE"
    assert tudor({"spx": up, "ndx": up}, rules, 3, True)["lean"] == "NEUTRAL"
    assert tudor({"spx": {"last": 110}, "ndx": up}, rules, 0, True)["lean"] is None
    flat = {"last": 100.5, "sma200": 100, "sma50": 99, "slope200": 0.2}
    assert tudor({"spx": flat, "ndx": up}, rules, 0, True)["borderline"] is True

    base = {
        "hy": 5.2,
        "prices": {name: 10 for name in cfg["ackmanHoldings"]},
        "exits": {name: 9 for name in cfg["ackmanHoldings"]},
        "names": cfg["ackmanHoldings"],
        "hike": False,
        "realUp": False,
        "breadthLow": False,
        "spxBelow": False,
    }
    assert ackman(base, rules, True)["lean"] == "BULLISH"
    tight = dict(base, hy=2.8, hike=True, realUp=True)
    assert ackman(tight, rules, True)["lean"] == "DEFENSIVE"
    cheap = dict(base, hy=3.4, hike=True, realUp=True)
    assert ackman(cheap, rules, True)["lean"] == "DEFENSIVE"
    mid = dict(base, hy=3.6, hike=True, realUp=True)
    assert ackman(mid, rules, True)["lean"] == "NEUTRAL"
    assert ackman(mid, rules, True)["change"] == "Spreads below 3.50% with two stress signals, or above 5%."
    broken = dict(base, hy=4.0, prices={"MSFT": 8, "META": 8, "AAPL": 10, "ADP": 10, "GILD": 10})
    assert ackman(broken, rules, True)["lean"] == "DEFENSIVE"
    assert ackman(broken, rules, False)["lean"] == "NEUTRAL"
    assert ackman(dict(base, hy=None), rules, True)["lean"] is None
    split = disagreement(["BULLISH", "NEUTRAL", "DEFENSIVE"])
    assert split["split"] and "Split" in split["text"]

    prior = {
        "session": "2026-12-24",
        "committee": {"druckenmiller": {"lean": "NEUTRAL"}, "tudor": {"lean": "NEUTRAL"}, "ackman": {"lean": "NEUTRAL"}},
        "regime": {"colour": "amber"},
        "trend": {"rows": []},
        "book": {"holdings": [], "triggers": []},
    }
    current = {
        "session": "2026-12-28",
        "committee": {"druckenmiller": {"lean": "DEFENSIVE"}, "tudor": {"lean": "NEUTRAL"}, "ackman": {"lean": "NEUTRAL"}},
        "regime": {"colour": "red"},
        "trend": {"rows": []},
        "book": {"holdings": [], "triggers": []},
    }
    first_diff = build_changes(current, prior, cfg)
    assert first_diff["prior"] == "2026-12-24"
    assert any("druckenmiller" in item for item in first_diff["items"])
    rerun = build_changes(current, prior, cfg)
    assert rerun["items"] == first_diff["items"]
    first = build_changes({"session": "2026-12-28"}, None, cfg)
    assert first["items"] == ["No prior session snapshot."]
    kept = keep({"fed": {"asOf": "2026-12-24", "hike": 82}}, "fed", None, "source down")
    assert kept["asOf"] == "2026-12-24" and kept["stale"] is True
    finished = completed_before([(date(2026, 12, 28), 1.0), (date(2026, 12, 29), 2.0)], date(2026, 12, 28), crypto=True)
    assert finished[-1][0] == date(2026, 12, 28)

    assert slower_upgrade(None, None, "BULLISH") == ("BULLISH", False)
    assert slower_upgrade("DEFENSIVE", "DEFENSIVE", "BULLISH") == ("DEFENSIVE", True)
    assert slower_upgrade("DEFENSIVE", "BULLISH", "BULLISH") == ("BULLISH", False)
    assert slower_upgrade("DEFENSIVE", "BULLISH", "NEUTRAL") == ("NEUTRAL", False)
    assert slower_upgrade("DEFENSIVE", "NEUTRAL", "BULLISH") == ("NEUTRAL", False)
    assert slower_upgrade("NEUTRAL", "NEUTRAL", "BULLISH") == ("NEUTRAL", True)
    assert slower_upgrade("NEUTRAL", "BULLISH", "BULLISH") == ("BULLISH", False)
    assert slower_upgrade("BULLISH", "BULLISH", "DEFENSIVE") == ("DEFENSIVE", False)
    assert slower_upgrade("DEFENSIVE", None, "BULLISH") == ("BULLISH", False)
    assert slower_upgrade("NEUTRAL", "BULLISH", None) == (None, False)

    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "morning_history.jsonl"
        upsert_history({"session": "2026-12-24", "raw": {"druckenmiller": "DEFENSIVE"}, "shown": {"druckenmiller": "DEFENSIVE"}}, path)
        upsert_history({"session": "2026-12-28", "raw": {"druckenmiller": "BULLISH"}, "shown": {"druckenmiller": "DEFENSIVE"}}, path)
        upsert_history({"session": "2026-12-28", "raw": {"druckenmiller": "BULLISH"}, "shown": {"druckenmiller": "DEFENSIVE"}, "rerun": True}, path)
        rows = read_history(path)
        assert [row["session"] for row in rows] == ["2026-12-24", "2026-12-28"]
        assert rows[-1]["rerun"] is True
        prior = prior_history_row(rows, "2026-12-28")
        assert prior["session"] == "2026-12-24"
        shown, pending = slower_upgrade(prior["shown"]["druckenmiller"], prior["raw"]["druckenmiller"], "BULLISH")
        assert shown == "DEFENSIVE" and pending is True
    print("morning self-test ok")


def fred_long(opener, series: str, start: str = "1990-01-01") -> list:
    import csv
    import io
    from fetch_markets import http_bytes

    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={start}"
    text = http_bytes(opener, url, timeout=40, attempts=2).decode("utf-8-sig")
    bars = []
    for row in csv.DictReader(io.StringIO(text)):
        raw = (row.get(series) or "").strip()
        if raw in ("", "."):
            continue
        bars.append((parse_day(row["observation_date"]), float(raw)))
    return bars


def empty_counts():
    return {name: {"BULLISH": 0, "NEUTRAL": 0, "DEFENSIVE": 0, "NONE": 0, "flips": 0} for name in ("druckenmiller", "tudor", "ackman")}


def add_lean(counts, prev, name, lean):
    key = lean or "NONE"
    counts[name][key] += 1
    if prev[name] is not None and prev[name] != key:
        counts[name]["flips"] += 1
    prev[name] = key


def year_return(bars, year: int):
    in_year = [(day, value) for day, value in bars if day.year == year]
    prior = [(day, value) for day, value in bars if day.year < year]
    if not in_year or not prior or not prior[-1][1]:
        return None
    return round((in_year[-1][1] / prior[-1][1] - 1.0) * 100.0, 2)


def series_span(bars):
    if not bars:
        return None
    return {"start": bars[0][0].isoformat(), "end": bars[-1][0].isoformat(), "n": len(bars)}


def backtest() -> None:
    """Lean counts for the proposed rules. Uses only observations dated on or before each session.

    Book exits are today's levels, so Tudor Jones and Ackman run without the book tests.
    Nasdaq-100 membership is today's list. Fed odds use futures closes available that day.
    Druckenmiller and Tudor Jones use the slower-upgrade rule. Ackman does not.
    """
    cfg = load_config()
    rules = cfg["rules"]
    old_rules = dict(rules)
    old_rules["druckenmillerBull"] = 3
    old_rules["druckenmillerBear"] = -3
    old_rules["ackmanCheapHy"] = 3.0
    opener = make_opener()
    crumb: dict = {}
    meetings = parse_fomc(http_text(cfg["fomcCalendar"]))
    lookback = 16000
    spx = fetch_yahoo(opener, "^GSPC", crumb, lookback)
    ndx = fetch_yahoo(opener, "^NDX", crumb, lookback)
    dxy = fetch_yahoo(opener, "DX-Y.NYB", crumb, lookback)
    dff = fred_long(opener, "DFF")
    two = fred_long(opener, "DGS2")
    hy = fred_long(opener, "BAMLH0A0HYM2")
    real = fred_long(opener, "DFII10")
    walcl = fred_long(opener, "WALCL")
    tga = fred_long(opener, "WDTGAL")
    rrp = fred_long(opener, "RRPONTSYD")
    ndx_list = json.loads((ROOT / cfg["ndxFallback"]).read_text())["tickers"]
    member_bars = {}
    for ticker in ndx_list:
        try:
            member_bars[ticker] = fetch_yahoo(opener, ticker.replace(".", "-"), crumb, lookback)
        except Exception as exc:  # noqa: BLE001
            print(f"backtest skip {ticker}: {exc}", file=sys.stderr)
        time.sleep(0.03)
    futures = {}

    def fut(symbol):
        if symbol not in futures:
            try:
                futures[symbol] = fetch_yahoo(opener, symbol, crumb, lookback)
            except Exception:
                futures[symbol] = []
        return futures[symbol]

    tga_map, rrp_map = dict(tga), dict(rrp)

    def session_inputs(session):
        look = cfg["slopeSessions"]
        two_bp = None if change_over(two, session, look) is None else change_over(two, session, look) * 100
        hy_bp = None if change_over(hy, session, look) is None else change_over(hy, session, look) * 100
        real_bp = None if change_over(real, session, look) is None else change_over(real, session, look) * 100
        dxy_pct = pct_change(dxy, session, look)
        hy_pt = last_on_or_before(hy, session)
        hist = []
        for day, value in walcl:
            if day <= session and day.weekday() == 2 and day in tga_map and day in rrp_map:
                hist.append(value - tga_map[day] - rrp_map[day] * 1000)
        liq = None
        if len(hist) > 13 and hist[-14]:
            liq = (hist[-1] / hist[-14] - 1) * 100
        above = eligible = 0
        for bars in member_bars.values():
            flag = sma_flag([(day, value) for day, value in bars if day <= session], 200)
            if flag is None:
                continue
            eligible += 1
            above += int(flag["above"])
        breadth = None if not eligible else above / eligible * 100
        fed_cut = fed_hike = None
        meeting = next_meeting(meetings, session)
        dff_pt = last_on_or_before(dff, session)
        if meeting and dff_pt:
            meet_pt = last_on_or_before(fut(futures_symbol(meeting["year"], meeting["month"])), session)
            nxt_m = meeting["month"] + 1
            nxt_y = meeting["year"] + (1 if nxt_m == 13 else 0)
            nxt_m = 1 if nxt_m == 13 else nxt_m
            nxt_pt = last_on_or_before(fut(futures_symbol(nxt_y, nxt_m)), session)
            if meet_pt:
                pre = dff_pt[1]
                post, _method = post_meeting_rate(meet_pt[1], None if not nxt_pt else nxt_pt[1], pre, meeting["year"], meeting["month"], meeting["day"], cfg["fedFunds"]["lateMeetingDay"])
                if post is not None:
                    odds = meeting_odds(pre, post, cfg["fedFunds"]["stepBp"])
                    fed_cut, fed_hike = odds["cut"], odds["hike"]
        spx_row = trend_row(spx, session, "price", look)
        ndx_row = trend_row(ndx, session, "price", look)
        return {
            "two_bp": two_bp,
            "hy_bp": hy_bp,
            "real_bp": real_bp,
            "dxy_pct": dxy_pct,
            "hy_pt": hy_pt,
            "liq": liq,
            "breadth": breadth,
            "fed_cut": fed_cut,
            "fed_hike": fed_hike,
            "spx_row": spx_row,
            "ndx_row": ndx_row,
        }

    def raw_leans(inputs, use_rules):
        votes = {
            "policy": vote_policy(inputs["fed_cut"], inputs["fed_hike"], inputs["two_bp"], use_rules),
            "liquidity": vote_liquidity(inputs["liq"], use_rules),
            "credit": vote_hy(inputs["hy_bp"], use_rules),
            "real": vote_real(inputs["real_bp"], use_rules),
            "dollar": vote_dollar(inputs["dxy_pct"], use_rules),
            "breadth": vote_breadth(inputs["breadth"], use_rules),
        }
        druck_read = druckenmiller(votes, use_rules)
        tud = tudor({"spx": inputs["spx_row"], "ndx": inputs["ndx_row"]}, use_rules, None, False)["lean"]
        ack = ackman({
            "hy": None if not inputs["hy_pt"] else inputs["hy_pt"][1],
            "prices": {name: 1 for name in cfg["ackmanHoldings"]},
            "exits": {name: 0 for name in cfg["ackmanHoldings"]},
            "names": cfg["ackmanHoldings"],
            "hike": None if inputs["fed_hike"] is None else inputs["fed_hike"] >= use_rules["policyHikeOdds"],
            "realUp": None if inputs["real_bp"] is None else inputs["real_bp"] >= use_rules["realYieldBp"],
            "breadthLow": None if inputs["breadth"] is None else inputs["breadth"] <= use_rules["breadthLow"],
            "spxBelow": None if not inputs["spx_row"] or inputs["spx_row"].get("sma200") is None else inputs["spx_row"]["last"] < inputs["spx_row"]["sma200"],
        }, use_rules, False)["lean"]
        return votes, druck_read, tud, ack

    window = [day for day, _ in spx if day >= date(2025, 12, 29) and day <= spx[-1][0]]
    old_counts = empty_counts()
    new_counts = empty_counts()
    old_prev = {name: None for name in old_counts}
    new_prev = {name: None for name in new_counts}
    shown = {"druckenmiller": None, "tudor": None}
    prev_raw = {"druckenmiller": None, "tudor": None}
    vote_counts = {name: {"1": 0, "0": 0, "-1": 0, "missing": 0} for name in ("policy", "liquidity", "credit", "real", "dollar", "breadth")}
    score_counts: dict[str, int] = {}
    hy_values = []
    stress_counts = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0}
    fed_missing = 0
    for session in window:
        inputs = session_inputs(session)
        if inputs["fed_cut"] is None:
            fed_missing += 1
        votes, druck_read, tud, ack = raw_leans(inputs, rules)
        _old_votes, old_druck, old_tud, old_ack = raw_leans(inputs, old_rules)
        for name, vote in votes.items():
            vote_counts[name]["missing" if vote is None else str(vote)] += 1
        if druck_read.get("total") is not None:
            score_counts[str(druck_read["total"])] = score_counts.get(str(druck_read["total"]), 0) + 1
        if inputs["hy_pt"]:
            hy_values.append(inputs["hy_pt"][1])
        stress_n = sum(1 for flag in (
            None if inputs["fed_hike"] is None else inputs["fed_hike"] >= rules["policyHikeOdds"],
            None if inputs["real_bp"] is None else inputs["real_bp"] >= rules["realYieldBp"],
            None if inputs["breadth"] is None else inputs["breadth"] <= rules["breadthLow"],
            None if not inputs["spx_row"] or inputs["spx_row"].get("sma200") is None else inputs["spx_row"]["last"] < inputs["spx_row"]["sma200"],
        ) if flag)
        stress_counts[stress_n] = stress_counts.get(stress_n, 0) + 1
        shown_druck, _pending = slower_upgrade(shown["druckenmiller"], prev_raw["druckenmiller"], druck_read["lean"])
        shown_tud, _pending = slower_upgrade(shown["tudor"], prev_raw["tudor"], tud)
        shown["druckenmiller"] = shown_druck
        shown["tudor"] = shown_tud
        prev_raw["druckenmiller"] = druck_read["lean"]
        prev_raw["tudor"] = tud
        for name, lean in (("druckenmiller", old_druck["lean"]), ("tudor", old_tud), ("ackman", old_ack)):
            add_lean(old_counts, old_prev, name, lean)
        for name, lean in (("druckenmiller", shown_druck), ("tudor", shown_tud), ("ackman", ack)):
            add_lean(new_counts, new_prev, name, lean)

    # Earlier years, once, with the same proposed rules. Hysteresis carries across years.
    hy_start = hy[0][0] if hy else None
    earlier_end = date(2025, 12, 28)
    earlier_sessions = [day for day, _ in spx if hy_start and day >= hy_start and day <= earlier_end]
    # Credit needs a 20-session change, so the first usable Druckenmiller day is later than the first HY print.
    year_counts = {}
    year_prev = {}
    carry = {name: None for name in ("druckenmiller", "tudor", "ackman")}
    shown = {"druckenmiller": None, "tudor": None}
    prev_raw = {"druckenmiller": None, "tudor": None}
    earlier_fed_missing = 0
    for session in earlier_sessions:
        inputs = session_inputs(session)
        if inputs["fed_cut"] is None:
            earlier_fed_missing += 1
        _votes, druck_read, tud, ack = raw_leans(inputs, rules)
        shown_druck, _pending = slower_upgrade(shown["druckenmiller"], prev_raw["druckenmiller"], druck_read["lean"])
        shown_tud, _pending = slower_upgrade(shown["tudor"], prev_raw["tudor"], tud)
        shown["druckenmiller"] = shown_druck
        shown["tudor"] = shown_tud
        prev_raw["druckenmiller"] = druck_read["lean"]
        prev_raw["tudor"] = tud
        year = str(session.year)
        if year not in year_counts:
            year_counts[year] = empty_counts()
            year_prev[year] = dict(carry)
        for name, lean in (("druckenmiller", shown_druck), ("tudor", shown_tud), ("ackman", ack)):
            add_lean(year_counts[year], year_prev[year], name, lean)
        carry = dict(year_prev[year])

    # Tudor Jones on its own, as far back as both index 200-day reads exist.
    tudor_years = {}
    tudor_prev = {}
    tudor_carry = None
    tudor_shown = None
    tudor_prev_raw = None
    tudor_sessions = 0
    for day, _ in spx:
        if day > earlier_end:
            break
        spx_row = trend_row(spx, day, "price", cfg["slopeSessions"])
        ndx_row = trend_row(ndx, day, "price", cfg["slopeSessions"])
        raw = tudor({"spx": spx_row, "ndx": ndx_row}, rules, None, False)["lean"]
        if raw is None and tudor_sessions == 0:
            continue
        shown_tud, _pending = slower_upgrade(tudor_shown, tudor_prev_raw, raw)
        tudor_shown = shown_tud
        tudor_prev_raw = raw
        tudor_sessions += 1
        year = str(day.year)
        if year not in tudor_years:
            tudor_years[year] = {"BULLISH": 0, "NEUTRAL": 0, "DEFENSIVE": 0, "NONE": 0, "flips": 0, "sessions": 0}
            tudor_prev[year] = tudor_carry
        key = shown_tud or "NONE"
        tudor_years[year][key] += 1
        tudor_years[year]["sessions"] += 1
        if tudor_prev[year] is not None and tudor_prev[year] != key:
            tudor_years[year]["flips"] += 1
        tudor_prev[year] = key
        tudor_carry = key

    def marked(block):
        flags = []
        for name in ("druckenmiller", "tudor"):
            row = block[name]
            days = row["BULLISH"] + row["NEUTRAL"] + row["DEFENSIVE"] + row["NONE"]
            if days and row["DEFENSIVE"] > days / 2:
                flags.append(f"{name} defensive on more than half the days")
            if row["flips"] > 25:
                flags.append(f"{name} flipped more than 25 times")
        return flags

    years = {}
    for year, block in year_counts.items():
        years[year] = {
            "counts": block,
            "spxReturnPct": year_return(spx, int(year)),
            "flags": marked(block),
        }
    tudor_report = {}
    for year, row in tudor_years.items():
        days = row["sessions"]
        flags = []
        if days and row["DEFENSIVE"] > days / 2:
            flags.append("tudor defensive on more than half the days")
        if row["flips"] > 25:
            flags.append("tudor flipped more than 25 times")
        tudor_report[year] = {"counts": row, "spxReturnPct": year_return(spx, int(year)), "flags": flags}

    hy_values.sort()
    mid = hy_values[len(hy_values) // 2] if hy_values else None
    print(json.dumps({
        "window": {
            "sessions": len(window),
            "start": None if not window else window[0].isoformat(),
            "end": None if not window else window[-1].isoformat(),
            "fedMissing": fed_missing,
            "oldRules": old_counts,
            "newRules": new_counts,
            "votes": vote_counts,
            "scores": score_counts,
            "hy": None if not hy_values else {"min": hy_values[0], "median": mid, "max": hy_values[-1]},
            "stressDays": stress_counts,
        },
        "series": {
            "spx": series_span(spx),
            "ndx": series_span(ndx),
            "dxy": series_span(dxy),
            "hy": series_span(hy),
            "two": series_span(two),
            "real": series_span(real),
            "dff": series_span(dff),
            "walcl": series_span(walcl),
        },
        "earlier": {
            "sessions": len(earlier_sessions),
            "fedMissing": earlier_fed_missing,
            "years": years,
        },
        "tudorFurther": tudor_report,
    }, indent=2))


def main() -> None:
    if "--self-test" in sys.argv:
        self_test()
        return
    if "--backtest" in sys.argv:
        backtest()
        return
    try:
        payload = build()
    except Exception as exc:  # noqa: BLE001
        print(f"morning failed, left the last file: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    write_output(payload)
    upsert_history(history_row(payload))
    print(f"wrote {OUTPUT.relative_to(ROOT)} session={payload['session']} colour={payload['regime']['colour']}")


if __name__ == "__main__":
    main()
