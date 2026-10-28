"""Debug Hirist page structure."""
import re
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}

# Try the search URL
urls = [
    "https://www.hirist.tech/jobs/search/python-developer",
    "https://www.hirist.tech/k/python-developer",
    "https://www.hirist.tech/k/python-developer-jobs",
]

for url in urls:
    print(f"\n=== {url} ===")
    try:
        r = requests.get(url, timeout=20, headers=HEADERS)
        print(f"Status: {r.status_code}, Length: {len(r.text)}")
        html = r.text
        # Check title
        title = re.search(r"<title>(.*?)</title>", html, re.S)
        if title:
            print(f"Title: {title.group(1).strip()}")
        # Check for job links
        job_links = re.findall(r'href="([^"]*/jobs/\d+[^"]*)"', html)
        print(f"/jobs/{id} links: {len(job_links)}")
        if job_links:
            print(f"First: {job_links[0]}")
        # Check for MUI cards
        print(f"MuiCard-root count: {html.count('MuiCard-root')}")
        # Check for job-related text
        print(f"'No result found' in page: {'No result found' in html}")
        # Check for JSON data
        json_blocks = re.findall(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', html, re.S)
        print(f"JSON script blocks: {len(json_blocks)}")
        for i, b in enumerate(json_blocks[:2]):
            print(f"  --- JSON block {i} (first 300) ---")
            print(b[:300])
    except Exception as e:
        print(f"ERROR: {e}")