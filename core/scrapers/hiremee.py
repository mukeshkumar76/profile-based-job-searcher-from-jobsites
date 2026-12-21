"""HireMee job scraper.

HireMee (hiremee.co.in) is a server-rendered Laravel site. The public jobs
page at ``https://www.hiremee.co.in/jobs`` returns 200 to plain requests and
contains job cards in ``div.events__item`` containers with links like:

    https://hiremee.co.in/company/{company}/jobs-list/{title}-{id}

Search on HireMee is a POST form (with a CSRF token), so instead of fighting
the form we fetch the full server-rendered jobs page and filter the parsed
cards locally by keyword relevance. This is fast, reliable, and avoids CSRF
token handling. Selenium is used only as a fallback.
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

logger = logging.getLogger(__name__)

HIREMEE_BASE = "https://www.hiremee.co.in"
HIREMEE_JOBS_PAGE = f"{HIREMEE_BASE}/jobs"

# Browser-like headers to reduce the chance of being blocked.
HIREMEE_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": HIREMEE_BASE,
}

# HireMee job cards live in .events__item containers.
HIREMEE_CARD_SELECTORS = (
    "div.events__item, div[class*='events__item'], "
    "div[class*='job_list_render_section'] div[class*='job'], "
    "div[class*='job-card'], div[class*='jobCard']"
)


class HireMeeScraper(BaseJobScraper):
    platform_name = "HireMee"

    def search(self, profile: UserProfile) -> ScrapeResult:
        result = ScrapeResult(platform=self.platform_name)
        try:
            location = profile.preferred_location or "India"

            jobs: List[JobPosting] = []
            # Requests first: HireMee is server-rendered and returns 200.
            req_jobs, err = self._safe(self._search_requests, profile, location)
            if err:
                result.errors.append(err)
            if req_jobs:
                jobs = req_jobs

            # Selenium fallback only if requests returned nothing.
            if not jobs and self._driver is not None:
                sel_jobs, err = self._safe(self._search_selenium, profile, location)
                if err:
                    result.errors.append(err)
                if sel_jobs:
                    jobs = sel_jobs

            result.jobs = self._truncate(jobs)
        except Exception as exc:
            logger.exception("HireMee search: unexpected error")
            result.errors.append(f"HireMee unexpected error: {exc}")
        return result

    # ------------------------------------------------------------------
    def _search_requests(self, profile: UserProfile, location: str) -> List[JobPosting]:
        """Fetch the full jobs page and filter cards by keyword relevance."""
        try:
            html = fetch_html(HIREMEE_JOBS_PAGE, self._session, timeout=20, headers=HIREMEE_HEADERS)
        except Exception as exc:
            raise RuntimeError(f"HireMee fetch failed: {exc}")
        soup = parse_html(html)
        all_jobs = self._parse_page(soup)

        # Filter locally by the profile's search keywords (HireMee search is a
        # POST form with CSRF, so we filter the server-rendered list instead).
        keywords = self._build_search_keywords(profile)
        return self._filter_by_keywords(all_jobs, keywords)

    def _search_selenium(self, profile: UserProfile, location: str) -> List[JobPosting]:
        try:
            self._load_selenium_page(HIREMEE_JOBS_PAGE)
        except Exception as exc:
            logger.debug("HireMee Selenium page load issue: %s", exc)

        # Wait for job cards to render.
        try:
            from selenium.webdriver.common.by import By
            from selenium.webdriver.support.ui import WebDriverWait
            from selenium.webdriver.support import expected_conditions as EC

            WebDriverWait(self._driver, 15).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, HIREMEE_CARD_SELECTORS))
            )
        except Exception:
            logger.debug("HireMee Selenium: job cards did not appear within 15s.")

        for _ in range(3):
            try:
                self._driver.execute_script("window.scrollBy(0, 1000);")
            except Exception:
                pass
            time.sleep(1)
        soup = parse_html(self._driver.page_source or "")
        all_jobs = self._parse_page(soup)
        keywords = self._build_search_keywords(profile)
        return self._filter_by_keywords(all_jobs, keywords)

    @staticmethod
    def _filter_by_keywords(jobs: List[JobPosting], keywords: List[str]) -> List[JobPosting]:
        """Keep jobs whose title/description matches any search keyword."""
        if not keywords:
            return jobs
        patterns = [re.compile(re.escape(kw), re.I) for kw in keywords]
        matched: List[JobPosting] = []
        for job in jobs:
            haystack = f"{job.title} {job.description} {job.company}"
            if any(p.search(haystack) for p in patterns):
                matched.append(job)
        return matched

    def _parse_page(self, soup) -> List[JobPosting]:
        jobs: List[JobPosting] = []
        cards = soup.select(HIREMEE_CARD_SELECTORS)
        for card in cards:
            job = self._parse_card(card)
            if job and job.title:
                jobs.append(job)
        return jobs

    def _parse_card(self, card) -> Optional[JobPosting]:
        try:
            # Title + company are in an h3.events__title like:
            #   "Technical Illustrator <small> - Vee Technologies</small>"
            title_node = card.select_one("h3.events__title, .events__title, h3 a, .title a")
            link_node = card.select_one("a[href*='jobs-list'], a.events__item-inner, a[href*='/company/']")

            title = ""
            company = ""
            if title_node:
                full = clean_text(safe_text(title_node))
                # Split "Title - Company" on the last " - " separator.
                if " - " in full:
                    title, company = full.rsplit(" - ", 1)
                else:
                    title = full

            url = (link_node.get("href") if link_node else "") or ""
            if url and not url.startswith("http"):
                url = HIREMEE_BASE + url

            # Location: "Job Location: <b>Bangalore</b>"
            loc_node = card.select_one("div.job-description span b, .job-description b")
            location = clean_text(safe_text(loc_node))

            # Posted date: "Posted Date: <b>08-04-2026</b>"
            posted_text = ""
            for span in card.select("div.job-description span"):
                text = clean_text(safe_text(span))
                if "Posted Date" in text:
                    m = re.search(r"Posted Date:\s*(.+)", text)
                    if m:
                        posted_text = m.group(1).strip()
                    break
            age = days_since(posted_text) if posted_text else None

            # Fetch the full job description from the detail page.
            # The div.job-description on the listing page only contains
            # metadata (location, posted date), not the actual job description.
            description = ""
            if url:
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
            logger.debug("HireMee card parse error: %s", exc)
            return None

    def _fetch_description(self, url: str) -> str:
        """Fetch the full job description from a HireMee job detail page."""
        if not url:
            return ""
        try:
            html = fetch_html(url, self._session, timeout=15, headers=HIREMEE_HEADERS)
            soup = parse_html(html)
            # HireMee detail pages use various selectors for the job description.
            desc = soup.select_one(
                "div.job-description, div[class*='job-desc'], "
                "div[class*='description'], div.jobDetails, "
                ".job-detail-content, div#jobDescription"
            )
            if desc:
                return clean_text(safe_text(desc))
            # Fallback: look for the main content area.
            main = soup.select_one("main, div.content, div.container")
            if main:
                return clean_text(safe_text(main))
            return ""
        except Exception:
            return ""
