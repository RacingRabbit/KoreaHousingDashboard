"""
Jeonse ratio (전세가율) = jeonse deposit / sale price for comparable units,
expressed as a percentage. Historically a useful signal for two different
things at once:
  - a high ratio in a normally-priced area can mean the area is undervalued
    relative to rental demand (jeonse buyers effectively "vote" on fair value
    with real cash, no leverage)
  - a high ratio is also the precondition for "gap investment" (갭투자) --
    buying with a small cash gap because jeonse deposits nearly cover the
    purchase price -- which carries real risk to the TENANT if the owner is
    over-leveraged (this is the mechanism behind 전세사기 deposit-fraud cases)

Methodology, deliberately mirroring compute_momentum.py's approach so the
two are easy to reason about together:
  1. Build a monthly median deposit-per-pyeong series from JEONSE-only
     transactions (monthly_rent_krw == 0 -- wolse is excluded because mixing
     it in would need a deposit/rent conversion rate this project doesn't
     attempt; see RentalTransaction.is_jeonse).
  2. For every month present in BOTH the sale series and the jeonse series,
     compute ratio_pct = jeonse_median / sale_median * 100.
  3. Report the latest available ratio plus the full monthly series, so the
     dashboard can show both a single current number and a trend line.

Districts with sale data but no (or too little) jeonse data simply get
jeonse_ratio_pct = None -- this is common early on, since the rental pipeline
backfills independently and on its own schedule from the sale pipeline.
"""
from __future__ import annotations

import statistics
from typing import Any


def _jeonse_monthly_series(rentals: list[dict]) -> dict[str, dict]:
    """rentals: list of dicts with deal_date, area_m2, deposit_krw,
    monthly_rent_krw. Returns {year_month: {median_deposit_pyeong, txn_count}}
    using only pure-jeonse (monthly_rent_krw == 0) records."""
    by_month: dict[str, list[float]] = {}
    for r in rentals:
        if r.get("monthly_rent_krw", 0) != 0:
            continue  # skip wolse, see module docstring
        ym = r["deal_date"][:7].replace("-", "")
        pyeong = r["area_m2"] / 3.3058
        by_month.setdefault(ym, []).append(r["deposit_krw"] / pyeong)

    return {
        ym: {"median_deposit_pyeong": round(statistics.median(v)), "txn_count": len(v)}
        for ym, v in by_month.items()
    }


def compute_jeonse_ratio(sale_series: list[dict], rentals: list[dict]) -> dict[str, Any]:
    """sale_series: the district's `series` list already computed by
    compute_momentum.py (each item has year_month, median_price_pyeong).
    rentals: raw cached rental transaction dicts for the same district.

    Returns {latest_ratio_pct, latest_year_month, series: [...]}."""
    jeonse_monthly = _jeonse_monthly_series(rentals)
    sale_by_month = {s["year_month"]: s["median_price_pyeong"] for s in sale_series}

    common_months = sorted(set(jeonse_monthly) & set(sale_by_month))
    out_series = []
    for ym in common_months:
        sale_price = sale_by_month[ym]
        jeonse_price = jeonse_monthly[ym]["median_deposit_pyeong"]
        if not sale_price:
            continue
        ratio = round(jeonse_price / sale_price * 100, 1)
        out_series.append({
            "year_month": ym,
            "jeonse_price_pyeong": jeonse_price,
            "sale_price_pyeong": sale_price,
            "ratio_pct": ratio,
            "jeonse_txn_count": jeonse_monthly[ym]["txn_count"],
        })

    latest = out_series[-1] if out_series else None
    return {
        "jeonse_ratio_pct": latest["ratio_pct"] if latest else None,
        "jeonse_ratio_as_of": latest["year_month"] if latest else None,
        "jeonse_series": out_series,
    }
