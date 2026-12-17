import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from config import AppConfig
from core.ghost_job_filter import GhostJobFilter
from core.models import JobPosting, UserProfile
from core.prerank import (
    diversified_shortlist,
    location_matches,
    rank_jobs,
    seniority_fit,
    title_relevance,
)
from core.sources.adzuna import parse_results
from core.sources.base import html_to_text, parse_iso_date
from core.sources.employer_boards import EmployerBoardsSource, _normalise
from core.storage import InsufficientCredits, Storage


class StorageTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self._tmp.name) / "test.db")

    def tearDown(self) -> None:
        self._tmp.cleanup()


class CreditTests(StorageTestCase):
    def test_signup_bonus_is_granted_once(self) -> None:
        self.storage.ensure_user("A@x.com", signup_credits=5)
        self.storage.ensure_user("a@x.com", signup_credits=5)
        self.assertEqual(self.storage.credits("a@x.com"), 5)
        self.assertEqual(len(self.storage.ledger("a@x.com")), 1)

    def test_spend_refuses_overdraft(self) -> None:
        self.storage.ensure_user("a@x.com", signup_credits=1)
        self.storage.spend("a@x.com", 1, "search")
        with self.assertRaises(InsufficientCredits):
            self.storage.spend("a@x.com", 1, "search")
        self.assertEqual(self.storage.credits("a@x.com"), 0)

    def test_grant_creates_account_and_never_goes_negative(self) -> None:
        self.assertEqual(self.storage.grant("new@x.com", 20, "payment"), 20)
        self.assertEqual(self.storage.grant("new@x.com", -50, "correction"), 0)


class TrackerTests(StorageTestCase):
    def test_save_update_delete(self) -> None:
        self.storage.save_job("a@x.com", "k1", "Engineer", "Acme", "https://a/1", "Pune", 80)
        self.storage.save_job("a@x.com", "k1", "Engineer", "Acme", "https://a/1", "Pune", 85)
        rows = self.storage.saved_jobs("a@x.com")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["score"], 85)
        self.storage.update_saved_job("a@x.com", "k1", "Applied", "sent via referral")
        self.assertEqual(self.storage.saved_jobs("a@x.com")[0]["status"], "Applied")
        self.storage.update_saved_job("a@x.com", "k1", "Bogus", "")
        self.assertEqual(self.storage.saved_jobs("a@x.com")[0]["status"], "Saved")
        self.storage.delete_saved_job("a@x.com", "k1")
        self.assertEqual(self.storage.saved_jobs("a@x.com"), [])
        self.assertEqual(self.storage.saved_jobs("b@x.com"), [])

    def test_cache_expiry(self) -> None:
        self.storage.cache_set("k", {"v": 1}, ttl_seconds=60)
        self.assertEqual(self.storage.cache_get("k"), {"v": 1})
        self.storage.cache_set("old", [1], ttl_seconds=-1)
        self.assertIsNone(self.storage.cache_get("old"))


