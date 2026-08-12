"""
Offline sanity check for the rental (jeonse/wolse) parsing logic in
fetch_transactions.py. Run with: python -m pytest tests/
"""
import pathlib
import sys

import xmltodict

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
from fetch_transactions import _rows_to_rentals  # noqa: E402

SAMPLE_PATH = pathlib.Path(__file__).parent / "sample_rent_response.xml"


def _load_sample_items():
    parsed = xmltodict.parse(SAMPLE_PATH.read_text(encoding="utf-8"))
    items = parsed["response"]["body"]["items"]["item"]
    if isinstance(items, dict):
        items = [items]
    return items


def test_parses_both_records():
    rentals = _rows_to_rentals(_load_sample_items(), lawd_cd="11350")
    assert len(rentals) == 2


def test_distinguishes_jeonse_from_wolse():
    rentals = _rows_to_rentals(_load_sample_items(), lawd_cd="11350")
    jeonse = next(r for r in rentals if r.apt_name == "노원현대")
    wolse = next(r for r in rentals if r.apt_name == "상계주공7단지")

    assert jeonse.monthly_rent_krw == 0
    assert jeonse.is_jeonse is True

    assert wolse.monthly_rent_krw == 80 * 10_000
    assert wolse.is_jeonse is False


def test_unit_conversion_and_fields():
    rentals = _rows_to_rentals(_load_sample_items(), lawd_cd="11350")
    jeonse = next(r for r in rentals if r.apt_name == "노원현대")
    assert jeonse.deposit_krw == 65_000 * 10_000  # 만원 -> KRW
    assert jeonse.deal_date == "2026-07-11"
    assert jeonse.floor == 7
    assert jeonse.build_year == 2008


if __name__ == "__main__":
    test_parses_both_records()
    test_distinguishes_jeonse_from_wolse()
    test_unit_conversion_and_fields()
    print("All offline rental parser tests passed.")
