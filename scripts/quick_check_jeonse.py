"""
Same idea as quick_check.py, for the jeonse/wolse (rental) endpoint. Run this
BEFORE build_data.py's rental pipeline, since:
  1. this is a SEPARATE data.go.kr activation from the sale dataset -- your
     sale key working does not mean this one is activated yet
  2. this endpoint's live field names were never verified against a real
     response either (see the warning at the top of fetch_transactions.py)

Usage:
    export MOLIT_API_KEY="your_key_here"
    python scripts/quick_check_jeonse.py                  # defaults to 강남구, last month
    python scripts/quick_check_jeonse.py 11350 202607      # or specify LAWD_CD + YYYYMM
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fetch_transactions import fetch_rent_month, MolitApiError  # noqa: E402


def _default_year_month() -> str:
    d = datetime.utcnow().replace(day=1) - timedelta(days=1)
    return f"{d.year}{d.month:02d}"


def main() -> None:
    key = os.environ.get("MOLIT_API_KEY")
    if not key:
        print("MOLIT_API_KEY is not set. Run:  export MOLIT_API_KEY=\"your_key_here\"")
        sys.exit(1)

    lawd_cd = sys.argv[1] if len(sys.argv) > 1 else "11680"  # 강남구
    year_month = sys.argv[2] if len(sys.argv) > 2 else _default_year_month()

    print(f"Calling MOLIT jeonse/wolse API for district={lawd_cd}, month={year_month} ...")
    try:
        rentals = fetch_rent_month(key, lawd_cd, year_month)
    except MolitApiError as exc:
        print(f"\nAPI returned an error: {exc}")
        print(
            "\nCommon causes:\n"
            "  - you haven't clicked 활용신청 on THIS dataset yet (it's separate "
            "from the sale one): https://www.data.go.kr/data/15126474/openapi.do\n"
            "  - key was approved less than ~1hr ago and isn't active yet\n"
            "  - you pasted the wrong key variant -- try the other one "
            "(Encoding vs Decoding) from your data.go.kr 마이페이지\n"
            "  - LAWD_CD isn't a valid 5-digit district code"
        )
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        print(f"\nUnexpected error (possibly a schema mismatch): {exc}")
        print(
            "The live field names for this endpoint were never confirmed against "
            "a real response when this was built. If this looks like a parsing "
            "error, add a print(resp.text[:2000]) right after the API call in "
            "_fetch_paged_items() to see the raw XML and compare tag names "
            "against RENT_FIELD_ALIASES in fetch_transactions.py."
        )
        sys.exit(1)

    print(f"\nSuccess -- {len(rentals)} rental records returned.\n")
    if rentals:
        jeonse = [r for r in rentals if r.is_jeonse]
        wolse = [r for r in rentals if not r.is_jeonse]
        print(f"Pure jeonse: {len(jeonse)}  |  Wolse (has monthly rent): {len(wolse)}\n")
        print("First 3 records parsed:")
        for r in rentals[:3]:
            kind = "jeonse" if r.is_jeonse else f"wolse (+{r.monthly_rent_krw:,} KRW/mo)"
            print(
                f"  {r.deal_date}  {r.apt_name:<14s}  {r.area_m2:>6.2f}m²  "
                f"deposit {r.deposit_krw:>13,} KRW  [{kind}]"
            )
        print(
            "\nIf apt_name, area, deposit, and the jeonse/wolse split look sane, "
            "the schema matches and you're good to run scripts/build_data.py."
        )
    else:
        print(
            "Zero records -- could be a genuinely quiet month for this district, "
            "or a parsing issue silently dropping every record. Try a bigger "
            "district (e.g. 11680 강남구) or a different month before assuming "
            "something's broken."
        )


if __name__ == "__main__":
    main()
