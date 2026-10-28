"""Inspect Shine card HTML structure for correct title/company parsing."""
import requests
from bs4 import BeautifulSoup

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}

r = requests.get(
    "https://www.shine.com/job-search/python-developer-jobs-in-bengaluru",
    timeout=20,
    headers=HEADERS,
)
soup = BeautifulSoup(r.text, "lxml")
cards = soup.select("div[class*='jobCardNova_bigCard']")
print(f"Cards found: {len(cards)}")
if cards:
    print("\n--- First card HTML (first 4000 chars) ---")
    print(str(cards[0])[:4000])