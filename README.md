# Markets

EOD desk for US equities, sectors, global indices, rates, FX, commodities, and crypto, plus DRAM, NCLD, and SOXX holdings and US sector ETF creations. Prior-session closes, not a live feed. Static site on GitHub Pages. No API keys, no server, no paid data.

Tabs are hash links: Morning (`#morning`, the default), Main (`#main`), DRAM (`#dram`), NCLD (`#ncld`), SOXX (`#soxx`), ETF Flows (`#flows`). The page reads `site/data/markets.json` on load. Holdings and flows load the first time that tab opens. A scheduled workflow rewrites the data files after the US cash close and commits them. The ticker list lives in [`universe.json`](universe.json). The sector flow basket lives in [`flows_basket.json`](flows_basket.json).

Published site: <https://kalapratik.github.io/markets-dashboard/>

## One-time setup

Do these two clicks or the workflows cannot publish or commit.

1. **Pages.** Repo **Settings → Pages → Build and deployment → Source: GitHub Actions**. Save. The deploy workflow publishes the `site/` directory. After the first successful run the site is at <https://kalapratik.github.io/markets-dashboard/>. If the first run fails because Pages was still off, use **Actions → Deploy GitHub Pages → Run workflow** once the source is set.

2. **Actions write.** Repo **Settings → Actions → General → Workflow permissions → Read and write permissions**. Save. The refresh job commits `site/data/markets.json`, `site/data/dram.json`, `site/data/ncld.json`, `site/data/soxx.json`, `site/data/flows.json`, `site/data/morning.json`, and `site/data/morning_history.jsonl` as `github-actions[bot]`. The workflow file already requests `contents: write`; this setting is what lets that request through. Leave the default branch unprotected, or allow that bot to push to `main`. A protected `main` with no bypass will reject the data commit.

Actions themselves are on by default. The snapshot already in the repo is enough for the first deploy. You do not have to wait for the cron.

To refresh immediately: **Actions → Refresh market data → Run workflow** (branch `main`).

## Schedule

`Refresh market data` runs weekdays at 22:30 UTC (5:30pm ET in winter, 6:30pm ET in summer), plus any manual run. It fetches, commits when a data file changed, then deploys that commit to Pages. A push from the workflow token does not start the `push` trigger on `Deploy GitHub Pages`, so the refresh workflow calls the deploy itself. A normal push to `main` still starts `Deploy GitHub Pages` on its own.

Each file is independent. The markets fetch still refuses to replace `site/data/markets.json` when fewer than 60% of names price. DRAM, NCLD, and SOXX each leave their last JSON in place when that holdings file cannot be read. Flows leaves `site/data/flows.json` in place when the basket cannot be read. One of those failing does not stop the others. Names that failed on a successful markets run show in the page footer.

## Add a ticker

Edit [`universe.json`](universe.json). Each group has an `instruments` list. Order in the file is the row order. `column` is `1` (left) or `2` (right).

US-listed price, ETF, future, FX pair, or crypto print on Yahoo:

```json
{ "id": "XBI", "name": "Biotech", "symbol": "XBI" }
```

`id` is what the desk shows. `symbol` is the Yahoo ticker (`^VIX`, `EURUSD=X`, `GC=F`, `BTC-USD`, `DX-Y.NYB`). Optional `decimals` (default 2). Optional `coingecko` id (`bitcoin`, `ethereum`, `solana`, `hyperliquid`) is used only if Yahoo fails for that row. HYPE is Yahoo `HYPE32196-USD`.

Global indices use the same Yahoo chart endpoint (`^KS11`, `^N225`, `^HSI`, `000001.SS`, `^TWII`, `^NSEI`, `^AXJO`, `^STOXX50E`, `^GDAXI`, `^FTSE`, `^FCHI`). The group `session` is `global`, so a finished Asian session is not dropped as a partial US print. The as-of anchor is still SPY, and a bar after that session is ignored. A row whose own print date differs from the US session is marked on the row. Index rows are price levels. EEM and ACWX are ETF total-return proxies for MSCI EM and MSCI ACWI ex-US; those index series are not on the keyless Yahoo chart. TOPIX (`^TOPX`, `^TPX`, `^TOPIX`) returns 404. CSI 300 (`000300.SS`) returns a quote and no daily history, so the China cash index on the desk is the Shanghai Composite.

A Treasury yield (changes print in basis points, not percent):

