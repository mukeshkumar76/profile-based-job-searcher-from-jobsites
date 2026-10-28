"""Examine Hirist performance logs to find the job API endpoint."""
import json
import sys
import time

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service

options = Options()
options.binary_location = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
options.add_argument("--headless=new")
options.add_argument("--no-sandbox")
options.add_argument("--disable-dev-shm-usage")
options.add_argument("--disable-gpu")
options.add_argument("--window-size=1920,1080")
options.add_argument("--disable-blink-features=AutomationControlled")
options.set_capability("goog:loggingPrefs", {"performance": "ALL", "browser": "ALL"})

driver = webdriver.Chrome(service=Service(), options=options)

url = "https://www.hirist.tech/k/python-developer-jobs"
print(f"Loading: {url}", flush=True)
try:
    driver.get(url)
except Exception as e:
    print(f"Page load issue: {e}", flush=True)

time.sleep(8)

# Get all performance logs and find API calls
logs = driver.get_log("performance")
print(f"Total performance logs: {len(logs)}", flush=True)

# Collect all URLs from network requests
urls = []
for entry in logs:
    try:
        msg = json.loads(entry.get("message", "{}"))
        params = msg.get("params", {})
        resp = params.get("response", {})
        u = resp.get("url", "")
        if u:
            urls.append(u)
    except Exception:
        pass

# Print unique URLs
unique_urls = list(dict.fromkeys(urls))
print(f"\nUnique URLs: {len(unique_urls)}", flush=True)
for u in unique_urls:
    if "hirist" in u or "gladiator" in u or "api" in u:
        print(f"  {u}", flush=True)

# Look for XHR/fetch requests
print("\n=== Network requests ===", flush=True)
for entry in logs:
    try:
        msg = json.loads(entry.get("message", "{}"))
        method = msg.get("method", "")
        if "Network.requestWillBeSent" in method:
            params = msg.get("params", {})
            req = params.get("request", {})
            u = req.get("url", "")
            if "hirist" in u or "gladiator" in u or "api" in u:
                print(f"  REQUEST: {req.get('method', '')} {u}", flush=True)
    except Exception:
        pass

driver.quit()
print("\nDone", flush=True)