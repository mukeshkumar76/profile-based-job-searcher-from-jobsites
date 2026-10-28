"""Examine Hirist performance log structure and embedded JSON."""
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

# Get performance logs and examine structure
logs = driver.get_log("performance")
print(f"Total logs: {len(logs)}", flush=True)

# Print first few log entries to understand structure
for i, entry in enumerate(logs[:3]):
    print(f"\n--- Log {i} ---", flush=True)
    print(entry.get("message", "")[:500], flush=True)

# Look for any network-related entries
network_entries = []
for entry in logs:
    msg_str = entry.get("message", "")
    if "Network." in msg_str:
        network_entries.append(msg_str)

print(f"\nNetwork entries: {len(network_entries)}", flush=True)
for msg in network_entries[:5]:
    print(f"  {msg[:300]}", flush=True)

driver.quit()
print("\nDone", flush=True)