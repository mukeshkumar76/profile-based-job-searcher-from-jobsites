"""Quick smoke-test for the Glassdoor scraper."""

import logging
import sys

logging.basicConfig(level=logging.DEBUG, stream=sys.stdout)

from config import AppConfig
from core.models import UserProfile
from core.scrapers.glassdoor import GlassdoorScraper


def main():
    cfg = AppConfig(use_selenium=True, headless=True, max_jobs_per_platform=5)
    profile = UserProfile(
        core_skills=["Python", "Machine Learning"],
        years_of_experience=5,
        preferred_job_titles=["Data Scientist"],
        preferred_location="Bangalore",
    )
    with GlassdoorScraper(cfg) as scraper:
        result = scraper.search(profile)
    print("\n=== RESULT ===")
    print("Platform:", result.platform)
    print("Errors:", result.errors)
    print("Jobs found:", len(result.jobs))
    for job in result.jobs[:5]:
        print("-", job.title, "|", job.company, "|", job.location, "|", job.url)


if __name__ == "__main__":
    main()