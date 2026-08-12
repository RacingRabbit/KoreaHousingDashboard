"""
Orchestrates the whole pipeline:
  1. figure out which (district, year_month) pairs need fetching -- for BOTH
     sale and jeonse/wolse data, independently
  2. fetch up to their respective per-run call budgets, caching each as JSON
     so a finalized month is never re-fetched
  3. feed sale data into compute_momentum, jeonse data into compute_jeonse
  4. write docs/data/momentum.json (summary) and docs/data/districts/*.json
     (per-district raw transactions, both sale and jeonse) for the dashboard

Why two independent pipelines instead of one combined fetch: the sale
endpoint (RTMSDataSvcAptTrade) and the rent endpoint (RTMSDataSvcAptRent) are
two SEPARATE data.go.kr dataset applications -- you activate them separately
(see README) and they very likely carry separate daily call quotas, so there
is no reason to make one wait on the other's budget. If you haven't activated
the rent dataset yet, the sale pipeline still runs fine on its own; jeonse
figures just stay null until you do.

Why incremental caching, not just "fetch everything every run":
data.go.kr free-tier keys carry a daily call quota (varies by dataset, often
around 1,000/day). A full backfill is (districts x lookback_months) calls per
data type -- with the default config that's 37 x 24 = 888, which is fine as a
ONE-TIME backfill but you don't want to redo it every week. So:
  - months older than RECENT_MONTHS are treated as final and fetched once,
    then left alone forever (deals can be reported late, but MOLIT requires
    reporting within 30 days, so anything >2 months old is settled)
  - the most recent RECENT_MONTHS are re-fetched every run, since transactions
    for the current and prior month keep trickling in
  - if a backfill run doesn't finish inside the budget, whatever is left over
    just gets picked up on the NEXT run automatically -- and the fetch queue
    is breadth-first across districts (see _build_fetch_queue) so a limited
    budget spreads evenly instead of finishing a few districts and leaving
    the rest untouched
"""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).parent))
from fetch_transactions import (  # noqa: E402
    fetch_month,
    fetch_rent_month,
    MolitApiError,
)
from compute_momentum import build_output  # noqa: E402
from compute_jeonse import compute_jeonse_ratio  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

ROOT = Path(__file__).parent.parent
CONFIG_PATH = ROOT / "config" / "districts.json"
CACHE_DIR = ROOT / "data" / "cache"
CACHE_DIR_JEONSE = ROOT / "data" / "cache_jeonse"
OUTPUT_PATH = ROOT / "docs" / "data" / "momentum.json"
DETAIL_DIR = ROOT / "docs" / "data" / "districts"

RECENT_MONTHS = int(os.environ.get("RECENT_MONTHS", 3))
MAX_CALLS_PER_RUN = int(os.environ.get("MAX_CALLS_PER_RUN", 300))
MAX_JEONSE_CALLS_PER_RUN = int(os.environ.get("MAX_JEONSE_CALLS_PER_RUN", 300))
FETCH_JEONSE = os.environ.get("FETCH_JEONSE", "true").lower() != "false"


def _last_n_year_months(n: int, from_date: datetime | None = None) -> list[str]:
    from_date = from_date or datetime.utcnow()
    out = []
    y, m = from_date.year, from_date.month
    for _ in range(n):
        out.append(f"{y}{m:02d}")
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    return out


def _cache_path(cache_dir: Path, district_code: str, year_month: str) -> Path:
    return cache_dir / district_code / f"{year_month}.json"


def _load_cache(cache_dir: Path, district_code: str, year_month: str) -> list[dict] | None:
    p = _cache_path(cache_dir, district_code, year_month)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _save_cache(cache_dir: Path, district_code: str, year_month: str, rows: list[dict]) -> None:
    p = _cache_path(cache_dir, district_code, year_month)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rows, ensure_ascii=False, indent=None), encoding="utf-8")


