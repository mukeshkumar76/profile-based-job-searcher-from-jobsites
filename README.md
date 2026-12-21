# Profile-Based Job Searcher

Upload a resume once and get **live openings straight from employers' own
careers sites**, ghost listings removed, each role scored the way a hiring
manager would score it, plus a **one-click tailored application kit** for every
match.

## What users get

- **Only real openings.** Jobs come from employers' public ATS job boards
  (Greenhouse, Lever, Ashby, SmartRecruiters): 66 companies and about 12,000 live
  roles out of the box (Razorpay, Swiggy, Freshworks, Paytm, Meesho, CRED, Groww, InMobi,
  Bosch India, Okta, Zscaler, MongoDB, Stripe, Databricks, Sarvam AI, …), remote
  roles from the Himalayas API, and optionally Adzuna. A job on an employer's
  own ATS is a live requisition by construction.
- **New openings on every visit.** Users who save their profile (opt-in) land on
  **New for you**: every live opening that fits, with additions since their last
  visit marked. It needs no upload, no AI call and no credits.
- **Email alerts.** Daily or weekly, only when something new fits the saved
  profile, with a stop link in every email. Needs an SMTP account; uses no AI.
- **Only roles that fit.** Openings that clearly ask for much more (or less)
  experience, state pay below the user's minimum, or need someone sooner than
  their notice period are set aside with the reason, and can still be viewed.
  Listings that don't say stay in: few in India state pay or a joining date.
- **Every job site, without getting blocked.** Naukri, LinkedIn, Indeed,
  Glassdoor, Monster, FoundIt, Shine, Hirist and Instahyre get one-click search
  links pre-filled with the candidate's titles and location. Users remove any of
  them, or add their own, under **Job sites** in the left pane. Any job found there
  (or anywhere else) can be added under **My applications** for an application
  kit and tailored resume.
- **Anti-ghost-job engine.** Stale requisitions, evergreen reposts, agency
  listings and content-free descriptions are filtered out, with the reason shown.
- **Hiring-manager scoring.** A five-dimension fit score (skills, projects,
  seniority, domain, leadership), selection probability, key strengths and a
  gap analysis with specific improvement steps.
- **Application kit.** Tailored cover letter, rewritten resume bullets, likely
  interview questions with answer angles, and a hiring-manager outreach note.
  Kits are kept with the job in **My applications**.
- **Tailored resume (Word and PDF).** The user's own resume in a clean,
  single-column layout that hiring systems can read, with suggested wording for
  the job. Suggestions that add a figure or a skill from the advert are dropped;
  other new claims are pointed out and left unticked. It also lists what the job
  asks for that the resume doesn't mention.
- **Honest listing age.** Shows when a job was first posted, not when it was last
  edited, and warns about roles open for 120+ days.
- **Application tracker.** Save jobs (or add ones from other sites) and move them
  through Saved → Applied → Interviewing → Offer / Rejected, with notes. It flags
  saved jobs the employer has taken down and applications that need a follow-up,
  and keeps a copy of each job description for interview preparation.
- **Not interested.** Hidden jobs stay out of later searches and the feed.

## How it works

1. The resume is parsed by an LLM (Groq) into a structured profile, cached for
   the session only and never written to disk.
2. All sources are queried in parallel. Employer boards are cached in SQLite
   and kept warm by a background refresher, so a search runs against the cache
   in seconds. Transient failures (429, 5xx, connection resets) are retried with
   backoff, and if a feed is down its last good copy is served, so one outage
   never empties the results. Feed health is tracked per board.
3. Jobs are filtered by title relevance (with synonyms such as developer ≈
   engineer, and catch-all titles such as "Software Engineer II" for back-end or
   Python roles) and location (with city aliases such as Bangalore ≈ Bengaluru,
   and remote-in-region), then passed through the ghost filter.
4. A fast local ranker (title fit, skill overlap, seniority fit) chooses a
   company-diverse shortlist; only that shortlist goes to the LLM for deep
   scoring, which keeps cost and latency bounded. More openings can be
   AI-scored on demand from the results.
5. All AI calls share a rate governor that keeps within the Groq plan's
   output-tokens-per-minute budget (learned automatically), so parallel scoring
   paces itself instead of failing. Jobs that still cannot be scored stay listed.

