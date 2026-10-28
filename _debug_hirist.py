"""Inspect Hirist job card structure via Selenium."""
import logging
import sys
import time

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s", stream=sys.stdout)

from config import AppConfig
from core.scrapers.hirist import HiristScraper
from utils.web_utils import parse_html

config = AppConfig(
    groq_api_key="test",
    platforms=["Hirist"],
    use_selenium=True,
    headless=True,
    max_jobs_per_platform=10,
    enable_ats_cross_check=False,
)

with HiristScraper(config) as scraper:
    driver = scraper._driver
    driver.get("https://www.hirist.tech/k/python-developer-jobs")
    time.sleep(8)
    for _ in range(4):
        try:
            driver.execute_script("window.scrollBy(0, 1200);")
        except Exception:
            pass
        time.sleep(1)
    html = driver.page_source or ""
    print(f"Page length: {len(html)}")
    soup = parse_html(html)

    # Find all links to /jobs/
    import re
    job_links = re.findall(r'href="([^"]*/jobs/\d+[^"]*)"', html)
    print(f"Job links found: {len(job_links)}")
    if job_links:
        print(f"First 5: {job_links[:5]}")

    # Find all MUI cards and their links
    cards = soup.select("div.MuiCard-root")
    print(f"MUI cards: {len(cards)}")
    for card in cards[:5]:
        a = card.select_one("a")
        if a:
            print(f"  Card link: {a.get('href')}")
            print(f"  Card text: {a.get_text(' ', strip=True)[:100]}")

    # Look for job-specific classes
    classes = re.findall(r'class="([^"]*(?:job|Job|jobCard|job-card)[^"]*)"', html)
    print(f"\nJob-related classes: {len(classes)}")
    print(f"Sample: {classes[:20]}")