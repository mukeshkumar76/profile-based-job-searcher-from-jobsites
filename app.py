"""Profile-Based Job Searcher with an Anti-Ghost-Job Engine.

A Streamlit application that:
  1. Parses an uploaded resume into a rich, structured profile (Azure OpenAI) —
     including projects, skill proficiency levels, domain expertise, and
     seniority level.
  2. Scrapes Naukri, LinkedIn, Hirist, Shine, Indeed, FoundIt and Glassdoor
     for live listings.
  3. Filters out likely ghost jobs (age, evergreen, agency, ATS cross-check,
     recruiter context, requirement specificity, salary & next steps).
  4. Scores each verified job against the profile using a multi-dimensional,
     senior-hiring-manager-style evaluation (Azure OpenAI, 0-100) that considers
     projects, skill depth, seniority, domain expertise, and soft/leadership
     skills — not just keyword matches.
  5. Produces a per-job gap analysis with actionable improvement suggestions
     so the candidate can close the gap to the role's actual requirements.
  6. Renders sorted results, per-job dimension breakdowns, gap analysis, and
     an overall profile improvement summary.

Run with:  streamlit run app.py
"""

from __future__ import annotations

import logging
import re
import sys
import time
from collections import Counter
from typing import List

import streamlit as st

from config import (
    AZURE_OPENAI_API_KEY,
    AZURE_OPENAI_DEPLOYMENT,
    AZURE_OPENAI_ENDPOINT,
    MAX_CONCURRENT_MATCHES,
    MAX_CONCURRENT_SCRAPERS,
    SUPPORTED_PLATFORMS,
    AppConfig,
)
from core.ghost_job_filter import GhostJobFilter
from core.llm_client import AzureOpenAIClient, LLMError
from core.matcher import JobMatcher
from core.models import JobPosting, MatchResult, ScrapeResult, UserProfile
from core.profile_extractor import ProfileExtractor
from core.scraper_runner import scrape_platforms
from core.scrapers import SCRAPER_REGISTRY
from utils.file_parser import FileParseError, extract_text_from_bytes
from utils.job_search import (
    apply_search_preferences,
    filter_jobs_by_market_preferences,
    matches_csv,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("jobsearcher")


# ---------------------------------------------------------------------------
# Streamlit page configuration
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="Profile-Based Job Searcher",
    page_icon="🎯",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.title("🎯 Profile-Based Job Searcher")
st.caption("Scrape • Verify • Smart-Match — with an explicit anti-ghost-job engine.")


# ---------------------------------------------------------------------------
# Sidebar: configuration
# ---------------------------------------------------------------------------
with st.sidebar:
    st.header("⚙️ Configuration")
    azure_openai_api_key_input = st.text_input(
        "Azure OpenAI API key",
        value=AZURE_OPENAI_API_KEY,
        type="password",
        help="Enter your key here, or set AZURE_OPENAI_API_KEY in the project's .env file.",
    )
    azure_openai_endpoint = st.text_input(
        "Azure OpenAI endpoint",
        value=AZURE_OPENAI_ENDPOINT,
        help="Azure resource endpoint; /openai/v1 is optional.",
    )
    azure_openai_deployment = st.text_input(
        "Azure OpenAI deployment",
        value=AZURE_OPENAI_DEPLOYMENT,
    )
    platforms = st.multiselect(
        "Target Platforms",
        options=SUPPORTED_PLATFORMS,
        default=[
            "Naukri",
            "LinkedIn",
            "Hirist",
            "Shine",
            "Indeed",
            "FoundIt",
            "Glassdoor",
            "HireMee",
        ],
    )
    st.subheader("Search preferences")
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
    minimum_salary_lpa = st.number_input(
        "Minimum annual salary (INR LPA)",
        min_value=0.0,
        max_value=200.0,
        value=0.0,
        step=1.0,
        help=(
            "Set to 0 to disable. A reported bracket matches if its top end "
            "reaches this value; unknown salary stays visible by default."
        ),
    )
    minimum_company_rating = st.slider(
        "Minimum company rating (out of 5)",
        min_value=0.0,
        max_value=5.0,
        value=0.0,
        step=0.1,
        help="Set to 0 to disable. Ratings are shown only when provided by the job board.",
    )
    exclude_unknown_salary = st.checkbox(
        "Exclude jobs without parsed salary",
        value=False,
    )
    exclude_unknown_rating = st.checkbox(
        "Exclude jobs without company rating",
        value=False,
    )
    max_jobs = st.slider(
        "Max jobs per platform",
        min_value=5,
        max_value=40,
        value=15,
        step=5,
        help="Lower values reduce scraping, ATS checks, and Azure scoring time.",
    )
    use_selenium = st.checkbox(
        "Use Selenium (for JS-rendered sites)", value=True, help="Requires Chrome."
    )
    manual_challenges = st.checkbox(
        "Pause for manual CAPTCHA/login verification",
        value=True,
        help=(
            "Opens visible Chrome windows and waits when a job site requires "
            "a human checkbox or login. Platforms are checked sequentially."
        ),
    )
    enable_ats = st.checkbox(
        "Enable corporate ATS cross-check", value=True,
        help=(
            "Checks each eligible listing against corporate careers pages. "
            "This improves ghost-job detection but can add significant time; "
            "uncheck it for the fastest run."
        ),
    )
    headless = st.checkbox("Headless browser", value=True)

    st.divider()
    st.markdown(
        "**Anti-ghost signals**\n"
        "• Posted/updated in the last ~2 weeks\n"
        "• Confirmed live on company careers page\n"
        "• Named recruiter / clear team context\n"
        "• Specific, coherent requirements\n"
        "• Salary range and clear next steps"
    )


# ---------------------------------------------------------------------------
# File uploader
# ---------------------------------------------------------------------------
uploaded = st.file_uploader(
    "Upload your resume (PDF or DOCX)", type=["pdf", "docx"]
)


def build_config() -> AppConfig:
    return AppConfig(
        azure_openai_api_key=azure_openai_api_key_input.strip() or AZURE_OPENAI_API_KEY,
        azure_openai_endpoint=azure_openai_endpoint.strip() or AZURE_OPENAI_ENDPOINT,
        azure_openai_deployment=azure_openai_deployment.strip() or AZURE_OPENAI_DEPLOYMENT,
        platforms=platforms,
        use_selenium=use_selenium,
        headless=False if manual_challenges and use_selenium else headless,
        manual_challenge_wait=manual_challenges and use_selenium,
        challenge_wait_seconds=300,
        max_jobs_per_platform=max_jobs,
        enable_ats_cross_check=enable_ats,
    )


def extract_resume_text() -> str | None:
    if uploaded is None:
        st.error("Please upload a resume file.")
        return None
    try:
        return extract_text_from_bytes(uploaded.getvalue(), uploaded.name)
    except FileParseError as exc:
        st.error(f"Could not read resume: {exc}")
        return None
    except Exception as exc:  # noqa: BLE001
        st.error(f"Unexpected error reading file: {exc}")
        return None


# ---------------------------------------------------------------------------
# Cross-platform deduplication
# ---------------------------------------------------------------------------
def _normalize_key(job: JobPosting) -> str:
    """Build a normalized dedup key from title + company.

    The same role is frequently posted on multiple boards (e.g. a company
    posts to both Naukri and LinkedIn). We normalize by lowercasing,
    removing punctuation, and stripping common filler words so that
    "Senior Software Engineer - Acme Corp" and "senior software engineer
    at acme corp" collapse to the same key.
    """
    title = re.sub(r"[^\w\s]", " ", (job.title or "")).lower()
    company = re.sub(r"[^\w\s]", " ", (job.company or "")).lower()
    # Remove common filler words that don't affect identity.
    for filler in ("the", "a", "an", "at", "for", "and", "of", "in", "on"):
        title = re.sub(rf"\b{filler}\b", " ", title)
        company = re.sub(rf"\b{filler}\b", " ", company)
    title = re.sub(r"\s+", " ", title).strip()
    company = re.sub(r"\s+", " ", company).strip()
    return f"{title}::{company}"


def deduplicate_jobs(jobs: List[JobPosting]) -> List[JobPosting]:
    """Remove cross-platform duplicate listings.

    When the same role appears on multiple boards, we keep the first
    occurrence (which has the most complete data from the primary scraper)
    and drop the rest. A summary of removed duplicates is logged.
    """
    seen: dict[str, JobPosting] = {}
    duplicates: List[str] = []
    for job in jobs:
        key = _normalize_key(job)
        if key in seen:
            seen[key].merge_missing_market_details(job)
            duplicates.append(f"{job.title} @ {job.company} ({job.platform})")
            continue
        seen[key] = job
    if duplicates:
        logger.info("Deduplication: removed %d cross-platform duplicates.", len(duplicates))
        for d in duplicates:
            logger.debug("  duplicate: %s", d)
    return list(seen.values())


# ---------------------------------------------------------------------------
# Profile display helpers
# ---------------------------------------------------------------------------
def render_profile(profile: UserProfile) -> None:
    """Render the rich extracted profile in an expander."""
    with st.expander("Extracted Profile", expanded=True):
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


def _salary_display(job: JobPosting) -> str:
    if not job.salary_text:
        return "Not disclosed"
    if job.salary_min_lpa is None or job.salary_max_lpa is None:
        return job.salary_text
    bracket = (
        f"{job.salary_min_lpa:g}–{job.salary_max_lpa:g} LPA"
        if job.salary_min_lpa != job.salary_max_lpa
        else f"{job.salary_min_lpa:g} LPA"
    )
    return f"{job.salary_text} ({bracket} annual)"


def _rating_display(job: JobPosting) -> str:
    if job.company_rating is None:
        return "Not available"
    return f"{job.company_rating:g}/5"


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
                st.markdown(f"- {item}")

    if gap.improvement_suggestions:
        st.markdown("**💡 Improvement Suggestions:**")
        for s in gap.improvement_suggestions:
            st.markdown(f"- {s}")


def render_match_card(result: MatchResult) -> None:
    """Render a single detailed match card with dimension breakdown."""
    score_color = (
        "🟢" if result.score_percent >= 70 else "🟡" if result.score_percent >= 40 else "🔴"
    )
    with st.container(border=True):
        cols = st.columns([4, 2, 1])
        cols[0].markdown(
            f"### {score_color} [{result.job.title}]({result.job.url})"
            f"\n\n**{result.job.company}** · {result.job.platform} · {result.job.location or 'N/A'}"
        )
        cols[1].metric("Match Score", f"{result.score_percent}%")
        cols[2].markdown(
            f"[🔗 Open Job]({result.job.url})" if result.job.url else "🔗 No link"
        )
        market_cols = st.columns(2)
        market_cols[0].metric("Salary", _salary_display(result.job))
        market_cols[1].metric("Company Rating", _rating_display(result.job))
        if result.job.company_rating_source:
            st.caption(
                f"Company rating source: {result.job.company_rating_source}"
            )
        if result.job.salary_source:
            st.caption(f"Salary source: {result.job.salary_source}")

        # Probability + confidence badges
        prob_emoji = _probability_emoji(result.selection_probability)
        conf_emoji = _confidence_emoji(result.confidence)
        st.markdown(
            f"{prob_emoji} **Selection Probability: {result.selection_probability}**"
            f" &nbsp;·&nbsp; {conf_emoji} **Confidence: {result.confidence}**"
        )

        if result.verdict:
            st.markdown(f"_{result.verdict}_")

        # Dimension breakdown
        if result.dimension_scores:
            st.markdown("**Dimension breakdown:**")
            dim_cols = st.columns(len(result.dimension_scores))
            for i, d in enumerate(result.dimension_scores):
                label = d.name.replace("_", " ").title()
                dim_cols[i].metric(label, f"{d.score}%")
                if d.detail:
                    dim_cols[i].caption(d.detail)

        # Key strengths
        if result.key_strengths:
            st.markdown("**Key strengths:**")
            for s in result.key_strengths:
                st.markdown(f"- ✅ {s}")

        if result.job.ats_verified:
            st.caption("✅ " + (result.job.ats_note or "ATS cross-checked."))

        # Gap analysis (collapsible)
        with st.expander("🔍 Gap Analysis & Improvement Suggestions", expanded=False):
            render_gap_analysis(result)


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
                st.markdown(f"- {gap} ({count} job{'s' if count > 1 else ''})")
        if suggestion_counter:
            st.markdown("**Top improvement suggestions:**")
            for suggestion, count in suggestion_counter.most_common(8):
                st.markdown(f"- {suggestion} ({count} job{'s' if count > 1 else ''})")


def render_results(results: List[MatchResult], ghost_jobs: List[JobPosting]) -> None:
    st.header("📊 Matching Jobs")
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
                use_container_width=True,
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
                use_container_width=True,
                key="matches_next",
            ):
                st.session_state.matches_page = current_page + 1
                st.rerun()

        start = (current_page - 1) * page_size
        visible_results = results[start : start + page_size]

        # Compact dataframe-style table
        table_rows = [
            {
                "Job Title": r.job.title,
                "Company": r.job.company,
                "Platform": r.job.platform,
                "Location": r.job.location,
                "Salary": _salary_display(r.job),
                "Company Rating": _rating_display(r.job),
                "Match %": r.score_percent,
                "Selection Probability": r.selection_probability,
                "Profile Fit Summary": r.justification,
            }
            for r in visible_results
        ]
        st.dataframe(table_rows, width="stretch", hide_index=True)

        st.subheader("Detailed Cards")
        for r in visible_results:
            render_match_card(r)

        # Overall improvement summary
        render_improvement_summary(results)

    # Ghost jobs expander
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
                    f"- **{job.title}** — {job.company} ({job.platform}) "
                    f"· _{reason_text}_"
                    + (f" · [🔗 Link]({job.url})" if job.url else "")
                )


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------
def run_pipeline() -> None:
    config = build_config()
    if not config.azure_openai_api_key:
        st.error(
            "An Azure OpenAI API key is required. Enter it in the sidebar, or set "
            "AZURE_OPENAI_API_KEY in the project's .env file."
        )
        return
    if not config.azure_openai_endpoint:
        st.error("Set the Azure OpenAI endpoint in the sidebar or .env file.")
        return
    if not config.azure_openai_deployment:
        st.error("Set the Azure OpenAI deployment name in the sidebar or .env file.")
        return
    if not config.platforms:
        st.error("Select at least one target platform.")
        return

    resume_text = extract_resume_text()
    if not resume_text:
        return

    progress = st.progress(0.0, text="Starting pipeline…")
    status = st.empty()
    stage_times: dict[str, float] = {}

    # --- 1. Profile extraction ---
    status.info("📄 Parsing resume with Azure OpenAI (deep profile analysis)…")
    stage_started = time.perf_counter()
    try:
        client = AzureOpenAIClient(
            config.azure_openai_api_key,
            config.azure_openai_endpoint,
            config.azure_openai_deployment,
        )
        profile = ProfileExtractor(client).extract(resume_text)
    except LLMError as exc:
        st.error(f"Profile extraction failed: {exc}")
        return
    except Exception as exc:  # noqa: BLE001 - never crash the UI
        logger.exception("Unexpected profile extraction error")
        st.error(f"Profile extraction failed unexpectedly: {exc}")
        return
    stage_times["profile"] = time.perf_counter() - stage_started
    apply_search_preferences(
        profile, title_override, skills_override, location_override
    )
    progress.progress(0.15, text="✅ Profile extracted.")

    render_profile(profile)

    # --- 2. Scraping ---
    status.info("🔎 Scraping job boards…")
    if config.manual_challenge_wait:
        st.warning(
            "Human verification enabled: complete any CAPTCHA checkbox or login "
            "in the opened Chrome window. The application will continue after "
            "the challenge disappears."
        )
    all_jobs: List[JobPosting] = []
    scrape_errors: List[str] = []
    scrape_stats: List[dict] = []
    n_platforms = len(config.platforms)
    status.info(
        f"🔎 Scraping {n_platforms} job board(s) concurrently "
        f"(up to {MAX_CONCURRENT_SCRAPERS} at a time)…"
    )

    def on_scrape_progress(
        completed: int, total: int, platform: str, result: ScrapeResult
    ) -> None:
        status.info(
            f"🔎 Scraped {platform}: {len(result.jobs)} job(s) "
            f"({completed}/{total} platforms complete)…"
        )
        progress.progress(
            0.15 + 0.45 * (completed / max(total, 1)),
            text=f"Scraped {completed}/{total} platforms.",
        )

    stage_started = time.perf_counter()
    platform_results = scrape_platforms(
        config.platforms,
        SCRAPER_REGISTRY,
        config,
        profile,
        1 if config.manual_challenge_wait else MAX_CONCURRENT_SCRAPERS,
        progress_cb=on_scrape_progress,
    )
    stage_times["scraping"] = time.perf_counter() - stage_started
    for result in platform_results:
        all_jobs.extend(result.jobs)
        scrape_errors.extend(result.errors)
        scrape_stats.append(
            {
                "Platform": result.platform,
                "Fetched jobs": len(result.jobs),
                "Scraper notes": len(result.errors),
            }
        )

    with st.expander("📡 Platform fetch diagnostics", expanded=True):
        st.dataframe(scrape_stats, width="stretch", hide_index=True)

    if scrape_errors:
        with st.expander(f"⚠️ Scraping notes ({len(scrape_errors)})", expanded=True):
            for err in scrape_errors:
                st.caption(err)

    if not all_jobs:
        st.warning("No jobs were scraped. See the notes above; sites may be blocking automated access.")
        return

    # --- 2b. Cross-platform deduplication ---
    # The same role is frequently posted on multiple boards. Remove duplicates
    # before ghost filtering so we don't waste ATS cross-checks on dupes.
    before_dedup = len(all_jobs)
    all_jobs = deduplicate_jobs(all_jobs)
    removed = before_dedup - len(all_jobs)
    if removed:
        st.info(f"Removed {removed} cross-platform duplicate(s) before filtering.")

    st.info(f"Found {len(all_jobs)} raw listings. Running anti-ghost-job engine…")
    total_jobs = len(all_jobs)

    # --- 3. Ghost-job filtering ---
    # The ATS cross-check is network-bound, so a per-job progress callback keeps
    # the UI alive instead of appearing frozen while each listing is verified.

    def on_filter_progress(processed: int, total: int) -> None:
        pct = 0.62 + 0.10 * ((processed or 0) / max(total, 1))
        check_label = (
            "ATS cross-check" if config.enable_ats_cross_check else "job filters"
        )
        progress.progress(
            min(pct, 0.72),
            text=f"🛡️ Checking job {processed}/{total} ({check_label})…",
        )

    ghost_filter = GhostJobFilter(config)
    stage_started = time.perf_counter()
    clean_jobs, ghost_jobs = ghost_filter.filter(all_jobs, progress_cb=on_filter_progress)
    stage_times["Ghost filtering"] = time.perf_counter() - stage_started
    before_market_filter = len(clean_jobs)
    clean_jobs = filter_jobs_by_market_preferences(
        clean_jobs,
        minimum_salary_lpa=minimum_salary_lpa,
        minimum_company_rating=minimum_company_rating,
        exclude_unknown_salary=exclude_unknown_salary,
        exclude_unknown_rating=exclude_unknown_rating,
    )
    market_filtered_count = before_market_filter - len(clean_jobs)
    if market_filtered_count:
        st.info(
            f"Filtered out {market_filtered_count} verified job(s) using the "
            "salary/rating preferences."
        )

    progress.progress(0.72, text=f"✅ {len(clean_jobs)} verified, {len(ghost_jobs)} ghost.")

    # --- 4. Smart semantic matching ---
    status.info(
        "🧠 Smart-matching with Azure OpenAI "
        f"(up to {MAX_CONCURRENT_MATCHES} jobs concurrently)…"
    )
    matcher = JobMatcher(client, max_workers=MAX_CONCURRENT_MATCHES)

    def on_match_progress(processed: int, total: int) -> None:
        progress.progress(
            0.72 + 0.25 * (processed / max(total, 1)),
            text=f"Scoring {processed}/{total}…",
        )

    # match() scores concurrently, drops jobs below MIN_MATCH_SCORE, and sorts.
    stage_started = time.perf_counter()
    results = matcher.match(profile, clean_jobs, progress_cb=on_match_progress)
    stage_times["Azure scoring"] = time.perf_counter() - stage_started
    if matcher.failed_count:
        st.warning(
            f"{matcher.failed_count} of {len(clean_jobs)} job(s) could not be "
            "scored (Azure OpenAI error or rate limit) and are not shown. Check the "
            "server logs, or retry with fewer jobs per platform."
        )

    progress.progress(1.0, text="✅ Done.")
    status.success("Pipeline complete.")
    st.caption(
        "Stage times: "
        + " · ".join(f"{name}: {seconds:.1f}s" for name, seconds in stage_times.items())
    )

    # Persist the complete result set so pagination controls can rerun the app
    # without repeating scraping, filtering, or LLM scoring.
    st.session_state.match_results = results
    st.session_state.ghost_jobs = ghost_jobs
    st.session_state.matches_page = 1


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if st.button("🚀 Run Match", type="primary", use_container_width=True):
    run_pipeline()

if "match_results" in st.session_state:
    render_results(
        st.session_state.match_results,
        st.session_state.get("ghost_jobs", []),
    )