> **Groq free tier:** 1,000 output tokens/minute, about 2 deep scores per minute.
> A search with 10 deep-scored jobs therefore takes about 5 minutes. Groq's Dev
> tier (or another org with a higher limit) makes the same search take seconds;
> no code change is needed.

## Quick start (local, single user)

```bash
pip install -r requirements.txt
cp .env.example .env          # set GROQ_API_KEY (https://console.groq.com)
streamlit run app.py
```

Without `.streamlit/secrets.toml` the app runs in **local mode**: no sign-in,
no credits, and the Groq key can also be entered in the sidebar.

## Hosted deployment (sign-in + credits)

1. **Sign-in.** Create an OAuth client (e.g. Google Cloud Console → Credentials,
   redirect URI `https://<your-domain>/oauth2callback`), then copy
   `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml` and fill it in.
   Any OIDC provider Streamlit supports works (Google, Microsoft, Auth0, Okta).
   The Docker image sets `REQUIRE_SIGN_IN=true`, so it refuses to serve anyone
   until this is done. Set it in `.env` if you host without Docker.
2. **Server config** in `.env`: `GROQ_API_KEY` (the server's key; users never
   see it), optionally `ADZUNA_APP_ID` / `ADZUNA_APP_KEY`, `ADMIN_EMAILS`,
   `SUPPORT_EMAIL`.
3. **Payments.** Create a Stripe or Razorpay payment link for your credit packs
   and set `PAYMENT_LINK_URL`; pack names and prices are set with
   `PRICE_STARTER` / `PRICE_PRO` / `PRICE_SPRINT`. After a payment, credit the
   buyer:

   ```bash
   python manage.py grant buyer@example.com 75 "Pro pack, order #1234"
   python manage.py balance buyer@example.com
   python manage.py users
   ```

   To credit automatically, point a Stripe/Razorpay webhook at a small
   endpoint that calls `Storage().grant(...)` (not included).
4. **Run** with Docker and mount a volume for the database:

   ```bash
   docker build -t jobsearcher .
   docker run -p 127.0.0.1:8501:8501 --restart unless-stopped --env-file .env \
     -v $(pwd)/.streamlit/secrets.toml:/app/.streamlit/secrets.toml:ro \
     -v jobsearcher-data:/app/var jobsearcher
   ```

   Put it behind HTTPS (any reverse proxy or a PaaS such as Render, Railway or
   Fly.io). Run a single instance: the SQLite database lives on one volume.
5. **Email alerts** (optional). Set `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`
   and `APP_URL` in `.env`, then check them with
   `python manage.py test-email you@example.com`. The running app sends due
   alerts itself; `python manage.py send-alerts` does the same from cron, and
   the two never send twice. Hosted users only get mail at their sign-in address.
6. **Optional cron** to refresh employer boards independently of traffic:
   `python manage.py refresh-boards`, and monitor feeds with
   `python manage.py health` (exits non-zero when a feed is failing).
7. **Back up daily.** `python manage.py backup backups/app-2026-12-16.db` copies
   the database safely while the app runs. Keep copies off the server.
8. **Policies.** Publish a privacy policy and terms, then set `PRIVACY_URL` and
   `TERMS_URL`. Users can delete their own account on the Account tab; for a
   request by email, use `python manage.py delete-account user@example.com`.

New accounts get `FREE_SIGNUP_CREDITS` (default 5). A search costs
`SEARCH_CREDIT_COST`, AI-scoring a job in **New for you** costs `SCORE_CREDIT_COST`, a kit
costs `KIT_CREDIT_COST`, a tailored resume costs `RESUME_CREDIT_COST`. Credits
are refunded automatically when one of these fails.

## Adding employers

Let the CLI find the company's ATS and add it:

```bash
python manage.py discover razorpay swiggy            # which ATS hosts their jobs?
python manage.py discover swiggy --add "Swiggy"      # append to data/employers.json
```

Or edit `data/employers.json` by hand. Each entry is the ATS and the company's
board name as it appears in the careers URL:

