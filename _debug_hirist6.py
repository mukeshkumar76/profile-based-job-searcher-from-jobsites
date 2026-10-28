"""Try to find Hirist's job API endpoint."""
import json
import re
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}

# First get the page to find the API endpoint
r = requests.get("https://www.hirist.tech/k/python-developer-jobs", timeout=20, headers=HEADERS)
html = r.text

# Look for gladiator API references
gladiator_refs = re.findall(r'gladiator[^"\']*', html)
print(f"Gladiator refs: {len(gladiator_refs)}")
for ref in gladiator_refs[:5]:
    print(f"  {ref}")

# Look for API endpoints in the JS
api_refs = re.findall(r'["\'](/api/[^"\']*)["\']', html)
print(f"\nAPI refs: {len(api_refs)}")
for ref in api_refs[:10]:
    print(f"  {ref}")

# Look for jobfeed API
jobfeed_refs = re.findall(r'["\']([^"\']*jobfeed[^"\']*)["\']', html)
print(f"\nJobfeed refs: {len(jobfeed_refs)}")
for ref in jobfeed_refs[:10]:
    print(f"  {ref}")

# Try common API patterns
print("\n=== Trying API endpoints ===")
api_urls = [
    "https://gladiator.hirist.tech/api/jobfeed",
    "https://gladiator.hirist.tech/api/jobs",
    "https://gladiator.hirist.tech/jobfeed",
    "https://gladiator.hirist.tech/api/v1/jobfeed",
    "https://gladiator.hirist.tech/api/v1/jobs",
    "https://www.hirist.tech/api/jobfeed",
    "https://www.hirist.tech/api/jobs",
]

for url in api_urls:
    try:
        resp = requests.get(url, timeout=10, headers=HEADERS)
        print(f"  {url}: {resp.status_code}, len={len(resp.text)}")
        if resp.status_code == 200 and len(resp.text) > 100:
            print(f"    First 200: {resp.text[:200]}")
    except Exception as e:
        print(f"  {url}: ERROR {e}")