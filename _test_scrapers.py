"""Test the Hirist, Shine, and HireMee scrapers with a sample profile."""
import logging
import sys

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s", stream=sys.stdout)

from config import AppConfig
from core.models import UserProfile
from core.scrapers.hiremee import HireMeeScraper
from core.scrapers.hirist import HiristScraper
from core.scrapers.shine import ShineScraper

# Sample profile: a Python developer with seniority.
profile = UserProfile(
    core_skills=["Python", "Django", "FastAPI", "PostgreSQL"],
    years_of_experience=5.0,
    preferred_job_titles=["Python Developer", "Backend Engineer"],
    preferred_location="Bengaluru",
    seniority_level="senior",
    summary="Senior Python developer with 5 years experience building web APIs.",
)

config = AppConfig(
    groq_api_key="test",
    platforms=["Hirist", "Shine", "HireMee"],
    use_selenium=False,  # test requests-only path first
    headless=True,
    max_jobs_per_platform=10,
    enable_ats_cross_check=False,
)


def run_scraper(name, scraper_cls):
    print(f"\n{'='*70}\nTesting {name} (requests-only)\n{'='*70}")
    try:
        with scraper_cls(config) as scraper:
            result = scraper.search(profile)
        print(f"Jobs found: {len(result.jobs)}")
        print(f"Errors: {result.errors}")
        for job in result.jobs[:5]:
            print(f"  - {job.title} | {job.company} | {job.location} | {job.platform}")
            print(f"    URL: {job.url}")
            print(f"    Posted: {job.posted_days_ago} days ago")
            print(f"    Desc: {job.description[:100]}...")
    except Exception as exc:
        print(f"CRASHED: {exc}")


run_scraper("Hirist", HiristScraper)
run_scraper("Shine", ShineScraper)
run_scraper("HireMee", HireMeeScraper)