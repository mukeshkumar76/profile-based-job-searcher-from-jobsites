"""Debug Hirist with Selenium."""
import json
import re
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

# Wait for content
time.sleep(5)

# Try to get performance logs
try:
    logs = driver.get_log("performance")
    print(f"Performance logs: {len(logs)}", flush=True)
    for entry in logs[:5]:
        try:
            msg = json.loads(entry.get("message", "{}"))
            params = msg.get("params", {})
            resp = params.get("response", {})
            u = resp.get("url", "")
            if "gladiator" in u or "api" in u:
                print(f"  API URL: {u}", flush=True)
                body = resp.get("body", "")
                if body:
                    print(f"  Body length: {len(body)}", flush=True)
                    print(f"  Body first 200: {body[:200]}", flush=True)
        except Exception:
            pass
except Exception as e:
    print(f"Performance log error: {e}", flush=True)

# Scroll to trigger lazy loading
for _ in range(4):
    try:
        driver.execute_script("window.scrollBy(0, 1200);")
    except Exception:
        pass
    time.sleep(1)

html = driver.page_source or ""
print(f"\nPage length: {len(html)}", flush=True)

# Check title
title = re.search(r"<title>(.*?)</title>", html, re.S)
if title:
    print(f"Title: {title.group(1).strip()}", flush=True)

# Check for job links
job_links = re.findall(r'href="([^"]*/jobs/\d+[^"]*)"', html)
print(f"Job links: {len(job_links)}", flush=True)
if job_links:
    print(f"First: {job_links[0]}", flush=True)

# Check for MUI cards
print(f"MuiCard-root count: {html.count('MuiCard-root')}", flush=True)

# Check for job-related text
for kw in ["No result found", "python developer", "Apply", "experience"]:
    print(f"  '{kw}': {html.count(kw)}", flush=True)

# Check for JSON data
json_blocks = re.findall(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', html, re.S)
print(f"JSON blocks: {len(json_blocks)}", flush=True)

driver.quit()
print("Done", flush=True)