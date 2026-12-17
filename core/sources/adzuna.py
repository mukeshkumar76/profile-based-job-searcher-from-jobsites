"""Adzuna job-search API (licensed aggregator, free developer key).

Docs: https://developer.adzuna.com. Adzuna's terms require attribution, which
the UI shows whenever Adzuna results are displayed. Descriptions are short
snippets, so the ghost filter skips its description-quality heuristics for
these jobs (flagged via ``raw_metadata["description_is_snippet"]``).
"""

from __future__ import annotations

import logging
from typing import List

from config import (
    ADZUNA_APP_ID,
    ADZUNA_APP_KEY,
    ADZUNA_COUNTRY,
    SEARCH_CACHE_TTL_SECONDS,
)
from core.models import JobPosting, ScrapeResult, UserProfile
from core.prerank import title_relevance
from core.sources.base import JobSource, days_ago, html_to_text, parse_iso_date
from utils.job_search import build_search_keywords

logger = logging.getLogger(__name__)

# Adzuna also matches words inside descriptions; keep roles whose title fits.
MIN_TITLE_RELEVANCE = 0.5
ADZUNA_SEARCH = "https://api.adzuna.com/v1/api/jobs/{country}/search/1"
_CURRENCY = {"in": "₹", "gb": "£", "us": "$", "sg": "S$", "au": "A$", "ca": "C$"}


def is_configured() -> bool:
    return bool(ADZUNA_APP_ID and ADZUNA_APP_KEY)


def _format_salary(item: dict, country: str) -> str:
    low, high = item.get("salary_min"), item.get("salary_max")
    if not low and not high:
        return ""
    symbol = _CURRENCY.get(country, "")
    if low and high and int(low) != int(high):
        text = f"{symbol}{int(low):,}-{symbol}{int(high):,} per year"
    else:
        text = f"{symbol}{int(low or high):,} per year"
    if str(item.get("salary_is_predicted")) == "1":
        text += " (Adzuna estimate)"
    return text


def parse_results(payload: dict, country: str = ADZUNA_COUNTRY) -> List[JobPosting]:
    jobs: List[JobPosting] = []
    for item in (payload or {}).get("results", []) or []:
        title = html_to_text(item.get("title", ""))
        url = item.get("redirect_url", "")
        if not title or not url:
            continue
        posted = parse_iso_date(item.get("created"))
        location = (item.get("location") or {}).get("display_name", "")
        description = html_to_text(item.get("description", ""))
        jobs.append(
            JobPosting(
                title=title,
                company=(item.get("company") or {}).get("display_name", ""),
                platform="Adzuna",
                url=url,
                description=description,
                location=location,
                posted_date=posted,
                posted_days_ago=days_ago(posted),
                salary=_format_salary(item, country),
                is_remote="remote" in f"{title} {location} {description}".lower(),
                source_type="aggregator",
                raw_metadata={"description_is_snippet": True, "adzuna_id": item.get("id")},
            )
        )
    return jobs


class AdzunaSource(JobSource):
    platform_name = "Adzuna"

    def search(self, profile: UserProfile) -> ScrapeResult:
        result = ScrapeResult(platform=self.platform_name)
        if not is_configured():
            result.errors.append(
                "Adzuna skipped: set ADZUNA_APP_ID and ADZUNA_APP_KEY (free at developer.adzuna.com)."
            )
            return result

        location = (profile.preferred_location or "").strip()
        remote_only = location.lower() == "remote"
        seen = set()
        title_keywords = build_search_keywords(profile, limit=6)
        for keyword in build_search_keywords(profile, limit=3):
            params = {
                "app_id": ADZUNA_APP_ID,
                "app_key": ADZUNA_APP_KEY,
                "what": f"{keyword} remote" if remote_only else keyword,
                "results_per_page": 20,
                "max_days_old": self.config.max_job_age_days,
                "sort_by": "date",
                "content-type": "application/json",
            }
            if location and not remote_only:
                params["where"] = location.replace(" or Remote", "").replace("Remote", "").strip(" ,/")
            cache_key = f"adzuna:{ADZUNA_COUNTRY}:{params['what']}:{params.get('where', '')}:{params['max_days_old']}"
            try:
                payload = self.storage.cache_get(cache_key)
                if payload is None:
                    payload = self.get_json(
                        ADZUNA_SEARCH.format(country=ADZUNA_COUNTRY), params=params
                    )
                    self.storage.cache_set(cache_key, payload, SEARCH_CACHE_TTL_SECONDS)
            except Exception as exc:  # noqa: BLE001 - degrade gracefully
                # Never echo the request URL: it carries the API key.
                status = getattr(getattr(exc, "response", None), "status_code", "")
                result.errors.append(f"Adzuna query '{keyword}' failed {status}".strip())
                continue
            for job in parse_results(payload):
                if job.key in seen:
                    continue
                if title_relevance(job.title, title_keywords, profile.core_skills) < MIN_TITLE_RELEVANCE:
                    continue
                seen.add(job.key)
                result.jobs.append(job)

        limit = self.config.max_jobs_per_platform
        result.jobs = result.jobs[:limit] if limit else result.jobs
        return result