class PrerankTests(unittest.TestCase):
    def test_title_relevance_uses_synonyms_and_ignores_level(self) -> None:
        self.assertEqual(title_relevance("Senior Backend Developer", ["Backend Engineer"]), 1.0)
        self.assertEqual(title_relevance("Product Designer", ["Product Manager"]), 0.71)
        # A shared generic role noun alone is a weak match.
        self.assertLess(title_relevance("Engineering Manager", ["Product Manager"]), 0.5)
        self.assertLess(title_relevance("Frontend Engineer", ["Backend Engineer"]), 0.5)
        self.assertEqual(title_relevance("Accountant", ["Backend Engineer"]), 0.0)
        self.assertEqual(title_relevance("Python Engineer", ["Data Analyst"], ["Python"]), 0.75)

    def test_location_matching(self) -> None:
        self.assertTrue(location_matches("Bangalore, India", False, "Bengaluru"))
        self.assertTrue(location_matches("Gurgaon", False, "Gurugram or Remote"))
        self.assertFalse(location_matches("Hyderabad, India", False, "Bengaluru"))
        self.assertTrue(location_matches("Remote - India", True, "Bengaluru"))
        self.assertFalse(location_matches("Remote - India", True, "Bengaluru", include_remote=False))
        self.assertFalse(location_matches("Remote (US)", True, "Bengaluru"))
        self.assertTrue(location_matches("Remote (US)", True, "Remote"))
        self.assertTrue(location_matches("Pune, India", False, "India"))
        self.assertTrue(location_matches("Anywhere", False, ""))

    def test_seniority_fit(self) -> None:
        senior = UserProfile(seniority_level="senior")
        junior = UserProfile(seniority_level="junior")
        self.assertLess(seniority_fit("Software Engineer, Intern", senior), 1.0)
        self.assertLess(seniority_fit("Staff Engineer", junior), 1.0)
        self.assertEqual(seniority_fit("Software Engineer", senior), 1.0)

    def test_rank_and_diversify(self) -> None:
        profile = UserProfile(core_skills=["Python"], preferred_job_titles=["Backend Engineer"])
        jobs = [JobPosting(title="Backend Engineer", company="Big", url=f"https://b/{i}") for i in range(5)]
        jobs.append(JobPosting(title="Backend Engineer, Python", company="Small", url="https://s/1"))
        ranked = rank_jobs(jobs, profile, ["Backend Engineer"])
        self.assertEqual(ranked[0].company, "Small")
        shortlist, rest = diversified_shortlist(ranked, size=4, max_per_company=2)
        self.assertEqual([j.company for j in shortlist], ["Small", "Big", "Big", "Big"])
        self.assertEqual(len(shortlist) + len(rest), 6)


