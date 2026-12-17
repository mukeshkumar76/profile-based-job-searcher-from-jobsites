"""What a job asks for and pays, compared with what the candidate needs.

Most listings never state pay or a joining date. A job is therefore only held
back when its own text clearly conflicts with the candidate's needs; missing
information never counts against it.
"""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

from core.models import JobPosting, UserProfile

LAKH = 100_000
# Asking for this much more experience than the candidate has is still worth a try.
EXPERIENCE_TOLERANCE_YEARS = 1
# "Immediate joiner" in practice means within about two weeks.
IMMEDIATE_JOINER_DAYS = 15

# ---------------------------------------------------------------------------
# Experience
# ---------------------------------------------------------------------------
_YEARS = re.compile(
    r"(?<![\d.$₹])(\d{1,2})(?:\.\d)?\s*\+?\s*(?:(?:-|–|—|to)\s*(\d{1,2})(?:\.\d)?\s*(\+)?\s*)?(\+)?\s*(?:years?|yrs?)\b",
    re.I,
)
_EXPERIENCE_CONTEXT = re.compile(r"\bexp(?:erience|erienced|\b)|\bminimum\b|\bat least\b|\bhands[- ]on\b", re.I)
# "We bring 20 years of experience", "founded 12 years ago"
_ABOUT_COMPANY = re.compile(
    r"\b(?:we|our|founded|company|combined|collective|over the (?:last|past)|for over|in business)\b[^.\n]*$", re.I
)
# A bullet that opens with the figure: "- Have 5+ years building APIs"
_REQUIREMENT_START = re.compile(r"\W*(?:you\s+)?(?:have|has|bring|over|typically)?\W*", re.I)
_MAX_PLAUSIBLE_YEARS = 20


def required_experience(text: str) -> Optional[Tuple[int, Optional[int]]]:
    """``(minimum, maximum or None)`` years asked for, or ``None`` if unstated.

    With several figures ("8+ years in software, 3+ with Go") the largest
    minimum is the overall requirement.
    """
    best: Optional[Tuple[int, Optional[int]]] = None
    for match in _YEARS.finditer(text or ""):
        low = int(match.group(1))
        high = int(match.group(2)) if match.group(2) and not match.group(3) else None
        if low > _MAX_PLAUSIBLE_YEARS or (high is not None and high < low):
            continue
        line_start = text.rfind("\n", 0, match.start()) + 1
        before = text[max(line_start, match.start() - 60) : match.start()]
        after = text[match.end() : match.end() + 60].split("\n")[0]
        starts_line = _REQUIREMENT_START.fullmatch(text[line_start : match.start()])
        doing = starts_line and re.match(r"\s+(?:of|in|as|with|[a-z-]+ing)\b", after, re.I)
        if not doing and not _EXPERIENCE_CONTEXT.search(f"{before} {after}"):
            continue
        if _ABOUT_COMPANY.search(before) or re.match(r"\s*(?:ago|old)\b", after, re.I):
            continue
        if best is None or low > best[0]:
            best = (low, high)
    return best


def job_experience(job: JobPosting) -> Optional[Tuple[int, Optional[int]]]:
    """Experience asked for, from the title ("SDE, 3-5 yrs") or the description."""
    if "experience" not in job.raw_metadata:
        title = _YEARS.search(job.title or "")
        found = required_experience(f"{title.group(0)} experience") if title else None
        job.raw_metadata["experience"] = found or required_experience(job.description)
    return job.raw_metadata["experience"]


def experience_label(job: JobPosting) -> str:
    years = job_experience(job)
    if years is None:
        return ""
    low, high = years
    return f"{low}-{high} yrs" if high is not None and high != low else f"{low}+ yrs"


