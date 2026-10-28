"""Smoke-test script: verifies imports, syntax, and core logic."""

import sys


def main():
    # 1. Import everything
    import config
    from core.models import UserProfile, JobPosting, MatchResult, ScrapeResult, GhostFlag
    from core.llm_client import GroqClient, LLMError
    from core.profile_extractor import ProfileExtractor
    from core.matcher import JobMatcher
    from core.ghost_job_filter import GhostJobFilter
    from core.ats_verifier import ATSVerifier
    from core.scrapers import SCRAPER_REGISTRY
    from utils.file_parser import extract_text_from_bytes
    from utils.web_utils import build_session, parse_relative_date, days_since
    print("All imports OK")
    print("Scrapers:", list(SCRAPER_REGISTRY.keys()))

    # 2. Date parsing
    assert days_since("3 days ago") == 3, days_since("3 days ago")
    assert days_since("today") == 0, days_since("today")
    assert days_since("Just posted") == 0, days_since("Just posted")
    print("Date parsing OK")

    # 3. JobPosting age
    j = JobPosting(title="SDE", company="Acme", platform="LinkedIn", posted_days_ago=45)
    assert j.age_days == 45, j.age_days
    p = UserProfile(core_skills=["Python"], years_of_experience=5,
                   preferred_job_titles=["SDE"], preferred_location="Bangalore")
    assert "Python" in p.to_prompt_context()
    print("Models OK")

    # 4. Ghost-job filter (ATS disabled to avoid network)
    from config import AppConfig
    cfg = AppConfig(groq_api_key="test", enable_ats_cross_check=False)
    gf = GhostJobFilter(cfg)
    jobs = [
        JobPosting(title="Old", company="Acme", platform="LinkedIn", posted_days_ago=45),
        JobPosting(title="Evergreen", company="Acme", platform="Naukri",
                   description="We are always hiring on a rolling basis"),
        JobPosting(title="Agency", company="XYZ Staffing", platform="Indeed", is_agency=True),
        JobPosting(title="Good", company="Acme", platform="LinkedIn", posted_days_ago=2),
    ]
    clean, ghost = gf.filter(jobs)
    clean_titles = [x.title for x in clean]
    ghost_titles = [(x.title, x.raw_metadata.get("ghost_reasons")) for x in ghost]
    print("clean:", clean_titles)
    print("ghost:", ghost_titles)
    assert "Good" in clean_titles, "Fresh direct-employer job should pass"
    assert "Old" in [g[0] for g in ghost_titles], "Old job should be ghost"
    assert "Evergreen" in [g[0] for g in ghost_titles], "Evergreen job should be ghost"
    assert "Agency" in [g[0] for g in ghost_titles], "Agency job should be ghost"
    print("Ghost filter OK")

    # 5. Test agency keyword matching with config keywords
    cfg2 = AppConfig(groq_api_key="test", enable_ats_cross_check=False)
    gf2 = GhostJobFilter(cfg2)
    agency_jobs = [
        JobPosting(title="Dev", company="Randstad Technologies", platform="LinkedIn", posted_days_ago=2),
        JobPosting(title="Dev", company="Kelly Services Inc", platform="LinkedIn", posted_days_ago=2),
        JobPosting(title="Dev", company="Teksystems", platform="LinkedIn", posted_days_ago=2),
        JobPosting(title="Dev", company="Acme Corp", platform="LinkedIn", posted_days_ago=2),
    ]
    clean2, ghost2 = gf2.filter(agency_jobs)
    ghost_companies = [g.company for g in ghost2]
    assert "Randstad Technologies" in ghost_companies, "Randstad should be flagged as agency"
    assert "Kelly Services Inc" in ghost_companies, "Kelly Services should be flagged as agency"
    assert "Teksystems" in ghost_companies, "Teksystems should be flagged as agency"
    assert "Acme Corp" not in ghost_companies, "Acme Corp should NOT be flagged as agency"
    print("Agency keyword matching OK")

    # 6. Test unknown date fallback
    cfg3 = AppConfig(groq_api_key="test", enable_ats_cross_check=False,
                     ghost_unknown_date_default_days=14)
    gf3 = GhostJobFilter(cfg3)
    unknown_date_job = JobPosting(title="Unknown Date", company="Acme", platform="LinkedIn")
    clean3, ghost3 = gf3.filter([unknown_date_job])
    assert len(ghost3) == 1, "Job with unknown date should be flagged (assumed 14 days)"
    assert ghost3[0].raw_metadata.get("ghost_reasons") is not None
    print("Unknown date fallback OK")

    print("\nALL CHECKS PASSED")


if __name__ == "__main__":
    main()