def _txn_to_dict(t) -> dict:
    return {
        "apt_name": t.apt_name, "dong": t.dong, "area_m2": t.area_m2,
        "price_krw": t.price_krw, "floor": t.floor, "build_year": t.build_year,
        "deal_date": t.deal_date, "region_code": t.region_code,
    }


def _rental_to_dict(r) -> dict:
    return {
        "apt_name": r.apt_name, "dong": r.dong, "area_m2": r.area_m2,
        "deposit_krw": r.deposit_krw, "monthly_rent_krw": r.monthly_rent_krw,
        "floor": r.floor, "build_year": r.build_year,
        "deal_date": r.deal_date, "region_code": r.region_code,
    }


def _build_fetch_queue(
    valid_tracked: list[tuple[str, str]],
    all_months: list[str],
    recent_months: set[str],
    cache_dir: Path,
) -> list[tuple[str, str, str]]:
    """Breadth-first across districts, most-recent-month first. See module
    docstring for why this ordering matters (it's what fixed the "some
    districts stay empty for weeks" issue from an earlier version)."""
    queue: list[tuple[str, str, str]] = []

    for ym in sorted(recent_months, reverse=True):
        for name, code in valid_tracked:
            queue.append((name, code, ym))

    older_months = [ym for ym in all_months if ym not in recent_months]
    for ym in older_months:
        for name, code in valid_tracked:
            if _load_cache(cache_dir, code, ym) is None:
                queue.append((name, code, ym))

    return queue


def _run_fetch_loop(
    queue: list[tuple[str, str, str]],
    fetch_fn: Callable,
    to_dict_fn: Callable,
    cache_dir: Path,
    service_key: str,
    max_calls: int,
    label: str,
) -> None:
    logger.info(
        "[%s] %d (district, month) pairs need fetching this run (budget=%d)",
        label, len(queue), max_calls,
    )
    calls_made = 0
    for name, code, ym in queue:
        if calls_made >= max_calls:
            logger.info(
                "[%s] Hit budget=%d, stopping early -- remaining pairs "
                "will be picked up on the next run", label, max_calls,
            )
            break
        try:
            rows = fetch_fn(service_key, code, ym)
            _save_cache(cache_dir, code, ym, [to_dict_fn(r) for r in rows])
            logger.info("[%s] Fetched %-14s %s: %d records", label, name, ym, len(rows))
        except MolitApiError as exc:
            logger.error("[%s] API error for %s %s: %s", label, name, ym, exc)
        except Exception as exc:  # noqa: BLE001
            logger.error("[%s] Unexpected error for %s %s: %s", label, name, ym, exc)
        calls_made += 1


def _assemble_by_district(
    valid_tracked: list[tuple[str, str]], all_months: list[str], cache_dir: Path
) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for name, code in valid_tracked:
        combined: list[dict] = []
        for ym in all_months:
            cached = _load_cache(cache_dir, code, ym)
            if cached:
                combined.extend(cached)
        out[name] = combined
    return out