class SourceParsingTests(unittest.TestCase):
    def test_html_to_text_keeps_bullets_and_unescapes(self) -> None:
        text = html_to_text("&lt;p&gt;Role&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Go&lt;/li&gt;&lt;li&gt;K8s&lt;/li&gt;&lt;/ul&gt;")
        self.assertIn("Role", text)
        self.assertIn("- Go", text)
        self.assertIn("- K8s", text)

    def test_parse_iso_date_variants(self) -> None:
        self.assertEqual(parse_iso_date("2026-09-14T03:52:53-04:00"), date(2026, 9, 14))
        self.assertEqual(parse_iso_date("2026-04-07T17:12:35.753+00:00"), date(2026, 4, 7))
        self.assertEqual(parse_iso_date(1790573982021).year, 2026)
        self.assertIsNone(parse_iso_date("not a date"))

    def test_normalise_each_ats(self) -> None:
        gh = _normalise("greenhouse", "Groww", {
            "title": "SDE 2", "absolute_url": "https://gh/1", "location": {"name": "Remote, India"},
            "content": "&lt;p&gt;Build things&lt;/p&gt;", "updated_at": "2026-10-01T00:00:00Z",
        })
        self.assertTrue(gh["is_remote"])
        self.assertEqual(gh["description"], "Build things")
        lv = _normalise("lever", "CRED", {
            "text": "Backend Engineer", "hostedUrl": "https://lv/1", "country": "IN",
            "categories": {"allLocations": ["bangalore"]}, "workplaceType": "onsite",
            "description": "<p>Intro</p>", "lists": [{"text": "You have", "content": "<li>Go</li>"}],
            "salaryRange": {"min": 3000000, "max": 4500000, "currency": "INR", "interval": "per-year-salary"},
            "createdAt": 1790573982021,
        })
        self.assertEqual(lv["location"], "bangalore, India")
        self.assertIn("- Go", lv["description"])
        self.assertIn("INR 3,000,000-4,500,000", lv["salary"])
        ab = _normalise("ashby", "Ramp", {
            "title": "ML Engineer", "jobUrl": "https://ab/1", "location": "New York",
            "secondaryLocations": [{"location": "Remote (US)"}], "isRemote": True,
            "descriptionPlain": "Do ML", "publishedAt": "2026-04-07T17:12:35.753+00:00",
            "shouldDisplayCompensationOnJobPostings": True,
            "compensation": {"scrapeableCompensationSalarySummary": "$200K - $330K"},
        })
        self.assertEqual(ab["location"], "New York; Remote (US)")
        self.assertEqual(ab["salary"], "$200K - $330K")
        self.assertIsNone(_normalise("ashby", "Ramp", {"isListed": False}))

    def test_adzuna_parse(self) -> None:
        jobs = parse_results({"results": [{
            "title": "<strong>Python</strong> Developer", "redirect_url": "https://adz/1",
            "company": {"display_name": "Acme"}, "location": {"display_name": "Pune"},
            "description": "Short snippet", "created": "2026-10-30T10:00:00Z",
            "salary_min": 1200000, "salary_max": 1800000, "salary_is_predicted": "1",
        }, {"title": "", "redirect_url": "https://adz/2"}]}, country="in")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].title, "Python Developer")
        self.assertEqual(jobs[0].salary, "₹1,200,000-₹1,800,000 per year (Adzuna estimate)")
        self.assertTrue(jobs[0].raw_metadata["description_is_snippet"])

    def test_employer_search_filters_by_title_and_location(self) -> None:
        board = [
            {"title": "Backend Engineer", "url": "https://x/1", "location": "Bengaluru", "description": "Python",
             "posted": "2026-10-30", "salary": "", "is_remote": False, "company": "X", "ats": "lever"},
            {"title": "Backend Engineer", "url": "https://x/2", "location": "London", "description": "",
             "posted": None, "salary": "", "is_remote": False, "company": "X", "ats": "lever"},
            {"title": "Accountant", "url": "https://x/3", "location": "Bengaluru", "description": "",
             "posted": None, "salary": "", "is_remote": False, "company": "X", "ats": "lever"},
        ]
        profile = UserProfile(preferred_job_titles=["Backend Engineer"], preferred_location="Bangalore")
        with tempfile.TemporaryDirectory() as tmp:
            source = EmployerBoardsSource(AppConfig(), Storage(Path(tmp) / "t.db"))
            with mock.patch("core.sources.employer_boards.load_employers",
                            return_value=[{"ats": "lever", "board": "x", "name": "X"}]), \
                 mock.patch.object(source, "fetch_board", return_value=board):
                result = source.search(profile)
        self.assertEqual([j.url for j in result.jobs], ["https://x/1"])
        job = result.jobs[0]
        self.assertTrue(job.ats_verified)
        self.assertEqual(job.source_type, "employer")


class VerifiedGhostRuleTests(unittest.TestCase):
    def _flags(self, **kwargs):
        job = JobPosting(title="Engineer", company="Acme", **kwargs)
        return [f.reason for f in GhostJobFilter(AppConfig())._evaluate(job)]

    def test_verified_jobs_get_longer_age_window_and_skip_content_checks(self) -> None:
        thin = "Short but substantive description of the role. " * 3
        verified = dict(source_type="employer", ats_verified=True, description=thin)
        self.assertEqual(self._flags(posted_days_ago=45, **verified), [])
        self.assertEqual(self._flags(posted_days_ago=61, **verified), ["Older than 60 days"])
        self.assertEqual(self._flags(posted_days_ago=20), ["Older than 14 days"])

    def test_snippets_skip_content_checks(self) -> None:
        snippet = "A generic snippet with no requirements, salary or contact details at all. " * 2
        self.assertEqual(
            self._flags(posted_days_ago=1, description=snippet,
                        raw_metadata={"description_is_snippet": True}),
            [],
        )
        self.assertIn(
            "Thin / low-quality job description",
            self._flags(posted_days_ago=1, description=snippet),
        )

    def test_structured_salary_counts(self) -> None:
        job = JobPosting(description="Apply now", salary="₹20L-30L")
        self.assertTrue(GhostJobFilter._has_salary_and_next_steps(job))


if __name__ == "__main__":
    unittest.main()
