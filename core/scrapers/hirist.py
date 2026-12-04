"""Hirist job scraper.

Hirist (hirist.tech) is a Next.js SPA using Material UI. The search pages
follow the pattern:

    https://www.hirist.tech/jobs/search/{keyword}

The page is fully client-rendered (jobs load via XHR to
gladiator.hirist.tech), so Selenium is the primary method. We intercept the
XHR API response for direct JSON when possible, and fall back to parsing the
rendered MUI DOM. A requests-only fallback parses any server-rendered HTML
when available.

Key robustness measures:
  * Multiple URL patterns tried in sequence.
  * Performance logging enabled in the Selenium driver so XHR responses
    can be intercepted for structured JSON data.
  * Course/learning cards are filtered out (Hirist shows courses alongside
    jobs in the same MUI Card containers).
  * Broad card selectors that look for job-like content rather than relying
    on specific CSS class names that change between builds.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import List, Optional

from core.models import JobPosting, ScrapeResult, UserProfile

from core.scrapers.base import BaseJobScraper
from utils.web_utils import clean_text, days_since, fetch_html, parse_html, safe_text

logger = logging.getLogger(__name__)

HIRIST_BASE = "https://www.hirist.tech"
HIRIST_JOB_PAGE = "https://www.hirist.tech/jobs/{id}.html"

# Browser-like headers to reduce the chance of being blocked.
HIRIST_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": HIRIST_BASE,
}

# URL patterns to try, in order of preference.
HIRIST_URL_PATTERNS = [
    "https://www.hirist.tech/jobs/search/{keyword}",
    "https://www.hirist.tech/k/{keyword}",
    "https://www.hirist.tech/k/{keyword}-jobs",
]

# Selectors for job cards. We use broad attribute selectors that survive
# CSS-module hash changes between builds.
HIRIST_CARD_SELECTORS = (
    "div.MuiCard-root, div[class*='MuiCard-root'], "
    "div[class*='job-card'], div[class*='jobCard'], "
    "div[class*='job-card-container'], div[class*='jobCardWrapper'], "
    "div[class*='job-listing'], div[class*='jobTuple'], "
    "a[href*='/jobs/']"
)

# Selectors that indicate a non-job card (course, learning, blog, etc.).
HIRIST_NON_JOB_SELECTORS = (
    "a[href*='/learning']",
    "a[href*='/course/']",
    "a[href*='/blog/']",
    "a[href*='/courses/']",
    "a[href*='/learning/']",
)


class HiristScraper(BaseJobScraper):
    platform_name = "Hirist"

    def search(self, profile: UserProfile) -> ScrapeResult:
        result = ScrapeResult(platform=self.platform_name)
        try:
            location = profile.preferred_location or "India"

            jobs: List[JobPosting] = []
            # Selenium first: Hirist is a client-rendered SPA.
            if self._driver is not None:
                sel_jobs, err = self._safe(self._search_selenium, profile, location)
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
                    self._search_requests, profile, location, log_level=log_level
                )
                if err:
                    if self._driver is not None and "403" in str(err):
                        logger.debug("Hirist requests fallback blocked (403); Selenium is primary.")
                    else:
                        result.errors.append(err)
                if req_jobs:
                    jobs = req_jobs

            result.jobs = jobs
        except Exception as exc:
            logger.exception("Hirist search: unexpected error")
            result.errors.append(f"Hirist unexpected error: {exc}")
        return result

    # ------------------------------------------------------------------
    @staticmethod
    def _slugify(keyword: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", keyword.lower()).strip("-")

    def _build_urls(self, keyword: str) -> List[str]:
        """Build multiple candidate search URLs to try in sequence."""
        slug = self._slugify(keyword)
        urls = []
        for pattern in HIRIST_URL_PATTERNS:
            urls.append(pattern.format(keyword=slug))
        return urls

    def _search_selenium(self, profile: UserProfile, location: str) -> List[JobPosting]:
        keywords = self._build_search_keywords(profile)
        keyword = keywords[0] if keywords else "software-engineer"
        urls = self._build_urls(keyword)

        for url in urls:
            try:
                self._load_selenium_page(url)
            except Exception as exc:
                logger.debug("Hirist Selenium page load issue for %s: %s", url, exc)

            # Try to intercept the XHR API response for direct JSON.
            api_jobs = self._try_intercept_api()
            if api_jobs:
                return api_jobs

            # Wait for client-side job cards to render (MUI cards).
            try:
                from selenium.webdriver.common.by import By
                from selenium.webdriver.support.ui import WebDriverWait
                from selenium.webdriver.support import expected_conditions as EC

                WebDriverWait(self._driver, 15).until(
                    EC.presence_of_element_located(
                        (By.CSS_SELECTOR, HIRIST_CARD_SELECTORS)
                    )
                )
            except Exception:
                logger.debug("Hirist Selenium: MUI job cards did not appear within 15s for %s.", url)

            # Scroll to trigger lazy loading of job cards.
            for _ in range(4):
                try:
                    self._driver.execute_script("window.scrollBy(0, 1200);")
                except Exception:
                    pass
                time.sleep(1)

            soup = parse_html(self._driver.page_source or "")
            jobs = self._parse_page(soup)
            if jobs:
                return jobs

        return []

    def _try_intercept_api(self) -> List[JobPosting]:
        """Try to read the gladiator.hirist.tech XHR response from the page.

        Hirist loads jobs via XHR to gladiator.hirist.tech. If the response is
        still in the browser's performance log, we can parse it directly for
        structured job data — much more reliable than DOM scraping.
        """
        try:
            logs = self._driver.get_log("performance")
        except Exception:
            return []
        jobs: List[JobPosting] = []
        for entry in logs:
            try:
                message = json.loads(entry.get("message", "{}"))
                params = message.get("params", {})
                response = params.get("response", {})
                url = response.get("url", "")
                if "gladiator.hirist.tech" not in url:
                    continue
                body = response.get("body", "")
                if not body:
                    continue
                data = json.loads(body)
                # The API may return a list or a dict with a list under a key.
                items = data if isinstance(data, list) else self._find_job_list(data)
                for item in items:
                    job = self._parse_api_item(item)
                    if job and job.title:
                        jobs.append(job)
            except Exception:
                continue
        return jobs

    @staticmethod
    def _find_job_list(data) -> List[dict]:
        """Recursively find a list of job-like dicts in an API response."""
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(value, list) and value and isinstance(value[0], dict):
                    # Heuristic: a list of dicts with a 'title' or 'jobTitle' key.
                    if any("title" in (item or {}) for item in value):
                        return value
                found = HiristScraper._find_job_list(value)
                if found:
                    return found
        elif isinstance(data, list):
            for item in data:
                found = HiristScraper._find_job_list(item)
                if found:
                    return found
        return []

    def _parse_api_item(self, item: dict) -> Optional[JobPosting]:
        try:
            title = clean_text(str(item.get("title") or item.get("jobTitle") or ""))
            if not title:
                return None
            company = clean_text(str(item.get("company") or item.get("companyName") or ""))
            job_id = str(item.get("id") or item.get("jobId") or "")
            url = str(item.get("url") or item.get("jobUrl") or "")
            if not url and job_id:
                url = HIRIST_JOB_PAGE.format(id=job_id)
            if url and not url.startswith("http"):
                url = HIRIST_BASE + url
            location = clean_text(str(item.get("location") or item.get("city") or ""))
            description = clean_text(str(item.get("description") or item.get("jobDescription") or ""))
            posted_text = clean_text(str(item.get("postedOn") or item.get("postedDate") or ""))
            age = days_since(posted_text) if posted_text else None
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
                source_text=json.dumps(item),
                structured_data=item,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Hirist API item parse error: %s", exc)
            return None

    def _search_requests(self, profile: UserProfile, location: str) -> List[JobPosting]:
        keywords = self._build_search_keywords(profile)
        keyword = keywords[0] if keywords else "software-engineer"
        urls = self._build_urls(keyword)

        for url in urls:
            try:
                html = fetch_html(url, self._session, timeout=20, headers=HIRIST_HEADERS)
            except Exception as exc:
                logger.debug("Hirist requests fetch failed for %s: %s", url, exc)
                continue
            soup = parse_html(html)
            jobs = self._parse_page(soup)
            if jobs:
                return jobs
        return []

    def _parse_page(self, soup) -> List[JobPosting]:
        jobs: List[JobPosting] = []
        cards = soup.select(HIRIST_CARD_SELECTORS)
        for card in cards:
            # Skip non-job cards (courses, learning, blog posts).
            if self._is_non_job_card(card):
                continue
            job = self._parse_html_card(card)
            if job and job.title:
                jobs.append(job)
        return jobs

    @staticmethod
    def _is_non_job_card(card) -> bool:
        """Check if a card is a course/learning/blog card, not a job card."""
        for sel in HIRIST_NON_JOB_SELECTORS:
            if card.select_one(sel):
                return True
        # Also check if the card text contains course/learning indicators.
        text = safe_text(card).lower()
        if any(kw in text for kw in ("course", "learning", "certificate", "programme", "program")):
            # But only flag as non-job if there's no job-like content.
            if not any(kw in text for kw in ("apply", "job", "hiring", "salary", "experience")):
                return True
        return False

    def _parse_html_card(self, card) -> Optional[JobPosting]:
        try:
            # Look for a job link — must point to /jobs/ or a job detail page.
            link_node = card.select_one(
                "a[href*='/jobs/'], a.job-title, a.title, .title a, "
                "a.jobTitle, a[href*='/job/'], a.MuiTypography-root"
            )
            if link_node:
                href = link_node.get("href") or ""
                # Skip non-job links.
                if any(seg in href for seg in ("/blog/", "/courses/", "/course/", "/learning", "/learning/")):
                    return None
            else:
                # No job link at all — not a job card.
                return None

            title_node = card.select_one(
                "a.job-title, .title a, h3 a, a.jobTitle, .jobTitle, "
                "a[href*='/jobs/'], .MuiTypography-h6 a, a.MuiTypography-root, "
                "h3, h4, h2"
            )
            company_node = card.select_one(
                ".company, .company-name, .comp-name, .companyName, "
                ".MuiTypography-body2, .MuiTypography-subtitle2, "
                "p[class*='company'], span[class*='company']"
            )
            link_node = card.select_one(
                "a[href*='/jobs/'], a.job-title, a.title, .title a, "
                "a.jobTitle, a[href*='/job/'], a.MuiTypography-root"
            )
            loc_node = card.select_one(
                ".location, .loc, .job-location, .MuiTypography-caption, "
                "span[class*='location'], p[class*='location']"
            )
            time_node = card.select_one(
                ".posted, .date, time, .job-date, .MuiTypography-caption, "
                "span[class*='posted'], span[class*='date']"
            )
            title = clean_text(safe_text(title_node))
            company = clean_text(safe_text(company_node))
            url = (link_node.get("href") if link_node else "") or ""
            if url and not url.startswith("http"):
                url = HIRIST_BASE + url
            location = clean_text(safe_text(loc_node))
            posted_text = safe_text(time_node)
            age = days_since(posted_text)

            # Try to fetch the full description; fall back to the title only.
            description = ""
            job_id = ""
            if url:
                m = re.search(r"/jobs/(\d+)", url)
                if m:
                    job_id = m.group(1)
            if job_id:
                description = self._fetch_description(job_id)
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
            logger.debug("Hirist HTML card parse error: %s", exc)
            return None

    def _fetch_description(self, job_id: str) -> str:
        if not job_id:
            return ""
        try:
            html = fetch_html(HIRIST_JOB_PAGE.format(id=job_id), self._session, 15)
            soup = parse_html(html)
            desc = soup.select_one(".job-desc, .jobdescription, .job-details, div[class*='description']")
            return clean_text(safe_text(desc))
        except Exception:
            return ""
