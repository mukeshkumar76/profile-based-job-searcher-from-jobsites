"""Debug Naukri page structure with Selenium."""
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

driver = webdriver.Chrome(service=Service(), options=options)
url = "https://www.naukri.com/python-developer-jobs?k=Python+Developer&experience=5&l=Bengaluru"
print(f"Loading: {url}", flush=True)
try:
    driver.get(url)
except Exception as e:
    print(f"Page load issue: {e}", flush=True)
time.sleep(5)
for _ in range(3):
    try:
        driver.execute_script("window.scrollBy(0, 1000);")
    except Exception:
        pass
    time.sleep(1)

html = driver.page_source or ""
print(f"Page length: {len(html)}", flush=True)

# Check title
title = re.search(r"<title>(.*?)</title>", html, re.S)
if title:
    print(f"Title: {title.group(1).strip()}", flush=True)

# Check for job-related classes
for pattern in ["jobTuple", "job-card", "jobCard", "srp-jobtuple", "job-title", "title"]:
    count = html.count(pattern)
    if count > 0:
        print(f"  {pattern}: {count}", flush=True)

# Check for job links
job_links = re.findall(r'href="([^"]*/job/[^"]*)"', html)
print(f"Job links: {len(job_links)}", flush=True)
if job_links:
    print(f"First: {job_links[0]}", flush=True)

# Check for bot/captcha
for kw in ["captcha", "recaptcha", "access denied", "verify", "unusual traffic"]:
    if kw.lower() in html.lower():
        print(f"  Bot indicator: {kw}", flush=True)

# Check for job count
job_count = re.findall(r'(\d+)\s*(?:Jobs|jobs)', html)
if job_count:
    print(f"Job count mentions: {job_count[:5]}", flush=True)

driver.quit()
print("Done", flush=True)