# ---------------------------------------------------------------------------
# Pay
# ---------------------------------------------------------------------------
# Approximate, and only used to compare pay with the candidate's minimum.
_INR_PER_UNIT = {
    "INR": 1, "USD": 90, "EUR": 104, "GBP": 119, "CAD": 64, "AUD": 59, "SGD": 69, "AED": 24.5,
}
_CURRENCY = (
    r"CA\$|C\$|A\$|AU\$|S\$|US\$|(?<![A-Z])\$|₹|€|£|\bRs\.?|\b(?:INR|USD|EUR|GBP|CAD|AUD|SGD|AED)\b"
)
_CURRENCY_CODES = {
    "CA$": "CAD", "C$": "CAD", "A$": "AUD", "AU$": "AUD", "S$": "SGD", "US$": "USD", "$": "USD",
    "₹": "INR", "€": "EUR", "£": "GBP", "RS": "INR", "RS.": "INR",
}
_UNITS = {"k": 1e3, "m": 1e6, "cr": 1e7, "crore": 1e7, "crores": 1e7}
_AMOUNT = r"(\d[\d,]*(?:\.\d+)?)\s*(k|m|lpa|lakhs?|lacs?|l|crores?|cr)?(?![a-z0-9])"
_SEPARATOR = r"\s*(?:per\s+(?:year|annum|month|hour))?\s*(?:-|–|—|to|and)+\s*"
_PAY_RANGE = re.compile(rf"({_CURRENCY})?\s*{_AMOUNT}{_SEPARATOR}(?:{_CURRENCY})?\s*{_AMOUNT}\s*({_CURRENCY})?", re.I)
_PAY_SINGLE = re.compile(rf"({_CURRENCY})?\s*{_AMOUNT}\s*({_CURRENCY})?", re.I)
_PAY_HINT = re.compile(r"[$₹€£]|\b(?:INR|USD|EUR|GBP|CAD|AUD|SGD|AED|Rs|LPA|lakhs?|lacs?)\b", re.I)
_PERIODS = (
    (re.compile(r"per\s+hour|/\s*h(?:ou)?r|hourly|an hour", re.I), 2080),
    (re.compile(r"per\s+week|weekly", re.I), 52),
    (re.compile(r"per\s+month|/\s*month|monthly|a month|\bp\.?m\.?\b", re.I), 12),
)
_PAY_CONTEXT = re.compile(
    r"salary|compensation|\bpay\b|\bctc\b|\bbase\b|wage|remuneration|stipend|per (?:year|annum|month)|annual", re.I
)


def _annual_inr(match: re.Match, text: str) -> Optional[Tuple[float, float]]:
    """Annual pay in rupees for a range or single-amount match."""
    groups = match.groups()
    if len(groups) == 6:
        before, low, low_unit, high, high_unit, after = groups
    else:
        before, low, low_unit, after = groups
        high, high_unit = low, low_unit
    units = [(u or "").lower() for u in (low_unit, high_unit)]
    # "12-18 LPA" and "$150-200K": the unit after the second amount covers both.
    if not units[0]:
        units[0] = units[1]
    in_lakhs = any(u.startswith(("l",)) for u in units)
    currency = (before or after or ("INR" if in_lakhs or "cr" in units else "")).upper()
    rate = _INR_PER_UNIT.get(_CURRENCY_CODES.get(currency, currency))
    if rate is None:
        return None
    values = []
    for amount, unit in zip((low, high), units):
        try:
            number = float(amount.replace(",", ""))
        except ValueError:
            return None
        values.append(number * (LAKH if unit.startswith("l") else _UNITS.get(unit, 1)) * rate)
    nearby = text[match.start() : match.end() + 40]
    periods = [factor for pattern, factor in _PERIODS if pattern.search(nearby)]
    factor = periods[0] if periods else 1
    if not periods and rate == 1 and not any(units) and values[1] < 2 * LAKH:
        factor = 12  # Indian pay this low without a period is a monthly figure
    annual = (values[0] * factor, values[1] * factor)
    # Outside this band, or very wide, it is not one person's pay.
    if annual[0] < 0.5 * LAKH or annual[1] > 5000 * LAKH or annual[0] > annual[1] or annual[1] > 6 * annual[0]:
        return None
    return annual


