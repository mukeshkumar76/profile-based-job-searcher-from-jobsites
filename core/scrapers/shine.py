"""Shine job scraper.

Shine exposes a public search page at:
    https://www.shine.com/job-search/{keyword}-jobs-in-{location}

The site is server-rendered and returns 200 to plain requests, so requests is
the primary method. Job cards use CSS-module classes prefixed with
``jobCardNova_`` (e.g. ``jobCardNova_bigCard__W2xn3``). We match them with
attribute selectors (``div[class*='jobCardNova']``) so the scraper survives
hash changes between builds. Selenium is used only as a fallback.
"""

from __future__ import annotations

import logging
import re
import time
from typing import List, Optional
from urllib.parse import quote_plus

from core.models import JobPosting, ScrapeResult, UserProfile
from core.scrapers.base import BaseJobScraper
from utils.web_utils import clean_text, days_since, fetch_html, parse_html, safe_text

from config import SHINE_EMAIL, SHINE_PASSWORD
from utils.web_utils import login_to_site

logger = logging.getLogger(__name__)

SHINE_BASE = "https://www.shine.com"

# Shine is sensitive to the Sec-* client-hint headers that build_session()
# adds — those trigger its bot detection and return a stripped page with no
# job cards. We use minimal headers here and explicitly null out the Sec-*
# headers so requests removes them from the session (setting a header to None
# deletes it from the merged request).
SHINE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": SHINE_BASE,
    # Null out headers that trigger Shine's bot detection (Accept-Encoding is
    # the main culprit; the Sec-* client-hints also contribute).
    "Accept-Encoding": None,
    "Sec-Ch-Ua": None,
    "Sec-Ch-Ua-Mobile": None,
    "Sec-Ch-Ua-Platform": None,
    "Sec-Fetch-Dest": None,
    "Sec-Fetch-Mode": None,
    "Sec-Fetch-Site": None,
    "Sec-Fetch-User": None,
}

# Shine job cards use CSS-module classes prefixed with jobCardNova_.
# Attribute selectors (class*='...') survive hash changes between builds.
SHINE_CARD_SELECTORS = (
    "div[class*='jobCardNova_bigCard'], div[class*='jobCardNova_bigCard__'], "
    "div[class*='jobCardNova'], div[class*='job-card'], div[class*='jobCard'], "
    "article[class*='job'], div[class*='job-listing'], div[class*='jobRow']"
)