```json
{ "id": "US2Y", "name": "US 2Y", "kind": "yield", "source": "treasury", "field": "2 Yr", "fred": "DGS2", "session": "yield" }
```

`field` is the column header on the Treasury daily par curve (`2 Yr`, `10 Yr`, `30 Yr`, …). `fred` is the fallback series. Put `"session": "yield"` on yields that sit in a group whose other rows are cash equities, so an open cash session does not treat them as a partial stock print.

USD/CNH is the one pair Yahoo does not publish as a daily history (the chart is a single live quote). It is set to `source: "currency-api"` (keyless daily USD file, weekday prints). If that file is down, `fallbackSymbol` `CNH=F` is the CME offshore RMB future. Any other Yahoo name can take a `fallbackSymbol` the same way.

Commit to `main` (or run the refresh workflow). The next fetch picks the new name up. Locally:

```bash
python3 scripts/refresh.py
python3 -m http.server -d site 8000
```

`refresh.py` runs the fetchers. One of them can be run alone: `scripts/fetch_markets.py`, `scripts/fetch_dram.py`, `scripts/fetch_dram.py --fund ncld`, `scripts/fetch_soxx.py`, `scripts/fetch_flows.py`. Open `http://127.0.0.1:8000`. The fetch scripts are stdlib only. ETF flow responses cache for 18 hours under `scripts/.cache/etfiq` (gitignored). `fetch_flows.py --no-cache` ignores that cache.

## Morning

The Morning tab is the default view. It reads `site/data/morning.json`, written by `scripts/fetch_morning.py`. Each session also appends one row to `site/data/morning_history.jsonl` with that session's Fed odds and inputs. A same-session rerun replaces that row. The banner colour is the Druckenmiller framework lean. On this branch the Druckenmiller and Ackman cut-offs, and the slower upgrades for Druckenmiller and Tudor Jones, are proposed and not yet approved. Fed odds are our estimate from fed funds futures, not CME FedWatch. FOMC dates come from the Federal Reserve calendar named in [`morning_config.json`](morning_config.json). Net liquidity is WALCL minus WDTGAL minus RRPONTSYD, using the Wednesday observation. WALCL and WDTGAL are millions; RRP is billions. Nasdaq-100 breadth uses the Wikipedia constituent table, with the dated fallback in [`ndx100.json`](ndx100.json). A failed source keeps its last good block and date. Committee lines are rules we wrote, not the investors' views. The book levels live in `morning_config.json`.

## DRAM

The DRAM tab is the Roundhill Memory ETF (Cboe BZX). The NCLD tab is the Roundhill Neocloud ETF (NASDAQ). Both read the same Roundhill daily Filepoint holdings CSV and keep one account. Total-return swaps are restated as the underlying stock (CUSIP and SEDOL overrides for Micron, Samsung, SK hynix, CXMT, CoreWeave, and Nebius, otherwise the listing ticker in the swap line). A name held both directly and through a swap is one row, weights added, with a small SWP mark. T-bills are omitted. Listed equities are priced on Yahoo. Korea, Taiwan, Japan, Hong Kong, Shanghai, and Shenzhen map to `.KS`, `.TW`, `.T`, `.HK`, `.SS`, and `.SZ`. A Korean code Yahoo does not list on `.KS` is retried as `.KQ`. Returns are in the local listing currency. Money-market, FX, and cash lines stay unpriced under the equities. An unmapped swap is kept on the page and printed in the fetch log. The holdings as-of date is the session whose US close matches the file's prices, and the page keeps showing that date if a later file cannot be read. Each of DRAM, NCLD, and SOXX shows breadth above the 50-day and 200-day simple moving averages of the daily closes. The strip reports both the equal-weighted share of eligible names and the share weighted by ETF equity weight. A name with fewer than 50 or 200 sessions is left out of that average's denominator. Weight breadth divides by the eligible equity weight only. The SMA column marks each equity above or below, and a dash when the history is short. Each breadth line ends with a regime label. BULLISH means both the equal-weighted and weight-weighted shares are at least 60%. BEARISH means both shares are below 50% and at least one is below 40%. Everything else is NEUTRAL, including a split where one share is above 50% and the other is not. A line with no eligible names shows a dash instead of a label.

## SOXX