def main() -> None:
    service_key = os.environ.get("MOLIT_API_KEY")
    if not service_key:
        logger.error(
            "MOLIT_API_KEY is not set. Get a key at "
            "https://www.data.go.kr/data/15126469/openapi.do and export it "
            "(or add it as a GitHub Actions secret -- see README)."
        )
        sys.exit(1)

    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    all_codes: dict[str, str] = {**config["seoul_gu"], **config["gyeonggi_incheon"]}
    all_codes.pop("_verify_before_relying_on_these", None)
    tracked = config["tracked"]
    lookback = config.get("lookback_months", 24)

    valid_tracked: list[tuple[str, str]] = []
    for name in tracked:
        code = all_codes.get(name)
        if not code:
            logger.warning("No district code configured for %r, skipping", name)
            continue
        valid_tracked.append((name, code))

    all_months = _last_n_year_months(lookback)
    recent_months = set(all_months[:RECENT_MONTHS])

    # --- sale pipeline (unchanged from before) ---
    sale_queue = _build_fetch_queue(valid_tracked, all_months, recent_months, CACHE_DIR)
    _run_fetch_loop(sale_queue, fetch_month, _txn_to_dict, CACHE_DIR, service_key, MAX_CALLS_PER_RUN, "sale")

    # --- jeonse/wolse pipeline (new) ---
    if FETCH_JEONSE:
        rent_queue = _build_fetch_queue(valid_tracked, all_months, recent_months, CACHE_DIR_JEONSE)
        _run_fetch_loop(
            rent_queue, fetch_rent_month, _rental_to_dict, CACHE_DIR_JEONSE,
            service_key, MAX_JEONSE_CALLS_PER_RUN, "jeonse",
        )
    else:
        logger.info("FETCH_JEONSE=false, skipping the rental pipeline this run")

    # assemble everything cached (not just what was fetched THIS run)
    all_sale_by_district = _assemble_by_district(valid_tracked, all_months, CACHE_DIR)
    all_rent_by_district = _assemble_by_district(valid_tracked, all_months, CACHE_DIR_JEONSE)

    total_rent_cached = sum(len(v) for v in all_rent_by_district.values())
    if FETCH_JEONSE and total_rent_cached == 0:
        logger.warning(
            "No jeonse/wolse data cached for ANY district yet. If you just set "
            "this up, this is expected until the rent dataset activates on "
            "data.go.kr (separate activation from the sale dataset -- see "
            "README) or the first rent fetch run completes."
        )

    output = build_output(all_sale_by_district, all_codes)

    # attach jeonse ratio to each district's entry
    for name, district_out in output["districts"].items():
        jeonse_info = compute_jeonse_ratio(district_out["series"], all_rent_by_district.get(name, []))
        district_out.update(jeonse_info)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Wrote %s", OUTPUT_PATH)

    # per-district detail files -- both sale and jeonse raw transactions, for
    # the dashboard's click-to-expand chart. Lazily fetched per-district by
    # the page, so this doesn't bloat the main momentum.json payload.
    DETAIL_DIR.mkdir(parents=True, exist_ok=True)
    written = 0
    for name, code in valid_tracked:
        sale_txns = all_sale_by_district.get(name, [])
        rent_txns = all_rent_by_district.get(name, [])
        if not sale_txns and not rent_txns:
            continue
        detail = {
            "district_name": name,
            "district_code": code,
            "generated_at": output["generated_at"],
            "transactions": sorted(
                (
                    {
                        "apt_name": t["apt_name"], "dong": t["dong"], "area_m2": t["area_m2"],
                        "price_krw": t["price_krw"],
                        "price_per_pyeong": round(t["price_krw"] / (t["area_m2"] / 3.3058)),
                        "floor": t["floor"], "build_year": t["build_year"], "deal_date": t["deal_date"],
                    }
                    for t in sale_txns
                ),
                key=lambda r: r["deal_date"],
            ),
            "jeonse_transactions": sorted(
                (
                    {
                        "apt_name": r["apt_name"], "dong": r["dong"], "area_m2": r["area_m2"],
                        "deposit_krw": r["deposit_krw"], "monthly_rent_krw": r["monthly_rent_krw"],
                        "deposit_per_pyeong": round(r["deposit_krw"] / (r["area_m2"] / 3.3058)),
                        "is_jeonse": r["monthly_rent_krw"] == 0,
                        "floor": r["floor"], "build_year": r["build_year"], "deal_date": r["deal_date"],
                    }
                    for r in rent_txns
                ),
                key=lambda r: r["deal_date"],
            ),
        }
        (DETAIL_DIR / f"{code}.json").write_text(json.dumps(detail, ensure_ascii=False), encoding="utf-8")
        written += 1
    logger.info("Wrote %d per-district detail files to %s", written, DETAIL_DIR)


if __name__ == "__main__":
    main()
