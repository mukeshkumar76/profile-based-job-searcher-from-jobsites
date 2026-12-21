"""FoundIt (formerly Monster India) job scraper.

FoundIt exposes a public search page at:
    https://www.foundit.in/search/{keyword}-jobs-in-{location}
The site is heavily bot-protected and frequently returns 403 to plain requests.
We use Selenium as the primary method and fall back to requests with retries.
"""

from __future__ import annotations

import logging
import re
from typing import List, Optional
from urllib.parse import quote_plus

from core.models import JobPosting, ScrapeResult, UserProfile
from core.scrapers.base import BaseJobScraper
from utils.web_utils import clean_text, days_since, fetch_html, parse_html, safe_text

logger = logging.getLogger(__name__)

FOUNDIT_BASE = "https://www.foundit.in"

# Browser-like headers to reduce the chance of being blocked.
FOUNDIT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": FOUNDIT_BASE,
}


class FoundItScraper(BaseJobScraper):
    platform_name = "FoundIt"

    def search(self, profile: UserProfile) -> ScrapeResult:
        result = ScrapeResult(platform=self.platform_name)
        try:
            keyword = self._build_keyword(profile)
            location = profile.preferred_location or "India"

            jobs: List[JobPosting] = []
            # Selenium first: FoundIt is heavily bot-protected.
            if self._driver is not None:
                sel_jobs, err = self._safe(self._search_selenium, keyword, location)
                if err:
                    result.errors.append(err)
                if sel_jobs:
                    jobs = sel_jobs

            if not jobs:
                # A 403 from the requests fallback is *expected* on this
                # bot-protected site when Selenium is the primary method.
                # Downgrade it to a debug note instead of a scary error.
                log_level = logging.DEBUG if self._driver is not None else logging.ERROR
                req_jobs, err = self._safe(
                    self._search_requests, keyword, location, log_level=log_level
                )
                if err:
                    if self._driver is not None and "403" in str(err):
                        logger.debug("FoundIt requests fallback blocked (403); Selenium is primary.")
                    else:
                        result.errors.append(err)
                if req_jobs:
                    jobs = req_jobs

            result.jobs = self._truncate(jobs)
        except Exception as exc:
            logger.exception("FoundIt search: unexpected error")
            result.errors.append(f"FoundIt unexpected error: {exc}")
        return result

    # ------------------------------------------------------------------
    def _build_keyword(self, profile: UserProfile) -> str:
        pool = (profile.preferred_job_titles or []) + (profile.core_skills or [])
        return pool[0] if pool else "software engineer"

    @staticmethod
    def _slugify(keyword: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", keyword.lower()).strip("-")

    def _build_url(self, keyword: str, location: str) -> str:
        slug = self._slugify(keyword)
        loc_slug = self._slugify(location)
        return f"{FOUNDIT_BASE}/search/{slug}-jobs-in-{loc_slug}"

    def _search_requests(self, keyword: str, location: str) -> List[JobPosting]:
        url = self._build_url(keyword, location)
        try:
            html = fetch_html(url, self._session, timeout=20, headers=FOUNDIT_HEADERS)
        except Exception as exc:
            raise RuntimeError(f"FoundIt fetch failed: {exc}")
        soup = parse_html(html)
        return self._parse_page(soup)

    def _search_selenium(self, keyword: str, location: str) -> List[JobPosting]:
        import time

        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC

        url = self._build_url(keyword, location)
        try:
            self._load_selenium_page(url)
        except Exception as exc:
            logger.debug("FoundIt Selenium page load issue: %s", exc)

        # Wait for job cards to actually render instead of a blind sleep.
        # This prevents a premature fallback to the (blocked) requests path
        # when the page is just slow to hydrate.
        try:
            WebDriverWait(self._driver, 15).until(
                EC.presence_of_element_located(
                    (By.CSS_SELECTOR, "div.job-card, div.jobCard, article.job, "
                     "div.job-row, div.jobRow, div.job-listing, "
                     "div.card, div.job-search-result, a[href*='/job/']")
                )
            )
        except Exception:
            logger.debug("FoundIt Selenium: job cards did not appear within 15s.")

        # Scroll to trigger lazy loading of job cards.
        for _ in range(3):
            try:
                self._driver.execute_script("window.scrollBy(0, 1000);")
            except Exception:
                pass
            time.sleep(1)
        soup = parse_html(self._driver.page_source or "")
        return self._parse_page(soup)

    def _parse_page(self, soup) -> List[JobPosting]:
        jobs: List[JobPosting] = []
        cards = soup.select(
            "div.job-card, div.jobCard, article.job, "
            "div.job-row, div.jobRow, div.job-listing, "
            "div.card, div.job-search-result, "
            "div[class*='job-card'], div[class*='jobCard'], "
            "div[class*='job-row'], div[class*='jobRow'], "
            "div[class*='job-listing'], div[class*='job-search-result']"
        )
        for card in cards:
            job = self._parse_card(card)
            if job and job.title:
                jobs.append(job)
        return jobs

    def _parse_card(self, card) -> Optional[JobPosting]:
        try:
            title_node = card.select_one(
                "a.jobTitle, .job-title, h2 a, .title a, .jobTitle"
            )
            company_node = card.select_one(
                "a.companyName, .company-name, .company, .comp-name"
            )
            link_node = card.select_one("a.jobTitle, a.job-title, h2 a, .title a")
            loc_node = card.select_one(
                "span.location, .location, .loc, .job-location"
            )
            time_node = card.select_one(
                "span.posted, .posted, .date, time, .job-date"
            )
            desc_node = card.select_one(
                "div.jobDesc, .job-desc, .jobDescription, .job-description"
            )

            title = clean_text(safe_text(title_node))
            company = clean_text(safe_text(company_node))
            url = (link_node.get("href") if link_node else "") or ""
            if url and not url.startswith("http"):
                url = FOUNDIT_BASE + url
            location = clean_text(safe_text(loc_node))
            posted_text = safe_text(time_node)
            age = days_since(posted_text)
            description = clean_text(safe_text(desc_node))

            # Fetch full description from the detail page if we have a URL
            # and no inline description.
            if not description and url:
                desc, _ = self._safe(self._fetch_description, url)
                if desc:
                    description = desc

            raw_metadata: dict = {"posted_text": posted_text}
            if not description:
                description = title
                raw_metadata["desc_is_title_only"] = True

            return self._enrich_market_details(
                JobPosting(
                    title=title,
                    company=company,
                    platform=self.platform_name,
                    url=url,
                    description=description,
                    location=location,
                    posted_days_ago=age,
                    raw_metadata=raw_metadata,
                ),
                source_text=safe_text(card),
                card=card,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("FoundIt card parse error: %s", exc)
            return None

    def _fetch_description(self, url: str) -> str:
        """Fetch the full job description from a FoundIt job detail page."""
        try:
            html = fetch_html(url, self._session, timeout=15)
            soup = parse_html(html)
            desc = soup.select_one(
                "div.job-desc, div.jobDescription, .job-description, "
                "div[class*='job-desc'], div[class*='description'], "
                "div.jobDetails, .job-detail-content"
            )
            return clean_text(safe_text(desc))
        except Exception:
            return ""
