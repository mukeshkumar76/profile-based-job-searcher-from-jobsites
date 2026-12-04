"""Abstract base class for all platform job scrapers."""

from __future__ import annotations

import abc
import logging
import time
from typing import Any, Callable, List, Optional

from config import AppConfig
from core.models import JobPosting, ScrapeResult, UserProfile
from utils.job_details import (
    extract_company_rating_from_card,
    extract_company_rating_from_mapping,
    extract_company_rating_from_text,
    extract_salary,
    extract_salary_from_mapping,
)
from utils.web_utils import (
    build_session,
    create_selenium_driver,
    detect_access_challenge,
    detect_login_wall,
)

logger = logging.getLogger(__name__)

# Cap on how many distinct keyword queries a single platform search will run.
# Keeps multi-keyword scraping fast while still covering the profile broadly.
MAX_SEARCH_KEYWORDS = 4

class BaseJobScraper(abc.ABC):
    """Common scaffolding: session/driver lifecycle, error capture, helpers."""

    platform_name: str = "Base"

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._session = build_session()
        self._driver = None
        if config.use_selenium:
            self._driver = create_selenium_driver(headless=config.headless)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    @abc.abstractmethod
    def search(self, profile: UserProfile) -> ScrapeResult:
        """Search the platform and return normalised job postings."""

    # ------------------------------------------------------------------
    # Smart keyword generation
    # ------------------------------------------------------------------
    def _build_search_keywords(self, profile: UserProfile) -> List[str]:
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

        return unique[:MAX_SEARCH_KEYWORDS]

    def _multi_search(
        self,
        profile: UserProfile,
        search_fn: Callable[[str, str], List[JobPosting]],
        location: str = "",
    ) -> List[JobPosting]:
        """Run a smart multi-keyword search and deduplicate by URL.

        ``search_fn(keyword, location)`` must return a list of ``JobPosting``
        for a single keyword query. Results are merged and deduplicated by URL
        (falling back to title+company when no URL is present), then truncated
        to the configured per-platform limit.
        """
        keywords = self._build_search_keywords(profile)
        location = location or profile.preferred_location or "India"

        merged: List[JobPosting] = []
        seen_urls = set()
        seen_keys = set()

        for kw in keywords:
            try:
                jobs = search_fn(kw, location) or []
            except Exception as exc:  # noqa: BLE001 - never crash the UI
                logger.debug("%s: keyword %r failed: %s", self.platform_name, kw, exc)
                continue

            for job in jobs:
                if not job or not job.title:
                    continue
                # Dedup key: prefer URL, else title+company.
                if job.url:
                    key = job.url.rstrip("/").lower()
                    if key in seen_urls:
                        continue
                    seen_urls.add(key)
                else:
                    key = f"{job.title.lower()}|{job.company.lower()}"
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                merged.append(job)

        return self._truncate(merged)

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------
    def _close(self) -> None:
        if self._driver is not None:
            try:
                self._driver.quit()
            except Exception:  # pragma: no cover
                pass
            self._driver = None
        try:
            self._session.close()
        except Exception:  # pragma: no cover
            pass

    def _load_selenium_page(self, url: str, settle_seconds: float = 3.0) -> str:
        """Load a page, with an optional human-verification wait for visible browsers."""
        import time

        last_challenge = None
        for attempt in range(2):
            try:
                self._driver.get(url)
            except Exception as exc:
                logger.debug("%s Selenium page load issue for %s: %s", self.platform_name, url, exc)
            time.sleep(settle_seconds)
            source = self._driver.page_source or ""
            last_challenge = (
                detect_access_challenge(source)
                or detect_login_wall(source, self._driver.current_url)
            )
            if not last_challenge:
                return source

            if self.config.manual_challenge_wait and not self.config.headless:
                logger.warning(
                    "%s requires human verification. Complete the CAPTCHA checkbox "
                    "or login in the Chrome window.",
                    self.platform_name,
                )
                deadline = time.monotonic() + max(30, self.config.challenge_wait_seconds)
                while time.monotonic() < deadline:
                    time.sleep(2)
                    source = self._driver.page_source or ""
                    still_blocked = (
                        detect_access_challenge(source)
                        or detect_login_wall(source, self._driver.current_url)
                    )
                    if not still_blocked:
                        logger.info("%s human verification completed.", self.platform_name)
                        return source
                raise RuntimeError(
                    f"{self.platform_name}: human verification was not completed "
                    f"within {self.config.challenge_wait_seconds} seconds"
                )

            if attempt == 0:
                try:
                    self._driver.refresh()
                except Exception:
                    pass
        raise RuntimeError(last_challenge or "Site access challenge detected")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self._close()
        return False

    def _safe(self, fn, *args, log_level: int = logging.ERROR, **kwargs):
        """Run ``fn`` capturing exceptions into a string instead of raising.

        ``log_level`` controls the severity of the log message. Use
        ``logging.DEBUG`` for expected / recoverable failures (e.g. a 403 from
        a bot-protected site when Selenium is the primary method) so the
        pipeline does not spam ERROR-level tracebacks for known conditions.
        """
        try:
            return fn(*args, **kwargs), None
        except Exception as exc:  # noqa: BLE001 - scrapers must not crash UI
            if log_level <= logging.DEBUG:
                logger.debug("%s: error in %s: %s", self.platform_name, fn.__name__, exc)
            else:
                logger.exception("%s: error in %s", self.platform_name, fn.__name__)
            return None, str(exc)

    def _truncate(self, jobs: List[JobPosting]) -> List[JobPosting]:
        if jobs is None or not jobs:
            return []
        limit = self.config.max_jobs_per_platform
        if limit and len(jobs) > limit:
            return jobs[:limit]
        return jobs

    def _enrich_market_details(
        self,
        job: JobPosting,
        source_text: str = "",
        card: Any = None,
        structured_data: Any = None,
    ) -> JobPosting:
        """Attach salary/rating details found in the board's listing content."""
        combined_text = "\n".join(
            part for part in (source_text, job.description) if part
        )
        structured_salary = extract_salary_from_mapping(structured_data)
        salary_text, min_lpa, max_lpa = (
            structured_salary
            if structured_salary is not None
            else extract_salary(combined_text)
        )
        if salary_text:
            job.salary_text = salary_text
            job.salary_min_lpa = min_lpa
            job.salary_max_lpa = max_lpa
            job.salary_source = self.platform_name

        rating = (
            extract_company_rating_from_mapping(structured_data)
            or extract_company_rating_from_card(card)
            or extract_company_rating_from_text(source_text)
        )
        if rating is not None:
            job.company_rating, job.company_rating_scale = rating
            job.company_rating_source = self.platform_name
        return job

    @staticmethod
    def _first_line(text: str, max_len: int = 600) -> str:
        if not text:
            return ""
        snippet = text.strip().split("\n")[0]
        return snippet[:max_len]