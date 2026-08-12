"""
Thin client for MOLIT's 아파트매매 실거래자료 (apartment sale transaction) open API,
served through data.go.kr.

Docs / where to get a key:
  https://www.data.go.kr/data/15126469/openapi.do  (아파트매매 실거래가 자료)
Sign up, "활용신청" (apply to use) -- it's auto-approved, usually within minutes.

IMPORTANT: this module has NOT been run against the live API from this environment
(the sandbox that built it has no network access to apis.data.go.kr). The field
names below are the ones documented across data.go.kr's own spec and the widely
used PublicDataReader library, but public APIs occasionally rename fields between
versions. To protect against silent breakage:
  - every field is looked up through a list of ALIASES, not a single hardcoded key
  - if a record is missing a field under every alias, we log the raw keys we DID
    see instead of failing silently, so a schema drift shows up immediately
  - tests/test_parser.py checks this parsing logic against a hand-built sample
    response so you can sanity check it (`pytest tests/`) without hitting the
    network at all
Run scripts/selftest_live.py once after you get a real key to confirm the live
schema still matches (instructions in README).
"""
from __future__ import annotations

import logging
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any

import requests
import xmltodict

logger = logging.getLogger(__name__)

BASE_URL = "http://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade"
RENT_BASE_URL = "http://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent"

# candidate XML tag names per logical field -- covers both the "basic" and "Dev"
# variants of this API that have circulated over the years
FIELD_ALIASES: dict[str, list[str]] = {
    "deal_amount": ["거래금액", "dealAmount"],
    "apt_name": ["아파트", "aptNm"],
    "exclusive_area": ["전용면적", "excluUseAr"],
    "build_year": ["건축년도", "buildYear"],
    "deal_year": ["년", "dealYear"],
    "deal_month": ["월", "dealMonth"],
    "deal_day": ["일", "dealDay"],
    "dong": ["법정동", "umdNm"],
    "floor": ["층", "floor"],
    "region_code": ["지역코드", "sggCd"],
    "cancel_flag": ["해제여부", "cdealType"],
}

# 아파트 전월세 (jeonse/wolse rental) uses the same request shape and response
# envelope as the sale endpoint, but different field names for the money
# amounts -- deposit (보증금액) instead of sale price, plus a monthly rent
# figure that's simply "0" for pure jeonse contracts.
RENT_FIELD_ALIASES: dict[str, list[str]] = {
    "deposit": ["보증금액", "deposit"],
    "monthly_rent": ["월세금액", "monthlyRent"],
    "apt_name": ["아파트", "aptNm"],
    "exclusive_area": ["전용면적", "excluUseAr"],
    "build_year": ["건축년도", "buildYear"],
    "deal_year": ["년", "dealYear"],
    "deal_month": ["월", "dealMonth"],
    "deal_day": ["일", "dealDay"],
    "dong": ["법정동", "umdNm"],
    "floor": ["층", "floor"],
    "region_code": ["지역코드", "sggCd"],
    "contract_type": ["계약구분", "contractType"],  # 신규/갱신, not always present
}


class MolitApiError(RuntimeError):
    pass


def _clean_service_key(raw_key: str) -> str:
    """data.go.kr keys are handed out already percent-encoded. If someone pastes
    that encoded form into the secret, requests will encode it AGAIN when it
    builds the query string, corrupting the key. Detect that and undo one layer."""
    if "%" in raw_key:
        return urllib.parse.unquote(raw_key)
    return raw_key


def _get_field(item: dict, field: str, aliases: dict[str, list[str]] = FIELD_ALIASES) -> Any:
    for alias in aliases[field]:
        if alias in item and item[alias] not in (None, ""):
            return item[alias]
    return None


def _parse_amount(raw: str) -> int | None:
    """'거래금액' comes back as a string in 만원 (10k KRW) units, often with
    thousands separators and stray whitespace, e.g. '  125,000'."""
    if raw is None:
        return None
    try:
        return int(str(raw).replace(",", "").strip())
    except ValueError:
        logger.warning("Could not parse deal amount: %r", raw)
        return None


