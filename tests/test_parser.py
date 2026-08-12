"""
Offline sanity check for fetch_transactions.py's parsing logic.
Run with:  python -m pytest tests/  (from the project root)
or just:   python tests/test_parser.py
"""
import pathlib
import sys

import xmltodict

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
from fetch_transactions import _rows_to_transactions  # noqa: E402

SAMPLE_PATH = pathlib.Path(__file__).parent / "sample_response.xml"


def _load_sample_items():
    xml_text = SAMPLE_PATH.read_text(encoding="utf-8")
    parsed = xmltodict.parse(xml_text)
    items = parsed["response"]["body"]["items"]["item"]
    if isinstance(items, dict):
        items = [items]
    return items


def test_parses_expected_count_and_drops_cancelled():
    items = _load_sample_items()
    txns = _rows_to_transactions(items, lawd_cd="11350")
    # sample has 3 raw records, 1 of which is a cancelled deal (해제여부 set)
    assert len(txns) == 2, f"expected 2 live transactions, got {len(txns)}"


def test_field_values_and_unit_conversion():
    items = _load_sample_items()
    txns = _rows_to_transactions(items, lawd_cd="11350")
    first = next(t for t in txns if t.apt_name == "노원현대")
    assert first.price_krw == 125_000 * 10_000  # 만원 -> KRW
    assert first.area_m2 == 84.97
    assert first.deal_date == "2026-07-14"
    assert first.dong == "상계동"
    assert first.floor == 11
    assert first.build_year == 2008


def test_price_per_pyeong_is_sane():
    items = _load_sample_items()
    txns = _rows_to_transactions(items, lawd_cd="11350")
    first = next(t for t in txns if t.apt_name == "노원현대")
    # 125,000만원 / (84.97m2 / 3.3058) pyeong ~= 48.6M KRW / pyeong
    assert 45_000_000 < first.price_per_pyeong < 52_000_000


if __name__ == "__main__":
    test_parses_expected_count_and_drops_cancelled()
    test_field_values_and_unit_conversion()
    test_price_per_pyeong_is_sane()
    print("All offline parser tests passed.")
