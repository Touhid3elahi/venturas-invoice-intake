"""Deterministic conversion of values as printed on the invoice into API types.

The LLM is asked to copy values exactly as printed. All interpretation
(era dates, yen signs, the triangle used for negative amounts, tax rates)
happens here, in plain code that can be unit-tested, instead of being
left to the model.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date

# Japanese era start years (year 1 of each era).
ERAS = {"令和": 2019, "平成": 1989, "R": 2019, "H": 1989}

TAX_CODE_BY_RATE = {10: "T10", 8: "T08"}


class NormalizeError(ValueError):
    """A printed value could not be converted safely."""


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text).strip()


def parse_amount(raw: str | None) -> int | None:
    """'¥1,234' -> 1234, '△30,000' / '▲30,000' / '-30,000' -> -30000."""
    if raw is None:
        return None
    text = _nfkc(str(raw))
    if text == "":
        return None
    negative = text.startswith(("△", "▲", "-", "−")) or (text.startswith("(") and text.endswith(")"))
    digits = re.sub(r"[¥￥,円\s△▲\-−()]", "", text)
    if not re.fullmatch(r"\d+", digits):
        raise NormalizeError(f"not an integer yen amount: {raw!r}")
    value = int(digits)
    return -value if negative else value


def parse_quantity(raw: str | None) -> int | None:
    if raw is None or _nfkc(str(raw)) == "":
        return None
    text = re.sub(r"[,\s]", "", _nfkc(str(raw)))
    if not re.fullmatch(r"\d+", text):
        raise NormalizeError(f"quantity is not a whole number: {raw!r}")
    return int(text)


def parse_date(raw: str | None) -> str | None:
    """Return YYYY-MM-DD for the date formats seen on Japanese invoices.

    Supported: 2026年1月7日, 2026/01/18, 2026-01-18, 2026.1.18, 令和8年2月5日, R8.2.5
    """
    if raw is None or _nfkc(raw) == "":
        return None
    text = _nfkc(raw).replace(" ", "")

    era = re.fullmatch(r"(令和|平成|R|H)(\d{1,2}|元)[年.\-/](\d{1,2})[月.\-/](\d{1,2})日?", text)
    if era:
        name, year, month, day = era.groups()
        year_num = 1 if year == "元" else int(year)
        y = ERAS[name] + year_num - 1
        return _make_date(y, int(month), int(day), raw)

    western = re.fullmatch(r"(\d{4})[年.\-/](\d{1,2})[月.\-/](\d{1,2})日?", text)
    if western:
        y, m, d = (int(x) for x in western.groups())
        return _make_date(y, m, d, raw)

    raise NormalizeError(f"unrecognised date format: {raw!r}")


def _make_date(y: int, m: int, d: int, raw: str) -> str:
    try:
        return date(y, m, d).isoformat()
    except ValueError as exc:
        raise NormalizeError(f"not a real date: {raw!r}") from exc


def parse_tax_rate(raw: str | None) -> int | None:
    if raw is None or _nfkc(raw) == "":
        return None
    match = re.search(r"(\d+)", _nfkc(raw))
    if not match:
        raise NormalizeError(f"unrecognised tax rate: {raw!r}")
    return int(match.group(1))


def tax_code_for(rate: int) -> str:
    if rate not in TAX_CODE_BY_RATE:
        raise NormalizeError(f"no tax code for {rate}% (known: 10%, 8%)")
    return TAX_CODE_BY_RATE[rate]


def normalize_registration_no(raw: str | None) -> str | None:
    if not raw:
        return None
    text = re.sub(r"[\s\-]", "", _nfkc(raw)).upper()
    return text or None


def normalize_invoice_number(raw: str | None) -> str:
    """One printed number, one key: full-width, case, spaces and dash style do not matter."""
    text = re.sub(r"\s", "", _nfkc(raw or "")).upper()
    return re.sub(r"[\u2010-\u2015\u2212\u30fc]", "-", text)


def normalize_company_name(raw: str | None) -> str:
    """Strip legal-entity words so '株式会社山田製作所' and 'ヤマダ製作所' compare on the core name."""
    if not raw:
        return ""
    text = _nfkc(raw)
    for word in ("株式会社", "有限会社", "合同会社", "(株)", "(有)", "㈱", "㈲"):
        text = text.replace(_nfkc(word), "")
    return re.sub(r"\s", "", text)