def _parse_area(raw: str) -> float | None:
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


@dataclass
class Transaction:
    apt_name: str
    dong: str
    area_m2: float
    price_krw: int
    floor: int | None
    build_year: int | None
    deal_date: str  # YYYY-MM-DD
    region_code: str

    @property
    def price_per_pyeong(self) -> float:
        pyeong = self.area_m2 / 3.3058
        return self.price_krw / pyeong


def _rows_to_transactions(items: list[dict], lawd_cd: str) -> list[Transaction]:
    out = []
    for item in items:
        cancel_flag = _get_field(item, "cancel_flag")
        if cancel_flag:  # a non-empty value here means the deal was later cancelled
            continue

        amount = _parse_amount(_get_field(item, "deal_amount"))
        area = _parse_area(_get_field(item, "exclusive_area"))
        year = _get_field(item, "deal_year")
        month = _get_field(item, "deal_month")
        day = _get_field(item, "deal_day")

        if amount is None or area is None or not (year and month and day):
            logger.warning(
                "Skipping unparseable record, raw keys=%s", list(item.keys())
            )
            continue

        try:
            deal_date = f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
        except ValueError:
            continue

        build_year_raw = _get_field(item, "build_year")
        floor_raw = _get_field(item, "floor")

        out.append(
            Transaction(
                apt_name=str(_get_field(item, "apt_name") or "").strip(),
                dong=str(_get_field(item, "dong") or "").strip(),
                area_m2=area,
                price_krw=amount * 10_000,  # convert 만원 -> KRW
                floor=int(floor_raw) if floor_raw not in (None, "") else None,
                build_year=int(build_year_raw)
                if build_year_raw not in (None, "")
                else None,
                deal_date=deal_date,
                region_code=str(_get_field(item, "region_code") or lawd_cd),
            )
        )
    return out


def _fetch_paged_items(
    base_url: str,
    service_key: str,
    lawd_cd: str,
    year_month: str,
    num_of_rows: int,
    session: requests.Session,
    timeout: int,
) -> list[dict]:
    """Shared paging/error-handling logic -- every RTMSDataSvc* endpoint in
    this MOLIT API family (sale, rent, ...) uses the identical request shape
    (serviceKey/LAWD_CD/DEAL_YMD) and identical response envelope
    (response > header > resultCode, response > body > items > item), so
    this is reused rather than duplicated per data type."""
    all_items: list[dict] = []
    page = 1

    while True:
        params = {
            "serviceKey": service_key,
            "LAWD_CD": lawd_cd,
            "DEAL_YMD": year_month,
            "numOfRows": num_of_rows,
            "pageNo": page,
        }
        resp = session.get(base_url, params=params, timeout=timeout)
        resp.raise_for_status()
        parsed = xmltodict.parse(resp.text)

        try:
            response = parsed["response"]
            result_code = response["header"]["resultCode"]
        except (KeyError, TypeError) as exc:
            raise MolitApiError(
                f"Unexpected response shape for {lawd_cd}/{year_month}: {resp.text[:300]}"
            ) from exc

        if result_code != "000":
            msg = response["header"].get("resultMsg", "unknown error")
            raise MolitApiError(f"API error {result_code} for {lawd_cd}/{year_month}: {msg}")

        body = response.get("body") or {}
        total_count = int(body.get("totalCount") or 0)
        items = (body.get("items") or {}).get("item") or []
        if isinstance(items, dict):  # xmltodict collapses single-item lists
            items = [items]
        all_items.extend(items)

        if page * num_of_rows >= total_count:
            break
        page += 1
        time.sleep(0.2)  # be polite between pages

    return all_items


