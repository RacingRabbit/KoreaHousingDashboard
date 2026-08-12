"""
Turns cached raw transactions into a per-district momentum score.

Methodology (deliberately mirrors IBD's Relative Strength Rating, since that's
the mental model this whole project is built around):

  1. For each district, build a monthly price-per-pyeong series using the
     MEDIAN of that month's transactions (median, not mean, so one lucky
     penthouse sale doesn't swing a whole district).
  2. Smooth it with a trailing 3-month rolling median -- raw monthly medians
     in a smaller district can be noisy when only a handful of units traded.
  3. Compute a weighted relative-strength score using IBD's own weighting:
     40% weight on the most recent quarter's price ratio, 20% each on the
     price ratios from 2, 3, and 4 quarters back. This rewards districts that
     are STILL accelerating, not just ones that happened to rise a lot a
     year ago and have since gone flat.
  4. Convert the raw score into a 1-99 percentile rank across all districts
     that have enough history -- exactly like IBD turns a raw price ratio
     into the familiar 1-99 RS number.

Districts with fewer than MIN_MONTHS of usable history are still reported
(so you can see raw data) but excluded from the percentile ranking, with
insufficient_data=True, rather than silently given a misleading score.
"""
from __future__ import annotations

import statistics
from datetime import datetime
from typing import Any

MIN_MONTHS_FOR_RANKING = 13  # need >=13 months to compare "now" vs "12 months ago"
ROLLING_WINDOW = 3


def _pyeong_price(txn: dict) -> float:
    pyeong = txn["area_m2"] / 3.3058
    return txn["price_krw"] / pyeong


def build_monthly_series(transactions: list[dict]) -> dict[str, dict]:
    """transactions: list of dicts with at least deal_date (YYYY-MM-DD),
    area_m2, price_krw. Returns {year_month: {median_price_pyeong, txn_count}}."""
    by_month: dict[str, list[float]] = {}
    for t in transactions:
        ym = t["deal_date"][:7].replace("-", "")  # 'YYYY-MM' -> 'YYYYMM'
        by_month.setdefault(ym, []).append(_pyeong_price(t))

    return {
        ym: {
            "median_price_pyeong": round(statistics.median(prices)),
            "txn_count": len(prices),
        }
        for ym, prices in by_month.items()
    }


def _rolling_smooth(series: dict[str, dict], months_sorted: list[str]) -> dict[str, float | None]:
    """trailing 3-month rolling median of the monthly medians, indexed by month."""
    smoothed = {}
    for i, ym in enumerate(months_sorted):
        window = months_sorted[max(0, i - ROLLING_WINDOW + 1): i + 1]
        vals = [series[m]["median_price_pyeong"] for m in window if m in series]
        smoothed[ym] = round(statistics.median(vals)) if vals else None
    return smoothed


def _months_back(months_sorted: list[str], from_idx: int, n: int) -> int | None:
    idx = from_idx - n
    return idx if idx >= 0 else None


def score_district(transactions: list[dict]) -> dict[str, Any]:
    series = build_monthly_series(transactions)
    months_sorted = sorted(series.keys())

    result: dict[str, Any] = {
        "series": [
            {"year_month": ym, **series[ym]} for ym in months_sorted
        ],
        "months_of_data": len(months_sorted),
        "avg_monthly_txns": round(
            sum(v["txn_count"] for v in series.values()) / len(series), 1
        )
        if series
        else 0,
        "insufficient_data": len(months_sorted) < MIN_MONTHS_FOR_RANKING,
        "raw_score": None,
        "qoq_pct": None,
        "yoy_pct": None,
    }

    if len(months_sorted) < MIN_MONTHS_FOR_RANKING:
        return result

    smoothed = _rolling_smooth(series, months_sorted)
    now_idx = len(months_sorted) - 1
    p_now = smoothed[months_sorted[now_idx]]

    ratios = {}
    for n_months, weight in [(3, 0.4), (6, 0.2), (9, 0.2), (12, 0.2)]:
        back_idx = _months_back(months_sorted, now_idx, n_months)
        if back_idx is None:
            result["insufficient_data"] = True
            return result
        p_back = smoothed[months_sorted[back_idx]]
        if not p_back:
            result["insufficient_data"] = True
            return result
        ratios[n_months] = p_now / p_back

    raw_score = sum(weight * ratios[n] for n, weight in [(3, 0.4), (6, 0.2), (9, 0.2), (12, 0.2)])
    result["raw_score"] = raw_score
    result["qoq_pct"] = round((ratios[3] - 1) * 100, 2)
    result["yoy_pct"] = round((ratios[12] - 1) * 100, 2)
    return result


def assign_rs_ratings(district_results: dict[str, dict]) -> dict[str, dict]:
    """Percentile-rank raw_score across districts that have one, 1-99 like IBD."""
    rankable = [
        (name, r["raw_score"])
        for name, r in district_results.items()
        if r["raw_score"] is not None
    ]
    rankable.sort(key=lambda x: x[1])
    n = len(rankable)

    for rank, (name, _) in enumerate(rankable, start=1):
        percentile = max(1, min(99, round(rank / n * 99)))
        district_results[name]["rs_rating"] = percentile

    for name, r in district_results.items():
        if r["raw_score"] is None:
            r["rs_rating"] = None

    return district_results


def build_output(all_transactions_by_district: dict[str, list[dict]], district_codes: dict[str, str]) -> dict:
    results = {}
    for name, txns in all_transactions_by_district.items():
        scored = score_district(txns)
        scored["district_code"] = district_codes.get(name)
        results[name] = scored

    results = assign_rs_ratings(results)

    return {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "methodology": (
            "RS-style score = 0.4*(P_now/P_3moAgo) + 0.2*(P_now/P_6moAgo) + "
            "0.2*(P_now/P_9moAgo) + 0.2*(P_now/P_12moAgo), each P a trailing "
            "3-month rolling median price-per-pyeong (KRW). Percentile-ranked "
            "1-99 across districts with >=13 months of data, same idea as "
            "IBD's stock RS Rating."
        ),
        "districts": results,
    }
