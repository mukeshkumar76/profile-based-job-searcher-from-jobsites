"""Extract salary and company-rating details when job-board markup provides them."""

from __future__ import annotations

import re
from typing import Any, Optional, Tuple

_AMOUNT = r"\d+(?:,\d{2,3})*(?:\.\d+)?"
_UNIT = r"(?:lpa|lakhs?|lacs?|crores?|cr|k|l)"
_RANGE_RE = re.compile(
    rf"(?P<currency1>₹|INR\s*|Rs\.?\s*)?\s*"
    rf"(?P<amount1>{_AMOUNT})\s*(?P<unit1>{_UNIT})?\s*"
    rf"(?:-|–|—|\bto\b)\s*"
    rf"(?P<currency2>₹|INR\s*|Rs\.?\s*)?\s*"
    rf"(?P<amount2>{_AMOUNT})\s*(?P<unit2>{_UNIT})?",
    re.IGNORECASE,
)
_SINGLE_RE = re.compile(
    rf"(?P<currency>₹|INR\s*|Rs\.?\s*)?\s*"
    rf"(?P<amount>{_AMOUNT})\s*(?P<unit>{_UNIT})?",
    re.IGNORECASE,
)
_SALARY_CONTEXT_RE = re.compile(
    r"\b(?:salary|ctc|compensation|pay|annual|annually|yearly|per\s+annum|"
    r"monthly|per\s+month)\b",
    re.IGNORECASE,
)
_MONTHLY_RE = re.compile(r"\b(?:monthly|per\s+month|/month|a\s+month)\b", re.I)
_ANNUAL_RE = re.compile(
    r"\b(?:annual(?:ly)?|yearly|per\s+annum|p\.?\s*a\.?)\b", re.IGNORECASE
)


def _number(value: str) -> float:
    return float(value.replace(",", ""))


def _to_annual_lpa(
    amount: float, unit: str, currency: bool, context: str
) -> Optional[float]:
    unit = unit.lower()
    if unit in {"lpa", "l"} or unit.startswith("lakh") or unit.startswith("lac"):
        return amount
    if unit.startswith("crore") or unit == "cr":
        return amount * 100
    if unit == "k":
        if _MONTHLY_RE.search(context):
            return amount * 12 / 100
        if _ANNUAL_RE.search(context):
            return amount / 100
        return None
    if currency and _MONTHLY_RE.search(context):
        return amount * 12 / 100_000
    if currency and _ANNUAL_RE.search(context):
        return amount / 100_000
    return None


def extract_salary(text: str) -> Tuple[str, Optional[float], Optional[float]]:
    """Return original salary text and annual INR bounds in LPA when unambiguous."""
    if not text:
        return "", None, None

    for match in _RANGE_RE.finditer(text):
        start, end = match.span()
        context = text[max(0, start - 32) : min(len(text), end + 32)]
        unit1 = match.group("unit1") or ""
        unit2 = match.group("unit2") or ""
        currency = bool(match.group("currency1") or match.group("currency2"))
        if not (unit1 or unit2 or currency or _SALARY_CONTEXT_RE.search(context)):
            continue
        unit = unit1 or unit2
        low = _to_annual_lpa(_number(match.group("amount1")), unit, currency, context)
        high = _to_annual_lpa(_number(match.group("amount2")), unit, currency, context)
        return match.group(0).strip(), low, high

    for match in _SINGLE_RE.finditer(text):
        start, end = match.span()
        context = text[max(0, start - 32) : min(len(text), end + 32)]
        unit = match.group("unit") or ""
        currency = bool(match.group("currency"))
        if not (unit or currency or _SALARY_CONTEXT_RE.search(context)):
            continue
        value = _to_annual_lpa(
            _number(match.group("amount")), unit, currency, context
        )
        return match.group(0).strip(), value, value

    return "", None, None


