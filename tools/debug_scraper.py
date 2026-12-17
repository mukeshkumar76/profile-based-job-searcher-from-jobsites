"""Debug any legacy job-board scraper from one place.

    python -m tools.debug_scraper naukri                      # run its search
    python -m tools.debug_scraper naukri --selenium -v        # same, in Chrome
    python -m tools.debug_scraper shine --url URL             # inspect one page
    python -m tools.debug_scraper shine --url URL --select "div.card"

Pass options instead of copying this file for each experiment.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
import time

from config import AppConfig
from core.models import UserProfile
from core.scrapers import SCRAPER_REGISTRY
from utils.web_utils import fetch_html, parse_html, safe_text

BLOCK_MARKERS = ("captcha", "access denied", "cloudflare", "unusual traffic")


def run_search(scraper, args) -> None:
    profile = UserProfile(
        core_skills=[s.strip() for s in args.skills.split(",") if s.strip()],
        years_of_experience=args.years,
        preferred_job_titles=[args.title],
        preferred_location=args.location,
    )
    result = scraper.search(profile)
    print(f"Jobs: {len(result.jobs)}  Errors: {result.errors or 'none'}")
    for job in result.jobs:
        print(f"- {job.title} | {job.company} | {job.location} | {job.posted_days_ago} days ago")
        print(f"  {job.url}")


def load_page(scraper, url: str, wait: float) -> str:
    driver = scraper._driver
    if driver is None:
        # Same per-site headers as the scraper: Shine, for one, hides its job
        # cards without them.
        module = sys.modules[type(scraper).__module__]
        headers = getattr(module, f"{scraper.platform_name.upper()}_HEADERS", None)
        return fetch_html(url, scraper._session, headers=headers)
    driver.get(url)
    time.sleep(wait)
    for _ in range(4):  # trigger lazy loading
        driver.execute_script("window.scrollBy(0, 1200);")
        time.sleep(1)
    return driver.page_source or ""


def inspect_page(scraper, args) -> None:
    html = load_page(scraper, args.url, args.wait)
    soup = parse_html(html)
    links = [a["href"] for a in soup.select("a[href*='job']")]
    classes = {c for node in soup.select("[class]") for c in node["class"] if re.search("job", c, re.I)}
    print(f"Length: {len(html)}  Title: {safe_text(soup.title)}")
    print(f"Block markers: {[m for m in BLOCK_MARKERS if m in html.lower()] or 'none'}")
    print(f"Job links: {len(links)}  {links[:5]}")
    print(f"Job classes: {sorted(classes)[:20]}")
    print(f"Embedded JSON blocks: {len(soup.select('script[type*=json]'))}")
    if args.select:
        nodes = soup.select(args.select)
        print(f"Matches for {args.select!r}: {len(nodes)}")
        if nodes:
            print(str(nodes[0])[:4000])


def main(argv=None) -> int:
    names = {name.lower(): name for name in SCRAPER_REGISTRY}
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("site", type=str.lower, choices=sorted(names))
    parser.add_argument("--selenium", action="store_true", help="Use Chrome instead of plain HTTP")
    parser.add_argument("-v", "--verbose", action="store_true", help="Show debug logs")
    parser.add_argument("--url", help="Inspect this page instead of running a search")
    parser.add_argument("--select", help="With --url: CSS selector to count and print")
    parser.add_argument("--wait", type=float, default=8, help="With --url --selenium: seconds to let the page render")
    parser.add_argument("--title", default="Python Developer")
    parser.add_argument("--skills", default="Python,Django")
    parser.add_argument("--location", default="Bengaluru")
    parser.add_argument("--years", type=float, default=5)
    parser.add_argument("--limit", type=int, default=10, help="Maximum jobs to return")
    args = parser.parse_args(argv)
    if args.select and not args.url:
        parser.error("--select needs --url")

    # Job titles may contain characters the Windows console cannot encode.
    sys.stdout.reconfigure(errors="replace")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)

    name = names[args.site]
    config = AppConfig(platforms=[name], use_selenium=args.selenium, max_jobs_per_platform=args.limit)
    with SCRAPER_REGISTRY[name](config) as scraper:
        if args.selenium and scraper._driver is None:
            print("Chrome could not be started; run with -v for details.", file=sys.stderr)
            return 1
        (inspect_page if args.url else run_search)(scraper, args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
