"""Helpers for tailoring profile-based searches and exporting their results."""

from __future__ import annotations

import csv
import io

from core.models import JobPosting, MatchResult, UserProfile


def apply_search_preferences(
    profile: UserProfile, titles: str, skills: str, location: str
) -> None:
    """Apply non-empty user overrides to a resume-derived search profile."""
    parsed_titles = [item.strip() for item in titles.split(",") if item.strip()]
    parsed_skills = [item.strip() for item in skills.split(",") if item.strip()]
    if parsed_titles:
        profile.preferred_job_titles = parsed_titles
    if parsed_skills:
        profile.core_skills = parsed_skills
    if location.strip():
        profile.preferred_location = location.strip()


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
            job.salary_text,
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