def extract_salary_from_mapping(
    data: Any,
) -> Optional[Tuple[str, Optional[float], Optional[float]]]:
    """Extract common structured salary ranges from a board's JSON listing."""
    return _extract_salary_mapping(data)


def _extract_salary_mapping(
    data: Any,
    inherited_currency: str = "",
    inherited_unit: str = "",
    salary_context: bool = False,
) -> Optional[Tuple[str, Optional[float], Optional[float]]]:
    if isinstance(data, dict):
        normalized = {
            re.sub(r"[^a-z]", "", str(key).lower()): value
            for key, value in data.items()
        }
        currency = str(
            normalized.get("salarycurrency")
            or normalized.get("currency")
            or inherited_currency
        )
        unit = str(
            normalized.get("salaryunit")
            or normalized.get("unittext")
            or normalized.get("unit")
            or inherited_unit
        )
        has_salary_context = salary_context or any(
            any(name in key for name in ("salary", "compensation", "basesalary", "payrange"))
            for key in normalized
        )
        min_value = next(
            (
                normalized[key]
                for key in (
                    "minsalary",
                    "salarymin",
                    "minimumsalary",
                    "minvalue",
                    "minimum",
                )
                if key in normalized
            ),
            None,
        )
        max_value = next(
            (
                normalized[key]
                for key in (
                "maxsalary",
                "salarymax",
                "maximumsalary",
                "maxvalue",
                "maximum",
                )
                if key in normalized
            ),
            None,
        )
        if has_salary_context and min_value is not None and max_value is not None:
            symbol = "₹" if currency.upper() in {"INR", "₹", "RS", "RS."} else ""
            suffix = ""
            if "lpa" in unit.lower():
                suffix = " LPA"
            elif any(part in unit.lower() for part in ("lakh", "lac")):
                suffix = " lakh"
            elif any(part in unit.lower() for part in ("month", "monthly")):
                suffix = " per month"
            elif any(part in unit.lower() for part in ("year", "annual")):
                suffix = " per annum"
            synthetic_text = (
                f"Salary {symbol}{_mapping_amount(min_value)} - "
                f"{symbol}{_mapping_amount(max_value)}{suffix}"
            )
            parsed = extract_salary(synthetic_text)
            if parsed[0]:
                return parsed

        for key, value in data.items():
            normalized_key = re.sub(r"[^a-z]", "", str(key).lower())
            if any(name in normalized_key for name in ("salary", "compensation", "payrange")):
                if isinstance(value, str):
                    parsed = extract_salary(value)
                    if parsed[0]:
                        return parsed
            if isinstance(value, (dict, list)):
                parsed = _extract_salary_mapping(
                    value,
                    inherited_currency=currency,
                    inherited_unit=unit,
                    salary_context=has_salary_context
                    or any(
                        name in normalized_key
                        for name in ("salary", "compensation", "basesalary", "payrange")
                    ),
                )
                if parsed is not None:
                    return parsed
        return None
    elif isinstance(data, list):
        for value in data:
            parsed = _extract_salary_mapping(
                value,
                inherited_currency=inherited_currency,
                inherited_unit=inherited_unit,
                salary_context=salary_context,
            )
            if parsed is not None:
                return parsed
    return None


def _mapping_amount(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("value") or value.get("amount") or "")
    return str(value)


def _normalize_rating(value: Any, scale: Any = 5) -> Optional[Tuple[float, float]]:
    try:
        rating = float(value)
        max_rating = float(scale)
    except (TypeError, ValueError):
        return None
    if max_rating <= 0 or max_rating > 10 or rating < 0 or rating > max_rating:
        return None
    return round(rating * 5 / max_rating, 2), 5.0


