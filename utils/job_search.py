"""Helpers for tailoring profile-based searches and exporting their results."""

from __future__ import annotations

import csv
import io
import re
from typing import Callable, Dict, List, Optional, Sequence
from urllib.parse import quote_plus

from core.models import JobPosting, MatchResult, UserProfile


def apply_search_preferences(
    profile: UserProfile,
    titles: str,
    skills: str,
    location: str,
    years: Optional[float] = None,
    min_salary_lpa: Optional[float] = None,
    notice_period_days: Optional[int] = None,
) -> None:
    """Apply the overrides the user filled in to a resume-derived search profile."""
    parsed_titles = [item.strip() for item in titles.split(",") if item.strip()]
    parsed_skills = [item.strip() for item in skills.split(",") if item.strip()]
    if parsed_titles:
        profile.preferred_job_titles = parsed_titles
    if parsed_skills:
        profile.core_skills = parsed_skills
    if location.strip():
        profile.preferred_location = location.strip()
    if years is not None:
        profile.years_of_experience = float(years)
        if not years:
            profile.seniority_level = "junior"  # tells "none" apart from "unknown"
    if min_salary_lpa is not None:
        profile.min_salary_lpa = float(min_salary_lpa)
    if notice_period_days is not None:
        profile.notice_period_days = int(notice_period_days)


def filter_jobs_by_market_preferences(
    jobs: list[JobPosting],
    minimum_salary_lpa: float = 0.0,
    minimum_company_rating: float = 0.0,
    exclude_unknown_salary: bool = False,
    exclude_unknown_rating: bool = False,
) -> list[JobPosting]:
    """Apply optional salary/rating thresholds, keeping unknown values by default."""
    filtered: list[JobPosting] = []
    for job in jobs:
        if minimum_salary_lpa > 0:
            if job.salary_max_lpa is None:
                if exclude_unknown_salary:
                    continue
            elif job.salary_max_lpa < minimum_salary_lpa:
                continue
        elif exclude_unknown_salary and job.salary_max_lpa is None:
            continue

        if minimum_company_rating > 0:
            if job.company_rating is None:
                if exclude_unknown_rating:
                    continue
            elif job.company_rating < minimum_company_rating:
                continue
        elif exclude_unknown_rating and job.company_rating is None:
            continue

        filtered.append(job)
    return filtered


def matches_csv(results: list[MatchResult]) -> bytes:
    """Serialize match results as spreadsheet-safe UTF-8 CSV."""
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        [
            "Job Title",
            "Company",
            "Platform",
            "Location",
            "Match Score",
            "Selection Probability",
            "Confidence",
            "Posted Days Ago",
            "Job URL",
            "Match Summary",
            "Salary",
            "Salary Min (INR LPA)",
            "Salary Max (INR LPA)",
            "Salary Source",
            "Company Rating (out of 5)",
            "Company Rating Source",
        ]
    )
    for result in results:
        job = result.job
        values = [
            job.title,
            job.company,
            job.platform,
            job.location,
            result.score_percent,
            result.selection_probability,
            result.confidence,
            job.age_days if job.age_days is not None else "",
            job.url,
            result.justification,
            job.salary_text or job.salary,
            job.salary_min_lpa if job.salary_min_lpa is not None else "",
            job.salary_max_lpa if job.salary_max_lpa is not None else "",
            job.salary_source,
            job.company_rating if job.company_rating is not None else "",
            job.company_rating_source,
        ]
        safe_values = [
            "'" + value
            if isinstance(value, str)
            and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r"))
            else value
            for value in values
        ]
        writer.writerow(safe_values)
    return output.getvalue().encode("utf-8-sig")


def build_search_keywords(profile: UserProfile, limit: int = 4) -> List[str]:
    """Generate a diverse set of search keywords from the profile.

    Instead of a single keyword (the first title/skill), we build a small
    ranked pool that covers the candidate's preferred titles, core skills,
    seniority-adjusted titles, and title+skill combinations. This makes the
    search dramatically smarter and more likely to surface relevant roles.
    """
    titles = [t for t in (profile.preferred_job_titles or []) if t]
    skills = [s for s in (profile.core_skills or []) if s]
    seniority = (profile.seniority_level or "").strip().lower()

    keywords: List[str] = []

    # 1. Preferred job titles (highest priority).
    keywords.extend(titles)

    # 2. Seniority-prefixed titles, e.g. "Senior Python Developer".
    if seniority and seniority not in ("junior", "fresher", "entry"):
        prefix = "senior" if seniority in ("senior", "lead", "architect", "manager") else seniority
        for t in titles:
            if not t.lower().startswith(prefix):
                keywords.append(f"{prefix} {t}")

    # 3. Core skills (as standalone queries).
    keywords.extend(skills)

    # 4. Title + top-skill combos for precision (only if we have both).
    if titles and skills:
        top_skill = skills[0]
        for t in titles[:2]:
            combo = f"{t} {top_skill}"
            if combo.lower() not in {k.lower() for k in keywords}:
                keywords.append(combo)

    # Deduplicate case-insensitively, preserving order.
    seen = set()
    unique: List[str] = []
    for kw in keywords:
        key = kw.strip().lower()
        if key and key not in seen:
            seen.add(key)
            unique.append(kw.strip())

    # Fallback so callers always get at least one keyword.
    if not unique:
        unique = ["software engineer"]

    return unique[:limit]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def _primary_location(location: str) -> str:
    """First concrete place in a preference like "Bengaluru or Remote"."""
    for part in re.split(r",|/|\bor\b|\band\b|\|", location or "", flags=re.I):
        part = part.strip()
        if part and part.lower() != "remote":
            return part
    return ""


