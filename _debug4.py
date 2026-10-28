"""Test HireMee POST search form."""
import re
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}

# First GET the page to get the CSRF token
s = requests.Session()
s.headers.update(HEADERS)
r = s.get("https://www.hiremee.co.in/jobs", timeout=20)
print(f"GET /jobs: {r.status_code}, Length: {len(r.text)}")

# Extract CSRF token
token_match = re.search(r'name="_token" type="hidden" value="([^"]+)"', r.text)
if token_match:
    token = token_match.group(1)
    print(f"CSRF token: {token[:20]}...")
else:
    print("No CSRF token found!")
    token = ""

# POST the search form
data = {
    "_token": token,
    "is_search": "1",
    "search_general": "python developer",
    "current_page_url": "https://hiremee.co.in/jobs-list",
}
r2 = s.post("https://www.hiremee.co.in/jobs-list", data=data, timeout=20, allow_redirects=True)
print(f"POST /jobs-list: {r2.status_code}, Length: {len(r2.text)}, Final URL: {r2.url}")

# Check for job cards
titles = re.findall(r'<h3 class="events__title">(.*?)</h3>', r2.text, re.S)
print(f"Job titles found: {len(titles)}")
for t in titles[:10]:
    print(f"  - {re.sub(r'<[^>]+>', '', t).strip()}")