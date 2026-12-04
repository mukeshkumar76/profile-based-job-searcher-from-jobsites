# Profile-Based Job Searcher (Anti-Ghost-Job Engine)

A Streamlit application that searches public job listings across multiple
boards, compares them with a candidate's resume, and flags listings that may be
stale or low quality. Powered by Azure OpenAI for resume
parsing and semantic match scoring.

## Features

- **Resume parsing** — upload a PDF/DOCX; Azure OpenAI extracts core skills,
  years of experience, preferred titles, and preferred location as strict JSON.
- **Multi-board scraping** — Naukri, LinkedIn, Hirist, Shine, Indeed, FoundIt,
  Glassdoor, and HireMee via modular scrapers (requests + optional Selenium).
- **Concurrent fetching** — selected boards are fetched in parallel with a
  bounded worker pool (4 by default; adjust with `MAX_CONCURRENT_SCRAPERS`).
- **Concurrent verification and scoring** — ATS checks and Azure match requests
  use bounded worker pools (4 by default each; adjust with
  `MAX_CONCURRENT_ATS` and `MAX_CONCURRENT_MATCHES`). Match progress stays
  responsive, results remain deterministically ordered, and completed runs show
  time spent in each major stage.
- **Search controls** — override resume-extracted titles, skills, and location
  before searching.
- **Compensation and company signals** — show salary text and annual INR LPA
  brackets and board-provided company ratings when the listing includes them;
  optionally filter verified jobs by minimum salary and rating.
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
- **Semantic matching** — Azure OpenAI scores each verified job 0–100 with a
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
│   ├── llm_client.py           # Azure OpenAI client with JSON response enforcement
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
    ├── job_details.py          # Salary and company-rating extraction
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

1. Copy `.env.example` to `.env` and set your Azure OpenAI API key, resource
   endpoint, and deployment name, or enter them in the app's sidebar.
2. **Upload** your resume (PDF or DOCX).
3. Optionally override the job titles, skills, or location in the sidebar.
4. **Select** target platforms and optionally set minimum salary/rating filters,
   then click **Run Match**. Unknown salary/rating details are kept by default.
5. Download the ranked matches as a CSV from the results section.

The board login settings are optional and should only be configured when you
have permission to use them. The application sends resume text to Azure OpenAI for
profile extraction and match scoring; do not upload sensitive information
unless you are comfortable with that processing. Keep `.env` private; it is
excluded from Git.

## Azure OpenAI

Configure these values in `.env` (see `.env.example`) or the app's sidebar:

```text
AZURE_OPENAI_API_KEY=<your Azure OpenAI key>
AZURE_OPENAI_ENDPOINT=https://<your-resource>.openai.azure.com
AZURE_OPENAI_DEPLOYMENT=<your deployment name>
```

The app uses the Azure OpenAI v1 chat-completions endpoint with the deployment
name in the `model` field and JSON mode (`response_format: json_object`). The
default completion limits are 900 tokens for profile extraction and 700 tokens
for matching; tune them for the deployed model and your workload if needed:

```text
LLM_MAX_TOKENS_PROFILE=900
LLM_MAX_TOKENS_MATCH=700
```

Azure match requests are no longer delayed by a fixed one-second pause; they
run concurrently up to `MAX_CONCURRENT_MATCHES`. If the deployment returns
HTTP 429 responses, lower this setting. ATS checks also run concurrently while
retaining their shared request throttle; disable the ATS checkbox in the app
for the fastest run when that additional verification is not needed.

The endpoint may be entered as the Azure resource URL or with `/openai/v1`
already appended. Do not commit credentials; keep the `.env` file private.

## India job-board coverage

The app's default selection includes Naukri, LinkedIn, Hirist, Shine, Indeed,
FoundIt, Glassdoor, and HireMee. Naukri, Indeed, FoundIt, Shine, Hirist, and
HireMee are India-focused; LinkedIn uses the selected location (defaulting to
India), while Glassdoor searches its global site using the location text. Each
site can block or change its pages, so selecting a board does not guarantee
results; use the platform diagnostics in the app to see what returned jobs or
errors. Search breadth also differs by scraper, and several currently use only
the first matching title/skill from the profile.

## Robustness

- Every scraper and network call is wrapped in try/except so the UI never
  crashes; failures are surfaced as "scraping notes".
- Requests and Selenium detect HTTP 403/429 responses and visible bot/CAPTCHA
  challenges, report the exact access problem, and avoid mistaking challenge
  pages for job listings.
- Selenium refreshes protected pages once and uses a hardened Chrome profile
  to reduce common bot-detection false negatives.
- With **Pause for manual CAPTCHA/login verification** enabled, Chrome stays
  visible and the application waits up to five minutes for the user to solve a
  CAPTCHA, complete a checkbox, or sign in. Platform access is sequential in
  this mode so each browser challenge can be handled clearly.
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