class ShineScraper(BaseJobScraper):
    platform_name = "Shine"

    def _ensure_logged_in(self):
        if not self._driver:
            return

        if not SHINE_EMAIL or not SHINE_PASSWORD:
            logger.warning("Shine login skipped: missing credentials.")
            return

        try:
            login_to_site(
                self._driver,
                "https://www.shine.com/login",
                "input[name='email']",
                "input[name='password']",
                "button[type='submit']",
                SHINE_EMAIL,
                SHINE_PASSWORD,
                wait_for_url_contains="shine.com",
            )
        except Exception as exc:
            logger.warning("Shine login failed: %s", exc)

    def search(self, profile: UserProfile) -> ScrapeResult:
        result = ScrapeResult(platform=self.platform_name)
        try:
            location = profile.preferred_location or "India"

            jobs: List[JobPosting] = []
            # Requests first: Shine is server-rendered and returns 200 to
            # plain requests, so this is fast and reliable.
            req_jobs, err = self._safe(self._multi_search, profile, self._search_requests, location)
            if err:
                result.errors.append(err)
            if req_jobs:
                jobs = req_jobs

            # Selenium fallback only if requests returned nothing.
            if not jobs and self._driver is not None:
                sel_jobs, err = self._safe(self._multi_search, profile, self._search_selenium, location)
                if err:
                    result.errors.append(err)
                if sel_jobs:
                    jobs = sel_jobs

            result.jobs = jobs
        except Exception as exc:
            logger.exception("Shine search: unexpected error")
            result.errors.append(f"Shine unexpected error: {exc}")
        return result

    # ------------------------------------------------------------------
    @staticmethod
    def _slugify(keyword: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", keyword.lower()).strip("-")

    def _build_url(self, keyword: str, location: str) -> str:
        slug = self._slugify(keyword)
        loc_slug = self._slugify(location)
        return f"{SHINE_BASE}/job-search/{slug}-jobs-in-{loc_slug}"

    def _search_requests(self, keyword: str, location: str) -> List[JobPosting]:
        url = self._build_url(keyword, location)
        try:
            html = fetch_html(url, self._session, timeout=20, headers=SHINE_HEADERS)
        except Exception as exc:
            raise RuntimeError(f"Shine fetch failed: {exc}")
        soup = parse_html(html)
        return self._parse_page(soup)

    def _search_selenium(self, keyword: str, location: str) -> List[JobPosting]:
        url = self._build_url(keyword, location)
        try:
            self._load_selenium_page(url)
        except Exception as exc:
            logger.debug("Shine Selenium page load issue: %s", exc)

        # Wait for job cards to render.
        try:
            from selenium.webdriver.common.by import By
            from selenium.webdriver.support.ui import WebDriverWait
            from selenium.webdriver.support import expected_conditions as EC

            WebDriverWait(self._driver, 15).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, SHINE_CARD_SELECTORS))
            )
        except Exception:
            logger.debug("Shine Selenium: job cards did not appear within 15s.")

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
        cards = soup.select(SHINE_CARD_SELECTORS)
        for card in cards:
            job = self._parse_card(card)
            if job and job.title:
                jobs.append(job)
        return jobs

    def _parse_card(self, card) -> Optional[JobPosting]:
        try:
            # Title: h3.jobCardNova_bigCardTopTitleHeading__* > a
            title_node = card.select_one(
                "h3[class*='jobCardNova_bigCardTopTitleHeading'] a, "
                "h3[class*='jobCardNova_bigCardTopTitle'] a, "
                "a[class*='jobCardNova_bigCardTopTitleHeading'], "
                "a.jobTitle, .job-title, h2 a, .title a, "
                "a[href*='/jobs/']"
            )
            # Company: span.jobCardNova_bigCardTopTitleName__*
            company_node = card.select_one(
                "span[class*='jobCardNova_bigCardTopTitleName'], "
                "a[class*='jobCardNova_bigCardTopTitleName'], "
                "a.companyName, .company-name, .company, .comp-name"
            )
            link_node = card.select_one(
                "h3[class*='jobCardNova_bigCardTopTitleHeading'] a, "
                "h3[class*='jobCardNova_bigCardTopTitle'] a, "
                "a[class*='jobCardNova_bigCardTopTitleHeading'], "
                "a.jobTitle, a.job-title, h2 a, .title a, "
                "a[href*='/jobs/']"
            )
            # Location: jobCardNova_bigCardCenterList__* / location spans
            loc_node = card.select_one(
                "span[class*='jobCardNova_bigCardCenterList'], "
                "span[class*='location'], span.location, .location, "
                ".loc, .job-location"
            )
            # Posted date: jobCardNova_postedData__*
            time_node = card.select_one(
                "span[class*='jobCardNova_postedData'], "
                "span.posted, .posted, .date, time, .job-date"
            )
            # Description: jobCardNova_bigCardCenter__* / job-desc
            desc_node = card.select_one(
                "div[class*='jobCardNova_bigCardCenter'], "
                "div.jobDesc, .job-desc, .jobDescription, .job-description"
            )

            title = clean_text(safe_text(title_node))
            company = clean_text(safe_text(company_node))
            url = (link_node.get("href") if link_node else "") or ""
            if url and not url.startswith("http"):
                url = SHINE_BASE + url
            location = clean_text(safe_text(loc_node))
            posted_text = safe_text(time_node)
            age = days_since(posted_text)
            description = clean_text(safe_text(desc_node))

            # Fetch full description from the detail page if we have a URL and
            # no inline description.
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
            logger.debug("Shine card parse error: %s", exc)
            return None

    def _fetch_description(self, url: str) -> str:
        """Fetch the full job description from a Shine job detail page."""
        try:
            html = fetch_html(url, self._session, timeout=15, headers=SHINE_HEADERS)
            soup = parse_html(html)
            desc = soup.select_one(
                "div[class*='jobCardNova_bigCardCenter'], "
                "div.jobDesc, .job-desc, .jobDescription, "
                "div[class*='job-description'], .job-details"
            )
            return clean_text(safe_text(desc))
        except Exception:
            return ""