def fetch_month(
    service_key: str,
    lawd_cd: str,
    year_month: str,
    num_of_rows: int = 1000,
    session: requests.Session | None = None,
    timeout: int = 15,
) -> list[Transaction]:
    """Fetch every apartment-sale transaction for one district (LAWD_CD, 5 digits)
    and one contract month (YYYYMM), paging automatically if there are more than
    `num_of_rows` records (rare, but Gangnam-sized districts can exceed 1000/month
    in a hot cycle)."""
    key = _clean_service_key(service_key)
    sess = session or requests.Session()
    all_items = _fetch_paged_items(BASE_URL, key, lawd_cd, year_month, num_of_rows, sess, timeout)
    return _rows_to_transactions(all_items, lawd_cd)


@dataclass
class RentalTransaction:
    apt_name: str
    dong: str
    area_m2: float
    deposit_krw: int
    monthly_rent_krw: int  # 0 for pure jeonse contracts
    floor: int | None
    build_year: int | None
    deal_date: str  # YYYY-MM-DD
    region_code: str

    @property
    def is_jeonse(self) -> bool:
        """Pure jeonse (lump-sum deposit, no monthly rent) vs wolse (deposit +
        monthly rent). Jeonse-ratio math only makes sense on pure jeonse --
        mixing in wolse would need a deposit/rent conversion rate to compare
        apples to apples, which this project doesn't attempt."""
        return self.monthly_rent_krw == 0

    @property
    def deposit_per_pyeong(self) -> float:
        pyeong = self.area_m2 / 3.3058
        return self.deposit_krw / pyeong


def _rows_to_rentals(items: list[dict], lawd_cd: str) -> list[RentalTransaction]:
    out = []
    for item in items:
        deposit = _parse_amount(_get_field(item, "deposit", RENT_FIELD_ALIASES))
        rent_raw = _get_field(item, "monthly_rent", RENT_FIELD_ALIASES)
        monthly_rent = _parse_amount(rent_raw) if rent_raw not in (None, "") else 0
        area = _parse_area(_get_field(item, "exclusive_area", RENT_FIELD_ALIASES))
        year = _get_field(item, "deal_year", RENT_FIELD_ALIASES)
        month = _get_field(item, "deal_month", RENT_FIELD_ALIASES)
        day = _get_field(item, "deal_day", RENT_FIELD_ALIASES)

        if deposit is None or area is None or not (year and month and day):
            logger.warning(
                "Skipping unparseable rental record, raw keys=%s", list(item.keys())
            )
            continue

        try:
            deal_date = f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
        except ValueError:
            continue

        build_year_raw = _get_field(item, "build_year", RENT_FIELD_ALIASES)
        floor_raw = _get_field(item, "floor", RENT_FIELD_ALIASES)

        out.append(
            RentalTransaction(
                apt_name=str(_get_field(item, "apt_name", RENT_FIELD_ALIASES) or "").strip(),
                dong=str(_get_field(item, "dong", RENT_FIELD_ALIASES) or "").strip(),
                area_m2=area,
                deposit_krw=deposit * 10_000,  # 만원 -> KRW
                monthly_rent_krw=(monthly_rent or 0) * 10_000,
                floor=int(floor_raw) if floor_raw not in (None, "") else None,
                build_year=int(build_year_raw) if build_year_raw not in (None, "") else None,
                deal_date=deal_date,
                region_code=str(_get_field(item, "region_code", RENT_FIELD_ALIASES) or lawd_cd),
            )
        )
    return out


def fetch_rent_month(
    service_key: str,
    lawd_cd: str,
    year_month: str,
    num_of_rows: int = 1000,
    session: requests.Session | None = None,
    timeout: int = 15,
) -> list[RentalTransaction]:
    """Fetch every jeonse/wolse (rental) transaction for one district and
    month. Requires a SEPARATE data.go.kr application approval from the sale
    endpoint -- see README for the activation step. Same request shape and
    error handling as fetch_month(), different endpoint and field names."""
    key = _clean_service_key(service_key)
    sess = session or requests.Session()
    all_items = _fetch_paged_items(
        RENT_BASE_URL, key, lawd_cd, year_month, num_of_rows, sess, timeout
    )
    return _rows_to_rentals(all_items, lawd_cd)
