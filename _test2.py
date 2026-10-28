"""Test Hirist with Selenium and HireMee with a matching profile."""
import logging
import sys

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s", stream=sys.stdout)

from config import AppConfig
from core.models import UserProfile
from core.scrapers.hiremee import HireMeeScraper
from core.scrapers.hirist import HiristScraper

# Python profile for Hirist
python_profile = UserProfile(
    core_skills=["Python", "Django", "FastAPI", "PostgreSQL"],
    years_of_experience=5.0,
    preferred_job_titles=["Python Developer", "Backend Engineer"],
    preferred_location="Bengaluru",
    seniority_level="senior",
)

# Sales profile for HireMee (matches its jobs)
sales_profile = UserProfile(
    core_skills=["Sales", "CRM"],
    years_of_experience=3.0,
    preferred_job_titles=["Sales Manager", "Sales Associate"],
    preferred_location="India",
    seniority_level="mid",
)

# Hirist with Selenium
config_sel = AppConfig(
    groq_api_key="test",
    platforms=["Hirist"],
    use_selenium=True,
    headless=True,
    max_jobs_per_platform=10,
    enable_ats_cross_check=False,
)

print("=" * 70)
print("Testing Hirist (Selenium)")
print("=" * 70)
try:
    with HiristScraper(config_sel) as scraper:
        result = scraper.search(python_profile)
    print(f"Jobs found: {len(result.jobs)}")
    print(f"Errors: {result.errors}")
    for job in result.jobs[:5]:
        print(f"  - {job.title} | {job.company} | {job.location} | {job.platform}")
        print(f"    URL: {job.url}")
except Exception as exc:
    print(f"CRASHED: {exc}")

# HireMee with sales profile
config_req = AppConfig(
    groq_api_key="test",
    platforms=["HireMee"],
    use_selenium=False,
    headless=True,
    max_jobs_per_platform=10,
    enable_ats_cross_check=False,
)

print("=" * 70)
print("Testing HireMee (sales profile)")
print("=" * 70)
try:
    with HireMeeScraper(config_req) as scraper:
        result = scraper.search(sales_profile)
    print(f"Jobs found: {len(result.jobs)}")
    print(f"Errors: {result.errors}")
    for job in result.jobs[:5]:
        print(f"  - {job.title} | {job.company} | {job.location} | {job.platform}")
        print(f"    URL: {job.url}")
except Exception as exc:
    print(f"CRASHED: {exc}")