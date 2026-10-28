"""Verify Shine header theory and HireMee matching."""
import re
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"

# --- Test 1: Shine with session-style headers vs minimal ---
print("=" * 70)
print("SHINE - session headers vs minimal headers")
print("=" * 70)
# Minimal (worked)
r_min = requests.get(
    "https://www.shine.com/job-search/python-developer-jobs-in-bengaluru",
    timeout=20,
    headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"},
)
print(f"Minimal headers: {len(r_min.text)} bytes, jobCardNova={r_min.text.count('jobCardNova')}")

# With Sec-* headers (session-style)
r_sec = requests.get(
    "https://www.shine.com/job-search/python-developer-jobs-in-bengaluru",
    timeout=20,
    headers={
        "User-Agent": UA,
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
        "Sec-Ch-Ua": '"Chromium";v="130", "Google Chrome";v="130", "Not?A_Brand";v="99"',
        "Sec-Ch-Ua-Mobile": "?0",
        "Sec-Ch-Ua-Platform": '"Windows"',
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    },
)
print(f"Sec headers: {len(r_sec.text)} bytes, jobCardNova={r_sec.text.count('jobCardNova')}")

# --- Test 2: HireMee with a matching profile keyword ---
print("=" * 70)
print("HIREMEE - does keyword filter work?")
print("=" * 70)
r = requests.get("https://www.hiremee.co.in/jobs", timeout=20, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
html = r.text
# Find all job titles
titles = re.findall(r'<h3 class="events__title">(.*?)</h3>', html, re.S)
print(f"Total job titles on page: {len(titles)}")
for t in titles[:10]:
    print(f"  - {re.sub(r'<[^>]+>', '', t).strip()}")