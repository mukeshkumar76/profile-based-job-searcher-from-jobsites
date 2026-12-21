"""Bounded concurrent execution for independent platform scrapers."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Dict, List, Mapping, Optional, Type

from config import AppConfig
from core.models import ScrapeResult, UserProfile
from core.scrapers.base import BaseJobScraper

logger = logging.getLogger(__name__)

ScraperProgressCallback = Callable[[int, int, str, ScrapeResult], None]


def _run_scraper(
    platform: str,
    scraper_cls: Type[BaseJobScraper],
    config: AppConfig,
    profile: UserProfile,
) -> ScrapeResult:
    with scraper_cls(config) as scraper:
        result = scraper.search(profile)
    if not isinstance(result, ScrapeResult):
        raise TypeError(
            f"{platform} scraper returned {type(result).__name__}, "
            "expected ScrapeResult."
        )
    return result


def scrape_platforms(
    platforms: List[str],
    registry: Mapping[str, Type[BaseJobScraper]],
    config: AppConfig,
    profile: UserProfile,
    max_workers: int,
    progress_cb: Optional[ScraperProgressCallback] = None,
) -> List[ScrapeResult]:
    """Run selected platform scrapers concurrently and preserve selection order.

    The callback runs on the calling thread, never in a scraper worker.
    """
    if not platforms:
        return []

    worker_count = max(1, min(max_workers, len(platforms)))
    results: Dict[str, ScrapeResult] = {}
    futures = {}
    completed = 0

    with ThreadPoolExecutor(
        max_workers=worker_count, thread_name_prefix="job-scraper"
    ) as executor:
        for platform in platforms:
            scraper_cls = registry.get(platform)
            if scraper_cls is None:
                result = ScrapeResult(
                    platform=platform,
                    errors=[f"No scraper registered for {platform}."],
                )
                results[platform] = result
                completed += 1
                if progress_cb is not None:
                    progress_cb(completed, len(platforms), platform, result)
                continue
            future = executor.submit(
                _run_scraper, platform, scraper_cls, config, profile
            )
            futures[future] = platform

        for future in as_completed(futures):
            platform = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # noqa: BLE001 - isolate platform failures
                logger.exception("%s scraper crashed", platform)
                result = ScrapeResult(
                    platform=platform,
                    errors=[f"{platform} scraper crashed: {exc}"],
                )
            results[platform] = result
            completed += 1
            if progress_cb is not None:
                progress_cb(completed, len(platforms), platform, result)

    return [results[platform] for platform in platforms]
