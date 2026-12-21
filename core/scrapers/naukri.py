"""Naukri job scraper.

Naukri's JSON API is blocked for unauthenticated requests. We use Selenium to
render the public HTML search page at the URL pattern:
    https://www.naukri.com/{keyword}-jobs?k={keyword}&experience={exp}
and parse the job cards from the rendered HTML. The agency filter is applied
at the data level using Naukri's consultancy/agency indicators.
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
from config import NAUKRI_EMAIL, NAUKRI_PASSWORD
from utils.web_utils import login_to_site

logger = logging.getLogger(__name__)

NAUKRI_BASE = "https://www.naukri.com"

AGENCY_HINTS = ("consultancy", "staffing", "recruitment", "hr solutions")

# Browser-like headers to reduce the chance of being blocked.
NAUKRI_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": NAUKRI_BASE,
}


class NaukriScraper(BaseJobScraper):
    platform_name = "Naukri"

    def _ensure_logged_in(self):
        if not self._driver:
            return

        if not NAUKRI_EMAIL or not NAUKRI_PASSWORD:
            logger.warning("Naukri login skipped: missing credentials.")
            return

        try:
            login_to_site(
                self._driver,
                "https://www.naukri.com/nlogin/",
                "input[name='email']",
                "input[name='password']",
                "button[type='submit']",
                NAUKRI_EMAIL,
                NAUKRI_PASSWORD,
                wait_for_url_contains="naukri.com",
            )
        except Exception as exc:
            logger.warning("Naukri login failed: %s", exc)
    
    def search(self, profile: UserProfile) -> ScrapeResult:
        result = ScrapeResult(platform=self.platform_name)
        try:
            keyword = self._build_keyword(profile)
            experience = self._build_experience(profile)
            location = profile.preferred_location or "India"

            # Primary: Selenium rendering of the public search page.
            jobs: List[JobPosting] = []
            if self._driver is not None:
                selenium_jobs, err = self._safe(self._search_selenium, keyword, experience, location)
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
                    self._search_requests, keyword, experience, location,
                    log_level=log_level,
                )
                if err:
                    if self._driver is not None and "403" in str(err):
                        logger.debug("Naukri requests fallback blocked (403); Selenium is primary.")
                    else:
                        result.errors.append(err)
                if req_jobs:
                    jobs = req_jobs

            result.jobs = self._truncate(jobs)
        except Exception as exc:
            logger.exception("Naukri search: unexpected error")
            result.errors.append(f"Naukri unexpected error: {exc}")
        return result

    # ------------------------------------------------------------------
    def _build_keyword(self, profile: UserProfile) -> str:
        pool = (profile.preferred_job_titles or []) + (profile.core_skills or [])
        return pool[0] if pool else "software engineer"

    @staticmethod
    def _build_experience(profile: UserProfile) -> str:
        """Convert years of experience to Naukri's experience filter format.

        Naukri uses a range like '20' for 20+ years. We map the candidate's
        total experience to the closest filter bucket.
        """
        years = int(profile.years_of_experience or 0)
        if years <= 0:
            return ""
        # Naukri experience filter accepts a single number (min years).
        return str(years)

    @staticmethod
    def _slugify(keyword: str) -> str:
        """Convert a keyword to a URL slug (e.g. 'java architect' -> 'java-architect')."""
        return re.sub(r"[^a-z0-9]+", "-", keyword.lower()).strip("-")

    def _build_url(self, keyword: str, experience: str, location: str) -> str:
        """Build the Naukri search URL per the user-specified pattern."""
        slug = self._slugify(keyword)
        params = [f"k={quote_plus(keyword)}"]
        if experience:
            params.append(f"experience={experience}")
        if location:
            params.append(f"l={quote_plus(location)}")
        return f"{NAUKRI_BASE}/{slug}-jobs?" + "&".join(params)

    def _search_selenium(self, keyword: str, experience: str, location: str) -> List[JobPosting]:
        url = self._build_url(keyword, experience, location)
        try:
            self._load_selenium_page(url)
        except Exception as exc:
            logger.debug("Naukri Selenium page load issue: %s", exc)
        time.sleep(5)
        # Scroll to trigger lazy loading of job cards.
        for _ in range(3):
            try:
                self._driver.execute_script("window.scrollBy(0, 1000);")
            except Exception:
                pass
            time.sleep(1)
        soup = parse_html(self._driver.page_source or "")
        return self._parse_page(soup)

    def _search_requests(self, keyword: str, experience: str, location: str) -> List[JobPosting]:
        url = self._build_url(keyword, experience, location)
        try:
            html = fetch_html(url, self._session, timeout=20, headers=NAUKRI_HEADERS)
        except Exception as exc:
            raise RuntimeError(f"Naukri fetch failed: {exc}")
        soup = parse_html(html)
        return self._parse_page(soup)

    def _parse_page(self, soup) -> List[JobPosting]:
        """Parse job cards from the rendered Naukri search page."""
        jobs: List[JobPosting] = []
        # Naukri uses various card selectors across versions.
        cards = soup.select(
            "article.jobTuple, div.jobTuple, .job-card, "
            "div.srp-jobtuple-wrapper, article.srp-result, "
            "div.srp-result-content, .jobTupleLiq"
        )
        for card in cards:
            job = self._parse_card(card)
            if job and job.title:
                jobs.append(job)
        return jobs

    def _parse_card(self, card) -> Optional[JobPosting]:
        try:
            title_node = card.select_one(
                "a.title, .title a, h2 a, a.titlefw, .jobTupleTitle"
            )
            company_node = card.select_one(
                "a.compName, .companyName, .comp-name, .companyInfo, "
                "a.comp-dtls-wrap"
            )
            link_node = card.select_one("a.title, a.titlefw, .title a, h2 a")
            exp_node = card.select_one("span.exp, .experience, .expwdth")
            loc_node = card.select_one(
                "span.loc, .location, .locWd, .job-location"
            )
            time_node = card.select_one(
                "span.type, .job-date, time, .jobTupleFooter span:last-child, "
                "span[data-tpl-type='posted']"
            )
            desc_node = card.select_one(
                "span.job-desc, .job-desc, .jobDescription, "
                "div.job-description"
            )

            title = clean_text(safe_text(title_node))
            company = clean_text(safe_text(company_node))
            url = (link_node.get("href") if link_node else "") or ""
            if url and not url.startswith("http"):
                url = NAUKRI_BASE + url
            location = clean_text(safe_text(loc_node))
            posted_text = safe_text(time_node)
            age = days_since(posted_text)
            # NOTE: use the raw inline snippet (may be empty) so we can detect
            # when a description is missing and fetch the full detail page.
            description = clean_text(safe_text(desc_node))

            # Fetch full description if we have a URL and no inline description.
            if not description and url:
                desc, _ = self._safe(self._fetch_description, url)
                if desc:
                    description = desc

            # Last-resort fallback: keep the title so callers always get text,
            # but mark it as title-only so the ghost filter can treat the job
            # as "unverifiable content" rather than a genuine ghost signal.
            raw_metadata: dict = {"posted_text": posted_text}
            if not description:
                description = title
                raw_metadata["desc_is_title_only"] = True

            agency = self._detect_agency(company, {})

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
                    raw_metadata=raw_metadata,
                ),
                source_text=safe_text(card),
                card=card,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Naukri card parse error: %s", exc)
            return None

    def _fetch_description(self, url: str) -> str:
        """Fetch the full job description from a Naukri job detail page."""
        try:
            html = fetch_html(url, self._session, timeout=15)
            soup = parse_html(html)
            desc = soup.select_one(
                "div.job-desc, div.JDC, .jobDescription, "
                "div.dang-inner-html, .job-desc-content"
            )
            return clean_text(safe_text(desc))
        except Exception:
            return ""

    @staticmethod
    def _detect_agency(company: str, item: dict) -> bool:
        if item.get("isAgency") or item.get("consultancy"):
            return True
        if not company:
            return False
        lowered = company.lower()
        return any(hint in lowered for hint in AGENCY_HINTS)