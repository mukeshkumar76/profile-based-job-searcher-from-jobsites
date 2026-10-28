"""Investigate Shine's smaller response and Hirist's job card structure."""
import re
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}

# --- Shine: check what the 61950-byte page contains ---
print("=" * 70)
print("SHINE - what does the smaller response contain?")
print("=" * 70)
r = requests.get("https://www.shine.com/job-search/python-developer-jobs-in-bengaluru", timeout=20, headers=HEADERS)
print(f"Status: {r.status_code}, Length: {len(r.text)}")
html = r.text
# Check for bot/captcha indicators
for keyword in ["captcha", "recaptcha", "bot", "verify", "access denied", "cloudflare", "challenge"]:
    if keyword.lower() in html.lower():
        print(f"  Found indicator: {keyword}")
# Check title
title = re.search(r'<title>(.*?)</title>', html, re.S)
if title:
    print(f"  Title: {title.group(1).strip()}")
# Check for jobCardNova
print(f"  jobCardNova count: {html.count('jobCardNova')}")
# Check for job links
hrefs = re.findall(r'href="([^"]*(?:/jobs/)[^"]*)"', html)
print(f"  /jobs/ hrefs: {len(hrefs)}")
if hrefs:
    print(f"  First: {hrefs[0]}")

# --- Hirist: find the actual job card structure ---
print("=" * 70)
print("HIRIST - find job card structure in HTML shell")
print("=" * 70)
r2 = requests.get("https://www.hirist.tech/k/python-developer-jobs", timeout=20, headers=HEADERS)
html2 = r2.text
print(f"Status: {r2.status_code}, Length: {len(html2)}")
# Look for job-related classes
classes = re.findall(r'class="([^"]*(?:job|Job)[^"]*)"', html2)
print(f"  job/Job classes: {len(classes)}")
print(f"  Sample: {classes[:20]}")
# Look for job URLs
job_urls = re.findall(r'href="([^"]*/jobs/\d+[^"]*)"', html2)
print(f"  /jobs/{id} hrefs: {len(job_urls)}")
if job_urls:
    print(f"  First: {job_urls[0]}")
# Look for JSON data embedded
json_blocks = re.findall(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', html2, re.S)
print(f"  JSON script blocks: {len(json_blocks)}")
for i, b in enumerate(json_blocks[:2]):
    print(f"  --- JSON block {i} (first 500) ---")
    print(b[:500])