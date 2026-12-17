"""Remote jobs from the Himalayas public API (https://himalayas.app/api).

Free to use, commercial use included, on these terms (see README > Compliance):
* show Himalayas as the source with a visible link back (the UI does this);
* every Apply button uses the job's ``applicationLink`` unchanged (it is the
  job URL here);
* expired jobs are removed (``expiryDate`` is checked);
* jobs must not be passed on to other job boards or aggregators.

An optional free API key (``HIMALAYAS_API_KEY``) raises the rate limit; without
one the shared public allowance applies. Results are cached for an hour, which
matches the API's own search cache.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, List, Optional

from config import HIMALAYAS_API_KEY, SEARCH_CACHE_TTL_SECONDS
from core.models import JobPosting, ScrapeResult, UserProfile
from core.prerank import is_india_preference, location_matches, title_relevance
from core.sources.base import JobSource, days_ago, describe_error, html_to_text
from utils.job_search import build_search_keywords

logger = logging.getLogger(__name__)

HIMALAYAS_SEARCH = "https://himalayas.app/jobs/api/search"
ATTRIBUTION_URL = "https://himalayas.app"
MIN_TITLE_RELEVANCE = 0.5


def _epoch_date(value: Any):
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _salary(item: dict) -> str:
    low, high = item.get("minSalary"), item.get("maxSalary")
    if not low and not high:
        return ""
    currency = item.get("currency") or ""
    period = item.get("salaryPeriod") or ""
    if low and high and low != high:
        amount = f"{int(low):,}-{int(high):,}"
    else:
        amount = f"{int(low or high):,}"
    return " ".join(p for p in (currency, amount, f"per {period}" if period else "") if p)


def parse_results(payload: dict, now: Optional[float] = None) -> List[JobPosting]:
    now = time.time() if now is None else now
    jobs: List[JobPosting] = []
    for item in (payload or {}).get("jobs", []) or []:
        title = " ".join((item.get("title") or "").split())
        url = item.get("applicationLink") or item.get("guid") or ""
        if not title or not url:
            continue
        try:
            if item.get("expiryDate") and int(item["expiryDate"]) < now:
                continue  # expired jobs must not be shown
        except (TypeError, ValueError):
            pass
        restrictions = [r for r in item.get("locationRestrictions") or [] if r]
        location = "Remote - " + ", ".join(restrictions) if restrictions else "Remote - Worldwide"
        posted = _epoch_date(item.get("pubDate"))
        jobs.append(
            JobPosting(
                title=title,
                company=item.get("companyName") or "",
                platform="Himalayas",
                url=url,
                description=html_to_text(item.get("description") or item.get("excerpt") or ""),
                location=location,
                posted_date=posted,
                posted_days_ago=days_ago(posted),
                salary=_salary(item),
                is_remote=True,
                source_type="aggregator",
                raw_metadata={"himalayas_guid": item.get("guid"), "seniority": item.get("seniority")},
            )
        )
    return jobs


class HimalayasSource(JobSource):
    platform_name = "Himalayas (remote)"

    def search(self, profile: UserProfile) -> ScrapeResult:
        result = ScrapeResult(platform=self.platform_name)
        if HIMALAYAS_API_KEY:
            self._session.headers["Authorization"] = f"Bearer {HIMALAYAS_API_KEY}"
        preferred = profile.preferred_location or ""
        country = "India" if is_india_preference(preferred) else ""
        seen = set()
        title_keywords = build_search_keywords(profile, limit=6)
        for keyword in build_search_keywords(profile, limit=3):
            params = {"q": keyword, "sort": "recent", "page": 1, "ai_training": "hide"}
            if country:
                params["country"] = country
            cache_key = f"himalayas:{keyword.lower()}:{country}"
            try:
                payload, _ = self.cached_fetch(
                    cache_key,
                    SEARCH_CACHE_TTL_SECONDS,
                    lambda p=params: self.get_json(HIMALAYAS_SEARCH, params=p),
                    health_key="api:himalayas",
                )
            except Exception as exc:  # noqa: BLE001 - degrade gracefully
                result.errors.append(f"Himalayas query '{keyword}' failed: {describe_error(exc)}")
                continue
            for job in parse_results(payload):
                if job.key in seen:
                    continue
                if not location_matches(job.location, True, preferred, self.config.include_remote):
                    continue
                # Himalayas' full-text search also matches descriptions; keep
                # only roles whose title fits what the candidate wants.
                if title_relevance(job.title, title_keywords, profile.core_skills) < MIN_TITLE_RELEVANCE:
                    continue
                seen.add(job.key)
                result.jobs.append(job)
        limit = self.config.max_jobs_per_platform
        result.jobs = result.jobs[:limit] if limit else result.jobs
        return result
