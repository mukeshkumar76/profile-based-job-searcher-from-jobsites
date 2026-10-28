"""Try different Hirist URL patterns to find working job search."""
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

driver = webdriver.Chrome(service=Service(), options=options)

urls = [
    "https://www.hirist.tech/jobs",
    "https://www.hirist.tech/jobs?search=python+developer",
    "https://www.hirist.tech/jobs/search/python-developer",
    "https://www.hirist.tech/k/python-developer",
    "https://www.hirist.tech/k/python-developer-jobs",
]

for url in urls:
    print(f"\n=== {url} ===", flush=True)
    try:
        driver.get(url)
    except Exception as e:
        print(f"  Page load issue: {e}", flush=True)
    time.sleep(5)
    
    # Scroll to trigger lazy loading
    for _ in range(3):
        try:
            driver.execute_script("window.scrollBy(0, 1000);")
        except Exception:
            pass
        time.sleep(1)
    
    html = driver.page_source or ""
    print(f"  Page length: {len(html)}", flush=True)
    
    # Check title
    title = re.search(r"<title>(.*?)</title>", html, re.S)
    if title:
        print(f"  Title: {title.group(1).strip()[:80]}", flush=True)
    
    # Check for job links
    job_links = re.findall(r'href="([^"]*/jobs/\d+[^"]*)"', html)
    print(f"  Job links: {len(job_links)}", flush=True)
    if job_links:
        print(f"  First: {job_links[0]}", flush=True)
    
    # Check for "No result found"
    print(f"  'No result found': {'No result found' in html}", flush=True)
    
    # Check for job-related text
    for kw in ["Apply", "experience", "salary"]:
        count = html.count(kw)
        if count > 0:
            print(f"  '{kw}': {count}", flush=True)

driver.quit()
print("\nDone", flush=True)