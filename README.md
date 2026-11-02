# Profile-Based Job Searcher (Anti-Ghost-Job Engine)

A Streamlit application that searches public job listings across multiple
boards, compares them with a candidate's resume, and flags listings that may be
stale or low quality. Powered by the Groq API (`qwen/qwen3.8-27b`) for resume
parsing and semantic match scoring.

## Features

- **Resume parsing** — upload a PDF/DOCX; the Groq LLM extracts core skills,
  years of experience, preferred titles, and preferred location as strict JSON.
- **Multi-board scraping** — Naukri, LinkedIn, Hirist, Shine, Indeed, FoundIt,
  Glassdoor, and HireMee via modular scrapers (requests + optional Selenium).
- **Search controls** — override resume-extracted titles, skills, and location
  before searching.
- **Anti-ghost-job engine**
  - *Age filter* — drops jobs older than 14 days (~2 weeks).
  - *Evergreen filter* — flags permanently/evergreen-reposted roles.
  - *Agency filter* — flags/demotes anonymous recruitment-agency listings on
    Naukri and Indeed.
  - *ATS cross-check* — searches for the role on the employer's corporate
    careers page (Lever, Greenhouse, Workday, Taleo, iCIMS, etc.) and flags
    listings absent from the official ATS.
  - *Recruiter / team context* — flags listings with no named recruiter,
    hiring manager, or clear team context.
  - *Specific requirements* — flags vague "3-in-1 wish list" descriptions.
  - *Salary & next steps* — flags listings without a stated salary range or
    clear application / next-step instructions.
- **Semantic matching** — Groq scores each verified job 0–100 with a
  one-sentence justification.
- **Results UI** — ranked results, match details, downloadable CSV, and a
  collapsible "Ghost Jobs" expander for transparency.

## Project Structure

```
ProfileBased-JobSearcher/
├── app.py                      # Streamlit entry point & UI
├── config.py                   # All tunable constants
├── requirements.txt
├── .env.example
├── core/
│   ├── models.py               # Dataclasses (UserProfile, JobPosting, MatchResult…)
│   ├── llm_client.py           # Groq client w/ strict JSON-schema enforcement
│   ├── profile_extractor.py     # Resume → UserProfile
│   ├── matcher.py              # Semantic scoring (0-100)
│   ├── ghost_job_filter.py     # Anti-ghost-job engine
│   ├── ats_verifier.py         # Corporate ATS cross-check
│   └── scrapers/
│       ├── base.py             # BaseJobScraper ABC
│       ├── naukri.py
│       ├── linkedin.py
│       ├── hirist.py
│       ├── shine.py
│       ├── indeed.py
│       ├── foundit.py
│       └── glassdoor.py
└── utils/
    ├── file_parser.py          # PDF/DOCX → text
    └── web_utils.py            # HTTP session, Selenium stealth, date parsing
```

## Setup

```bash
pip install -r requirements.txt
```

Selenium requires a recent Chrome browser; chromedriver is managed automatically
via Selenium Manager. For headless servers, Chrome must still be installed.

## Running

```bash
streamlit run app.py
```

1. Copy `.env.example` to `.env` and set `GROQ_API_KEY` to your **Groq API key**
   in `.env` (not in `.env.example`), or enter the key in the app's sidebar.
2. **Upload** your resume (PDF or DOCX).
3. Optionally override the job titles, skills, or location in the sidebar.
4. **Select** target platforms and click **Run Match**.
5. Download the ranked matches as a CSV from the results section.

The board login settings are optional and should only be configured when you
have permission to use them. The application sends resume text to Groq for
profile extraction and match scoring; do not upload sensitive information
unless you are comfortable with that processing. Keep `.env` private; it is
excluded from Git.

## Groq API

Get a key at <https://console.groq.com>. Set it as `GROQ_API_KEY` in your `.env`
file (see `.env.example`). The app uses the OpenAI-compatible
chat-completions endpoint with JSON mode (`response_format: json_object`) and
explicit schema instructions to guarantee predictable parsing. The default
completion limits are 900 tokens for profile extraction and 700 tokens for
matching, which fit the 1,000 output-token-per-minute limit on many on-demand
organizations. If your organization has a larger quota, override them in `.env`:

```text
GROQ_MODEL=qwen/qwen3.8-27b
GROQ_MAX_TOKENS_PROFILE=900
GROQ_MAX_TOKENS_MATCH=700
```

Do not set either value above your organization's OTPM limit. A larger model does
not automatically increase the organization's rate limit. If the complete JSON
profile still does not fit, increase the Groq quota or split extraction into
multiple requests rather than lowering the limit until responses are truncated.

## Robustness

- Every scraper and network call is wrapped in try/except so the UI never
  crashes; failures are surfaced as "scraping notes".
- LLM outputs are validated and coerced; malformed JSON raises `LLMError`,
  which degrades a match score to 0 with a clear message instead of crashing.
- Selenium is optional: if Chrome is unavailable, scrapers fall back to
  requests-only paths.

## Limitations & Compliance

Job boards actively resist automated access (login walls, CAPTCHAs, Cloudflare).
This tool targets **public** listings only and degrades gracefully when
blocked. Respect each platform's Terms of Service and applicable law
(e.g. India's DPDP Act, GDPR) when scraping. For high-volume use, prefer
official APIs or authenticated, rate-limited access. The ATS cross-check uses
DuckDuckGo's public HTML results as a privacy-respecting search source.

## License

Provided as-is for educational and internal-tooling purposes.