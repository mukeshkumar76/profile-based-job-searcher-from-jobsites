"""Debug Shine through the actual scraper session."""
import logging
import sys

logging.basicConfig(level=logging.DEBUG, format="%(levelname)s: %(message)s", stream=sys.stdout)

from config import AppConfig
from core.models import UserProfile
from core.scrapers.shine import ShineScraper, SHINE_HEADERS, SHINE_CARD_SELECTORS
from utils.web_utils import fetch_html, parse_html

profile = UserProfile(
    core_skills=["Python", "Django"],
    years_of_experience=5.0,
    preferred_job_titles=["Python Developer"],
    preferred_location="Bengaluru",
    seniority_level="senior",
)

config = AppConfig(
    groq_api_key="test",
    platforms=["Shine"],
    use_selenium=False,
    headless=True,
    max_jobs_per_platform=10,
    enable_ats_cross_check=False,
)

with ShineScraper(config) as s:
    url = "https://www.shine.com/job-search/python-developer-jobs-in-bengaluru"
    html = fetch_html(url, s._session, timeout=20, headers=SHINE_HEADERS)
    print(f"Response length: {len(html)}")
    print(f"jobCardNova count: {html.count('jobCardNova')}")
    soup = parse_html(html)
    cards = soup.select(SHINE_CARD_SELECTORS)
    print(f"Cards found: {len(cards)}")
    # Check title
    import re
    title = re.search(r'<title>(.*?)</title>', html, re.S)
    if title:
        print(f"Title: {title.group(1).strip()}")