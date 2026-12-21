"""Profile-Based Job Searcher with an Anti-Ghost-Job Engine.

A Streamlit application that:
  1. Parses an uploaded resume into a rich, structured profile (Groq LLM) -
     projects, skill proficiency levels, domain expertise and seniority.
  2. Pulls live roles, in parallel, from verified sources: employers' own ATS
     job boards (Greenhouse, Lever, Ashby, SmartRecruiters), the Himalayas
     remote-jobs API and the Adzuna jobs API. Sites without a public API
     (Naukri, LinkedIn, Indeed, ...) get pre-filled search links, and any job
     found there can be added under "My applications". Legacy browser
     scrapers are available only when ENABLE_LEGACY_SCRAPERS is set.
  3. Filters out likely ghost jobs (age, evergreen, agency, content quality).
  4. Pre-ranks jobs locally, then deep-scores the best ones with a
     multi-dimensional, hiring-manager-style evaluation (Groq LLM, 0-100).
  5. Produces gap analysis, a tailored application kit and resume (Word/PDF)
     per job, and an application tracker that keeps the kits.
  6. Remembers the profile (opt-in), flags new matching openings each visit and
     emails them daily or weekly on request.
  7. Supports hosted use: OIDC sign-in, credits, and credit-pack checkout.

Run with:  streamlit run app.py
"""

from __future__ import annotations

import hashlib
import logging
import re
import sys
import threading
import time
from collections import Counter
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote

import streamlit as st