| ATS | Careers URL | Entry |
|---|---|---|
| Greenhouse | `job-boards.greenhouse.io/stripe` | `{"ats": "greenhouse", "board": "stripe", "name": "Stripe"}` |
| Lever | `jobs.lever.co/cred` | `{"ats": "lever", "board": "cred", "name": "CRED"}` |
| Ashby | `jobs.ashbyhq.com/ramp` | `{"ats": "ashby", "board": "ramp", "name": "Ramp"}` |
| SmartRecruiters | `jobs.smartrecruiters.com/swiggy` | `{"ats": "smartrecruiters", "board": "swiggy", "name": "Swiggy"}` |

For large global SmartRecruiters employers, add `"country": "in"` to fetch only
their roles in one country (e.g. Bosch India).

More employers means more coverage. This list is the product's main growth lever.

## Configuration

All settings are environment variables; see `.env.example`. Notable ones:
`MAX_JOB_AGE_DAYS` (aggregator jobs, default 14), `VERIFIED_MAX_JOB_AGE_DAYS`
(employer jobs, default 60), `MAX_LLM_SCORED_JOBS` (default 20),
`BOARD_CACHE_TTL_HOURS` (default 6), `DATA_DIR` (database location).

## Compliance

- **Job data** comes from public ATS feeds published for embedding, the
  Himalayas public API and Adzuna's licensed API. Attribution is shown in the UI
  as their terms require; Himalayas jobs use its `applicationLink` unchanged,
  expired ones are dropped, and they must not be re-published to other job
  boards. The app identifies itself honestly and caches responses to keep load
  low. Remotive is deliberately not used: its terms forbid showing its jobs
  behind a sign-up, which hosted mode requires.
- **Naukri, LinkedIn, Indeed, Glassdoor, FoundIt, Shine, Hirist, HireMee**
  actively block automated access (Cloudflare/Akamai challenges, CAPTCHAs,
  HTTP 403, connection resets; verified December 2026) and their terms prohibit
  scraping. The app does not try to evade that. It links to their own search
  pages instead, and users can add any job under **My applications**.
  The old browser scrapers remain **off** unless `ENABLE_LEGACY_SCRAPERS=true`
  and must not be enabled on a hosted or commercial deployment. When on, they
  also read salary and company ratings from listings, and can pause for you to
  complete a CAPTCHA or login by hand.
- **Personal data.** The search page says that resumes are sent to Groq; resumes
  and tailored resumes are not stored. Stored data is the account email, the credit
  ledger, hidden jobs, and saved jobs with their application kits (removing a job
  deletes its kit). If a user chooses **Save my profile**, the profile extracted
  from the resume (not its text) and the openings they have seen are stored too,
  along with any email alert settings, until they delete them in **New for you**. Before launch, publish a privacy policy and terms of service
  (DPDP Act / GDPR) and have them reviewed by a lawyer.

## Project structure

```
app.py                     Streamlit UI: landing, search, tracker, account
manage.py                  Operator CLI: credits, users, board refresh, alerts
config.py                  All settings (env-driven)
data/employers.json        Curated employer job boards
data/fonts/                Noto Sans for PDF resumes (SIL Open Font License)
core/
  auth.py                  OIDC sign-in (hosted) / local single-user mode
  storage.py               SQLite: cache, accounts & credits, tracker
  sources/                 Verified sources: employer_boards.py (Greenhouse,
                           Lever, Ashby, SmartRecruiters), himalayas.py, adzuna.py
  openings.py              Fetching, dedup, job feed, listing age and status
  preferences.py           Experience, pay and notice period: reading and matching
  alerts.py                Daily and weekly emails with new openings
  resume_builder.py        Resume parsing, checked tailoring, Word and PDF output
  prerank.py               Local relevance, location, seniority ranking
  ghost_job_filter.py      Anti-ghost-job engine
  llm_client.py            Groq client: profile, scoring, application kit
  matcher.py               Paced multi-dimensional scoring
  profile_extractor.py     Resume → UserProfile
  scrapers/                Legacy browser scrapers (disabled by default)
utils/                     File parsing, keyword building, CSV export
tests/                     unittest suite
tools/debug_scraper.py     Debug any legacy scraper (development only)
```

## Tests

```bash
python -m unittest discover -s tests -t .
```

## Debugging a legacy scraper

One tool covers every site; pass options instead of writing a new script:

```bash
python -m tools.debug_scraper naukri --selenium -v          # run its search
python -m tools.debug_scraper shine --url URL --select CSS  # inspect one page
```
