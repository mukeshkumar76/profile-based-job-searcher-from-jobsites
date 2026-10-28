"""Examine Hirist embedded JSON for job data."""
import json
import re
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}

r = requests.get("https://www.hirist.tech/k/python-developer-jobs", timeout=20, headers=HEADERS)
html = r.text

# Extract the JSON script block
json_blocks = re.findall(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', html, re.S)
print(f"JSON blocks: {len(json_blocks)}")

for i, block in enumerate(json_blocks):
    try:
        data = json.loads(block)
        print(f"\n=== JSON block {i} ===")
        print(f"Top-level keys: {list(data.keys())}")
        
        # Navigate to find job data
        def find_jobs(obj, path="", depth=0):
            if depth > 6:
                return
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if isinstance(v, list) and v and isinstance(v[0], dict):
                        # Check if this looks like a job list
                        if any("title" in (item or {}) or "jobTitle" in (item or {}) for item in v[:3]):
                            print(f"  Found job list at {path}.{k} (len={len(v)})")
                            if v:
                                print(f"  First item keys: {list(v[0].keys())[:15]}")
                                print(f"  First item: {json.dumps(v[0], indent=2)[:500]}")
                    find_jobs(v, f"{path}.{k}", depth+1)
            elif isinstance(obj, list):
                for idx, item in enumerate(obj):
                    find_jobs(item, f"{path}[{idx}]", depth+1)
        
        find_jobs(data)
    except json.JSONDecodeError as e:
        print(f"  JSON block {i} parse error: {e}")