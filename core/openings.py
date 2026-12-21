"""Collecting openings from every source, shared by searches and the job feed."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from config import VERIFIED_SOURCES, AppConfig
from core.ghost_job_filter import GhostJobFilter
from core.models import JobPosting, UserProfile, job_key
from core.prerank import rank_jobs
from core.sources import SOURCE_REGISTRY
from core.sources.adzuna import is_configured as adzuna_configured
from core.sources.employer_boards import (
    SR_MAX_PAGES,
    SR_PAGE_SIZE,
    EmployerBoardsSource,
    load_employers,
)
from core.storage import Storage
from utils.job_search import build_search_keywords

logger = logging.getLogger(__name__)

# One visible Chrome window at a time while the user clears CAPTCHAs or logins.
_MANUAL_CHALLENGE_LOCK = threading.Lock()

# An application with no tracker activity for this long deserves a follow-up.
FOLLOW_UP_AFTER_DAYS = 7
# A listing open this long is often a standing or stalled requisition.
LONG_OPEN_DAYS = 120


# ---------------------------------------------------------------------------
# Cross-source deduplication
# ---------------------------------------------------------------------------
def _normalize_key(job: JobPosting) -> str:
    """Build a normalized dedup key from title + company + location."""
    title = re.sub(r"[^\w\s]", " ", (job.title or "")).lower()
    company = re.sub(r"[^\w\s]", " ", (job.company or "")).lower()
    for filler in ("the", "a", "an", "at", "for", "and", "of", "in", "on"):
        title = re.sub(rf"\b{filler}\b", " ", title)
        company = re.sub(rf"\b{filler}\b", " ", company)
    title = re.sub(r"\s+", " ", title).strip()
    company = re.sub(r"\s+", " ", company).strip()
    location = re.sub(r"\W+", " ", (job.location or "").lower()).strip()
    return f"{title}::{company}::{location}"


def deduplicate_jobs(jobs: List[JobPosting]) -> List[JobPosting]:
    """Remove cross-source duplicates, preferring employer-verified listings."""
    priority = {"employer": 0, "aggregator": 1, "scraped": 2}
    seen: dict[str, JobPosting] = {}
    for job in sorted(jobs, key=lambda j: priority.get(j.source_type, 3)):
        kept = seen.setdefault(_normalize_key(job), job)
        if kept is not job:
            kept.merge_missing_market_details(job)
    removed = len(jobs) - len(seen)
    if removed:
        logger.info("Deduplication: removed %d duplicates.", removed)
    return list(seen.values())


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------
def _search_one_source(
    platform: str, source_cls, config: AppConfig, profile: UserProfile, storage: Storage
):
    started = time.monotonic()
    verified = platform in SOURCE_REGISTRY
    try:
        one_at_a_time = config.manual_challenge_wait and not verified
        with _MANUAL_CHALLENGE_LOCK if one_at_a_time else nullcontext():
            with source_cls(config, storage) if verified else source_cls(config) as source:
                result = source.search(profile)
        return platform, result.jobs, result.errors, time.monotonic() - started
    except Exception as exc:  # noqa: BLE001 - never crash the UI
        logger.exception("%s source crashed", platform)
        return platform, [], [f"{platform} failed: {exc}"], time.monotonic() - started


def fetch_all_sources(
    config: AppConfig, profile: UserProfile, registry: dict, storage: Storage
) -> Tuple[List[JobPosting], List[str], List[dict]]:
    """Query every selected source concurrently; one slow or failing source
    never blocks or breaks the others."""
    all_jobs: List[JobPosting] = []
    notes: List[str] = []
    stats: List[dict] = []
    tasks = []
    for platform in config.platforms:
        source_cls = registry.get(platform)
        if source_cls:
            tasks.append((platform, source_cls))
        else:
            notes.append(f"No source registered for {platform}.")
    if not tasks:
        return all_jobs, notes, stats
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = [
            pool.submit(_search_one_source, p, cls, config, profile, storage) for p, cls in tasks
        ]
        for future in futures:
            platform, jobs, errors, seconds = future.result()
            jobs = [j for j in jobs if j.key not in config.excluded_job_keys]
            all_jobs.extend(jobs)
            notes.extend(errors)
            stats.append({
                "Source": platform,
                "Jobs found": len(jobs),
                "Notes": len(errors),
                "Seconds": round(seconds, 1),
            })
    return all_jobs, notes, stats


def default_platforms() -> List[str]:
    """Verified sources that work with the current configuration."""
    return [s for s in VERIFIED_SOURCES if s != "Adzuna" or adzuna_configured()]


def matching_openings(
    config: AppConfig, profile: UserProfile, registry: dict, storage: Storage
) -> Tuple[List[JobPosting], List[str]]:
    """Every live, non-ghost opening that fits ``profile``, best first. Uses no AI."""
    jobs, notes, _ = fetch_all_sources(config, profile, registry, storage)
    clean, _ = GhostJobFilter(config).filter(deduplicate_jobs(jobs))
    return rank_jobs(clean, profile, build_search_keywords(profile, limit=6)), notes


# ---------------------------------------------------------------------------
# Listing age and status
# ---------------------------------------------------------------------------
def days_open(job: JobPosting) -> Optional[int]:
    """Days since the job first appeared, not since its last edit."""
    open_days = job.raw_metadata.get("open_days")
    return open_days if open_days is not None else job.age_days


def age_label(job: JobPosting) -> str:
    opened, updated = days_open(job), job.age_days
    if opened is None:
        return ""
    if opened == 0:
        return "🕒 Posted today"
    label = f"🕒 Posted {opened} day{'s' if opened != 1 else ''} ago"
    if updated is not None and updated < opened:
        label += ", updated " + ("today" if updated == 0 else f"{updated}d ago")
    if opened >= LONG_OPEN_DAYS:
        label += " ⚠️ open a long time, check it's still hiring"
    return label


def closed_job_keys(rows: Iterable[Dict[str, Any]], storage: Storage) -> Set[str]:
    """Keys of tracked jobs that have left their employer's careers feed.

    Only jobs whose link has the same form as the feed's own links are judged;
    anything else (say, a pasted LinkedIn link) is unknown, never "closed".
    """
    by_company: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        by_company.setdefault(row["company"].strip().lower(), []).append(row)
    closed: Set[str] = set()
    with EmployerBoardsSource(AppConfig(), storage) as source:
        for employer in load_employers():
            tracked = by_company.get((employer.get("name") or employer["board"]).lower())
            if not tracked:
                continue
            try:
                live = tuple(job_key(item["url"]) for item in source.fetch_board(employer))
            except Exception:  # noqa: BLE001 - feed down: status unknown
                continue
            # An empty or truncated feed proves nothing about a missing job.
            if not live or len(live) >= SR_PAGE_SIZE * SR_MAX_PAGES:
                continue
            link_form = re.sub(r"[a-z0-9]+$", "", os.path.commonprefix(live))
            for row in tracked:
                key = row["job_key"]
                if key.startswith(link_form) and not key.startswith(live):
                    closed.add(key)
    return closed


def needs_follow_up(row: Dict[str, Any], now: Optional[float] = None) -> bool:
    """Whether an application has gone quiet (no tracker update for a week)."""
    now = time.time() if now is None else now
    return row["status"] == "Applied" and now - row["updated_at"] >= FOLLOW_UP_AFTER_DAYS * 86400
