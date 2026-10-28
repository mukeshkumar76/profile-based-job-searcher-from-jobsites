"""Examine Hirist embedded JSON for job data structure."""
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
        
        # Navigate to initialState
        props = data.get("props", {})
        page_props = props.get("pageProps", {})
        print(f"pageProps keys: {list(page_props.keys())}")
        
        # Check initialState
        init_state = page_props.get("initialState", {})
        print(f"initialState keys: {list(init_state.keys())}")
        
        # Check for jobfeed
        if "jobfeed" in init_state:
            jf = init_state["jobfeed"]
            print(f"jobfeed keys: {list(jf.keys()) if isinstance(jf, dict) else type(jf)}")
            if isinstance(jf, dict):
                for k, v in jf.items():
                    if isinstance(v, list):
                        print(f"  {k}: list of {len(v)}")
                        if v and isinstance(v[0], dict):
                            print(f"    First item keys: {list(v[0].keys())[:15]}")
                    elif isinstance(v, dict):
                        print(f"  {k}: dict with keys {list(v.keys())[:10]}")
        
        # Check for jobs in various locations
        def find_job_lists(obj, path="", depth=0):
            if depth > 8:
                return
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if isinstance(v, list) and v and isinstance(v[0], dict):
                        # Check if this looks like a job
                        first = v[0]
                        if any(key in first for key in ["jobTitle", "title", "company", "companyName", "jobId", "id"]):
                            print(f"  Job list at {path}.{k} (len={len(v)})")
                            print(f"    First item keys: {list(first.keys())[:20]}")
                            print(f"    First item: {json.dumps(first, indent=2)[:300]}")
                    find_job_lists(v, f"{path}.{k}", depth+1)
            elif isinstance(obj, list):
                for idx, item in enumerate(obj):
                    find_job_lists(item, f"{path}[{idx}]", depth+1)
        
        find_job_lists(init_state, "initialState")
        
    except json.JSONDecodeError as e:
        print(f"  JSON block {i} parse error: {e}")