The SOXX tab is the iShares Semiconductor ETF (NASDAQ). The nightly job reads the issuer CSV at `https://www.ishares.com/us/products/239705/x/latest-holdings.csv`. That URL returns the holdings file to a plain GET. The older iShares `.ajax?fileType=csv` links return an HTML page, so they are not used. If the issuer file cannot be read, the job falls back to the ETFIQ holdings book at `https://etfiq.com/data/books/soxx.json`. Every equity is listed by weight and priced on Yahoo. The same 50-day and 200-day breadth strip and SMA flags used on DRAM and NCLD sit on this tab. Money-market, futures, collateral, and cash lines stay unpriced under the equities. T-bills are omitted if they appear. Cash-collateral tickers such as `GS` and `JPM` are classified from the asset class, so they are not priced as those stocks.

## ETF flows

The ETF Flows tab sums creations and redemptions for the sector basket in [`flows_basket.json`](flows_basket.json). ETFIQ publishes the keyless files at `https://etfiq.com/data/flows/funds/{ticker}.json`. Flow is the change in shares outstanding times the prior session NAV. A print dated D was struck on D-1. A print that covers more than one session is not labeled 1D. Vanguard, Fidelity, and Schwab sector funds in this basket are monthly N-PORT only; those months stay on the ETF row (marked N) and stay out of the daily sector sum. A window that omits a basket member is marked †. The rotation map puts each sector on a ring. Links split net outflows across net inflows pro-rata. They are not observed transfers. The cumulative chart shows every sector at the hovered session. The licence requires attribution and a link: <https://etfiq.com/license/>.

## What the columns are

Aligned to the anchor session (`SPY`). Anything dated after that session is ignored, so a next-day futures or crypto bar does not sit next to the prior equity close. If you run the script while US cash is still open (before 16:15 America/New_York, weekdays), today's partial US bar is dropped and the as-of date stays on the prior session. On the early-close sessions of 27 Nov 2026 and 24 Dec 2026, that cutoff is 13:15.

Yahoo sometimes publishes the latest daily bar with a null close after the session has finished, while `meta.regularMarketPrice` already holds that session's price. The fetch fills that null bar from the meta price only when `regularMarketTime` falls on the bar's session date in the exchange timezone and the regular session has ended. An intraday price is not stored as a close. When Yahoo later publishes the bar, that close is used. A name whose meta timestamp is still on an earlier session stays on that earlier close.

| Column | Prices | Yields |
| --- | --- | --- |
| LAST | Adjusted close | Par yield, percent |
| 1D | 1 session | change, bp |
| 1W | 5 sessions | change, bp |
| 1M | 21 sessions | change, bp |
| YTD | vs last print of the prior calendar year | change, bp |
| 52W | where the last close sits in the trailing 365-day close range | same |
| 3M | last 63 closes | same |

The strip is computed in the browser from that file: tape (SPY, QQQ, IWM, VIX, DXY, BTC, 2Y, 10Y), 2s10s in bp, RSP minus SPY on the day (breadth), and the three largest and three smallest 1D price moves. VIX is tagged `LOW` under 14, `ELEVATED` at 20, `STRESS` at 30. A yield or future whose own print date is behind the equity session is marked on the row.

ETF returns use Yahoo adjusted closes. Futures are the front-month Yahoo series (`GC=F`, `SI=F`, `CL=F`, `BZ=F`, `NG=F`, `HG=F`) and can gap on the roll. FX and crypto are the latest daily bar on the as-of date, not an official fix. Treasury is the par curve and can update after the equity close; FRED is only the fallback and is often a day behind.

## Sources

- Yahoo Finance chart, no key: `query1.finance.yahoo.com/v8/finance/chart`
- US Treasury daily par yield curve CSV, no key
- currency-api daily USD file, no key, for USD/CNH spot only (Yahoo has no history on that pair)
- FRED graph CSV (`DGS2`, `DGS10`, `DGS30`), no key, fallback only
- CoinGecko market chart, no key, crypto fallback only
- CME `CNH=F` via Yahoo, only if the USD/CNH spot file fails
- Roundhill daily Filepoint holdings CSV, for the DRAM and NCLD accounts
- iShares SOXX holdings CSV, no key: `https://www.ishares.com/us/products/239705/x/latest-holdings.csv`
- ETFIQ SOXX holdings book, fallback only: `https://etfiq.com/data/books/soxx.json`
- ETFIQ computed fund flows, no key, with attribution: [ETFIQ](https://etfiq.com/flows/)

Stooq was checked and rejected: it returns a bot wall instead of a CSV.

Type is JetBrains Mono, SIL Open Font License, in `site/fonts/`.
