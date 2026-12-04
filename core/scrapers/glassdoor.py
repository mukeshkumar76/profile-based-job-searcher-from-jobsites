"""Glassdoor job scraper.

Glassdoor is heavily JS-rendered and bot-protected. We use Selenium to render
the public jobs search page and parse the embedded JSON (``__NEXT_DATA__`` /
inline state) plus JSON-LD and DOM job cards. A requests-only fallback parses
the server-rendered HTML when available.

Key robustness measures:
  * Current search URL pattern (``/Job/jobs.htm`` with ``sc.keyword``).
  * Interstitial / bot-check detection so a blocked page is reported clearly
    instead of silently returning zero jobs.
  * Cookie-consent dismissal before waiting for job cards.
  * Embedded JSON extraction (most reliable on this React SPA) with JSON-LD
    and DOM-card fallbacks.
  * Full description fetching from job detail pages (like Indeed/Naukri).
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import List, Optional
from urllib.parse import quote_plus, urljoin

from core.models import JobPosting, ScrapeResult, UserProfile
from core.scrapers.base import BaseJobScraper
from utils.web_utils import clean_text, days_since, fetch_html, parse_html, safe_text
from config import GLASSDOOR_EMAIL, GLASSDOOR_PASSWORD
from utils.web_utils import login_to_site

logger = logging.getLogger(__name__)

GLASSDOOR_SEARCH = "https://www.glassdoor.com/Job/jobs.htm"
GLASSDOOR_BASE = "https://www.glassdoor.com"

AGENCY_HINTS = ("staffing", "consultancy", "recruitment", "recruiter", "agency")

# Browser-like headers to reduce the chance of being blocked.
GLASSDOOR_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": GLASSDOOR_BASE,
}

# Phrases that indicate a bot-check / interstitial page rather than results.
# NOTE: keep these specific — generic phrases like "something went wrong"
# appear in the page's i18n JS bundle and would cause false positives.
_BOT_CHECK_MARKERS = (
    "access denied",
    "are you a human",
    "captcha",
    "verify you are human",
    "unusual traffic",
    "robot check",
    "please enable cookies",
    "enable javascript",
)

# Job-card selectors across Glassdoor's current DOM versions.
_CARD_SELECTORS = (
    "li.react-job-listing, li.jl, li.jobListing, div.jobCard, "
    "div[data-test='job-link'], div[data-test='jobListing'], "
    "div[class*='JobCard'], div[class*='job-listing'], "
    "div[class*='jobListing'], li[class*='job-listing'], "
    "li[class*='jobListing'], a[href*='/job-listing/']"
)


class GlassdoorScraper(BaseJobScraper):
    platform_name = "Glassdoor"

    def _ensure_logged_in(self):
        if not self._driver:
            return
        if not GLASSDOOR_EMAIL or not GLASSDOOR_PASSWORD:
            return
        login_to_site(
            self._driver,
            "https://www.glassdoor.com/profile/login_input.htm",
            "input[name='username']",
            "input[name='password']",
            "button[type='submit']",
            GLASSDOOR_EMAIL,
            GLASSDOOR_PASSWORD,
            wait_for_url_contains="glassdoor.com",
        )

    def search(self, profile: UserProfile) -> ScrapeResult:
        result = ScrapeResult(platform=self.platform_name)
        try:
            keyword = self._build_keyword(profile)
            location = profile.preferred_location or "India"

            jobs: List[JobPosting] = []
            # Selenium first: Glassdoor is heavily bot-protected.
            if self._driver is not None:
                jobs, err = self._safe(self._search_selenium, keyword, location)
                if err:
                    result.errors.append(err)

            if not jobs:
                # A 403 from the requests fallback is *expected* on this
                # bot-protected site when Selenium is the primary method.
                # Downgrade it to a debug note instead of a scary error.
                log_level = logging.DEBUG if self._driver is not None else logging.ERROR
                jobs, err = self._safe(
                    self._search_requests, keyword, location, log_level=log_level
                )
                if err:
                    if self._driver is not None and "403" in str(err):
                        logger.debug("Glassdoor requests fallback blocked (403); Selenium is primary.")
                    else:
                        result.errors.append(err)

            result.jobs = self._truncate(jobs if jobs else [])
        except Exception as exc:
            logger.exception("Glassdoor search: unexpected error")
            result.errors.append(f"Glassdoor unexpected error: {exc}")
        return result

    # ------------------------------------------------------------------
    def _build_keyword(self, profile: UserProfile) -> str:
        pool = (profile.preferred_job_titles or []) + (profile.core_skills or [])
        return pool[0] if pool else "software engineer"

    def _build_url(self, keyword: str, location: str) -> str:
        return (
            f"{GLASSDOOR_SEARCH}?sc.keyword={quote_plus(keyword)}"
            f"&locT=C&locName={quote_plus(location)}&locId=0"
        )

    def _search_selenium(self, keyword: str, location: str) -> List[JobPosting]:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC

        url = self._build_url(keyword, location)
        try:
            self._load_selenium_page(url)
        except Exception as exc:
            logger.debug("Glassdoor Selenium page load issue: %s", exc)

        # Dismiss cookie-consent banner if present (it can block content).
        self._dismiss_cookie_banner()

        # Wait for job cards to actually render instead of a blind sleep.
        # This prevents a premature fallback to the (blocked) requests path
        # when the page is just slow to hydrate.
        try:
            WebDriverWait(self._driver, 15).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, _CARD_SELECTORS))
            )
        except Exception:
            logger.debug("Glassdoor Selenium: job cards did not appear within 15s.")

        # Scroll to trigger lazy loading of job cards.
        for _ in range(3):
            try:
                self._driver.execute_script("window.scrollBy(0, 1000);")
            except Exception:
                pass
            time.sleep(1)
        html = self._driver.page_source or ""
        return self._parse_page(html)

    def _dismiss_cookie_banner(self) -> None:
        """Click common cookie-consent buttons if present."""
        from selenium.webdriver.common.by import By

        selectors = (
            "button#onetrust-accept-btn-handler",
            "button[data-test='cookie-accept']",
            "button[aria-label*='Accept']",
            "button[aria-label*='accept']",
            "button:contains('Accept All')",
            "button:contains('Accept Cookies')",
            "button:contains('I Accept')",
            "button:contains('Got it')",
            "button:contains('Got It')",
        )
        for sel in selectors:
            try:
                btn = self._driver.find_element(By.CSS_SELECTOR, sel)
                btn.click()
                logger.debug("Glassdoor: dismissed cookie banner via %s", sel)
                return
            except Exception:
                continue

    def _search_requests(self, keyword: str, location: str) -> List[JobPosting]:
        url = self._build_url(keyword, location)
        try:
            html = fetch_html(url, self._session, timeout=20, headers=GLASSDOOR_HEADERS)
        except Exception as exc:
            raise RuntimeError(f"Glassdoor fetch failed: {exc}")
        return self._parse_page(html)

    def _parse_page(self, html: str) -> List[JobPosting]:
        if self._is_bot_check(html):
            logger.warning(
                "Glassdoor returned a bot-check / interstitial page; no jobs parsed."
            )
            return []

        soup = parse_html(html)
        jobs: List[JobPosting] = []

        # 1) Embedded JSON (__NEXT_DATA__ / inline state) — most reliable on
        #    this React SPA.
        jobs = self._parse_embedded_json(html)

        # 2) JSON-LD structured data (JobPosting and ItemList).
        if not jobs:
            for script in soup.select("script[type='application/ld+json']"):
                try:
                    data = json.loads(script.string or "{}")
                except (json.JSONDecodeError, TypeError):
                    continue
                items = data if isinstance(data, list) else [data]
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if item.get("@type") == "ItemList":
                        for entry in item.get("itemListElement", []):
                            if not isinstance(entry, dict):
                                continue
                            job = self._parse_jsonld(entry)
                            if job and job.title:
                                jobs.append(job)
                    elif item.get("@type") in ("JobPosting", "JobPostings"):
                        job = self._parse_jsonld(item)
                        if job and job.title:
                            jobs.append(job)

        # 3) Fallback to DOM cards.
        if not jobs:
            cards = soup.select(_CARD_SELECTORS)
            for card in cards:
                job = self._parse_card(card)
                if job and job.title:
                    jobs.append(job)

        if not jobs:
            logger.debug(
                "Glassdoor: no jobs parsed. Page title=%r, html_len=%d",
                soup.title.get_text(strip=True) if soup.title else "",
                len(html),
            )
        return jobs

    # ------------------------------------------------------------------
    def _is_bot_check(self, html: str) -> bool:
        """Return True if the page looks like a bot-check / interstitial.

        Only the visible text is checked — raw HTML contains script URLs
        (e.g. Cloudflare's ``/cdn-cgi/challenge-platform/``) that include
        the word "captcha" and would cause false positives.
        """
        if not html:
            return False
        soup = parse_html(html)
        text = (soup.get_text(" ", strip=True) or "").lower()
        return any(marker in text for marker in _BOT_CHECK_MARKERS)

    def _parse_embedded_json(self, html: str) -> List[JobPosting]:
        """Extract jobs from embedded JSON state (__NEXT_DATA__ / inline)."""
        jobs: List[JobPosting] = []

        # __NEXT_DATA__ script (Next.js apps).
        m = re.search(
            r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>',
            html,
            re.DOTALL | re.IGNORECASE,
        )
        if m:
            try:
                data = json.loads(m.group(1))
                jobs = self._walk_json_for_jobs(data)
            except (json.JSONDecodeError, TypeError) as exc:
                logger.debug("Glassdoor __NEXT_DATA__ parse error: %s", exc)

        # Generic inline JSON blobs containing job listings.
        if not jobs:
            for m in re.finditer(
                r'<script[^>]*type="application/json"[^>]*>(.*?)</script>',
                html,
                re.DOTALL | re.IGNORECASE,
            ):
                try:
                    data = json.loads(m.group(1))
                    jobs = self._walk_json_for_jobs(data)
                except (json.JSONDecodeError, TypeError):
                    continue
                if jobs:
                    break
        return jobs

    def _walk_json_for_jobs(self, data) -> List[JobPosting]:
        """Recursively walk a JSON structure looking for job-like objects."""
        jobs: List[JobPosting] = []
        if isinstance(data, dict):
            # A single job object.
            if self._looks_like_job(data):
                job = self._parse_jsonld(data)
                if job and job.title:
                    jobs.append(job)
            # Recurse into values.
            for value in data.values():
                jobs.extend(self._walk_json_for_jobs(value))
        elif isinstance(data, list):
            for item in data:
                jobs.extend(self._walk_json_for_jobs(item))
        return jobs

    @staticmethod
    def _looks_like_job(item: dict) -> bool:
        """Heuristic: does this dict look like a job posting?"""
        if not isinstance(item, dict):
            return False
        if item.get("@type") in ("JobPosting", "JobPostings"):
            return True
        # Common Glassdoor job fields.
        if "jobTitle" in item or "jobtitle" in item or "jobTitleText" in item:
            return True
        if "jobListingId" in item or "jobListing" in item:
            return True
        if "hiringOrganization" in item and "title" in item:
            return True
        # __NEXT_DATA__ jobview wrapper (header.jobTitleText).
        if "jobview" in item and isinstance(item.get("jobview"), dict):
            header = item["jobview"].get("header") or {}
            if header.get("jobTitleText"):
                return True
        # ItemList entry (name + url).
        if item.get("name") and item.get("url"):
            return True
        return False

    def _parse_jsonld(self, item: dict) -> Optional[JobPosting]:
        try:
            rating_data = item
            # Unwrap __NEXT_DATA__ jobview structure.
            if "jobview" in item and isinstance(item.get("jobview"), dict):
                jv = item["jobview"]
                header = jv.get("header") or {}
                job = jv.get("job") or {}
                item = {
                    "title": header.get("jobTitleText") or job.get("jobTitleText"),
                    "company": header.get("employerNameFromSearch")
                    or (header.get("employer") or {}).get("shortName")
                    or (header.get("employer") or {}).get("name"),
                    "url": header.get("seoJobLink") or header.get("jobLink"),
                    "location": header.get("locationName"),
                    "ageInDays": header.get("ageInDays"),
                    "description": " ".join(job.get("descriptionFragmentsText") or []),
                }

            title = clean_text(
                item.get("title")
                or item.get("jobTitle")
                or item.get("jobTitleText")
                or item.get("name")
                or ""
            )
            company = clean_text(
                (item.get("hiringOrganization") or {}).get("name")
                or item.get("companyName")
                or item.get("employerName")
                or ""
            )
            url = item.get("url") or item.get("jobLink") or ""
            location_obj = item.get("jobLocation") or {}
            if isinstance(location_obj, list):
                location_obj = location_obj[0] if location_obj else {}
            location = clean_text(
                (location_obj.get("address") or {}).get("addressLocality")
                or location_obj.get("city")
                or location_obj.get("locationName")
                or item.get("location")
                or ""
            )
            posted = item.get("datePosted") or item.get("postedDate") or ""
            age = item.get("ageInDays") or days_since(posted)
            description = clean_text(item.get("description") or "")

            # Fetch full description if we have a URL and no inline text.
            if not description and url:
                desc, _ = self._safe(self._fetch_description, url)
                if desc:
                    description = desc

            raw_metadata: dict = {"posted_text": posted}
            if not description:
                description = title
                raw_metadata["desc_is_title_only"] = True

            agency = self._detect_agency(company)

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
                source_text=json.dumps(item),
                structured_data=rating_data,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Glassdoor JSON-LD parse error: %s", exc)
            return None

    def _parse_card(self, card) -> Optional[JobPosting]:
        try:
            title_node = card.select_one(
                "a.jobTitle, .jobTitle, span.jobTitle, "
                "a[data-test='job-link'], a[data-test='job-title'], "
                "a[class*='JobCard_jobTitle'], h2 a"
            )
            company_node = card.select_one(
                "a.jobInfoItem, .jobInfoItem, .employerName, .companyName, "
                "span[data-test='employer-name'], a[class*='EmployerProfile']"
            )
            link_node = card.select_one(
                "a.jobTitle, a.jobLink, a[data-test='job-link'], "
                "a[class*='JobCard_jobTitle'], a[href*='/job-listing/']"
            )
            loc_node = card.select_one(
                ".loc, .location, .jobLocation, "
                "span[data-test='job-location'], span[class*='location']"
            )
            time_node = card.select_one(
                "span[data-test='job-age'], .jobAge, time, "
                "span[class*='age'], span[class*='posted']"
            )
            title = clean_text(safe_text(title_node))
            company = clean_text(safe_text(company_node))
            url = (link_node.get("href") if link_node else "") or ""
            if url and not url.startswith("http"):
                url = urljoin(GLASSDOOR_BASE, url)
            location = clean_text(safe_text(loc_node))
            posted_text = safe_text(time_node)
            age = days_since(posted_text)

            description = title
            if url:
                desc, _ = self._safe(self._fetch_description, url)
                if desc:
                    description = desc

            agency = self._detect_agency(company)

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
            logger.debug("Glassdoor card parse error: %s", exc)
            return None

    def _fetch_description(self, url: str) -> str:
        """Fetch the full job description from a Glassdoor job detail page."""
        if not url:
            return ""
        try:
            html = fetch_html(url, self._session, timeout=15)
            soup = parse_html(html)
            desc = soup.select_one(
                "div[data-test='job-description'], div.jobDescriptionContent, "
                "div[class*='JobDetails_jobDescription'], "
                "div[class*='job-description'], div[class*='jobDescription'], "
                "div[class*='desc']"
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