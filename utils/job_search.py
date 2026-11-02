"""Helpers for tailoring profile-based searches and exporting their results."""

from __future__ import annotations

import csv
import io

from core.models import MatchResult, UserProfile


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