from config import (
    APP_NAME,
    BOARD_CACHE_TTL_SECONDS,
    CREDIT_PACKS,
    ENABLE_LEGACY_SCRAPERS,
    FREE_SIGNUP_CREDITS,
    GROQ_API_KEY,
    GROQ_DEFAULT_MODEL,
    KIT_CREDIT_COST,
    LEGACY_PLATFORMS,
    PAYMENT_LINK_URL,
    PRIVACY_URL,
    REQUIRE_SIGN_IN,
    RESUME_CREDIT_COST,
    SCORE_CREDIT_COST,
    SEARCH_CREDIT_COST,
    SUPPORT_EMAIL,
    TERMS_URL,
    AppConfig,
)
from core.alerts import (
    FREQUENCIES,
    EmailError,
    build_email,
    email_configured,
    send_due_alerts,
    send_email,
    valid_address,
)
from core.auth import auth_configured, current_user
from core.ghost_job_filter import GhostJobFilter
from core.llm_client import GroqClient, LLMError
from core.matcher import JobMatcher
from core.models import JobPosting, MatchResult, UserProfile, job_key
from core.openings import (
    FOLLOW_UP_AFTER_DAYS,
    age_label,
    closed_job_keys,
    days_open,
    deduplicate_jobs,
    default_platforms,
    fetch_all_sources,
    matching_openings,
    needs_follow_up,
)
from core.preferences import experience_label, split_by_preferences
from core.prerank import diversified_shortlist, rank_jobs
from core.profile_extractor import ProfileExtractor
from core.resume_builder import (
    TailoredResume,
    apply_changes,
    file_stem,
    letter_docx,
    parse_resume,
    resume_docx,
    resume_pdf,
    review_proposals,
)
from core.sources import SOURCE_REGISTRY
from core.sources.adzuna import is_configured as adzuna_configured
from core.sources.employer_boards import EmployerBoardsSource, load_employers
from core.storage import TRACKER_STATUSES, InsufficientCredits, Storage
from utils.file_parser import FileParseError, extract_text_from_bytes
from utils.job_search import (
    apply_search_preferences,
    build_search_keywords,
    JOB_SITES,
    external_search_links,
    filter_jobs_by_market_preferences,
    matches_csv,
    normalise_site,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("jobsearcher")

st.set_page_config(
    page_title=APP_NAME,
    page_icon="🎯",
    layout="wide",
    initial_sidebar_state="auto",
)


# ---------------------------------------------------------------------------
# Shared resources
# ---------------------------------------------------------------------------
@st.cache_resource(show_spinner=False)
def get_storage() -> Storage:
    return Storage()


@st.cache_resource(show_spinner=False)
def start_board_refresher() -> bool:
    """Keep employer boards warm in the background so searches stay fast."""

    def loop() -> None:
        # The first pass only downloads boards whose cached copy has expired:
        # re-downloading all of them slows the app for a minute after a restart.
        force = False
        while True:
            try:
                counts = EmployerBoardsSource(AppConfig(), get_storage()).refresh_all(
                    force=force, workers=2  # leave the CPU to people using the app
                )
                force = True
                logger.info("Employer boards refreshed: %d boards", len(counts))
            except Exception:  # noqa: BLE001 - the refresher must never die
                logger.exception("Employer board refresh failed")
            time.sleep(max(BOARD_CACHE_TTL_SECONDS // 2, 600))

    threading.Thread(target=loop, name="board-refresher", daemon=True).start()
    return True


@st.cache_resource(show_spinner=False)
def start_alert_sender() -> bool:
    """Send due email alerts while the app runs (see also ``manage.py send-alerts``)."""

    def loop() -> None:
        while True:
            try:
                for outcome in send_due_alerts(get_storage()).values():
                    logger.info("Email alert: %s", outcome)
            except Exception:  # noqa: BLE001 - the sender must never die
                logger.exception("Email alert run failed")
            time.sleep(900)

    threading.Thread(target=loop, name="alert-sender", daemon=True).start()
    return True


storage = get_storage()
start_board_refresher()
if email_configured():
    start_alert_sender()


def render_unsubscribe(token: str) -> None:
    """Landing page of the link in every alert email; needs no sign-in."""
    st.title("Job alert emails")
    if st.session_state.get("unsubscribed"):
        st.success("Done. You won't get any more job alert emails.")
    # A button, because mail scanners open links automatically.
    elif st.button("Stop my job alert emails", type="primary"):
        storage.delete_alert_by_token(token)
        st.session_state.unsubscribed = True
        st.rerun()


if "unsubscribe" in st.query_params:
    render_unsubscribe(st.query_params["unsubscribe"])
    st.stop()


if REQUIRE_SIGN_IN and not auth_configured():
    logger.error("REQUIRE_SIGN_IN is on but .streamlit/secrets.toml has no [auth] section.")
    st.title(APP_NAME)
    st.error("Sign-in isn't set up yet. Please come back soon.")
    st.stop()


def _legacy_registry() -> dict:
    if not ENABLE_LEGACY_SCRAPERS:
        return {}
    from core.scrapers import SCRAPER_REGISTRY

    return SCRAPER_REGISTRY


# ---------------------------------------------------------------------------
# Landing page (signed-out visitors in hosted mode)
# ---------------------------------------------------------------------------
def policy_links() -> str:
    links = (("Privacy policy", PRIVACY_URL), ("Terms of service", TERMS_URL))
    return " · ".join(f"[{label}]({url})" for label, url in links if url)


def render_landing() -> None:
    st.caption(f"**{APP_NAME}**")
    st.title("🎯 Find real jobs that fit you, and land them faster")
    st.markdown(
        "Upload your resume once. We search **live openings straight from "
        f"employers' own careers sites** ({len(load_employers())}+ companies) "
        "plus remote roles worldwide, drop ghost listings, and score every "
        "role the way a hiring manager would. Found a job on LinkedIn or "
        "Naukri? Add it to your applications and get a tailored kit for it too."
    )
    c1, c2, c3 = st.columns(3)
    c1.markdown(
        "#### ✅ Only real openings\nEvery employer listing is confirmed live on "
        "the company's own applicant-tracking system. No ghost jobs or reposts."
    )
    c2.markdown(
        "#### 🧠 Hiring-manager scoring\nFive-dimension fit score, selection "
        "probability, and a gap analysis telling you exactly what to fix."
    )
    c3.markdown(
        "#### ✍️ Apply in minutes\nOne click drafts a tailored cover letter, "
        "resume bullets, interview prep and a recruiter message."
    )
    st.divider()
    st.markdown(
        f"**Start free: {FREE_SIGNUP_CREDITS} credits on sign-up.** "
        f"A search costs {SEARCH_CREDIT_COST} credit; an application kit costs "
        f"{KIT_CREDIT_COST}."
    )
    cols = st.columns(len(CREDIT_PACKS))
    for col, (name, credits, price) in zip(cols, CREDIT_PACKS):
        with col.container(border=True):
            st.markdown(f"**{name}**")
            st.markdown(f"### {price}")
            st.caption(f"{credits} credits")
    st.button("Sign in to get started", type="primary", on_click=st.login)
    if policy_links():
        st.caption(f"By signing in you accept our terms. {policy_links()}")


user = current_user()
if user is None:
    render_landing()
    st.stop()

if st.session_state.get("account_deleted"):  # until the sign-out completes
    st.success("Your account and all its data have been deleted.")
    st.stop()

storage.ensure_user(user.email, user.name, signup_credits=FREE_SIGNUP_CREDITS)


# ---------------------------------------------------------------------------
# Header & sidebar
# ---------------------------------------------------------------------------
head_left, head_right = st.columns([5, 2])
head_left.title("🎯 " + APP_NAME)
head_left.caption("Verified jobs • Hiring-manager scoring • Tailored application kits")
with head_right:
    if user.billed:
        st.metric("Credits", storage.credits(user.email))
    if user.hosted:
        st.caption(f"Signed in as {user.email}")
        st.button("Sign out", on_click=st.logout)

MAX_JOB_SITES = 20


def save_job_sites() -> None:
    """Tidy what the user picked or typed, and remember it."""
    sites, rejected = [], []
    for entry in st.session_state.job_sites:
        site = normalise_site(entry)
        if site is None:
            rejected.append(entry)
        elif site not in sites:
            sites.append(site)
    st.session_state.job_sites = sites
    st.session_state.rejected_sites = rejected
    storage.set_job_sites(user.email, sites)


def render_job_sites() -> None:
    if "job_sites" not in st.session_state:
        saved = storage.job_sites(user.email)
        st.session_state.job_sites = list(JOB_SITES) if saved is None else saved
    st.multiselect(
        "Job sites",
        options=list(JOB_SITES) + [s for s in st.session_state.job_sites if s not in JOB_SITES],
        key="job_sites",
        accept_new_options=True,
        max_selections=MAX_JOB_SITES,
        on_change=save_job_sites,
        placeholder="Choose or type a site",
        help="We give you a ready-filled search on each of these sites. They don't allow "
             "apps to search them automatically.",
    )
    st.caption("Click × to remove a site. To add one, type its address, such as reed.co.uk, and press Enter.")
    if st.session_state.get("rejected_sites"):
        st.warning("That isn't a website address. Try something like reed.co.uk.")


NOTICE_OPTIONS = {
    "Not stated": None, "Can join immediately": 0, "15 days": 15, "30 days": 30,
    "45 days": 45, "60 days": 60, "90 days": 90,
}

with st.sidebar:
    st.header("⚙️ Search setup")
    if user.hosted:
        groq_api_key_input, groq_model = "", GROQ_DEFAULT_MODEL
    else:
        groq_api_key_input = st.text_input(
            "Groq API key",
            type="password",
            help="Enter your key here, or set GROQ_API_KEY in the project's .env file.",
        )
        groq_model = st.text_input("Groq Model", value=GROQ_DEFAULT_MODEL)

    render_job_sites()
    if user.is_admin and not adzuna_configured():
        st.caption(
            "💡 Search far more companies: get a free key at "
            "[developer.adzuna.com](https://developer.adzuna.com) and set "
            "ADZUNA_APP_ID and ADZUNA_APP_KEY in .env."
        )
    st.subheader("Search preferences")
    st.caption("For **Find jobs**. **New for you** uses your saved profile's own settings.")
    title_override = st.text_input(
        "Job titles",
        placeholder="Backend Engineer, Python Developer",
        help="Comma-separated. Leave blank to use titles extracted from your resume.",
    )
    skills_override = st.text_input(
        "Skills",
        placeholder="Python, Django, PostgreSQL",
        help="Comma-separated. Leave blank to use skills extracted from your resume.",
    )
    location_override = st.text_input(
        "Preferred location",
        placeholder="Bengaluru or Remote",
        help="Leave blank to use the location extracted from your resume.",
    )
    years_override = st.number_input(
        "Years of experience", min_value=0.0, max_value=50.0, value=None, step=1.0, format="%g",
        placeholder="From your resume",
        help="Roles that clearly ask for much more, or much less, are set aside.",
    )
    salary_override = st.number_input(
        "Minimum salary (₹ lakh per year)", min_value=0.0, value=None, step=1.0, format="%g",
        placeholder="No minimum",
        help="Sets aside roles that state lower pay. Most listings don't state pay, and those "
             "stay in. Other currencies are converted at approximate rates.",
    )
    notice_override = NOTICE_OPTIONS[st.selectbox(
        "Notice period", list(NOTICE_OPTIONS),
        help="Sets aside roles that need someone sooner, and is used in your application kits.",
    )]
    include_remote = st.checkbox(
        "Include remote roles in my region", value=True
    )
    max_jobs = st.slider(
        "Max jobs per source", min_value=10, max_value=100, value=40, step=10
    )
    max_scored = st.slider(
        "Jobs to deep-score with AI",
        min_value=5,
        max_value=40,
        value=10,
        step=5,
        help=(
            "The best locally ranked jobs get the full hiring-manager evaluation; "
            "you can AI-score more from the results. On Groq's free tier about "
            "2-3 jobs are scored per minute."
        ),
    )
    use_selenium = headless = manual_challenges = enable_ats = False
    minimum_company_rating = 0.0
    if ENABLE_LEGACY_SCRAPERS:
        st.subheader("Legacy scrapers")
        st.caption("For private, permitted use only; see README.")
        use_selenium = st.checkbox("Use Selenium", value=True, help="Requires Chrome.")
        headless = st.checkbox("Headless browser", value=True)
        manual_challenges = st.checkbox(
            "Pause for manual CAPTCHA/login verification",
            value=False,
            help="Opens visible Chrome windows, one site at a time, and waits while you "
                 "complete a CAPTCHA or login.",
        )
        minimum_company_rating = st.slider(
            "Minimum company rating (out of 5)", min_value=0.0, max_value=5.0, value=0.0, step=0.1,
            help="0 = off. Jobs without a rating stay in.",
        )
        enable_ats = st.checkbox("Search-engine ATS cross-check", value=False)


# ---------------------------------------------------------------------------
# Search settings
# ---------------------------------------------------------------------------
def build_config() -> AppConfig:
    platforms = default_platforms()
    if ENABLE_LEGACY_SCRAPERS:
        platforms += [p for p in LEGACY_PLATFORMS if p in st.session_state.job_sites]
    return AppConfig(
        groq_api_key=groq_api_key_input.strip() or GROQ_API_KEY,
        groq_model=groq_model,
        platforms=platforms,
        use_selenium=use_selenium,
        headless=headless and not (manual_challenges and use_selenium),
        manual_challenge_wait=manual_challenges and use_selenium,
        max_jobs_per_platform=max_jobs,
        enable_ats_cross_check=enable_ats,
        include_remote=include_remote,
        max_llm_scored_jobs=max_scored,
    )


def current_llm() -> Optional[Tuple[str, str]]:
    """(API key, model) for AI calls, or ``None`` when no key is configured."""
    config = build_config()
    return (config.groq_api_key, config.groq_model) if config.groq_api_key else None


def load_saved_profile() -> Optional[UserProfile]:
    """A fresh copy of the profile the user chose to save, if any."""
    data = storage.saved_profile(user.email)
    return UserProfile.from_dict(data) if data else None


if "profile" not in st.session_state:
    # Returning users can score jobs and draft kits without a new upload.
    _saved_profile = load_saved_profile()
    if _saved_profile is not None:
        st.session_state.profile = _saved_profile


def _widget_id(job: JobPosting) -> str:
    return hashlib.sha1(job.key.encode("utf-8")).hexdigest()[:12]


def _plain(text: str) -> str:
    """Escape Markdown, so "$150K - $250K" is not shown as a formula."""
    return re.sub(r"([\\`*_$\[\]<>~#|])", r"\\\1", text)


def _job_link(title: str, url: str) -> str:
    return f"[{_plain(title)}]({url.replace(')', '%29').replace(' ', '%20')})" if url else _plain(title)


def track_job(job: JobPosting, score: Optional[int] = None) -> None:
    storage.save_job(
        user.email, job.key, job.title, job.company, job.url, job.location, score,
        description=job.description, salary=job.salary,
    )


# ---------------------------------------------------------------------------
# Profile display helpers
# ---------------------------------------------------------------------------
def render_profile(profile: UserProfile) -> None:
    """Render the rich extracted profile in an expander."""
    with st.expander("Extracted Profile", expanded=False):
        c1, c2 = st.columns(2)
        c1.markdown(f"**Years of experience:** {profile.years_of_experience}")
        c1.markdown(f"**Preferred location:** {profile.preferred_location or 'N/A'}")
        c1.markdown(f"**Seniority level:** {profile.seniority_level or 'N/A'}")
        c2.markdown("**Core skills:** " + ", ".join(profile.core_skills))
        c2.markdown("**Preferred titles:** " + ", ".join(profile.preferred_job_titles))
        if profile.summary:
            st.markdown(f"_{profile.summary}_")

        if profile.skill_proficiencies:
            st.markdown("**Skill proficiency levels:**")
            level_emoji = {
                "beginner": "🟢",
                "intermediate": "🟡",
                "advanced": "🟠",
                "expert": "🔴",
            }
            prof_cols = st.columns(4)
            for i, sp in enumerate(profile.skill_proficiencies):
                emoji = level_emoji.get(sp.level, "🟡")
                prof_cols[i % 4].markdown(f"{emoji} **{sp.skill}** — {sp.level}")

        if profile.domain_expertise:
            st.markdown("**Domain expertise:** " + ", ".join(profile.domain_expertise))

        if profile.projects:
            st.markdown("**Projects:**")
            for p in profile.projects:
                st.markdown(
                    f"- **{p.name}**"
                    + (f" — {p.role}" if p.role else "")
                    + (f" ({p.duration})" if p.duration else "")
                )
                if p.tech_stack:
                    st.markdown(f"  _Tech:_ {', '.join(p.tech_stack)}")
                if p.description:
                    st.markdown(f"  {p.description}")
                if p.impact:
                    st.markdown(f"  _Impact:_ {p.impact}")

        if profile.key_achievements:
            st.markdown("**Key achievements:**")
            for a in profile.key_achievements:
                st.markdown(f"- {a}")

        if profile.leadership_experience:
            st.markdown(f"**Leadership experience:** {profile.leadership_experience}")

        if profile.certifications:
            st.markdown("**Certifications:** " + ", ".join(profile.certifications))

        if profile.education:
            st.markdown(f"**Education:** {profile.education}")


# ---------------------------------------------------------------------------
# Results display helpers
# ---------------------------------------------------------------------------
def _probability_emoji(prob: str) -> str:
    return {"High": "🟢", "Medium": "🟡", "Low": "🔴"}.get(prob, "⚪")


def _confidence_emoji(conf: str) -> str:
    return {"High": "🟢", "Medium": "🟡", "Low": "🔴"}.get(conf, "⚪")


def render_gap_analysis(result: MatchResult) -> None:
    """Render the per-job gap analysis and improvement suggestions."""
    gap = result.gap_analysis
    if gap is None or not gap.has_gaps:
        st.success("No significant gaps identified — strong fit for this role. 🎯")
        return

    st.markdown("#### 🔍 Gap Analysis & Improvement Areas")
    sections = [
        ("Critical Skill Gaps", gap.critical_skill_gaps, "🔴"),
        ("Proficiency Gaps", gap.proficiency_gaps, "🟠"),
        ("Project Experience Gaps", gap.project_gaps, "🟡"),
        ("Experience / Seniority Gaps", gap.experience_gaps, "🟡"),
        ("Domain Gaps", gap.domain_gaps, "🟡"),
        ("Soft Skill Gaps", gap.soft_skill_gaps, "🟡"),
    ]
    for label, items, emoji in sections:
        if items:
            st.markdown(f"**{emoji} {label}:**")
            for item in items:
                st.markdown(f"- {_plain(item)}")

    if gap.improvement_suggestions:
        st.markdown("**💡 Improvement Suggestions:**")
        for s in gap.improvement_suggestions:
            st.markdown(f"- {_plain(s)}")


def _kit_as_text(job: JobPosting, kit: dict) -> str:
    lines = [f"Application kit: {job.title} at {job.company}", job.url, "", "COVER LETTER", kit["cover_letter"], ""]
    lines += ["TAILORED RESUME BULLETS"] + [f"- {b}" for b in kit["resume_bullets"]] + [""]
    lines.append("INTERVIEW PREP")
    for q in kit["interview_questions"]:
        lines += [f"Q: {q['question']}", f"   Tip: {q['answer_tip']}"]
    lines += ["", "OUTREACH MESSAGE", kit["outreach_message"]]
    return "\n".join(lines)


def _charge(cost: int, reason: str) -> bool:
    if user.billed:
        try:
            storage.spend(user.email, cost, reason)
        except InsufficientCredits:
            st.error("You're out of credits. Top up on the Account tab.")
            return False
    return True


def _refund(cost: int, reason: str) -> str:
    """Return the credit, and the words to add to the error message."""
    if not user.billed:
        return ""
    storage.grant(user.email, cost, f"refund: {reason}")
    return " Your credit was refunded."


def _cost_note(cost: int) -> str:
    return f" ({cost} credit{'s' if cost != 1 else ''})" if user.billed else ""


def _signature() -> str:
    """The candidate's name for the end of a letter, when we know it."""
    if user.hosted:
        return user.name
    name = parse_resume(st.session_state.get("resume_text") or "").name
    is_name = re.fullmatch(r"[^\W\d_][\w.'’-]*(?: [\w.'’-]+){1,3}", name)
    return name if is_name and not re.search(r"resume|curriculum|vitae", name, re.I) else ""


def generate_kit(job: JobPosting, score: Optional[int] = None, redraft: bool = False) -> None:
    """Charge for and draft an application kit, and keep it with the tracked job."""
    if not redraft and storage.kit(user.email, job.key):
        return  # never charge twice for the same kit
    llm = current_llm()
    profile: UserProfile | None = st.session_state.get("profile")
    if not llm or profile is None:
        st.error("This needs your profile (run a search first) and a Groq API key.")
        return
    if not _charge(KIT_CREDIT_COST, f"application kit: {job.title} @ {job.company}"):
        return
    try:
        with st.spinner("Drafting your tailored application kit…"):
            kit = GroqClient(*llm).generate_application_kit(
                profile.to_prompt_context(), job.to_prompt_context()
            )
    except Exception as exc:  # noqa: BLE001 - whatever went wrong, return the credit
        logger.exception("Kit generation failed")
        reason = exc if isinstance(exc, LLMError) else "unexpected error."
        st.error(f"Could not generate the kit: {reason}{_refund(KIT_CREDIT_COST, 'kit generation failed')}")
        return
    if kit["cover_letter"].endswith(",") and _signature():  # "Sincerely,"
        kit["cover_letter"] += f"\n{_signature()}"
    if job.key not in storage.saved_job_keys(user.email):
        track_job(job, score)
    storage.save_kit(user.email, job.key, kit)


def render_kit(job: JobPosting, kit: dict, scope: str = "") -> None:
    wid = scope + _widget_id(job)
    st.markdown("#### ✍️ Application kit")
    st.caption(
        "Kept in **My applications** until you remove the job there. Written by AI from your "
        "profile, so check every claim before you send it."
    )
    st.markdown("**Cover letter**")
    # Keyed by its text, so a redrafted letter replaces the one on screen.
    version = hashlib.sha1(kit["cover_letter"].encode("utf-8")).hexdigest()[:8]
    letter = st.text_area(
        "Cover letter", kit["cover_letter"], height=220, label_visibility="collapsed", key=f"cl_{wid}_{version}"
    )
    st.markdown("**Tailored resume bullets**")
    for b in kit["resume_bullets"]:
        st.markdown(f"- {_plain(b)}")
    if kit["interview_questions"]:
        st.markdown("**Likely interview questions**")
        for q in kit["interview_questions"]:
            st.markdown(
                f"- **{_plain(q['question'])}**"
                + (f"  \n  {_plain(q['answer_tip'])}" if q["answer_tip"] else "")
            )
    if kit["outreach_message"]:
        st.markdown("**Message to the hiring manager**")
        st.code(kit["outreach_message"], language=None, wrap_lines=True)
    c1, c2, c3 = st.columns(3)
    c1.download_button(
        "⬇️ Cover letter (Word)",
        lambda: letter_docx(letter),
        file_name=file_stem("Cover letter", job.company) + ".docx",
        mime=DOCX_MIME,
        key=f"cldl_{wid}",
        on_click="ignore",
        width="stretch",
    )
    c2.download_button(
        "⬇️ Whole kit (text)",
        _kit_as_text(job, {**kit, "cover_letter": letter}),
        file_name=file_stem("Application kit", job.company) + ".txt",
        key=f"kitdl_{wid}",
        on_click="ignore",
        width="stretch",
    )
    if c3.button(f"🔁 Draft again{_cost_note(KIT_CREDIT_COST)}", key=f"rekit_{wid}", width="stretch"):
        generate_kit(job, redraft=True)
        if storage.kit(user.email, job.key) != kit:
            st.rerun()


# ---------------------------------------------------------------------------
# Tailored resume
# ---------------------------------------------------------------------------
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def tailor_resume(job: JobPosting, resume_text: str) -> Optional[TailoredResume]:
    """Charge for and fetch suggested changes, keeping only the truthful ones."""
    llm = current_llm()
    if not llm:
        st.error("A Groq API key is required. Enter it in the sidebar or set GROQ_API_KEY.")
        return None
    resume = parse_resume(resume_text)
    if not resume.sections:
        st.error(
            "We couldn't find sections such as Experience or Skills in your resume. "
            "Try uploading a Word copy."
        )
        return None
    if not _charge(RESUME_CREDIT_COST, f"tailored resume: {job.title} @ {job.company}"):
        return None
    bullets = "\n".join(f"{n}. {line.text}" for n, line in resume.bullets().items())
    try:
        with st.spinner("Tailoring your resume to this job…"):
            data = GroqClient(*llm).tailor_resume(
                bullets, resume.section_text("summary"), resume.section_text("skills"),
                job.to_prompt_context(),
            )
        return review_proposals(resume, resume_text, f"{job.title}\n{job.description}", data)
    except Exception as exc:  # noqa: BLE001 - whatever went wrong, return the credit
        logger.exception("Resume tailoring failed")
        reason = exc if isinstance(exc, LLMError) else "unexpected error."
        st.error(
            f"Could not tailor the resume: {reason}{_refund(RESUME_CREDIT_COST, 'resume tailoring failed')}"
        )
        return None


def render_resume_panel(job: JobPosting, scope: str) -> None:
    """Tailor the user's own resume to one job. Works on this session's copy only."""
    wid = scope + _widget_id(job)
    st.markdown("#### 📄 Tailored resume")
    resume_text = st.session_state.get("resume_text")
    if not resume_text:
        st.caption(
            "We don't store resumes, so add yours once for this session. When you press the "
            "button, its summary, skills and experience bullets are sent to our AI provider "
            "(Groq) to tailor the wording."
        )
        uploaded = st.file_uploader("Your resume (PDF or DOCX)", type=["pdf", "docx"], key=f"rs_{wid}")
        if uploaded is None or read_resume(uploaded) is None:
            return
        resume_text = st.session_state.resume_text
    results = st.session_state.setdefault("tailored", {})
    result_key = (job.key, hashlib.sha256(resume_text.encode("utf-8")).hexdigest())
    tailored: Optional[TailoredResume] = results.get(result_key)
    if tailored is None:
        if not st.button(
            f"✨ Suggest changes for this job{_cost_note(RESUME_CREDIT_COST)}",
            key=f"tailor_{wid}",
            type="primary",
        ):
            return
        tailored = tailor_resume(job, resume_text)
        if tailored is None:
            return
        results[result_key] = tailored
        st.rerun()

    if tailored.changes:
        st.markdown(
            "**Suggested changes.** Tick the ones to use. Any that add something your resume "
            "doesn't say start unticked. Everything else stays in your own words."
        )
    else:
        st.info("No changes suggested. You can still download a clean copy of your resume.")
    accepted = set()
    for change in tailored.changes:
        with st.container(border=True):
            if st.checkbox(f"**{change.label}**", value=not change.new_words, key=f"chg_{wid}_{change.id}"):
                accepted.add(change.id)
            if change.before:
                st.caption(f"Was: {_plain(change.before)}")
            st.markdown(_plain(change.after))
            if change.new_words:
                st.caption(
                    f"⚠️ Not in your resume: **{_plain(', '.join(change.new_words))}**. Tick only if it's true."
                )
    if tailored.rejected:
        st.caption(
            f"🛡️ {tailored.rejected} suggestion(s) dropped for adding a figure or skill that "
            "isn't in your resume."
        )
    if tailored.missing_keywords:
        st.warning(
            "**The job asks for these, and your resume doesn't mention them:** "
            + _plain(", ".join(tailored.missing_keywords))
            + ". If you have the experience, add it to the Word copy before applying."
        )
    resume = apply_changes(tailored, accepted)
    stem = file_stem(resume.name, job.title, job.company)
    c1, c2 = st.columns(2)
    c1.download_button(
        "⬇️ Download Word", lambda: resume_docx(resume), file_name=f"{stem}.docx", mime=DOCX_MIME,
        key=f"rdocx_{wid}", type="primary", on_click="ignore", width="stretch",
    )
    c2.download_button(
        "⬇️ Download PDF", lambda: resume_pdf(resume), file_name=f"{stem}.pdf", mime="application/pdf",
        key=f"rpdf_{wid}", type="primary", on_click="ignore", width="stretch",
    )
    st.caption("Read it through before you send it. We don't keep a copy, so download it now.")


def render_resume_toggle(job: JobPosting, scope: str, column) -> bool:
    """The button that opens and closes the resume panel; returns whether it is open."""
    key = f"resume_open_{scope}{_widget_id(job)}"
    if column.button("📄 Tailor my resume", key=f"btn_{key}", width="stretch"):
        st.session_state[key] = not st.session_state.get(key, False)
    return st.session_state.get(key, False)


def render_match_card(result: MatchResult, saved_keys: set, scope: str = "") -> None:
    """Render a single detailed match card with dimension breakdown and actions.

    ``scope`` prefixes widget keys so the same job can appear in two tabs.
    """
    job = result.job
    wid = scope + _widget_id(job)
    score_color = (
        "🟢" if result.score_percent >= 70 else "🟡" if result.score_percent >= 40 else "🔴"
    )
    with st.container(border=True):
        cols = st.columns([4, 2, 1])
        cols[0].markdown(
            f"### {score_color} {_job_link(job.title, job.url)}"
            f"\n\n**{_plain(job.company)}** · {_plain(job.platform)} · {_plain(job.location or 'N/A')}"
        )
        cols[1].metric("Match Score", f"{result.score_percent}%")
        cols[2].markdown(_job_link("🔗 Apply", job.url) if job.url else "🔗 No link")

        facts = []
        if job.source_type == "employer":
            facts.append("✅ Verified live on employer's careers site")
        elif job.platform == "Himalayas":
            facts.append("Via [Himalayas](https://himalayas.app)")
        if job.salary:
            facts.append(f"💰 {_plain(job.salary)}")
        if job.company_rating is not None:
            facts.append(f"⭐ {job.company_rating:g}/5 ({_plain(job.company_rating_source)})")
        if experience_label(job):
            facts.append(f"🎓 Asks for {experience_label(job)}")
        if age_label(job):
            facts.append(age_label(job))
        if job.is_remote:
            facts.append("🌍 Remote")
        if facts:
            st.caption(" · ".join(facts))

        prob_emoji = _probability_emoji(result.selection_probability)
        conf_emoji = _confidence_emoji(result.confidence)
        st.markdown(
            f"{prob_emoji} **Selection Probability: {result.selection_probability}**"
            f" &nbsp;·&nbsp; {conf_emoji} **Confidence: {result.confidence}**"
        )

        if result.verdict:
            st.markdown(f"_{_plain(result.verdict)}_")

        if result.dimension_scores:
            st.markdown("**Dimension breakdown:**")
            dim_cols = st.columns(len(result.dimension_scores))
            for i, d in enumerate(result.dimension_scores):
                label = d.name.replace("_", " ").title()
                dim_cols[i].metric(label, f"{d.score}%")
                if d.detail:
                    dim_cols[i].caption(_plain(d.detail))

        if result.key_strengths:
            st.markdown("**Key strengths:**")
            for s in result.key_strengths:
                st.markdown(f"- ✅ {_plain(s)}")

        if job.ats_verified and job.source_type != "employer":
            st.caption("✅ " + (job.ats_note or "ATS cross-checked."))

        with st.expander("🔍 Gap Analysis & Improvement Suggestions", expanded=False):
            render_gap_analysis(result)

        act1, act2, act3, act4 = st.columns(4)
        if job.key in saved_keys:
            act1.button("📌 Saved to tracker", disabled=True, key=f"saved_{wid}", width="stretch")
        elif act1.button("📌 Save to tracker", key=f"save_{wid}", width="stretch"):
            track_job(job, result.score_percent)
            st.rerun()
        if act4.button("🚫 Not interested", key=f"hide_{wid}", width="stretch",
                       help="Hide this job from your results and future searches."):
            storage.hide_job(user.email, job.key)
            st.rerun()
        kit = storage.kit(user.email, job.key)
        if not kit and act2.button(
            f"✍️ Application kit{_cost_note(KIT_CREDIT_COST)}", key=f"kit_{wid}", type="primary", width="stretch",
            help="Cover letter, resume bullets, interview questions and a message to the hiring "
                 "manager. Also saves the job to your tracker.",
        ):
            generate_kit(job, result.score_percent)
            kit = storage.kit(user.email, job.key)
        resume_open = render_resume_toggle(job, scope, act3)
        if kit:
            render_kit(job, kit, scope)
        if resume_open:
            render_resume_panel(job, scope)


def render_improvement_summary(results: List[MatchResult]) -> None:
    """Aggregate the most common gaps and suggestions across all jobs."""
    suggestion_counter: Counter = Counter()
    gap_counter: Counter = Counter()
    for r in results:
        gap = r.gap_analysis
        if gap is None:
            continue
        for s in gap.improvement_suggestions:
            suggestion_counter[s] += 1
        for g in (
            gap.critical_skill_gaps
            + gap.proficiency_gaps
            + gap.project_gaps
            + gap.experience_gaps
            + gap.domain_gaps
            + gap.soft_skill_gaps
        ):
            gap_counter[g] += 1

    if not suggestion_counter and not gap_counter:
        return

    with st.expander("📈 Overall Profile Improvement Summary", expanded=False):
        st.caption(
            "Aggregated across all matched jobs — the most frequently cited "
            "gaps and improvement areas for your profile."
        )
        if gap_counter:
            st.markdown("**Most common gaps:**")
            for gap, count in gap_counter.most_common(8):
                st.markdown(f"- {_plain(gap)} ({count} job{'s' if count > 1 else ''})")
        if suggestion_counter:
            st.markdown("**Top improvement suggestions:**")
            for suggestion, count in suggestion_counter.most_common(8):
                st.markdown(f"- {_plain(suggestion)} ({count} job{'s' if count > 1 else ''})")


def render_results(
    results: List[MatchResult],
    ghost_jobs: List[JobPosting],
    other_jobs: List[JobPosting],
) -> None:
    st.header("📊 Matching Jobs")
    saved_keys = storage.saved_job_keys(user.email)
    hidden = storage.hidden_job_keys(user.email)
    results = [r for r in results if r.job.key not in hidden]
    other_jobs = [j for j in other_jobs if j.key not in hidden | saved_keys]
    render_save_profile_prompt("results")
    if st.session_state.get("profile") is not None:
        render_site_links(st.session_state.profile)
    if not results:
        st.info("No verified matching jobs to display.")
    else:
        st.download_button(
            "Download matches as CSV",
            data=matches_csv(results),
            file_name="job-matches.csv",
            mime="text/csv",
        )
        page_size = st.selectbox(
            "Matches per page",
            options=[5, 10, 20],
            index=1,
            key="matches_page_size",
        )
        page_count = max((len(results) + page_size - 1) // page_size, 1)
        current_page = min(
            st.session_state.get("matches_page", 1), page_count
        )
        nav_left, nav_status, nav_right = st.columns([1, 2, 1])
        with nav_left:
            if st.button(
                "← Previous",
                disabled=current_page <= 1,
                width="stretch",
                key="matches_previous",
            ):
                st.session_state.matches_page = current_page - 1
                st.rerun()
        with nav_status:
            st.markdown(
                f"<div style='text-align:center;padding-top:0.45rem'>"
                f"Page {current_page} of {page_count} · {len(results)} matches"
                "</div>",
                unsafe_allow_html=True,
            )
        with nav_right:
            if st.button(
                "Next →",
                disabled=current_page >= page_count,
                width="stretch",
                key="matches_next",
            ):
                st.session_state.matches_page = current_page + 1
                st.rerun()

        start = (current_page - 1) * page_size
        visible_results = results[start : start + page_size]

        table_rows = [
            {
                "Job Title": r.job.title,
                "Company": r.job.company,
                "Location": r.job.location,
                "Match %": r.score_percent,
                "Selection Probability": r.selection_probability,
                "Salary": r.job.salary,
                "Verified": "✅" if r.job.source_type == "employer" else "",
            }
            for r in visible_results
        ]
        st.dataframe(table_rows, width="stretch", hide_index=True)

        st.subheader("Detailed Cards")
        for r in visible_results:
            render_match_card(r, saved_keys)

        render_improvement_summary(results)

    misfits = [j for j in st.session_state.get("misfit_jobs", []) if j.key not in hidden | saved_keys]
    if other_jobs:
        render_score_more(other_jobs)
        with st.expander(f"📄 More relevant openings, not AI-scored ({len(other_jobs)})"):
            render_openings_table(other_jobs, "more")
    if misfits:
        with st.expander(f"⚖️ Set aside: experience, pay or notice period doesn't fit ({len(misfits)})"):
            render_openings_table(misfits, "misfit")

    render_attribution([r.job for r in results] + other_jobs + misfits)

    st.divider()
    with st.expander(f"👻 Filtered Ghost Jobs ({len(ghost_jobs)})", expanded=False):
        st.caption(
            "These listings were flagged as likely ghost jobs. Review them to "
            "verify the engine's accuracy."
        )
        if not ghost_jobs:
            st.success("No ghost jobs detected. 🎉")
        else:
            for job in ghost_jobs:
                reasons = job.raw_metadata.get("ghost_reasons", [])
                reason_text = ", ".join(reasons) if reasons else "flagged"
                st.markdown(
                    f"- **{_plain(job.title)}** — {_plain(job.company)} ({job.platform}) "
                    f"· _{reason_text}_"
                    + (f" · {_job_link('🔗 Link', job.url)}" if job.url else "")
                )


def render_attribution(jobs: List[JobPosting]) -> None:
    """Source credits required by the job APIs' terms."""
    platforms_shown = {j.platform for j in jobs}
    if "Adzuna" in platforms_shown:
        st.caption("Some jobs by [Adzuna](https://www.adzuna.com).")
    if "Himalayas" in platforms_shown:
        st.caption("Remote jobs sourced from [Himalayas](https://himalayas.app).")


def render_openings_table(
    jobs: List[JobPosting], scope: str, new_keys: frozenset = frozenset()
) -> List[JobPosting]:
    """List jobs with bulk save / hide actions; returns the selected jobs."""
    # Tying the widget to its rows clears the selection whenever they change,
    # so an action can never hit a job that moved into a selected position.
    digest = hashlib.sha1("\n".join(j.key for j in jobs).encode("utf-8")).hexdigest()[:12]
    any_misfit = any(j.raw_metadata.get("misfit") for j in jobs)
    rows = []
    for job in jobs:
        row = {"New": "🆕" if job.key in new_keys else ""} if new_keys else {}
        row.update({
            "Job Title": job.title,
            "Company": job.company,
            "Location": job.location,
            "Experience": experience_label(job),
            "Salary": job.salary,
            "Days open": days_open(job),
            "Relevance": job.raw_metadata.get("prerank", 0),
            "Link": job.url,
        })
        if any_misfit:
            row["Why set aside"] = job.raw_metadata.get("misfit", "")
        rows.append(row)
    event = st.dataframe(
        rows,
        column_config={"Link": st.column_config.LinkColumn("Link", display_text="Open")},
        width="stretch",
        hide_index=True,
        on_select="rerun",
        selection_mode="multi-row",
        key=f"{scope}_table_{digest}",
    )
    selected = [jobs[i] for i in event.selection.rows if i < len(jobs)]
    count = f" ({len(selected)})" if selected else ""
    save_col, hide_col = st.columns(2)
    if save_col.button(f"📌 Save to tracker{count}", disabled=not selected, key=f"{scope}_save", width="stretch"):
        for job in selected:
            track_job(job)
        st.rerun()
    if hide_col.button(f"🚫 Not interested{count}", disabled=not selected, key=f"{scope}_hide", width="stretch"):
        for job in selected:
            storage.hide_job(user.email, job.key)
        st.rerun()
    if not selected:
        st.caption(f"Tick rows to save{', AI-score' if scope == 'feed' else ''} or hide them.")
    return selected


SCORE_MORE_BATCH = 5
MAX_AI_SCORED_PER_SEARCH = 40


def render_score_more(other_jobs: List[JobPosting]) -> None:
    """Let the user deep-score the next best openings on demand (no extra credit,
    capped per search to bound AI cost)."""
    scored = st.session_state.get("ai_scored_count", 0)
    llm = current_llm()
    profile = st.session_state.get("profile")
    if not llm or profile is None or scored >= MAX_AI_SCORED_PER_SEARCH:
        return
    batch_size = min(SCORE_MORE_BATCH, len(other_jobs), MAX_AI_SCORED_PER_SEARCH - scored)
    if not st.button(f"🧠 AI-score the next {batch_size} openings", key="score_more"):
        return
    batch = other_jobs[:batch_size]
    matcher = JobMatcher(GroqClient(*llm))
    with st.spinner(f"Scoring {batch_size} more openings…"):
        new_results = matcher.match(profile, batch)
    failed_keys = {j.key for j in matcher.failed_jobs}
    batch_keys = {j.key for j in batch}
    st.session_state.other_jobs = [j for j in other_jobs if j.key not in batch_keys or j.key in failed_keys]
    st.session_state.match_results = sorted(
        st.session_state.match_results + new_results, key=lambda r: r.score_percent, reverse=True
    )
    st.session_state.ai_scored_count = scored + batch_size - len(failed_keys)
    st.rerun()


def render_site_links(profile: UserProfile) -> None:
    """Pre-filled searches on job sites that have no public API."""
    links = external_search_links(profile, sites=st.session_state.job_sites)
    if not links:
        return
    with st.expander("🌐 Search your job sites", expanded=True):
        st.caption(
            "Each link opens the site's own search with your job titles and location "
            "already filled in. Found a role you like? Add it under "
            "**My applications** to get an application kit and tailored resume for it."
        )
        by_keyword: dict = {}
        for link in links:
            by_keyword.setdefault(link["keyword"], []).append(link)
        for keyword, items in by_keyword.items():
            st.markdown(f"**{_plain(keyword)}:** " + " · ".join(f"[{i['site']}]({i['url']})" for i in items))


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------
def extract_profile_cached(client: GroqClient, resume_text: str, model: str) -> UserProfile:
    """Parse the resume once per session; re-runs reuse the extracted profile.

    Cached in the user's session only, never on disk, so resume data is not
    retained after the session ends.
    """
    digest = hashlib.sha256(f"{model}\n{resume_text}".encode("utf-8")).hexdigest()
    cache = st.session_state.setdefault("profile_cache", {})
    if digest not in cache:
        cache[digest] = ProfileExtractor(client).extract(resume_text)
    # Return a copy so search overrides never leak into the cached original.
    cached = cache[digest]
    return UserProfile(**{**cached.__dict__, "core_skills": list(cached.core_skills),
                          "preferred_job_titles": list(cached.preferred_job_titles)})


def read_resume(uploaded) -> Optional[str]:
    """Return the resume's text, or ``None`` after showing why it failed."""
    if uploaded is None:
        st.error("Please upload a resume file.")
        return None
    try:
        # Kept for this session only, so resumes can be tailored without a new upload.
        st.session_state.resume_text = extract_text_from_bytes(uploaded.getvalue(), uploaded.name)
        return st.session_state.resume_text
    except FileParseError as exc:
        st.error(f"Could not read resume: {exc}")
    except Exception as exc:  # noqa: BLE001
        logger.exception("Resume could not be read")
        st.error(
            "We couldn't open that file. It may be damaged or password-protected. "
            "Try saving it again as PDF or Word."
        )
    return None


def run_pipeline(uploaded) -> None:
    config = build_config()
    if not config.groq_api_key:
        st.error(
            "A Groq API key is required. Enter it in the sidebar, or set "
            "GROQ_API_KEY in the project's .env file."
        )
        return
    remembered = load_saved_profile()
    saved_profile = remembered if uploaded is None else None
    resume_text = None
    if saved_profile is None:
        resume_text = read_resume(uploaded)
        if resume_text is None:
            return
    # Hidden jobs and ones already applied to should not use up AI scoring.
    config.excluded_job_keys = frozenset(storage.hidden_job_keys(user.email)) | {
        row["job_key"] for row in storage.saved_jobs(user.email) if row["status"] != "Saved"
    }

    if user.billed:
        try:
            storage.spend(user.email, SEARCH_CREDIT_COST, "job search")
        except InsufficientCredits:
            st.error("You're out of credits. Top up on the Account tab to keep searching.")
            return

    def refund(reason: str) -> None:
        if user.billed:
            storage.grant(user.email, SEARCH_CREDIT_COST, f"refund: {reason}")
            st.caption("Your search credit was refunded.")

    progress = st.progress(0.0, text="Starting…")
    status = st.empty()

    # --- 1. Profile extraction ---
    status.info("📄 Analysing your resume…")
    try:
        client = GroqClient(config.groq_api_key, config.groq_model)
        profile = saved_profile or extract_profile_cached(client, resume_text, config.groq_model)
    except LLMError as exc:
        st.error(f"Profile extraction failed: {exc}")
        refund("profile extraction failed")
        return
    except Exception as exc:  # noqa: BLE001 - never crash the UI
        logger.exception("Unexpected profile extraction error")
        st.error("Profile extraction failed unexpectedly. Please try again.")
        refund("profile extraction failed")
        return
    if remembered is not None:
        # A new resume says nothing about pay or notice, so keep what was saved.
        profile.min_salary_lpa = remembered.min_salary_lpa
        profile.notice_period_days = remembered.notice_period_days
    apply_search_preferences(
        profile, title_override, skills_override, location_override,
        years=years_override, min_salary_lpa=salary_override, notice_period_days=notice_override,
    )
    progress.progress(0.15, text="✅ Profile extracted.")
    render_profile(profile)

    # --- 2. Fetch jobs from every source in parallel ---
    registry = {**SOURCE_REGISTRY, **_legacy_registry()}
    status.info(f"🔎 Searching {len(load_employers())} companies' careers sites and remote jobs…")
    all_jobs, notes, stats = fetch_all_sources(config, profile, registry, storage)
    progress.progress(0.45, text="✅ Sources searched.")

    with st.expander("📡 Source diagnostics", expanded=bool(notes) and not all_jobs):
        st.dataframe(stats, width="stretch", hide_index=True)
        for note in notes:
            st.caption(note)
        unhealthy = [h for h in storage.source_health() if h["consecutive_failures"]]
        if unhealthy:
            st.caption(
                "Feeds currently failing: "
                + ", ".join(f"{h['source']} ({h['last_error']})" for h in unhealthy)
            )

    if not all_jobs:
        st.warning(
            "No matching openings found. Try broader job titles, another "
            "location, or enable remote roles."
        )
        refund("no jobs found")
        return

    all_jobs = deduplicate_jobs(all_jobs)

    # --- 3. Ghost-job filtering ---
    status.info(f"🛡️ Checking {len(all_jobs)} listings for ghost jobs…")

    def on_filter_progress(processed: int, total: int) -> None:
        progress.progress(
            min(0.45 + 0.1 * (processed / max(total, 1)), 0.55),
            text=f"🛡️ Checked {processed}/{total} listings…",
        )

    clean_jobs, ghost_jobs = GhostJobFilter(config).filter(all_jobs, progress_cb=on_filter_progress)

    clean_jobs = filter_jobs_by_market_preferences(
        clean_jobs, minimum_company_rating=minimum_company_rating
    )

    # Openings that clearly don't suit the candidate should not use up AI scoring.
    clean_jobs, misfit_jobs = split_by_preferences(clean_jobs, profile)

    # --- 4. Local pre-rank, then deep AI scoring of the shortlist ---
    keywords = build_search_keywords(profile, limit=6)
    ranked = rank_jobs(clean_jobs, profile, keywords)
    shortlist, other_jobs = diversified_shortlist(ranked, config.max_llm_scored_jobs)

    status.info(f"🧠 Deep-scoring your top {len(shortlist)} matches…")
    matcher = JobMatcher(client)

    def on_match_progress(processed: int, total: int) -> None:
        progress.progress(
            0.55 + 0.43 * (processed / max(total, 1)),
            text=f"Scoring {processed}/{total}…",
        )

    # match() paces Groq calls, drops jobs below MIN_MATCH_SCORE and sorts.
    results = matcher.match(profile, shortlist, progress_cb=on_match_progress)
    if matcher.failed_count:
        st.warning(
            f"{matcher.failed_count} of {len(shortlist)} job(s) could not be AI-scored "
            "(AI rate limit or service error). They are listed under **More relevant "
            "openings**, where you can score them later."
        )
        # Unscored jobs stay visible, at the top of the remaining openings.
        other_jobs = matcher.failed_jobs + other_jobs

    progress.progress(1.0, text="✅ Done.")
    status.success(
        f"Found {len(results)} strong matches from {len(all_jobs)} live openings "
        f"({len(ghost_jobs)} ghost listings removed"
        + (f", {len(misfit_jobs)} set aside as not fitting your experience, pay or notice period" if misfit_jobs else "")
        + ")."
    )
    if not clean_jobs:
        refund("no suitable jobs found")
    elif matcher.failed_count == len(shortlist):
        refund("AI scoring unavailable")

    # Persist results so pagination, saving and kit generation can rerun the
    # app without repeating the search.
    st.session_state.match_results = results
    st.session_state.ghost_jobs = ghost_jobs
    st.session_state.other_jobs = other_jobs
    # Set aside before ranking, so rank them now: best first.
    st.session_state.misfit_jobs = rank_jobs(misfit_jobs, profile, keywords)
    st.session_state.profile = profile
    st.session_state.matches_page = 1
    st.session_state.ai_scored_count = len(shortlist)


# ---------------------------------------------------------------------------
# Tabs
# ---------------------------------------------------------------------------
def render_save_profile_prompt(scope: str) -> None:
    """Offer to remember the profile from the last search. Strictly opt-in."""
    profile: Optional[UserProfile] = st.session_state.get("profile")
    if profile is None or storage.saved_profile(user.email):
        return
    with st.container(border=True):
        st.markdown("**🔔 Skip the upload next time and see new matching jobs on every visit**")
        st.caption(
            "Saves the profile extracted from your resume (skills, titles, location, "
            "experience, projects, education), not the resume file or its text. It is "
            "sent to our AI provider (Groq) only when you search, score a job or "
            "draft a kit. Delete it any time in **New for you**."
        )
        if st.button("Save my profile", key=f"save_profile_{scope}", type="primary"):
            storage.save_profile(user.email, profile.to_saved_dict())
            st.session_state.pop("feed", None)
            st.rerun()


FEED_SCORE_LIMIT = 5


def load_feed(profile: UserProfile) -> Dict:
    """Matching openings for the saved profile, fetched once per session
    (and again when the profile or remote setting changes, or on refresh)."""
    signature = (hash(profile.to_prompt_context()), include_remote)
    feed = st.session_state.get("feed")
    if feed and feed["signature"] == signature:
        return feed
    config = AppConfig(
        platforms=default_platforms(),
        max_jobs_per_platform=0,
        include_remote=include_remote,
        excluded_job_keys=frozenset(
            storage.hidden_job_keys(user.email) | storage.saved_job_keys(user.email)
        ),
    )
    with st.spinner("Checking employers' careers sites for openings that fit you…"):
        jobs, notes = matching_openings(config, profile, SOURCE_REGISTRY, storage)
    # Keep this session's earlier "new" flags when the list is refreshed.
    new_keys = storage.mark_seen(user.email, [j.key for j in jobs])
    if feed:
        new_keys |= feed["new_keys"]
    st.session_state.feed = {
        "signature": signature, "jobs": jobs, "notes": notes, "new_keys": new_keys,
    }
    return st.session_state.feed


def score_openings(jobs: List[JobPosting], profile: UserProfile) -> None:
    """Deep-score chosen feed jobs, charging per job and refunding failures."""
    llm = current_llm()
    if not llm:
        st.error("A Groq API key is required. Enter it in the sidebar or set GROQ_API_KEY.")
        return
    matcher = JobMatcher(GroqClient(*llm))
    scores = st.session_state.setdefault("feed_scores", {})
    failed = 0
    with st.spinner(f"🧠 Scoring {len(jobs)} job(s) like a hiring manager…"):
        for job in jobs:
            if user.billed:
                try:
                    storage.spend(user.email, SCORE_CREDIT_COST, f"job score: {job.title[:60]}")
                except InsufficientCredits:
                    st.error("You're out of credits. Top up on the Account tab.")
                    break
            result = matcher.score(profile, job)
            if matcher.failed_count > failed:
                failed = matcher.failed_count
                if user.billed:
                    storage.grant(user.email, SCORE_CREDIT_COST, "refund: scoring failed")
                continue
            scores[job.key] = result
    if failed:
        st.warning(f"{failed} job(s) could not be scored (AI rate limit or error). Try again in a minute.")


def render_saved_profile_settings(profile: UserProfile) -> None:
    with st.expander("⚙️ What I'm looking for"):
        with st.form("saved_profile_form"):
            titles = st.text_input("Job titles", ", ".join(profile.preferred_job_titles))
            skills = st.text_input("Skills", ", ".join(profile.core_skills))
            location = st.text_input("Preferred location", profile.preferred_location)
            c1, c2, c3 = st.columns(3)
            years = c1.number_input(
                "Years of experience", min_value=0.0, max_value=50.0, step=1.0, format="%g",
                value=float(min(max(profile.years_of_experience, 0), 50)),
            )
            min_salary = c2.number_input(
                "Minimum salary (₹ lakh per year, 0 = any)", min_value=0.0, step=1.0, format="%g",
                value=float(profile.min_salary_lpa),
            )
            notice_days = list(NOTICE_OPTIONS.values())
            notice = c3.selectbox(
                "Notice period", list(NOTICE_OPTIONS),
                index=notice_days.index(profile.notice_period_days)
                if profile.notice_period_days in notice_days else 0,
            )
            if st.form_submit_button("Save changes"):
                changed_years = years if years != profile.years_of_experience else None
                apply_search_preferences(profile, titles, skills, location, changed_years, min_salary)
                profile.notice_period_days = NOTICE_OPTIONS[notice]
                storage.save_profile(user.email, profile.to_saved_dict())
                st.session_state.profile = profile
                st.rerun()
        latest: Optional[UserProfile] = st.session_state.get("profile")
        if latest is not None and latest.to_prompt_context() != profile.to_prompt_context():
            if st.button("Replace with the profile from my last search"):
                storage.save_profile(user.email, latest.to_saved_dict())
                st.rerun()
        hidden_count = len(storage.hidden_job_keys(user.email))
        if hidden_count and st.button(f"Show my {hidden_count} hidden job(s) again"):
            storage.unhide_all(user.email)
            st.session_state.pop("feed", None)
            st.rerun()
        if st.button("🗑️ Delete my saved profile"):
            storage.delete_profile(user.email)
            for state_key in ("feed", "feed_scores", "profile"):
                st.session_state.pop(state_key, None)
            st.rerun()


def render_alert_settings(profile: UserProfile, jobs: List[JobPosting]) -> None:
    """Daily or weekly email with new openings that fit the saved profile."""
    if not email_configured():
        if user.is_admin:
            with st.expander("🔔 Email me new openings"):
                st.markdown(
                    "Add a mail account to `.env` and restart the app to switch this on:\n"
                    "```\nSMTP_HOST=smtp.gmail.com\nSMTP_USER=you@gmail.com\n"
                    "SMTP_PASSWORD=your-app-password\n```\n"
                    "Gmail needs an [app password](https://myaccount.google.com/apppasswords), "
                    "not your normal one."
                )
        return
    alert = storage.alert(user.email)
    with st.expander("🔔 Email me new openings" + (" · on" if alert else ""), expanded=not alert):
        with st.form("alert_form"):
            c1, c2 = st.columns([3, 2])
            if user.hosted:  # only ever to the verified sign-in address
                address = user.email
                c1.markdown(f"To **{_plain(address)}**")
            else:
                address = c1.text_input("Email address", alert["address"] if alert else "").strip()
            days = list(FREQUENCIES.values())
            frequency = c2.selectbox(
                "How often", list(FREQUENCIES),
                index=days.index(alert["every_days"]) if alert and alert["every_days"] in days else 0,
            )
            if st.form_submit_button("Save" if alert else "Turn on", type="primary"):
                if not valid_address(address):
                    st.error("Enter a valid email address.")
                else:
                    storage.set_alert(user.email, address, FREQUENCIES[frequency], include_remote)
                    st.rerun()
        if not alert:
            st.caption("You'll only get an email when something new fits. Every email has a stop link.")
            return
        if alert["last_error"]:
            st.warning(f"The last email didn't go out and will be retried. {alert['last_error']}")
        elif alert["sent_at"]:
            st.caption("Last email: " + time.strftime("%d %b %Y, %H:%M", time.localtime(alert["sent_at"])))
        if not user.hosted:
            st.caption(
                "Emails go out while this app is running. To get them when it's closed, schedule "
                "`python manage.py send-alerts` to run once an hour."
            )
        c1, c2 = st.columns(2)
        if c1.button(
            "✉️ Email me today's top 5 now", width="stretch",
            disabled=not jobs or st.session_state.get("test_email_sent", False),
        ):
            try:
                with st.spinner("Sending…"):
                    send_email(build_email(alert["address"], profile, jobs[:5], alert["token"], new=False))
                st.session_state.test_email_sent = True  # once per session
                st.success(f"Sent to {alert['address']}.")
            except EmailError as exc:
                st.error(str(exc))
        if c2.button("🔕 Turn off email alerts", width="stretch"):
            storage.delete_alert(user.email)
            st.rerun()


def render_feed_tab() -> None:
    profile = load_saved_profile()
    if profile is None:
        st.info(
            "Save your profile once and this page lists every live opening that fits "
            "you, with the ones added since your last visit marked 🆕. "
            "No upload, no credits."
        )
        if st.session_state.get("profile") is None:
            st.caption("To start, run a search on the **Find jobs** tab.")
        render_save_profile_prompt("feed")
        return

    feed = load_feed(profile)
    unavailable = storage.hidden_job_keys(user.email) | storage.saved_job_keys(user.email)
    jobs, misfits = split_by_preferences([j for j in feed["jobs"] if j.key not in unavailable], profile)
    new_keys = frozenset(j.key for j in jobs if j.key in feed["new_keys"])

    head, refresh = st.columns([5, 1])
    titles = ", ".join(profile.preferred_job_titles[:3]) or "your skills"
    head.markdown(
        f"#### {len(new_keys)} new · {len(jobs)} live openings for {titles}"
        + (f" in {profile.preferred_location}" if profile.preferred_location else "")
    )
    if refresh.button("🔄 Refresh", width="stretch"):
        feed["signature"] = None
        st.rerun()
    render_saved_profile_settings(profile)
    render_alert_settings(profile, jobs)

    if misfits:
        st.caption(
            f"⚖️ {len(misfits)} more set aside: the listing clearly doesn't fit your experience, "
            "pay or notice period."
        )
        if st.toggle("Show those too", key="feed_show_misfits"):
            jobs = jobs + misfits
    if not jobs:
        st.info("Nothing matches right now. Try broader job titles or another location above.")
    else:
        if new_keys and st.toggle("Only show new openings", key="feed_only_new"):
            jobs = [j for j in jobs if j.key in new_keys]
        jobs = sorted(jobs, key=lambda j: j.key not in new_keys)  # stable: best first within each
        selected = render_openings_table(jobs, "feed", new_keys)
        if selected:
            to_score = selected[:FEED_SCORE_LIMIT]
            cost = f", {len(to_score) * SCORE_CREDIT_COST} credit(s)" if user.billed else ""
            limit = f" (first {FEED_SCORE_LIMIT})" if len(selected) > FEED_SCORE_LIMIT else ""
            if st.button(f"🧠 AI-score selected{limit}{cost}", type="primary", key="feed_score"):
                score_openings(to_score, profile)
        render_attribution(jobs)

    scores = st.session_state.get("feed_scores", {})
    hidden = storage.hidden_job_keys(user.email)
    visible = [r for key, r in scores.items() if key not in hidden]
    if visible:
        st.subheader("Scored openings")
        saved_keys = storage.saved_job_keys(user.email)
        for result in sorted(visible, key=lambda r: r.score_percent, reverse=True):
            render_match_card(result, saved_keys, scope="f")
    if feed["notes"]:
        with st.expander(f"📡 Source notes ({len(feed['notes'])})"):
            for note in feed["notes"]:
                st.caption(note)
    render_site_links(profile)


def render_search_tab() -> None:
    has_saved_profile = storage.saved_profile(user.email) is not None
    uploaded = st.file_uploader("Upload your resume (PDF or DOCX)", type=["pdf", "docx"])
    if has_saved_profile and uploaded is None:
        st.caption("✅ Using your saved profile. Upload a resume only if it has changed.")
    cost = f" ({SEARCH_CREDIT_COST} credit)" if user.billed else ""
    clicked = st.button(
        f"🚀 Find my matches{cost}", type="primary", width="stretch",
        disabled=uploaded is None and not has_saved_profile,
    )
    if not has_saved_profile or uploaded is not None:
        st.caption(
            "When you search, your resume's text is sent to our AI provider (Groq) to read your "
            "skills and experience. We don't store your resume."
        )
    st.caption(
        f"We find and score jobs from {len(load_employers())} companies' own careers sites, plus remote "
        "roles. For the **Job sites** in the left pane, you get ready-filled search links."
    )
    if clicked:
        run_pipeline(uploaded)

    if "match_results" in st.session_state:
        render_results(
            st.session_state.match_results,
            st.session_state.get("ghost_jobs", []),
            st.session_state.get("other_jobs", []),
        )
    elif st.session_state.get("profile") is not None:
        render_site_links(st.session_state.profile)


def render_add_application() -> None:
    """Track jobs applied to elsewhere (LinkedIn, Naukri, referrals)."""
    with st.expander("➕ Add an application from another site"):
        with st.form("add_application", clear_on_submit=True):
            c1, c2 = st.columns(2)
            title = c1.text_input("Job title *").strip()
            company = c2.text_input("Company *").strip()
            url = c1.text_input("Job link", placeholder="https://…").strip()
            status = c2.selectbox("Status", TRACKER_STATUSES, index=1)
            description = st.text_area(
                "Job description", height=140,
                placeholder="Optional. Paste it to draft a kit or tailor your resume, and to keep "
                            "a copy if the listing closes.",
            ).strip()
            if not st.form_submit_button("Add to tracker"):
                return
        if not title or not company:
            st.error("Add at least the job title and company.")
        elif url and not url.lower().startswith(("http://", "https://")):
            st.error("The job link must start with http:// or https://.")
        else:
            key = job_key(url, title, company)
            if key in storage.saved_job_keys(user.email):
                st.warning("That job is already in your tracker.")
                return
            storage.save_job(user.email, key, title, company, url, description=description[:8000])
            storage.update_saved_job(user.email, key, status, "")
            st.rerun()


def render_job_workspace(rows: List[Dict], kit_keys: set) -> None:
    """Everything for one tracked job: description, kit and tailored resume."""
    st.divider()
    by_key = {r["job_key"]: r for r in rows}
    chosen = st.selectbox(
        "📂 Open a job to see its description, application kit and tailored resume",
        list(by_key),
        index=None,
        placeholder="Choose a job",
        format_func=lambda k: f"{by_key[k]['title']} · {by_key[k]['company']}"
        + (" · ✍️ kit" if k in kit_keys else ""),
        key="workspace_job",
    )
    if chosen is None or chosen not in by_key:
        return
    row = by_key[chosen]
    job = JobPosting(
        title=row["title"], company=row["company"], url=row["url"], location=row["location"],
        description=row["description"], salary=row["salary"], source_type="manual",
    )
    if not job.description:
        st.info("There's no job description saved for this one. Paste it to draft a kit or tailor your resume.")
        pasted = st.text_area("Job description", height=200, key=f"jd_{_widget_id(job)}")
        if st.button("Save description"):
            if pasted.strip():
                storage.set_job_description(user.email, chosen, pasted.strip()[:8000])
                st.rerun()
            else:
                st.error("Paste the job description first.")
    else:
        with st.expander("📄 Job description (your saved copy)"):
            st.text(job.description)
    kit = storage.kit(user.email, chosen)
    if job.description:
        c1, c2 = st.columns(2)
        if not kit and c1.button(
            f"✍️ Application kit{_cost_note(KIT_CREDIT_COST)}", key="ws_kit", type="primary", width="stretch"
        ):
            generate_kit(job)
            kit = storage.kit(user.email, chosen)
        resume_open = render_resume_toggle(job, "w", c2)
    else:
        resume_open = False
    if kit:
        render_kit(job, kit, scope="w")
    if resume_open:
        render_resume_panel(job, scope="w")


def render_tracker_tab() -> None:
    rows = storage.saved_jobs(user.email)
    render_add_application()
    if not rows:
        st.info("Save jobs from your search results to track your applications here.")
        return
    closed = closed_job_keys(rows, storage) if tab_tracker.open else set()
    counts = Counter(r["status"] for r in rows)
    metric_cols = st.columns(len(TRACKER_STATUSES))
    for col, status_name in zip(metric_cols, TRACKER_STATUSES):
        col.metric(status_name, counts.get(status_name, 0))

    quiet = [r for r in rows if needs_follow_up(r)]
    if quiet:
        st.warning(
            f"⏰ **Time to follow up:** no update for {FOLLOW_UP_AFTER_DAYS}+ days on "
            + "; ".join(f"{r['title']} ({r['company']})" for r in quiet[:5])
            + (f" and {len(quiet) - 5} more" if len(quiet) > 5 else "")
            + ". Once you have, add a note below and the reminder resets."
        )
    missed = [r for r in rows if r["status"] == "Saved" and r["job_key"] in closed]
    if missed:
        st.info(
            "🚪 **No longer listed by the employer:** "
            + "; ".join(f"{r['title']} ({r['company']})" for r in missed)
        )

    kit_keys = storage.kit_job_keys(user.email)
    table = [
        {
            "Remove": False,
            "Status": r["status"],
            "Last update": time.strftime("%Y-%m-%d", time.localtime(r["updated_at"])),
            "Listing": "🚪 Closed" if r["job_key"] in closed else "",
            "Kit": "✍️" if r["job_key"] in kit_keys else "",
            "Job Title": r["title"],
            "Company": r["company"],
            "Location": r["location"],
            "Match %": r["score"],
            "Notes": r["notes"],
            "Link": r["url"],
        }
        for r in rows
    ]
    edited = st.data_editor(
        table,
        column_config={
            "Remove": st.column_config.CheckboxColumn(
                "Remove", width="small", help="Also deletes its application kit."
            ),
            "Status": st.column_config.SelectboxColumn("Status", options=TRACKER_STATUSES, required=True),
            "Link": st.column_config.LinkColumn("Link", display_text="Open"),
            "Notes": st.column_config.TextColumn("Notes", max_chars=500),
        },
        disabled=["Last update", "Listing", "Kit", "Job Title", "Company", "Location", "Match %", "Link"],
        hide_index=True,
        width="stretch",
        key="tracker_editor",
    )
    if st.button("💾 Save changes", type="primary"):
        for original, row in zip(rows, edited):
            if row["Remove"]:
                storage.delete_saved_job(user.email, original["job_key"])
            elif row["Status"] != original["status"] or (row["Notes"] or "") != original["notes"]:
                storage.update_saved_job(user.email, original["job_key"], row["Status"], row["Notes"] or "")
        st.success("Tracker updated.")
        st.rerun()
    render_job_workspace(rows, kit_keys)


def _checkout_url() -> str:
    if "stripe.com" in PAYMENT_LINK_URL:
        return f"{PAYMENT_LINK_URL}{'&' if '?' in PAYMENT_LINK_URL else '?'}prefilled_email={quote(user.email)}"
    return PAYMENT_LINK_URL


def render_account_tab() -> None:
    if not user.billed:
        st.info(
            "Usage is unlimited in local/admin mode. Configure `[auth]` in "
            "`.streamlit/secrets.toml` to enable sign-in and credits (see README)."
        )
    else:
        st.metric("Credit balance", storage.credits(user.email))
        st.caption(
            f"A search costs {SEARCH_CREDIT_COST} credit, AI-scoring a job in New for you "
            f"{SCORE_CREDIT_COST}, an application kit {KIT_CREDIT_COST}, and a tailored "
            f"resume {RESUME_CREDIT_COST}."
        )
        cols = st.columns(len(CREDIT_PACKS))
        for col, (name, credits, price) in zip(cols, CREDIT_PACKS):
            with col.container(border=True):
                st.markdown(f"**{name}**")
                st.markdown(f"### {price}")
                st.caption(f"{credits} credits")
        if PAYMENT_LINK_URL:
            st.link_button("Buy credits", _checkout_url(), type="primary")
            st.caption(
                "Credits are added to the email you're signed in with, usually "
                "within a few hours of payment."
            )
        elif SUPPORT_EMAIL:
            st.markdown(f"To buy credits, email **{SUPPORT_EMAIL}**.")
        history = storage.ledger(user.email)
        if history:
            st.markdown("**History**")
            st.dataframe(
                [
                    {
                        "When": time.strftime("%Y-%m-%d %H:%M", time.localtime(h["created_at"])),
                        "Credits": f"{h['delta']:+d}",
                        "Reason": h["reason"],
                    }
                    for h in history
                ],
                hide_index=True,
                width="stretch",
            )
    with st.expander("Privacy & data"):
        st.markdown(
            "- Your resume is processed in memory for your session and is **not stored**.\n"
            "- Resume text and job descriptions are sent to Groq to generate scores and kits.\n"
            "- We store your email, credit history, your job sites, and the jobs you save or hide, with their "
            "application kits. Removing a job from **My applications** deletes its kit.\n"
            "- Tailored resumes are **not stored**.\n"
            "- If you choose **Save my profile**, we also store the profile extracted from your "
            "resume and which openings you have seen, plus your email alert settings if you turn "
            "alerts on. Delete it all any time in **New for you**.\n"
            + (f"- Questions about your data? Email {SUPPORT_EMAIL}.\n" if SUPPORT_EMAIL else "")
        )
        if policy_links():
            st.markdown(policy_links())
    if user.hosted:
        render_delete_account()


def render_delete_account() -> None:
    with st.expander("Delete my account"):
        st.markdown(
            "This permanently deletes your profile, applications, kits, alerts and credit "
            "history. **Unused credits are lost.** It can't be undone. We keep only a scrambled "
            "form of your email address, so free credits aren't given twice."
        )
        sure = st.checkbox("I understand, delete everything", key="delete_account_sure")
        if st.button("🗑️ Delete my account", disabled=not sure):
            storage.delete_account(user.email)
            st.session_state.clear()
            st.session_state.account_deleted = True  # so a rerun cannot recreate it
            st.logout()


TAB_LABELS = ["🔎 Find jobs", "✨ New for you", "📋 My applications", "💳 Account"]
# Returning users land on their new openings. Decided once, so saving a
# profile mid-session does not switch tabs.
if "default_tab" not in st.session_state:
    st.session_state.default_tab = TAB_LABELS[1 if storage.saved_profile(user.email) else 0]
tab_search, tab_feed, tab_tracker, tab_account = st.tabs(
    TAB_LABELS, default=st.session_state.default_tab, key="main_tabs", on_change="rerun"
)
with tab_search:
    render_search_tab()
with tab_feed:
    # Opening the tab is what marks jobs as seen, so only run it when shown.
    if tab_feed.open:
        render_feed_tab()
with tab_tracker:
    render_tracker_tab()
with tab_account:
    render_account_tab()
