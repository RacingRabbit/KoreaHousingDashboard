"""
Run this FIRST, before scripts/build_data.py, to confirm two things with a
single API call instead of a few hundred:
  1. your MOLIT_API_KEY actually works
  2. the live response still matches the field names fetch_transactions.py
     expects (see the big warning at the top of that file -- this repo was
     built without live network access to data.go.kr, so this schema was
     never checked against a real response until you run this)

Usage:
    export MOLIT_API_KEY="your_key_here"
    python scripts/quick_check.py                  # defaults to 강남구, last month
    python scripts/quick_check.py 11350 202607      # or specify LAWD_CD + YYYYMM
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fetch_transactions import fetch_month, MolitApiError  # noqa: E402


def _default_year_month() -> str:
    # last month, since the current month is often still thin on reported deals
    d = datetime.utcnow().replace(day=1) - timedelta(days=1)
    return f"{d.year}{d.month:02d}"


def main() -> None:
    key = os.environ.get("MOLIT_API_KEY")
    if not key:
        print("MOLIT_API_KEY is not set. Run:  export MOLIT_API_KEY=\"your_key_here\"")
        sys.exit(1)

    lawd_cd = sys.argv[1] if len(sys.argv) > 1 else "11680"  # 강남구
    year_month = sys.argv[2] if len(sys.argv) > 2 else _default_year_month()

    print(f"Calling MOLIT API for district={lawd_cd}, month={year_month} ...")
    try:
        txns = fetch_month(key, lawd_cd, year_month)
    except MolitApiError as exc:
        print(f"\nAPI returned an error: {exc}")
        print(
            "\nCommon causes:\n"
            "  - key was approved less than ~1hr ago and isn't active yet\n"
            "  - you pasted the wrong key variant -- try the other one "
            "(Encoding vs Decoding) from your data.go.kr 마이페이지\n"
            "  - LAWD_CD isn't a valid 5-digit district code"
        )
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        print(f"\nUnexpected error (possibly a schema mismatch): {exc}")
        print(
            "If this looks like a parsing error, the live API field names may "
            "have drifted from what fetch_transactions.py expects. Add a "
            "print(resp.text[:2000]) right after the API call in fetch_month() "
            "to see the raw XML and compare tag names against FIELD_ALIASES."
        )
        sys.exit(1)

    print(f"\nSuccess -- {len(txns)} transactions returned.\n")
    if txns:
        print("First 3 transactions parsed:")
        for t in txns[:3]:
            print(
                f"  {t.deal_date}  {t.apt_name:<14s}  {t.area_m2:>6.2f}m²  "
                f"{t.price_krw:>13,} KRW  ({t.price_per_pyeong:>13,.0f} KRW/pyeong)"
            )
        print(
            "\nIf apt_name, area, and price look sane, the schema matches and "
            "you're good to run scripts/build_data.py for real."
        )
    else:
        print(
            "Zero transactions -- could be a genuinely quiet month for this "
            "district, or a parsing issue silently dropping every record. Try "
            "a bigger district (e.g. 11680 강남구) or a different month before "
            "assuming something's broken."
        )


if __name__ == "__main__":
    main()
