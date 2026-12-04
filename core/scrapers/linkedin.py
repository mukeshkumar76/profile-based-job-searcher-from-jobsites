"""LinkedIn job scraper.

LinkedIn serves job listings via a public JSON-backed jobs search endpoint that
does not require authentication for the first page of results. We attempt the
JSON path first and fall back to Selenium rendering of the public jobs search
page when the lightweight request is blocked. All access is read-only.
"""

from __future__ import annotations

import logging
import time
from typing import List, Optional
from urllib.parse import quote_plus

from core.models import JobPosting, ScrapeResult, UserProfile
from core.scrapers.base import BaseJobScraper
from utils.web_utils import clean_text, days_since, fetch_html, parse_html, safe_text

logger = logging.getLogger(__name__)

LINKEDIN_JOBS_API = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LINKEDIN_JOBS_PAGE = "https://www.linkedin.com/jobs/search/"

# Browser-like headers to reduce the chance of being blocked.
LINKEDIN_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.linkedin.com/jobs/",
    "X-Requested-With": "XMLHttpRequest",
}

# 14 days in seconds — matches the ghost filter's MAX_JOB_AGE_DAYS threshold.
LINKEDIN_F_TPR = "r1209600"


class LinkedInScraper(BaseJobScraper):
    platform_name = "LinkedIn"

    def search(self, profile: UserProfile) -> ScrapeResult:
        result = ScrapeResult(platform=self.platform_name)
        try:
            keywords = self._build_keywords(profile)
            location = profile.preferred_location or "India"

            # 1) Try the lightweight guest JSON endpoint.
            jobs, err = self._safe(self._search_api, keywords, location)
            if err:
                result.errors.append(err)
            if not jobs and self._driver is not None:
                # 2) Fall back to a rendered page via Selenium.
                jobs, err = self._safe(self._search_selenium, keywords, location)
                if err:
                    result.errors.append(err)

            result.jobs = self._truncate(jobs if jobs else [])
        except Exception as exc:
            logger.exception("LinkedIn search: unexpected error")
            result.errors.append(f"LinkedIn unexpected error: {exc}")
        return result

    # ------------------------------------------------------------------
    def _build_keywords(self, profile: UserProfile) -> str:
        """Build a single search keyword string from the profile.

        LinkedIn's jobs API accepts a single ``keywords`` parameter. We use the
        first preferred title as the primary keyword for a focused search.
        """
        titles = profile.preferred_job_titles or []
        skills = profile.core_skills or []
        pool = titles + skills
        if not pool:
            return "software engineer"
        return pool[0]

    def _search_api(self, keywords: str, location: str) -> List[JobPosting]:
        params = {
            "keywords": keywords,
            "location": location,
            "f_TPR": LINKEDIN_F_TPR,  # last 14 days — matches ghost filter age threshold
            "start": "0",
            "count": "25",
        }
        # Use explicit GET with params and browser-like headers.
        try:
            resp = self._session.get(
                LINKEDIN_JOBS_API,
                params=params,
                headers=LINKEDIN_HEADERS,
                timeout=20,
            )
            resp.raise_for_status()
            html = resp.text
        except Exception as exc:
            raise RuntimeError(f"LinkedIn API fetch failed: {exc}")

        soup = parse_html(html)
        cards = soup.select("li")
        jobs: List[JobPosting] = []
        for card in cards:
            job = self._parse_card(card)
            if job and job.title:
                jobs.append(job)
        return jobs

    def _search_selenium(self, keywords: str, location: str) -> List[JobPosting]:
        driver = self._driver
        url = f"{LINKEDIN_JOBS_PAGE}?keywords={quote_plus(keywords)}&location={quote_plus(location)}&f_TPR={LINKEDIN_F_TPR}"
        try:
            self._load_selenium_page(url)
        except Exception as exc:
            # Page load may time out on slow networks; still try to parse.
            logger.debug("LinkedIn Selenium page load issue: %s", exc)
        time.sleep(4)
        # Scroll to trigger lazy loading of job cards.
        for _ in range(3):
            try:
                driver.execute_script("window.scrollBy(0, 1200);")
            except Exception:
                pass
            time.sleep(1)
        soup = parse_html(driver.page_source or "")
        # Updated selectors for LinkedIn's current DOM structure.
        cards = soup.select(
            "div.jobs-search-results__list-item, "
            "li.jobs-search-results__list-item, "
            ".job-card-container, "
            "div[data-view='job-card'], "
            "li[data-view='job-card']"
        )
        jobs: List[JobPosting] = []
        for card in cards:
            job = self._parse_card(card)
            if job and job.title:
                jobs.append(job)
        return jobs

    def _parse_card(self, card) -> Optional[JobPosting]:
        try:
            title_node = card.select_one(
                "h3.base-search-card__title, a.job-card-list__title, "
                "span.job-card-search__title, h3.job-card-list__title"
            )
            company_node = card.select_one(
                "h4.base-search-card__subtitle, a.job-card-container__link, "
                ".job-card-container__company-name, h4.job-card-container__company-name"
            )
            link_node = card.select_one(
                "a.base-card__full-link, a.job-card-list__title, a"
            )
            location_node = card.select_one(
                "span.job-search-card__location, .job-card-container__metadata-item"
            )
            time_node = card.select_one("time, .job-search-card__listdate")

            title = clean_text(safe_text(title_node))
            company = clean_text(safe_text(company_node))
            url = ""
            if link_node:
                url = link_node.get("href", "") or ""
            location = clean_text(safe_text(location_node))
            posted_text = ""
            if time_node:
                posted_text = time_node.get("datetime", "") or safe_text(time_node)
            age = days_since(posted_text)

            description = self._fetch_description(url) if url else ""
            return self._enrich_market_details(
                JobPosting(
                    title=title,
                    company=company,
                    platform=self.platform_name,
                    url=url.split("?")[0] if url else "",
                    description=description or title,
                    location=location,
                    posted_days_ago=age,
                    raw_metadata={"posted_text": posted_text},
                ),
                source_text=safe_text(card),
                card=card,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("LinkedIn card parse error: %s", exc)
            return None

    def _fetch_description(self, url: str) -> str:
        if not url:
            return ""
        try:
            html = fetch_html(url, self._session, timeout=15)
            soup = parse_html(html)
            desc = soup.select_one(
                "div.description__text, .jobs-description__content, "
                ".show-more-less-html__markup, div.jobs-description-content"
            )
            return clean_text(safe_text(desc))
        except Exception:
            return ""
