"""Deep-inspect Hirist rendered page to find the job feed container."""
import logging
import sys
import time
import re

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
    time.sleep(10)
    for _ in range(6):
        try:
            driver.execute_script("window.scrollBy(0, 1500);")
        except Exception:
            pass
        time.sleep(1)
    html = driver.page_source or ""
    print(f"Page length: {len(html)}")
    soup = parse_html(html)

    # Look for any element with 'job' in class or id (case-insensitive)
    job_elements = soup.find_all(attrs={"class": re.compile(r"job", re.I)})
    print(f"Elements with 'job' in class: {len(job_elements)}")
    for el in job_elements[:10]:
        print(f"  <{el.name} class='{el.get('class')}'> text: {el.get_text(' ', strip=True)[:80]}")

    # Look for jobfeed container
    feed = soup.select_one("[class*='jobfeed'], [id*='jobfeed'], [class*='jobFeed'], [class*='job-feed']")
    print(f"\nJob feed container: {feed is not None}")

    # Look for salary/experience indicators that appear in job cards
    for kw in ["LPA", "experience", "Experience", "Apply", "Posted"]:
        count = html.count(kw)
        if count:
            print(f"  '{kw}' occurrences: {count}")

    # Dump a section of HTML around 'jobfeed' or 'job' text
    idx = html.lower().find("jobfeed")
    if idx > 0:
        print(f"\n--- HTML around 'jobfeed' (idx {idx}) ---")
        print(html[max(0, idx-500):idx+1500])
    else:
        # Find where job titles might be
        idx2 = html.find("Python Developer")
        if idx2 > 0:
            print(f"\n--- HTML around 'Python Developer' (idx {idx2}) ---")
            print(html[max(0, idx2-500):idx2+1500])