# 아파트 모멘텀 관측소 — Apartment District Momentum Ledger

A GitHub Pages dashboard that scores Korean apartment districts on price
momentum, using the same idea as IBD's stock Relative Strength (RS) Rating
but built from MOLIT's public actual-transaction-price data. Same pattern as
a stock-RS dashboard: Python pulls public data on a schedule via GitHub
Actions, writes a JSON file, and a static page on GitHub Pages renders it.

**Live demo state:** the dashboard ships with synthetic sample data so it
renders immediately. It gets replaced with real data the first time the
Action runs successfully with your API key.

## What it actually measures

For each tracked district, every month:
1. Take the median price-per-pyeong (평당가) across that month's real
   MOLIT-reported sale transactions (median, not mean, so one outlier
   penthouse sale doesn't distort the number).
2. Smooth with a trailing 3-month rolling median.
3. Score = `0.4×(now / 3mo ago) + 0.2×(now / 6mo ago) + 0.2×(now / 9mo ago) + 0.2×(now / 12mo ago)`
   — this is IBD's own quarterly weighting scheme, applied to price instead
   of a stock quote. It rewards districts that are *still* accelerating, not
   ones that popped a year ago and have since gone flat.
4. Percentile-rank that score across all tracked districts, 1-99, same as
   the familiar IBD RS number.

Districts with less than ~13 months of usable history are shown with their
raw data but excluded from ranking (`insufficient_data: true`) rather than
given a misleading score.

This is a personal analytical tool, not investment advice, and the RS
rating is a self-defined metric, not an official statistic.

## One-time setup

1. **Get a MOLIT API key** (free): register at
   [data.go.kr](https://www.data.go.kr/data/15126469/openapi.do) and click
   "활용신청" (apply to use) on "국토교통부_아파트 매매 실거래자료". It's
   auto-approved, usually within minutes to an hour.
   - **Gotcha:** data.go.kr gives you the key already percent-encoded. If you
     copy the "Encoding" version and it contains `%`, the code in
     `fetch_transactions.py` will automatically decode it once before use —
     but if you hit auth errors, try pasting the "Decoding" version instead.

1b. **Also activate the jeonse dataset (separate step!)** if you want the
   Jeonse % column populated: click "활용신청" on
   [국토교통부_아파트 전월세 실거래가 자료](https://www.data.go.kr/data/15126474/openapi.do)
   too. This is a genuinely separate application from the sale dataset above
   — approving one does NOT automatically approve the other, even though
   they use the same account and (usually) the same key once both are
   active. Skip this and the pipeline still runs fine; `jeonse_ratio_pct`
   just stays `null` for everything until you do it.
   - Once approved, sanity-check it before trusting the full pipeline, same
     idea as `quick_check.py`:
     ```bash
     export MOLIT_API_KEY="your_key_here"
     python scripts/quick_check_jeonse.py
     ```

2. **Push this folder to a new GitHub repo.**

3. **Add the key as a repo secret:** Settings → Secrets and variables →
   Actions → New repository secret → name it `MOLIT_API_KEY`.

4. **Enable GitHub Pages:** Settings → Pages → Source: "GitHub Actions".

5. **Run the workflow once manually:** Actions tab → "Update apartment
   momentum data" → Run workflow. Check the logs — if `resultCode` errors
   show up, your key hasn't finished activating yet (can take up to an hour
   after applying).

6. After that it runs weekly on its own (Monday 21:00 UTC / Tuesday 06:00
   KST — apartment data doesn't move intraday and MOLIT itself lags by up to
   30 days, so weekly is plenty).

## Local development

```bash
pip install -r requirements.txt
python -m pytest tests/          # offline tests, no network/API key needed

export MOLIT_API_KEY="your_key_here"
python scripts/build_data.py     # first run backfills up to MAX_CALLS_PER_RUN months
open docs/index.html             # or just open the file in a browser
```

## District detail charts

Click any row (ranked or still-gathering) to open a price chart for that
district: individual sales as dots, the monthly median as a line, and a
volume histogram underneath — built with
[lightweight-charts](https://github.com/tradingview/lightweight-charts),
TradingView's own open-source charting library, loaded from a CDN. A
dropdown lets you filter down to one specific apartment complex.

This reads from `docs/data/districts/{code}.json`, which `build_data.py` now
writes alongside `momentum.json` -- one small file per district with every
cached raw transaction, fetched lazily only when you open that district (so
the main page stays fast).

**Honest caveat:** this sandbox has no network access to the CDN that serves
the chart library, so the actual chart *rendering* couldn't be visually
verified before shipping this. What *was* verified: the data pipeline (per-
district files write correctly), the time-handling and monthly-grouping math
that feeds the chart (unit-tested in isolation), and the full click/expand/
collapse/filter DOM wiring including the fallback path if the chart library
fails to load (renders a plain table instead of a blank panel). If the chart
itself looks visually wrong once you're actually looking at it in a real
browser, check the browser console first -- most likely culprit would be a
version mismatch in the lightweight-charts API, in which case the fallback
table will already be covering for you while you fix it.

## If most districts show as "still gathering data"

Earlier versions of `build_data.py` fetched one district's full history before
moving to the next, so a limited `MAX_CALLS_PER_RUN` left the back half of
`tracked` at zero data for multiple runs. That's fixed now -- the fetch queue
is breadth-first (spreads each run's budget across every tracked district,
most recent months first), so all districts progress together.

If you want to finish the full backfill in one sitting rather than waiting for
several weekly runs, data.go.kr's daily quota for this dataset is typically
generous enough to cover it in one call:

```bash
MAX_CALLS_PER_RUN=900 python scripts/build_data.py
```

(888 calls covers the default 37 districts × 24 months. If you hit `resultCode
22` -- quota exceeded -- partway through, just re-run it the next day; already
-cached months are skipped automatically.)

## Tuning

Everything lives in `config/districts.json`:
- `tracked`: which districts to pull. Add/remove freely.
- `gyeonggi_incheon`: only two codes here (성남시 분당구, 하남시) are verified
  against real data; double check any others against
  [code.go.kr](https://www.code.go.kr/stdcode/regCodeL.do) before trusting
  them — 법정동코드 (legal-dong codes) occasionally get reorganized when
  administrative boundaries change.
- `lookback_months`: how far back the momentum window reaches (default 24,
  minimum useful value is 13).

Environment variables (set in the workflow file or your shell):
- `MAX_CALLS_PER_RUN` (default 300): caps API calls per run so you don't
  blow through data.go.kr's daily quota. A full backfill across the default
  ~37 districts × 24 months is 888 calls; at 300/run that's 3 runs to
  finish, after which weekly runs only need `RECENT_MONTHS` × district-count
  calls (~111 by default).
- `RECENT_MONTHS` (default 3): how many of the most recent months get
  re-fetched every run, since transactions for the current/prior month keep
  trickling in as they're legally reported (up to a 30-day window).
- `MAX_JEONSE_CALLS_PER_RUN` (default 300): same idea as `MAX_CALLS_PER_RUN`
  but for the jeonse/wolse pipeline. Independent budget since it's a
  separate data.go.kr application (and likely a separate quota).
- `FETCH_JEONSE` (default `true`): set to `false` to skip the rental pipeline
  entirely for a run (e.g. to conserve quota) without touching the sale
  pipeline at all.

## Jeonse ratio (전세가율)

For each district/month, `compute_jeonse.py` divides the median jeonse
deposit-per-pyeong by the median sale price-per-pyeong for that same
month, giving a percentage shown as **Jeonse %** in the ledger. Rows at
80%+ get a dotted-underline flag — not a verdict, just a "look closer"
signal, since a high ratio can mean either the area is undervalued
relative to rental demand, or that gap-investment (갭투자) activity is
heavier there, which carries real deposit risk to tenants if owners are
over-leveraged.

Only pure jeonse contracts count toward the ratio (`monthly_rent_krw == 0`
in the cached data) — wolse (전세+월세 mixed) is deliberately excluded,
since comparing it to a lump-sum jeonse figure would need a deposit/rent
conversion rate this project doesn't attempt. Wolse transactions are still
cached and available in `data/cache_jeonse/` and the per-district detail
files if you want to build that conversion yourself later.

In the click-to-expand chart, the jeonse median renders as a dashed second
line alongside the solid sale-price line — the vertical gap between the two
*is* the "gap" in gap investment, made visible rather than left as an
abstract percentage.

## Known limitations, honestly

- **The Gyeonggi/Incheon district codes beyond the two verified ones are
  unverified.** I built this without live network access to MOLIT's API, so
  I confirmed Seoul's 25 gu codes and two Gyeonggi codes against real
  sources, but the rest are standard/widely-cited codes I couldn't check
  live. `tests/test_parser.py` validates the *parsing* logic against a
  hand-built sample response, not the live schema — run
  `python scripts/build_data.py` once and check the logs for warnings before
  trusting the numbers.
- **The jeonse/wolse field names (RENT_FIELD_ALIASES in
  fetch_transactions.py) are similarly unverified against a live response.**
  Run `scripts/quick_check_jeonse.py` before trusting `jeonse_ratio_pct` —
  see the setup step above.
- **Median price-per-pyeong mixes apartment sizes and ages** within a
  district. Two districts can have the same median while one is all-new
  59㎡ units and the other is old 114㎡ units. If you want unit-level
  precision, filter `data/cache/*.json` by `area_m2` before it hits
  `compute_momentum.py` — the cache stores every raw transaction.
- **Small districts are noisier.** A district with 5 transactions/month will
  swing more than one with 50. `avg_monthly_txns` is shown in the ledger
  precisely so you can eyeball that before trusting a big RS swing. The same
  applies to `jeonse_txn_count` inside each `jeonse_series` entry, just not
  surfaced in the ledger itself.
- Momentum tells you where prices are *moving*, not whether a price is
  *fair* or whether you can *afford* it — pair this with an affordability
  check against your own LTV/DSR limits before acting on it.