def _in_place(place: str) -> str:
    return f"-in-{_slug(place)}" if place else ""


# The job sites offered to every user: name -> search URL for (title, place, remote only).
JOB_SITES: Dict[str, Callable[[str, str, bool], str]] = {
    "Naukri": lambda t, p, r: f"https://www.naukri.com/{_slug(t)}-jobs{_in_place(p)}",
    "LinkedIn": lambda t, p, r: (
        f"https://www.linkedin.com/jobs/search/?keywords={quote_plus(t)}"
        f"&location={quote_plus(p) or 'India'}&f_TPR=r1209600" + ("&f_WT=2" if r else "")
    ),
    "Hirist": lambda t, p, r: f"https://www.hirist.tech/search/{_slug(t)}",
    "Shine": lambda t, p, r: f"https://www.shine.com/job-search/{_slug(t)}-jobs{_in_place(p)}",
    "Indeed": lambda t, p, r: f"https://in.indeed.com/jobs?q={quote_plus(t)}&l={quote_plus(p)}&fromage=14",
    "Monster": lambda t, p, r: f"https://www.monster.com/jobs/search?q={quote_plus(t)}&where={quote_plus(p)}",
    "Glassdoor": lambda t, p, r: (
        f"https://www.glassdoor.co.in/Job/jobs.htm?sc.keyword={quote_plus(t)}"
        + (f"&locKeyword={quote_plus(p)}" if p else "")
    ),
    "FoundIt": lambda t, p, r: (
        f"https://www.foundit.in/srp/results?query={quote_plus(t)}" + (f"&locations={quote_plus(p)}" if p else "")
    ),
    "Instahyre": lambda t, p, r: (
        f"https://www.instahyre.com/search-jobs/?q={quote_plus(t)}" + (f"&l={quote_plus(p)}" if p else "")
    ),
}
_DOMAINS = {
    "naukri.com": "Naukri", "linkedin.com": "LinkedIn", "hirist.tech": "Hirist", "hirist.com": "Hirist",
    "shine.com": "Shine", "indeed.com": "Indeed", "in.indeed.com": "Indeed", "monster.com": "Monster",
    "glassdoor.com": "Glassdoor", "glassdoor.co.in": "Glassdoor", "foundit.in": "FoundIt",
    "instahyre.com": "Instahyre",
}
_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}")


def normalise_site(entry: str) -> Optional[str]:
    """A known site's name, or the bare address of any other site a user typed
    ("https://www.reed.co.uk/jobs" -> "reed.co.uk"). ``None`` if it is neither."""
    text = (entry or "").strip().lower()
    for name in JOB_SITES:
        if text == name.lower():
            return name
    domain = re.sub(r"^https?://", "", text).split("/")[0].removeprefix("www.")
    if domain in _DOMAINS:
        return _DOMAINS[domain]
    return domain if _DOMAIN.fullmatch(domain) else None


def external_search_links(
    profile: UserProfile, limit: int = 2, sites: Optional[Sequence[str]] = None
) -> List[Dict[str, str]]:
    """Pre-filled searches on the chosen job sites (default: all of ``JOB_SITES``).

    Naukri, LinkedIn, Indeed, Glassdoor and the others block automated access
    (CAPTCHAs, Cloudflare challenges, login walls) and their terms forbid
    scraping. Opening their own search page with the candidate's titles and
    location, in the candidate's own browser, is reliable and allowed. Any job
    found there can be added under "My applications". A site the user added has
    no known search URL, so Google searches inside it instead.
    """
    keywords = [k for k in (profile.preferred_job_titles or [])[:limit] if k.strip()]
    if not keywords:
        keywords = build_search_keywords(profile, limit=limit)
    place = _primary_location(profile.preferred_location)
    remote = not place and "remote" in (profile.preferred_location or "").lower()
    links: List[Dict[str, str]] = []
    for kw in keywords:
        for site in JOB_SITES if sites is None else sites:
            if site in JOB_SITES:
                url = JOB_SITES[site](kw, place, remote)
            else:
                url = "https://www.google.com/search?q=" + quote_plus(
                    f'site:{site} "{kw}" {place or ("remote" if remote else "")}'.strip()
                )
            links.append({"keyword": kw, "site": site, "url": url})
    return links
