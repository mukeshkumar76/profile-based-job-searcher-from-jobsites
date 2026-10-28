"""Debug HireMee page structure."""
import re
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}

r = requests.get("https://www.hiremee.co.in/jobs", timeout=20, headers=HEADERS)
print(f"Status: {r.status_code}, Length: {len(r.text)}")
html = r.text

# Check title
title = re.search(r"<title>(.*?)</title>", html, re.S)
if title:
    print(f"Title: {title.group(1).strip()}")

# Check for job-related classes
classes = re.findall(r'class="([^"]*(?:job|Job)[^"]*)"', html)
print(f"job/Job classes: {len(classes)}")
print(f"Sample: {classes[:20]}")

# Check for job links
job_links = re.findall(r'href="([^"]*(?:jobs-list|job)[^"]*)"', html)
print(f"job links: {len(job_links)}")
if job_links:
    print(f"First: {job_links[0]}")

# Check for events__item
print(f"events__item count: {html.count('events__item')}")

# Check for common card patterns
for pattern in ["job-card", "jobCard", "job_list", "jobList", "job-listing", "jobListing"]:
    print(f"  {pattern}: {html.count(pattern)}")

# Look for h3 elements with job titles
h3s = re.findall(r"<h3[^>]*>(.*?)</h3>", html, re.S)
print(f"h3 elements: {len(h3s)}")
for h3 in h3s[:10]:
    text = re.sub(r"<[^>]+>", "", h3).strip()
    if text:
        print(f"  - {text[:100]}")