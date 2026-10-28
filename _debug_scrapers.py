"""Debug what each scraper actually parses from the live HTML."""
import logging
import sys

logging.basicConfig(level=logging.DEBUG, format="%(levelname)s: %(message)s", stream=sys.stdout)

from config import AppConfig
from core.models import UserProfile
from core.scrapers.hiremee import HireMeeScraper, HIREMEE_CARD_SELECTORS
from core.scrapers.hirist import HiristScraper, HIRIST_CARD_SELECTORS
from core.scrapers.shine import ShineScraper, SHINE_CARD_SELECTORS
from utils.web_utils import fetch_html, parse_html

profile = UserProfile(
    core_skills=["Python", "Django", "FastAPI", "PostgreSQL"],
    years_of_experience=5.0,
    preferred_job_titles=["Python Developer", "Backend Engineer"],
    preferred_location="Bengaluru",
    seniority_level="senior",
)

config = AppConfig(
    groq_api_key="test",
    platforms=["Hirist", "Shine", "HireMee"],
    use_selenium=False,
    headless=True,
    max_jobs_per_platform=10,
    enable_ats_cross_check=False,
)

# --- Shine ---
print("=" * 70)
print("SHINE DEBUG")
print("=" * 70)
with ShineScraper(config) as s:
    html = fetch_html("https://www.shine.com/job-search/python-developer-jobs-in-bengaluru", s._session, timeout=20, headers=__import__("core.scrapers.shine", fromlist=["SHINE_HEADERS"]).SHINE_HEADERS)
    soup = parse_html(html)
    cards = soup.select(SHINE_CARD_SELECTORS)
    print(f"Shine cards found: {len(cards)}")
    if cards:
        print(f"First card HTML: {str(cards[0])[:800]}")
    else:
        # Check what jobCardNova classes exist
        import re
        classes = re.findall(r'class="([^"]*jobCardNova[^"]*)"', html)
        print(f"jobCardNova classes found: {len(classes)}")
        print(f"Sample: {classes[:5]}")

# --- HireMee ---
print("=" * 70)
print("HIREMEE DEBUG")
print("=" * 70)
with HireMeeScraper(config) as s:
    html = fetch_html("https://www.hiremee.co.in/jobs", s._session, timeout=20, headers=__import__("core.scrapers.hiremee", fromlist=["HIREMEE_HEADERS"]).HIREMEE_HEADERS)
    soup = parse_html(html)
    cards = soup.select(HIREMEE_CARD_SELECTORS)
    print(f"HireMee cards found: {len(cards)}")
    if cards:
        print(f"First card HTML: {str(cards[0])[:800]}")
    else:
        import re
        # Check for events__item
        items = soup.select("div.events__item")
        print(f"events__item found: {len(items)}")
        # Check for job links
        links = soup.select("a[href*='jobs-list']")
        print(f"jobs-list links found: {len(links)}")
        if links:
            print(f"First link: {links[0].get('href')}")

# --- Hirist ---
print("=" * 70)
print("HIRIST DEBUG")
print("=" * 70)
with HiristScraper(config) as s:
    html = fetch_html("https://www.hirist.tech/k/python-developer-jobs", s._session, timeout=20, headers=__import__("core.scrapers.hirist", fromlist=["HIRIST_HEADERS"]).HIRIST_HEADERS)
    soup = parse_html(html)
    cards = soup.select(HIRIST_CARD_SELECTORS)
    print(f"Hirist cards found: {len(cards)}")
    if cards:
        print(f"First card HTML: {str(cards[0])[:800]}")
    else:
        import re
        # Check for MUI cards
        mui = soup.select("div.MuiCard-root")
        print(f"MuiCard-root found: {len(mui)}")
        # Check for job links
        links = soup.select("a[href*='/jobs/']")
        print(f"job links found: {len(links)}")
        if links:
            print(f"First link: {links[0].get('href')}")