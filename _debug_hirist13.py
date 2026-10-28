"""Examine Hirist initialState.job for job data."""
import json
import re
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}

r = requests.get("https://www.hirist.tech/k/python-developer-jobs", timeout=20, headers=HEADERS)
html = r.text

json_blocks = re.findall(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', html, re.S)
for i, block in enumerate(json_blocks):
    try:
        data = json.loads(block)
        props = data.get("props", {})
        page_props = props.get("pageProps", {})
        init_state = page_props.get("initialState", {})
        
        # Check job key
        job = init_state.get("job", {})
        print(f"job keys: {list(job.keys()) if isinstance(job, dict) else type(job)}")
        if isinstance(job, dict):
            for k, v in job.items():
                if isinstance(v, list):
                    print(f"  {k}: list of {len(v)}")
                    if v and isinstance(v[0], dict):
                        print(f"    First item keys: {list(v[0].keys())[:20]}")
                        print(f"    First item: {json.dumps(v[0], indent=2)[:500]}")
                elif isinstance(v, dict):
                    print(f"  {k}: dict with keys {list(v.keys())[:10]}")
                else:
                    print(f"  {k}: {str(v)[:100]}")
        
        # Check jobDetail
        job_detail = init_state.get("jobDetail", {})
        print(f"\njobDetail keys: {list(job_detail.keys()) if isinstance(job_detail, dict) else type(job_detail)}")
        
        # Check botDetection
        bot = init_state.get("botDetection", {})
        print(f"\nbotDetection: {json.dumps(bot, indent=2)[:300]}")
        
    except json.JSONDecodeError as e:
        print(f"JSON parse error: {e}")