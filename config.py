"""Central configuration constants for the Profile-Based Job Searcher.

All tunable parameters (timeouts, thresholds, model names, user agents) live here
so that scraper and LLM behaviour can be adjusted without touching logic.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from email.utils import formataddr
from pathlib import Path
from typing import FrozenSet, List

try:
    from dotenv import load_dotenv

    load_dotenv(dotenv_path=Path(__file__).resolve().parent / ".env")
except Exception:  # pragma: no cover - dotenv is optional at runtime
    pass


# ---------------------------------------------------------------------------
# Groq / LLM configuration
# ---------------------------------------------------------------------------
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_DEFAULT_MODEL = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")
GROQ_REQUEST_TIMEOUT = int(os.getenv("GROQ_TIMEOUT", "60"))
# Keep each completion below the free/on-demand 1,000 output-token quota. These
# can be raised when the Groq organization has a higher OTPM limit.
GROQ_MAX_TOKENS_PROFILE = int(os.getenv("GROQ_MAX_TOKENS_PROFILE", "900"))
GROQ_MAX_TOKENS_MATCH = int(os.getenv("GROQ_MAX_TOKENS_MATCH", "550"))
GROQ_TEMPERATURE = 0.2  # low temperature for deterministic structured output
# Output-token budget per minute of the Groq organization (the free/on-demand
# tier allows 1,000). 0 = learn it from Groq's first rate-limit response. All
# calls share this budget, so parallel scoring paces itself instead of failing.
GROQ_OUTPUT_TOKENS_PER_MINUTE = int(os.getenv("GROQ_OUTPUT_TOKENS_PER_MINUTE", "0"))
# Longest a single AI call may wait for rate-limit headroom before giving up.
GROQ_MAX_WAIT_SECONDS = float(os.getenv("GROQ_MAX_WAIT_SECONDS", "150"))


NAUKRI_EMAIL = os.getenv("NAUKRI_EMAIL", "")
NAUKRI_PASSWORD = os.getenv("NAUKRI_PASSWORD", "")

SHINE_EMAIL = os.getenv("SHINE_EMAIL", "")
SHINE_PASSWORD = os.getenv("SHINE_PASSWORD", "")

INDEED_EMAIL = os.getenv("INDEED_EMAIL", "")
INDEED_PASSWORD = os.getenv("INDEED_PASSWORD", "")

GLASSDOOR_EMAIL = os.getenv("GLASSDOOR_EMAIL", "")
GLASSDOOR_PASSWORD = os.getenv("GLASSDOOR_PASSWORD", "")

# ---------------------------------------------------------------------------
# Smart matching: dimension weights (must sum to 100)
# ---------------------------------------------------------------------------
# The final 0-100 score is a weighted sum of five independent dimensions that a
# senior hiring manager would evaluate. Weights are tunable here.
MATCH_WEIGHTS = {
    "technical_skills": 30,   # required skills vs candidate proficiency level
    "project_relevance": 25,  # do the candidate's projects demonstrate the role's needs
    "experience_seniority": 20,  # seniority level appropriate for the role
    "domain_expertise": 15,   # relevant industries / domains worked in
    "soft_leadership": 10,    # communication, ownership, team management
}

# Selection-probability thresholds derived from the final weighted score.
HIGH_PROBABILITY_THRESHOLD = 75
MEDIUM_PROBABILITY_THRESHOLD = 50

# Minimum match score (0-100) a job must reach to be listed in the results.
# Jobs scoring below this threshold (including 0-scoring LLM failures) are
# excluded from the displayed matches.
MIN_MATCH_SCORE = 50


# ---------------------------------------------------------------------------
# Scraping configuration
# ---------------------------------------------------------------------------
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "20"))
SELENIUM_PAGE_LOAD_TIMEOUT = int(os.getenv("SELENIUM_PAGE_LOAD_TIMEOUT", "30"))
SELENIUM_SCRIPT_TIMEOUT = int(os.getenv("SELENIUM_SCRIPT_TIMEOUT", "20"))
SELENIUM_IMPLICIT_WAIT = int(os.getenv("SELENIUM_IMPLICIT_WAIT", "5"))

# A realistic, rotating set of desktop user agents. Using a current Chrome UA
# dramatically reduces the chance of being served a bot-interstitial.
USER_AGENTS: List[str] = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
]

DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    # Chrome client-hint headers. Without these a requests-based fetch is
    # trivially distinguishable from a real browser (strong bot signal).
    "Sec-Ch-Ua": '"Chromium";v="130", "Google Chrome";v="130", "Not?A_Brand";v="99"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}


# ---------------------------------------------------------------------------
# Anti-ghost-job configuration
# ---------------------------------------------------------------------------
# Jobs posted/updated more than this many days ago are flagged as ghost.
# Per requirements: "Posted/updated in the last ~2 weeks?" -> 14 days.
MAX_JOB_AGE_DAYS = int(os.getenv("MAX_JOB_AGE_DAYS", "14"))

# Keywords that strongly indicate an evergreen / permanently-reposted ghost role.
EVERGREEN_KEYWORDS: List[str] = [
    "evergreen",
    "ongoing hiring",
    "continuous recruitment",
    "always hiring",
    "rolling basis",
    "permanently posted",
    "requisition open",
    # Pipeline-building adverts with no vacancy behind them.
    "this is a future opportunity",
    "[expression of interest]",
]

# Heuristics that a listing comes from a staffing / recruitment agency rather
# than a direct employer. Matched (case-insensitive) against the company name
# or the posting agency field exposed by some boards.
AGENCY_KEYWORDS: List[str] = [
    "staffing",
    "consultancy",
    "consulting services",
    "recruitment",
    "recruiter",
    "talent acquisition",
    "hr solutions",
    "manpower",
    "adecco",
    "randstad",
    "kelly services",
    "allegis",
    "teksystems",
    "act1 group",
    "private limited - staffing",
    "anonymous",
]

# Boards where the agency filter is actively applied (per requirements).
AGENCY_FILTER_PLATFORMS = {"Naukri", "Indeed"}

# When True, the agency filter is applied to ALL platforms, not just the ones
# listed in AGENCY_FILTER_PLATFORMS. This catches agency/recruiter jobs that
# appear on LinkedIn, Glassdoor, Shine, etc.
AGENCY_FILTER_ALL_PLATFORMS = os.getenv("AGENCY_FILTER_ALL_PLATFORMS", "true").lower() in (
    "true", "1", "yes",
)

# How many of the three content-quality checks (recruiter context, specific
# requirements, salary & next steps) must fail before a job is flagged as a
# "thin / low-quality description" ghost. Set to 3 for the original lenient
# behaviour (all three must fail), or 2 for stricter filtering.
GHOST_CONTENT_MISSING_THRESHOLD = int(os.getenv("GHOST_CONTENT_MISSING_THRESHOLD", "2"))

# When a job's posted date cannot be parsed (posted_days_ago is None), assume
# this many days as a conservative default. Jobs older than MAX_JOB_AGE_DAYS
# are flagged; unknown-age jobs are treated as this many days old.
GHOST_UNKNOWN_DATE_DEFAULT_DAYS = int(os.getenv("GHOST_UNKNOWN_DATE_DEFAULT_DAYS", "14"))


# ---------------------------------------------------------------------------
# Anti-ghost-job: recruiter / team context heuristics
# ---------------------------------------------------------------------------
# Phrases that indicate a named recruiter, hiring manager, or clear team context.
RECRUITER_CONTEXT_KEYWORDS: List[str] = [
    "hiring manager",
    "recruiter",
    "talent acquisition",
    "reporting to",
    "you will report",
    "you will work with",
    "you will join",
    "team of",
    "our team",
    "the team",
    "join our",
    "work alongside",
    "collaborate with",
    "you will be part of",
    "you will collaborate",
    "you will partner",
    "you will own",
    "you will lead",
    "you will manage",
    "you will build",
    "you will design",
    "you will develop",
    "you will drive",
    "you will support",
    "you will be responsible",
    "you will be accountable",
    "your responsibilities",
    "your role",
    "in this role",
    "about the role",
    "about you",
    "what you'll do",
    "what you will do",
    "who you are",
    "we are looking for",
    "we're looking for",
    "we are seeking",
    "we're seeking",
    "we are hiring",
    "we're hiring",
]

# Email / contact patterns that indicate a named recruiter or hiring manager.
RECRUITER_EMAIL_PATTERN = r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"

# ---------------------------------------------------------------------------
# Anti-ghost-job: specific / coherent requirements heuristics
# ---------------------------------------------------------------------------
# A job with fewer than this many distinct requirement bullets is likely a
# vague "3-in-1 wish list" rather than a specific, coherent role.
MIN_REQUIREMENT_BULLETS = 3

# Keywords that indicate vague / generic requirements (a "wish list").
VAGUE_REQUIREMENT_KEYWORDS: List[str] = [
    "must have",
    "should have",
    "nice to have",
    "good to have",
    "preferred",
    "plus",
    "bonus",
    "desired",
    "familiarity with",
    "knowledge of",
    "experience with",
    "understanding of",
    "exposure to",
    "ability to",
    "willingness to",
    "passion for",
    "interest in",
    "self-starter",
    "team player",
    "fast-paced",
    "dynamic environment",
    "multitask",
    "multi-task",
    "detail-oriented",
    "detail oriented",
    "results-driven",
    "results driven",
    "go-getter",
    "go getter",
    "out-of-the-box",
    "out of the box",
    "think outside",
    "problem solver",
    "problem-solver",
    "communication skills",
    "interpersonal skills",
    "organizational skills",
    "organisational skills",
    "time management",
    "attention to detail",
]

# ---------------------------------------------------------------------------
# Anti-ghost-job: salary / next-steps heuristics
# ---------------------------------------------------------------------------
# Patterns that indicate a salary range is stated.
SALARY_PATTERNS: List[str] = [
    r"\$\s?\d{2,3}[kK]?\s*[-–—to]+\s*\$\s?\d{2,3}[kK]?",
    r"₹\s?\d{1,2}(\.\d)?\s*(L|l|LPA|lpa|Lakh|lakh)\s*[-–—to]+\s*₹\s?\d{1,2}(\.\d)?\s*(L|l|LPA|lpa|Lakh|lakh)",
    r"\d{2,3}[kK]\s*[-–—to]+\s*\d{2,3}[kK]",
    r"\d{1,2}(\.\d)?\s*(L|l|LPA|lpa|Lakh|lakh)\s*[-–—to]+\s*\d{1,2}(\.\d)?\s*(L|l|LPA|lpa|Lakh|lakh)",
    r"salary\s*(range|band|package|compensation)",
    r"compensation\s*(range|band|package)",
    r"pay\s*range",
    r"annual\s*(salary|compensation|pay)",
    r"ctc\s*[-–—]",
    r"ctc\s*range",
]

# Phrases that indicate clear next steps are stated.
NEXT_STEPS_KEYWORDS: List[str] = [
    "apply",
    "apply now",
    "submit your resume",
    "submit your application",
    "send your resume",
    "send your cv",
    "email your resume",
    "email your cv",
    "contact us",
    "contact",
    "next steps",
    "next step",
    "interview process",
    "interview",
    "hiring process",
    "recruitment process",
    "selection process",
    "how to apply",
    "to apply",
    "click apply",
    "click the apply",
    "apply button",
    "apply here",
    "apply today",
    "apply online",
    "apply through",
    "apply via",
    "apply at",
    "apply to",
    "apply with",
    "apply using",
    "apply by",
    "apply before",
    "apply until",
    "apply for",
    "apply on",
    "apply in",
    "apply from",
    "apply within",
    "apply directly",
    "apply directly to",
    "apply directly at",
    "apply directly via",
    "apply directly through",
    "apply directly on",
    "apply directly with",
    "apply directly using",
    "apply directly by",
]


def _env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("true", "1", "yes")


# ---------------------------------------------------------------------------
# Verified job sources (official, ToS-friendly APIs)
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent
# Writable directory for the SQLite database (accounts, credits, tracker, cache).
DATA_DIR = Path(os.getenv("DATA_DIR", str(PROJECT_ROOT / "var")))
# Curated list of employers whose public ATS job boards are queried directly.
EMPLOYER_BOARDS_FILE = Path(
    os.getenv("EMPLOYER_BOARDS_FILE", str(PROJECT_ROOT / "data" / "employers.json"))
)
# Employer boards are cached because one fetch returns every open role.
BOARD_CACHE_TTL_SECONDS = int(os.getenv("BOARD_CACHE_TTL_HOURS", "6")) * 3600
SEARCH_CACHE_TTL_SECONDS = int(os.getenv("SEARCH_CACHE_TTL_MINUTES", "60")) * 60
SOURCE_FETCH_WORKERS = int(os.getenv("SOURCE_FETCH_WORKERS", "8"))
# Identify the app honestly to the public job APIs.
SOURCE_USER_AGENT = os.getenv(
    "SOURCE_USER_AGENT", "ProfileJobMatch/2.0 (+https://github.com/)"
)

# Adzuna aggregator API (free key at https://developer.adzuna.com).
ADZUNA_APP_ID = os.getenv("ADZUNA_APP_ID", "").strip()
ADZUNA_APP_KEY = os.getenv("ADZUNA_APP_KEY", "").strip()
ADZUNA_COUNTRY = os.getenv("ADZUNA_COUNTRY", "in").strip().lower()

# Himalayas remote-jobs API. Works without a key on a shared allowance; a free
# key (https://himalayas.app/api) raises the limit to 60 requests/minute.
HIMALAYAS_API_KEY = os.getenv("HIMALAYAS_API_KEY", "").strip()

# Employer-direct jobs are proven live by the employer's own ATS, so a longer
# age window applies before a requisition is considered stale.
VERIFIED_MAX_JOB_AGE_DAYS = int(os.getenv("VERIFIED_MAX_JOB_AGE_DAYS", "60"))

# Only the best locally pre-ranked jobs are sent to the LLM for deep scoring,
# which bounds Groq cost and latency per search.
MAX_LLM_SCORED_JOBS = int(os.getenv("MAX_LLM_SCORED_JOBS", "20"))
# Parallel Groq scoring calls. 429s are retried with backoff, so raising this
# is safe; it only helps while the Groq org's rate limit has headroom.
MATCH_CONCURRENCY = max(1, int(os.getenv("MATCH_CONCURRENCY", "3")))
# Minimum spacing (seconds) between the starts of successive scoring calls.
MATCH_SCORE_INTERVAL = float(os.getenv("MATCH_SCORE_INTERVAL", "0.5"))
# Parallel search-engine ATS cross-checks (legacy scrapers only).
MAX_CONCURRENT_ATS = min(8, max(1, int(os.getenv("MAX_CONCURRENT_ATS", "4"))))
GROQ_MAX_TOKENS_KIT = int(os.getenv("GROQ_MAX_TOKENS_KIT", "900"))

# Browser-automation scrapers for Naukri, LinkedIn, Indeed, etc. These sites'
# terms prohibit automated access, so they are off unless explicitly enabled
# for private, permitted use. Never enable them on a commercial deployment.
ENABLE_LEGACY_SCRAPERS = _env_bool("ENABLE_LEGACY_SCRAPERS")


# ---------------------------------------------------------------------------
# Accounts & billing
# ---------------------------------------------------------------------------
# Credits granted to every new account, and the cost of each paid action.
FREE_SIGNUP_CREDITS = int(os.getenv("FREE_SIGNUP_CREDITS", "5"))
SEARCH_CREDIT_COST = int(os.getenv("SEARCH_CREDIT_COST", "1"))
KIT_CREDIT_COST = int(os.getenv("KIT_CREDIT_COST", "1"))
# AI-scoring one job in the "New for you" list.
SCORE_CREDIT_COST = int(os.getenv("SCORE_CREDIT_COST", "1"))
RESUME_CREDIT_COST = int(os.getenv("RESUME_CREDIT_COST", "1"))
# The name customers see.
APP_NAME = os.getenv("APP_NAME", "").strip() or "RealRole"
# Refuse to run without sign-in. Otherwise a hosted copy whose secrets.toml is
# missing would give every visitor one shared, unlimited account. The Docker
# image turns this on.
REQUIRE_SIGN_IN = _env_bool("REQUIRE_SIGN_IN")
# Your published policies, linked on the landing page and the Account tab.
PRIVACY_URL = os.getenv("PRIVACY_URL", "").strip()
TERMS_URL = os.getenv("TERMS_URL", "").strip()
# Hosted checkout page (Stripe / Razorpay payment link) for buying credits.
PAYMENT_LINK_URL = os.getenv("PAYMENT_LINK_URL", "").strip()
SUPPORT_EMAIL = os.getenv("SUPPORT_EMAIL", "").strip()

# ---------------------------------------------------------------------------
# Email alerts for new matching openings (any SMTP account)
# ---------------------------------------------------------------------------
SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").strip()
ALERT_FROM = os.getenv("ALERT_FROM", "").strip() or SMTP_USER
if "@" not in ALERT_FROM and "@" in SMTP_USER:  # only a display name was given
    ALERT_FROM = formataddr((ALERT_FROM, SMTP_USER))
# Where links in alert emails point.
APP_URL = os.getenv("APP_URL", "http://localhost:8501").strip().rstrip("/")
# Alerts go out from this hour (0-23) in this time zone.
ALERT_HOUR = int(os.getenv("ALERT_HOUR", "8"))
ALERT_TIMEZONE = os.getenv("ALERT_TIMEZONE", "Asia/Kolkata").strip()
# Accounts with unlimited credits (comma-separated emails).
ADMIN_EMAILS = {
    e.strip().lower() for e in os.getenv("ADMIN_EMAILS", "").split(",") if e.strip()
}
# Credit packs shown on the Account tab: (name, credits, display price).
CREDIT_PACKS = [
    ("Starter", 20, os.getenv("PRICE_STARTER", "₹499")),
    ("Pro", 75, os.getenv("PRICE_PRO", "₹1,499")),
    ("Career Sprint", 200, os.getenv("PRICE_SPRINT", "₹2,999")),
]


@dataclass
class AppConfig:
    """Runtime configuration container passed through the pipeline."""

    groq_api_key: str = GROQ_API_KEY
    groq_model: str = GROQ_DEFAULT_MODEL
    
    naukri_email: str = NAUKRI_EMAIL
    naukri_password: str = NAUKRI_PASSWORD

    shine_email: str = SHINE_EMAIL
    shine_password: str = SHINE_PASSWORD

    indeed_email: str = INDEED_EMAIL
    indeed_password: str = INDEED_PASSWORD

    glassdoor_email: str = GLASSDOOR_EMAIL
    glassdoor_password: str = GLASSDOOR_PASSWORD

    max_job_age_days: int = MAX_JOB_AGE_DAYS
    verified_max_job_age_days: int = VERIFIED_MAX_JOB_AGE_DAYS

    platforms: List[str] = field(default_factory=list)
    use_selenium: bool = False
    headless: bool = True
    # Legacy scrapers: wait for the user to finish a CAPTCHA or login in Chrome.
    manual_challenge_wait: bool = False
    challenge_wait_seconds: int = 300
    max_jobs_per_platform: int = 15
    # Cross-checks scraped listings against search-engine results; only
    # meaningful for legacy scrapers (verified sources are already proven).
    enable_ats_cross_check: bool = False
    include_remote: bool = True
    max_llm_scored_jobs: int = MAX_LLM_SCORED_JOBS
    # ``JobPosting.key`` of jobs the user hid or already applied to.
    excluded_job_keys: FrozenSet[str] = frozenset()
    # Ghost-filter tunables
    agency_filter_all_platforms: bool = AGENCY_FILTER_ALL_PLATFORMS
    ghost_content_missing_threshold: int = GHOST_CONTENT_MISSING_THRESHOLD
    ghost_unknown_date_default_days: int = GHOST_UNKNOWN_DATE_DEFAULT_DAYS
    # Cross-platform deduplication
    dedupe_across_platforms: bool = True
    # Rate limiting (seconds between requests to the same host)
    request_delay: float = 1.0


# Verified sources, always available.
VERIFIED_SOURCES: List[str] = ["Direct employers", "Remote jobs (Himalayas)", "Adzuna"]

# Browser-automation scrapers, offered only when ENABLE_LEGACY_SCRAPERS is set.
LEGACY_PLATFORMS: List[str] = [
    "Naukri",
    "LinkedIn",
    "Shine",
    "Indeed",
    "FoundIt",
    "Glassdoor",
    "HireMee",
]
