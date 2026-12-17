"""Direct-from-employer jobs via public ATS job-board APIs.

Greenhouse, Lever, Ashby and SmartRecruiters each publish a documented, unauthenticated JSON
feed of a company's open roles, intended for embedding on careers sites. A job
that appears in this feed is, by construction, a live requisition on the
employer's own ATS, which is the strongest available anti-ghost-job signal.

Each board is fetched once (in parallel), normalised, and cached for
``BOARD_CACHE_TTL_SECONDS``; per-search filtering by title relevance and
location happens locally against the cached data. When a board is temporarily
unreachable its last good copy is served, so one outage never empties results.

SmartRecruiters' list feed carries no description, so descriptions are fetched
(and cached) only for the jobs that survive title/location filtering.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Set

from config import (
    BOARD_CACHE_TTL_SECONDS,
    EMPLOYER_BOARDS_FILE,
    SOURCE_FETCH_WORKERS,
)
from core.models import JobPosting, ScrapeResult, UserProfile, job_key
from core.preferences import find_salary, required_experience
from core.prerank import location_matches, rank_jobs, title_relevance
from core.sources.base import (
    JobSource,
    days_ago,
    describe_error,
    html_to_text,
    parse_iso_date,
)
from utils.job_search import build_search_keywords

logger = logging.getLogger(__name__)

BOARD_URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{board}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{board}/postings",
}
SR_DETAIL_URL = "https://api.smartrecruiters.com/v1/companies/{board}/postings/{id}"
SR_PAGE_SIZE = 100
SR_MAX_PAGES = 10
# Descriptions are read in full, then trimmed to what scoring and display need.
FULL_TEXT_CHARS = 30_000
DESCRIPTION_CHARS = 6_000
SR_DETAIL_TTL_SECONDS = 24 * 3600
# Upper bound on SmartRecruiters description fetches per search.
SR_MAX_HYDRATE = 40
# A failing board with no cached copy is not retried for this long.
FAILED_BOARD_BACKOFF_SECONDS = 600
# Minimum title relevance for an employer job to be considered at all.
MIN_TITLE_RELEVANCE = 0.5
# Cap per company so results span many employers.
MAX_PER_COMPANY = 5
# Process-level memo over the SQLite cache: decoding large boards on every
# search costs seconds, so hot boards are kept in memory until they expire.
_MEMO: Dict[str, tuple] = {}
_MEMO_LOCK = threading.Lock()
ATS_LABELS = {
    "greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby",
    "smartrecruiters": "SmartRecruiters",
}
_COUNTRY_CODES = {
    "IN": "India", "US": "United States", "GB": "United Kingdom", "SG": "Singapore",
    "DE": "Germany", "CA": "Canada", "AE": "United Arab Emirates", "AU": "Australia",
}


def load_employers() -> List[Dict[str, str]]:
    try:
        with open(EMPLOYER_BOARDS_FILE, encoding="utf-8") as handle:
            entries = json.load(handle)
    except (OSError, ValueError) as exc:
        logger.error("Could not load employer boards from %s: %s", EMPLOYER_BOARDS_FILE, exc)
        return []
    return [
        e for e in entries
        if isinstance(e, dict) and e.get("ats") in BOARD_URLS and e.get("board")
    ]


def board_key(employer: Dict[str, str]) -> str:
    """Stable identity of one board (also used for health tracking)."""
    key = f"{employer['ats']}:{employer['board']}"
    if employer.get("country"):
        key += f":{employer['country'].lower()}"
    return key


def _normalise(ats: str, company: str, raw: dict) -> Optional[dict]:
    """Map one ATS posting to a JSON-serialisable dict of JobPosting fields."""
    if ats == "greenhouse":
        location = (raw.get("location") or {}).get("name", "")
        return {
            "title": (raw.get("title") or "").strip(),
            "url": raw.get("absolute_url", ""),
            "location": location,
            "description": html_to_text(raw.get("content", ""), FULL_TEXT_CHARS),
            # "updated_at" moves on every edit, so the original date is kept too.
            "posted": raw.get("updated_at") or raw.get("first_published"),
            "first_published": raw.get("first_published"),
            "salary": "",
            "is_remote": "remote" in location.lower(),
        }
    if ats == "lever":
        cats = raw.get("categories") or {}
        locations = cats.get("allLocations") or [cats.get("location", "")]
        country = _COUNTRY_CODES.get(raw.get("country") or "", raw.get("country") or "")
        location = ", ".join(l for l in locations if l)
        if country and country.lower() not in location.lower():
            location = f"{location}, {country}" if location else country
        parts = [raw.get("description", "")]
        for section in raw.get("lists") or []:
            parts.append(f"<h3>{section.get('text', '')}</h3><ul>{section.get('content', '')}</ul>")
        parts.append(raw.get("additional", ""))
        salary = ""
        rng = raw.get("salaryRange") or {}
        if rng.get("min") and rng.get("max"):
            salary = (
                f"{rng.get('currency', '')} {rng['min']:,}-{rng['max']:,} "
                f"{(rng.get('interval') or '').replace('-', ' ')}"
            ).strip()
        return {
            "title": (raw.get("text") or "").strip(),
            "url": raw.get("hostedUrl", ""),
            "location": location,
            "description": html_to_text("".join(parts), FULL_TEXT_CHARS),
            "posted": raw.get("createdAt"),
            "salary": salary,
            "is_remote": (raw.get("workplaceType") or "").lower() == "remote",
        }
    if ats == "ashby":
        if raw.get("isListed") is False:
            return None
        locs = [raw.get("location") or ""]
        locs += [s.get("location", "") for s in raw.get("secondaryLocations") or []]
        address = ((raw.get("address") or {}).get("postalAddress") or {})
        if address.get("addressCountry"):
            locs.append(address["addressCountry"])
        comp = raw.get("compensation") or {}
        salary = ""
        if raw.get("shouldDisplayCompensationOnJobPostings"):
            salary = comp.get("scrapeableCompensationSalarySummary") or ""
        return {
            "title": (raw.get("title") or "").strip(),
            "url": raw.get("jobUrl", ""),
            "location": "; ".join(dict.fromkeys(l for l in locs if l)),
            "description": (raw.get("descriptionPlain") or "")[:FULL_TEXT_CHARS]
            or html_to_text(raw.get("descriptionHtml", ""), FULL_TEXT_CHARS),
            "posted": raw.get("publishedAt"),
            "salary": salary,
            "is_remote": bool(raw.get("isRemote"))
            or (raw.get("workplaceType") or "").lower() == "remote",
        }
    if ats == "smartrecruiters":
        loc = raw.get("location") or {}
        company_id = (raw.get("company") or {}).get("identifier") or ""
        if not raw.get("id") or not company_id:
            return None
        location = loc.get("fullLocation") or ", ".join(
            p for p in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()) if p
        )
        location = re.sub(r"(\s*,\s*)+", ", ", location).strip(" ,")
        return {
            "title": (raw.get("name") or "").strip(),
            "url": f"https://jobs.smartrecruiters.com/{company_id}/{raw['id']}",
            "location": location,
            "description": "",  # filled in lazily by _hydrate_smartrecruiters
            "posted": raw.get("releasedDate"),
            "salary": "",
            "is_remote": bool(loc.get("remote")),
            "sr_id": raw["id"],
        }
    return None


def _add_requirements(item: dict) -> None:
    """Record stated pay and experience, then trim the description.

    Pay often sits at the very end of a listing, so it is read first.
    """
    text = item["description"]
    if text:
        item["salary"] = item["salary"] or find_salary(text)
        item["experience"] = required_experience(text)
        item["description"] = text[:DESCRIPTION_CHARS]


def smartrecruiters_description(detail: dict) -> str:
    """Readable description from a SmartRecruiters posting-detail payload."""
    sections = ((detail or {}).get("jobAd") or {}).get("sections") or {}
    parts = []
    for name in ("jobDescription", "qualifications", "additionalInformation", "companyDescription"):
        section = sections.get(name) or {}
        if section.get("text"):
            parts.append(f"<h3>{section.get('title', '')}</h3>{section['text']}")
    return html_to_text("".join(parts))


def discover_boards(source: "EmployerBoardsSource", slug: str) -> List[Dict[str, object]]:
    """Probe every supported ATS for a board named ``slug``.

    Returns ``[{"ats", "board", "jobs"}]`` for each ATS that has a non-empty
    board, so an operator can add a company without knowing its ATS.
    """
    found: List[Dict[str, object]] = []
    for ats in BOARD_URLS:
        try:
            jobs = source._download_board({"ats": ats, "board": slug, "name": slug})
        except Exception:  # noqa: BLE001 - absent on this ATS
            continue
        if jobs:
            found.append({"ats": ats, "board": slug, "jobs": len(jobs)})
    return found


class EmployerBoardsSource(JobSource):
    platform_name = "Direct employers"

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Boards served from their last good copy during this object's life.
        self.stale_boards: Set[str] = set()

    def _download_board(self, employer: Dict[str, str]) -> List[dict]:
        ats, board = employer["ats"], employer["board"]
        company = employer.get("name") or board
        if ats == "smartrecruiters":
            raw_jobs: List[dict] = []
            for page in range(SR_MAX_PAGES):
                params = {"limit": SR_PAGE_SIZE, "offset": page * SR_PAGE_SIZE}
                if employer.get("country"):
                    params["country"] = employer["country"].lower()
                data = self.get_json(BOARD_URLS[ats].format(board=board), params=params) or {}
                content = data.get("content") or []
                raw_jobs.extend(content)
                if len(content) < SR_PAGE_SIZE or len(raw_jobs) >= int(data.get("totalFound") or 0):
                    break
        else:
            data = self.get_json(BOARD_URLS[ats].format(board=board))
            raw_jobs = data if isinstance(data, list) else (data or {}).get("jobs", [])
        jobs = []
        for raw in raw_jobs:
            item = _normalise(ats, company, raw)
            if item and item["title"] and item["url"]:
                _add_requirements(item)
                item["company"] = company
                item["ats"] = ats
                item["board"] = board
                jobs.append(item)
        return jobs

    def fetch_board(self, employer: Dict[str, str], force: bool = False) -> List[dict]:
        """Return normalised postings for one employer (cached unless ``force``).

        Falls back to the last good copy when the board is unreachable, and
        raises only when there is no copy at all.
        """
        key = board_key(employer)
        cache_key = f"board:{key}"
        with _MEMO_LOCK:
            memo = _MEMO.get(cache_key)
        if memo and memo[0] > time.time() and not force:
            if isinstance(memo[1], Exception):
                raise memo[1]
            return memo[1]
        try:
            jobs, stale = self.cached_fetch(
                cache_key,
                BOARD_CACHE_TTL_SECONDS,
                lambda: self._download_board(employer),
                health_key=f"board:{key}",
                force=force,
            )
        except Exception as exc:  # noqa: BLE001 - remember the failure briefly
            with _MEMO_LOCK:
                _MEMO[cache_key] = (time.time() + FAILED_BOARD_BACKOFF_SECONDS, exc)
            raise
        if stale:
            self.stale_boards.add(employer.get("name") or employer["board"])
            # Retry the live board soon, but not on every search.
            ttl = FAILED_BOARD_BACKOFF_SECONDS
        else:
            ttl = BOARD_CACHE_TTL_SECONDS
        with _MEMO_LOCK:
            _MEMO[cache_key] = (time.time() + ttl, jobs)
        return jobs

    def _hydrate_smartrecruiters(self, items: List[dict]) -> None:
        """Fill in descriptions for SmartRecruiters jobs (cached per posting)."""
        todo = [i for i in items if i.get("ats") == "smartrecruiters" and not i.get("description")]
        todo = todo[:SR_MAX_HYDRATE]
        if not todo:
            return

        def hydrate(item: dict) -> None:
            board = item.get("board") or item["url"].split("/")[3]
            try:
                detail, _ = self.cached_fetch(
                    f"srjob:{board.lower()}:{item['sr_id']}",
                    SR_DETAIL_TTL_SECONDS,
                    lambda: {"description": smartrecruiters_description(
                        self.get_json(SR_DETAIL_URL.format(board=board, id=item["sr_id"]))
                    )},
                )
                item["description"] = detail.get("description", "")
            except Exception as exc:  # noqa: BLE001 - a missing description is not fatal
                logger.debug("SmartRecruiters detail failed for %s: %s", item["url"], exc)

        with ThreadPoolExecutor(max_workers=SOURCE_FETCH_WORKERS) as pool:
            list(pool.map(hydrate, todo))

    def refresh_all(self, force: bool = True, workers: int = SOURCE_FETCH_WORKERS) -> Dict[str, int]:
        """Fetch every configured board (used for warm-up and scheduled refresh)."""
        counts: Dict[str, int] = {}

        def fetch(employer):
            name = employer.get("name") or employer["board"]
            try:
                return name, len(self.fetch_board(employer, force=force))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Board refresh failed for %s: %s", name, describe_error(exc))
                return name, -1

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for name, count in pool.map(fetch, load_employers()):
                counts[name] = count
        return counts

    def search(self, profile: UserProfile) -> ScrapeResult:
        result = ScrapeResult(platform=self.platform_name)
        employers = load_employers()
        if not employers:
            result.errors.append("No employer boards configured (data/employers.json).")
            return result

        keywords = build_search_keywords(profile, limit=6)
        skills = profile.core_skills or []

        def fetch(employer):
            try:
                return employer, self.fetch_board(employer), None
            except Exception as exc:  # noqa: BLE001 - one board must not sink the search
                return employer, [], describe_error(exc)

        with ThreadPoolExecutor(max_workers=SOURCE_FETCH_WORKERS) as pool:
            fetched = list(pool.map(fetch, employers))

        scored: List[tuple] = []
        for employer, items, err in fetched:
            if err:
                result.errors.append(f"{employer.get('name')}: careers feed unavailable ({err})")
                continue
            for item in items:
                if job_key(item["url"]) in self.config.excluded_job_keys:
                    continue
                relevance = title_relevance(item["title"], keywords, skills)
                if relevance < MIN_TITLE_RELEVANCE:
                    continue
                if not location_matches(
                    item["location"], item["is_remote"], profile.preferred_location,
                    self.config.include_remote,
                ):
                    continue
                scored.append((relevance, dict(item)))

        # SmartRecruiters descriptions are fetched only for the most relevant
        # survivors, best first.
        scored.sort(key=lambda pair: pair[0], reverse=True)
        self._hydrate_smartrecruiters([item for _, item in scored])
        if self.stale_boards:
            result.errors.append(
                "Served from the last good copy (live feed temporarily unavailable): "
                + ", ".join(sorted(self.stale_boards))
            )

        candidates: List[JobPosting] = []
        for relevance, item in scored:
            posted = parse_iso_date(item.get("posted"))
            metadata = {
                "ats": item["ats"],
                "title_relevance": relevance,
                "open_days": days_ago(parse_iso_date(item.get("first_published"))),
            }
            if item.get("experience"):
                metadata["experience"] = tuple(item["experience"])
            candidates.append(
                JobPosting(
                    title=item["title"],
                    company=item["company"],
                    platform=f"{item['company']} careers",
                    url=item["url"],
                    description=item["description"],
                    location=item["location"],
                    posted_date=posted,
                    posted_days_ago=days_ago(posted),
                    salary=item.get("salary") or find_salary(item["description"]),
                    is_remote=item["is_remote"],
                    source_type="employer",
                    ats_verified=True,
                    ats_note=f"Live on {item['company']}'s own {ATS_LABELS.get(item['ats'], item['ats'].title())} careers board.",
                    raw_metadata=metadata,
                )
            )
        ranked = rank_jobs(candidates, profile, keywords, max_per_company=MAX_PER_COMPANY)
        limit = self.config.max_jobs_per_platform
        result.jobs = ranked[:limit] if limit else ranked
        logger.info(
            "Direct employers: %d relevant jobs from %d boards", len(result.jobs), len(employers)
        )
        return result