def _rating_from_text(value: str, allow_bare: bool = False) -> Optional[Tuple[float, float]]:
    ratio = re.search(
        r"(?P<rating>\d{1,2}(?:\.\d+)?)\s*(?:/|out\s+of)\s*"
        r"(?P<scale>\d{1,2}(?:\.\d+)?)",
        value,
        re.IGNORECASE,
    )
    if ratio:
        return _normalize_rating(ratio.group("rating"), ratio.group("scale"))

    labeled = re.search(
        r"(?:rating|rated)\s*[:\-]?\s*(?P<rating>\d(?:\.\d+)?)",
        value,
        re.IGNORECASE,
    )
    if labeled:
        return _normalize_rating(labeled.group("rating"))

    if allow_bare:
        bare_rating = re.fullmatch(
            r"\s*(\d(?:\.\d+)?)\s*(?:stars?)?\s*", value, re.IGNORECASE
        )
        if bare_rating:
            return _normalize_rating(bare_rating.group(1))
    return None


def extract_company_rating_from_card(card: Any) -> Optional[Tuple[float, float]]:
    """Read ratings only from markup explicitly marked as rating-related."""
    if card is None or not hasattr(card, "select"):
        return None
    selectors = "[data-rating], [data-score], [class], [data-test], [aria-label], [title]"
    try:
        nodes = card.select(selectors)
    except Exception:
        return None

    for node in nodes:
        attrs = getattr(node, "attrs", {})
        values = [
            str(attrs.get(key, ""))
            for key in ("data-rating", "data-score", "aria-label", "title")
        ]
        values.append(node.get_text(" ", strip=True))
        marked = " ".join(
            str(attrs.get(key, ""))
            for key in ("class", "data-test", "aria-label", "title")
        ).lower()
        for value in values:
            result = _rating_from_text(value, allow_bare=True)
            if result is not None and (
                "rating" in marked
                or "rating" in value.lower()
                or "data-rating" in attrs
            ):
                return result
    return None


def extract_company_rating_from_mapping(
    data: Any,
) -> Optional[Tuple[float, float]]:
    """Read explicit employer/company rating fields from a board JSON object."""
    if isinstance(data, dict):
        for key, value in data.items():
            normalized_key = re.sub(r"[^a-z]", "", str(key).lower())
            if any(name in normalized_key for name in ("companyrating", "employerrating")):
                if isinstance(value, dict):
                    result = _rating_from_mapping_value(value)
                else:
                    result = _rating_from_text(str(value), allow_bare=True)
                if result is not None:
                    return result

        for key, value in data.items():
            if str(key).lower() in {"company", "employer", "hiringorganization"}:
                result = _rating_from_mapping_value(value)
                if result is not None:
                    return result
        for value in data.values():
            result = extract_company_rating_from_mapping(value)
            if result is not None:
                return result
    elif isinstance(data, list):
        for value in data:
            result = extract_company_rating_from_mapping(value)
            if result is not None:
                return result
    return None


def _rating_from_mapping_value(data: Any) -> Optional[Tuple[float, float]]:
    if isinstance(data, dict):
        scale = data.get("bestRating") or data.get("maxRating") or 5
        for key in ("ratingValue", "rating", "averageRating", "score", "value"):
            if key in data:
                result = _normalize_rating(data[key], scale)
                if result is not None:
                    return result
        for value in data.values():
            result = _rating_from_mapping_value(value)
            if result is not None:
                return result
    return None


def extract_company_rating_from_text(text: str) -> Optional[Tuple[float, float]]:
    """Parse explicitly labeled company/employer ratings from visible text."""
    if not text:
        return None
    match = re.search(
        r"(?:company|employer|overall)?\s*rating\s*[:\-]?\s*"
        r"(\d{1,2}(?:\.\d+)?)\s*(?:/|out\s+of)\s*(\d{1,2}(?:\.\d+)?)",
        text,
        re.IGNORECASE,
    )
    if match:
        return _normalize_rating(match.group(1), match.group(2))
    match = re.search(
        r"(?:company|employer)\s+(?:rated|rating)\s*[:\-]?\s*"
        r"(\d(?:\.\d+)?)",
        text,
        re.IGNORECASE,
    )
    return _normalize_rating(match.group(1)) if match else None
