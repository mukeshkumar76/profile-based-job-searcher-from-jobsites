"""Test which session headers trigger Shine's bot detection."""
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
URL = "https://www.shine.com/job-search/python-developer-jobs-in-bengaluru"


def test(label, headers):
    r = requests.get(URL, timeout=20, headers=headers)
    print(f"{label}: {len(r.text)} bytes, jobCardNova={r.text.count('jobCardNova')}")


# Baseline: minimal
test("minimal", {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})

# Add Accept-Encoding
test("+Accept-Encoding", {
    "User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
})

# Add Connection
test("+Connection", {
    "User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
})

# Add Upgrade-Insecure-Requests
test("+Upgrade-Insecure", {
    "User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
    "Upgrade-Insecure-Requests": "1",
})

# Add Accept (full)
test("+Accept", {
    "User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
})

# Full DEFAULT_HEADERS minus Sec-*
test("DEFAULT minus Sec-*", {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
})