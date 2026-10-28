"""Find the correct Hirist search URL and XHR API endpoint."""
import logging
import sys
import time
import re
import json

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s", stream=sys.stdout)

from config import AppConfig
from core.scrapers.hirist import HiristScraper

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

    # Try the main jobs page first
    print("=== Trying https://www.hirist.tech/jobs ===")
    driver.get("https://www.hirist.tech/jobs")
    time.sleep(8)
    html = driver.page_source or ""
    print(f"Page length: {len(html)}")
    # Check for job links
    job_links = re.findall(r'href="([^"]*/jobs/\d+[^"]*)"', html)
    print(f"Job links: {len(job_links)}")
    if job_links:
        print(f"First 3: {job_links[:3]}")
    # Check for "No result"
    if "No result found" in html:
        print("  -> No result found on /jobs")
    else:
        print("  -> Jobs found on /jobs!")

    # Check performance logs for API calls
    try:
        logs = driver.get_log("performance")
        api_calls = []
        for entry in logs:
            try:
                msg = json.loads(entry.get("message", "{}"))
                params = msg.get("params", {})
                req = params.get("request", {})
                url = req.get("url", "")
                if "gladiator" in url or "api" in url.lower() or "search" in url.lower():
                    api_calls.append(url)
            except Exception:
                pass
        print(f"\nAPI calls found: {len(api_calls)}")
        for u in api_calls[:10]:
            print(f"  {u}")
    except Exception as exc:
        print(f"Could not get performance logs: {exc}")