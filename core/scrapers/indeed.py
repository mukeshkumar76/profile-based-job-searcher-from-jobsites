"""Indeed job scraper.

Indeed blocks direct RSS/API access (403). We use Selenium to render the
public jobs search page at the URL pattern:
    https://in.indeed.com/jobs?q={keyword}&l={location}&sort=date
and parse the job cards from the rendered HTML. A requests-only fallback is
kept for environments where Selenium is unavailable.

Note: ``www.indeed.com`` redirects to the country-specific domain (e.g.
``in.indeed.com`` for India) and drops query parameters on the root path,
so we target the ``/jobs`` endpoint on the India domain directly.
"""

from __future__ import annotations

import logging
import time
from typing import List, Optional
from urllib.parse import quote_plus, urljoin

from core.models import JobPosting, ScrapeResult, UserProfile
from core.scrapers.base import BaseJobScraper
from utils.web_utils import clean_text, days_since, fetch_html, parse_html, safe_text
from config import INDEED_EMAIL, INDEED_PASSWORD
from utils.web_utils import login_to_site

logger = logging.getLogger(__name__)

INDEED_SEARCH = "https://in.indeed.com/jobs"
INDEED_BASE = "https://in.indeed.com"

AGENCY_HINTS = ("staffing", "consultancy", "recruitment", "recruiter", "agency")

# Browser-like headers to reduce the chance of being blocked.
INDEED_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": INDEED_BASE,
}


class IndeedScraper(BaseJobScraper):
    platform_name = "Indeed"

    def _ensure_logged_in(self):
        if not self._driver:
            return
        if not INDEED_EMAIL or not INDEED_PASSWORD:
            return
        login_to_site(
            self._driver,
            "https://secure.indeed.com/auth",
            "input[name='email']",
            "input[name='password']",
            "button[type='submit']",
            INDEED_EMAIL,
            INDEED_PASSWORD,
            wait_for_url_contains="indeed.com",
        )

    def search(self, profile: UserProfile) -> ScrapeResult:
        result = ScrapeResult(platform=self.platform_name)
        try:
            keyword = self._build_keyword(profile)
            location = profile.preferred_location or "India"

            # Primary: Selenium rendering of the public search page.
            jobs: List[JobPosting] = []
            if self._driver is not None:
                selenium_jobs, err = self._safe(self._search_selenium, keyword, location)
                if err:
                    result.errors.append(err)
                if selenium_jobs:
                    jobs = selenium_jobs

            # Fallback: requests-only (likely blocked, but kept for resilience).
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
                        logger.debug("Indeed requests fallback blocked (403); Selenium is primary.")
                    else:
                        result.errors.append(err)
                if req_jobs:
                    jobs = req_jobs

            result.jobs = self._truncate(jobs)
        except Exception as exc:
            logger.exception("Indeed search: unexpected error")
            result.errors.append(f"Indeed unexpected error: {exc}")
        return result

    # ------------------------------------------------------------------
    def _build_keyword(self, profile: UserProfile) -> str:
        pool = (profile.preferred_job_titles or []) + (profile.core_skills or [])
        return pool[0] if pool else "software engineer"

    def _build_url(self, keyword: str, location: str) -> str:
        """Build the Indeed search URL per the user-specified pattern."""
        return (
            f"{INDEED_SEARCH}?q={quote_plus(keyword)}"
            f"&l={quote_plus(location)}&sort=date"
        )

    def _search_selenium(self, keyword: str, location: str) -> List[JobPosting]:
        url = self._build_url(keyword, location)
        try:
            self._load_selenium_page(url)
        except Exception as exc:
            logger.debug("Indeed Selenium page load issue: %s", exc)
        time.sleep(5)
        # Scroll to trigger lazy loading of job cards.
        for _ in range(3):
            try:
                self._driver.execute_script("window.scrollBy(0, 1000);")
            except Exception:
                pass
            time.sleep(1)
        page_source = self._driver.page_source
        if not page_source:
            logger.warning("Indeed Selenium: page_source was empty/None")
            return []
        soup = parse_html(page_source)
        return self._parse_page(soup)

    def _search_requests(self, keyword: str, location: str) -> List[JobPosting]:
        url = self._build_url(keyword, location)
        try:
            html = fetch_html(url, self._session, timeout=20, headers=INDEED_HEADERS)
        except Exception as exc:
            raise RuntimeError(f"Indeed fetch failed: {exc}")
        soup = parse_html(html)
        return self._parse_page(soup)

    def _parse_page(self, soup) -> List[JobPosting]:
        """Parse job cards from the rendered Indeed search page."""
        jobs: List[JobPosting] = []
        # Indeed uses various card selectors across versions. We match only the
        # outer card containers (not the inner title links) to avoid duplicates.
        cards = soup.select(
            "div.cardOutline, div.result, div.tapItem, "
            "div.job_seen, div.jobCard, div.css-1m4cuuf, "
            "div.css-jbuxx0, li.css-5lfss"
        )
        for card in cards:
            job = self._parse_card(card)
            if job and job.title:
                jobs.append(job)
        return jobs

    def _parse_card(self, card) -> Optional[JobPosting]:
        try:
            title_node = card.select_one(
                "a.jcs-JobTitle, h2.jobTitle, .jobTitle, a[id^='job_'], "
                "a[data-jk], span[title]"
            )
            company_node = card.select_one(
                "span.companyName, .companyName, .company, "
                "div.company_location span:first-child"
            )
            loc_node = card.select_one(
                "span.companyLocation, .companyLocation, .location, "
                "div[data-testid='text-location']"
            )
            time_node = card.select_one(
                "span.date, .date, time, span[data-testid='date']"
            )
            title = clean_text(safe_text(title_node))
            # Fallback: use the title attribute if text is empty.
            if not title and title_node:
                title = clean_text(title_node.get("title", ""))
            company = clean_text(safe_text(company_node))
            link_node = card.select_one(
                "a.jcs-JobTitle, a[id^='job_'], a.jobtitle, a[data-jk]"
            )
            url = (link_node.get("href") if link_node else "") or ""
            if url and not url.startswith("http"):
                url = urljoin(INDEED_BASE, url)
            location = clean_text(safe_text(loc_node))
            posted_text = safe_text(time_node)
            age = days_since(posted_text)
            agency = self._detect_agency(company)

            # Fetch full description if we have a URL.
            description = title
            if url:
                desc, _ = self._safe(self._fetch_description, url)
                if desc:
                    description = desc

            return self._enrich_market_details(
                JobPosting(
                    title=title,
                    company=company,
                    platform=self.platform_name,
                    url=url,
                    description=description,
                    location=location,
                    posted_days_ago=age,
                    is_agency=agency,
                    agency_name=company if agency else None,
                    raw_metadata={"posted_text": posted_text},
                ),
                source_text=safe_text(card),
                card=card,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Indeed card parse error: %s", exc)
            return None

    def _fetch_description(self, url: str) -> str:
        """Fetch the full job description from an Indeed job detail page."""
        try:
            html = fetch_html(url, self._session, timeout=15)
            soup = parse_html(html)
            desc = soup.select_one(
                "div#jobDescriptionText, div.jobsearch-JobComponent-description, "
                "div.jobDescriptionText, #jobDescriptionText"
            )
            return clean_text(safe_text(desc))
        except Exception:
            return ""

    @staticmethod
    def _detect_agency(company: str) -> bool:
        if not company:
            return False
        lowered = company.lower()
        return any(hint in lowered for hint in AGENCY_HINTS)