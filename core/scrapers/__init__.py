"""Platform job-board scrapers.

Each scraper implements ``BaseJobScraper.search`` and returns a
``ScrapeResult`` containing normalised ``JobPosting`` objects.
"""

from __future__ import annotations

from typing import Dict, Type

from core.scrapers.base import BaseJobScraper
from core.scrapers.foundit import FoundItScraper
from core.scrapers.glassdoor import GlassdoorScraper
from core.scrapers.hiremee import HireMeeScraper
from core.scrapers.hirist import HiristScraper
from core.scrapers.indeed import IndeedScraper
from core.scrapers.linkedin import LinkedInScraper
from core.scrapers.naukri import NaukriScraper
from core.scrapers.shine import ShineScraper

SCRAPER_REGISTRY: Dict[str, Type[BaseJobScraper]] = {
    "Naukri": NaukriScraper,
    "LinkedIn": LinkedInScraper,
    "Hirist": HiristScraper,
    "Shine": ShineScraper,
    "Indeed": IndeedScraper,
    "FoundIt": FoundItScraper,
    "Glassdoor": GlassdoorScraper,
    "HireMee": HireMeeScraper,
}

__all__ = [
    "BaseJobScraper",
    "SCRAPER_REGISTRY",
    "NaukriScraper",
    "LinkedInScraper",
    "HiristScraper",
    "ShineScraper",
    "IndeedScraper",
    "FoundItScraper",
    "GlassdoorScraper",
    "HireMeeScraper",
]