def annual_pay_inr(salary: str) -> Optional[Tuple[float, float]]:
    """Parse a salary field such as "$150K – $250K" or "12-18 LPA"."""
    text = (salary or "").replace("\xa0", " ")
    for pattern in (_PAY_RANGE, _PAY_SINGLE):
        for match in pattern.finditer(text):
            pay = _annual_inr(match, text)
            if pay:
                return pay
    return None


def find_salary(description: str) -> str:
    """The pay range quoted inside a description, or ``""``."""
    text = (description or "").replace("\xa0", " ")
    searched_to = 0
    # The range pattern is slow, so it only runs next to a currency or unit.
    for hint in _PAY_HINT.finditer(text):
        if hint.start() < searched_to:
            continue
        start, searched_to = max(searched_to, hint.start() - 50), hint.end() + 60
        for match in _PAY_RANGE.finditer(text, start, searched_to + 20):
            context = text[max(0, match.start() - 160) : match.end() + 40]
            if _PAY_CONTEXT.search(context) and _annual_inr(match, text):
                return " ".join(match.group(0).split())
    return ""


def job_pay_inr(job: JobPosting) -> Optional[Tuple[float, float]]:
    if "estimate" in job.salary.lower():
        return None  # an aggregator's guess must not rule a job out
    return annual_pay_inr(job.salary)


# ---------------------------------------------------------------------------
# Notice period
# ---------------------------------------------------------------------------
_IMMEDIATE = re.compile(r"\bimmediate(?:ly)?\s+(?:joiners?|joining)|\bjoin(?:ing)?\s*:?\s*immediate(?:ly)?\b", re.I)
_NOTICE_DAYS = re.compile(
    r"\b(?:notice period|join(?:ing)?\s+(?:with)?in|available\s+within)\b[^.\n\d]{0,40}?"
    r"(\d{1,3})(?:\s*(?:-|–|to)\s*(\d{1,3}))?\s*(days?|weeks?|months?)\b",
    re.I,
)


def max_notice_days(text: str) -> Optional[int]:
    """Longest notice period the employer accepts, when the listing says so."""
    match = _NOTICE_DAYS.search(text or "")
    if match:
        factor = {"d": 1, "w": 7, "m": 30}[match.group(3)[0].lower()]
        return int(match.group(2) or match.group(1)) * factor
    return IMMEDIATE_JOINER_DAYS if _IMMEDIATE.search(text or "") else None


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------
def misfit_reasons(job: JobPosting, profile: UserProfile) -> List[str]:
    """Why this job clearly conflicts with the candidate's needs, if it does."""
    reasons = []
    asked = job_experience(job)
    has = profile.years_of_experience
    # Zero also means "not found in the resume", except for a junior profile.
    if asked and (has > 0 or profile.seniority_level == "junior"):
        low, high = asked
        if low > has + EXPERIENCE_TOLERANCE_YEARS:
            reasons.append(f"asks for {experience_label(job)} experience")
        elif high is not None and has > high + 2 * EXPERIENCE_TOLERANCE_YEARS:
            reasons.append(f"meant for {experience_label(job)} experience")
    if profile.min_salary_lpa:
        pay = job_pay_inr(job)
        if pay and pay[1] < profile.min_salary_lpa * LAKH:
            reasons.append(f"pays up to about ₹{pay[1] / LAKH:.0f} lakh a year")
    if profile.notice_period_days is not None:
        limit = max_notice_days(job.description)
        if limit is not None and profile.notice_period_days > limit:
            reasons.append(f"wants someone within {limit} days")
    return reasons


def split_by_preferences(
    jobs: List[JobPosting], profile: UserProfile
) -> Tuple[List[JobPosting], List[JobPosting]]:
    """``(fitting, conflicting)``; conflicts carry ``raw_metadata["misfit"]``."""
    fitting, conflicting = [], []
    for job in jobs:
        reasons = misfit_reasons(job, profile)
        job.raw_metadata["misfit"] = "; ".join(reasons)
        (conflicting if reasons else fitting).append(job)
    return fitting, conflicting
