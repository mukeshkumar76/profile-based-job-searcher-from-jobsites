import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from config import AppConfig
from core.models import JobPosting, Project, SkillProficiency, UserProfile
from core.openings import age_label, closed_job_keys, matching_openings, needs_follow_up
from core.prerank import location_matches, title_relevance
from core.sources import SOURCE_REGISTRY
from core.sources.employer_boards import _normalise
from core.storage import Storage

ACME = {"ats": "lever", "board": "acme", "name": "Acme"}


def listing(number: int, **overrides) -> dict:
    return {
        "title": "Backend Engineer", "url": f"https://jobs.lever.co/acme/{number}",
        "location": f"Bengaluru {number}", "description": "Python", "posted": None, "salary": "",
        "is_remote": False, "company": "Acme", "ats": "lever", **overrides,
    }


class StorageCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.storage = Storage(Path(tmp.name) / "t.db")

    def board(self, jobs=None, error=None):
        for target, kwargs in (
            ("load_employers", {"return_value": [ACME]}),
            ("EmployerBoardsSource.fetch_board", {"return_value": jobs, "side_effect": error}),
        ):
            for module in ("core.sources.employer_boards", "core.openings"):
                if module == "core.openings" and "." in target:
                    continue  # same class object
                patcher = mock.patch(f"{module}.{target}", **kwargs)
                patcher.start()
                self.addCleanup(patcher.stop)


class SavedProfileTests(StorageCase):
    def test_round_trip_never_stores_the_resume_text(self) -> None:
        profile = UserProfile(
            core_skills=["Python"], preferred_job_titles=["Backend Engineer"], raw_text="SECRET RESUME",
            projects=[Project(name="P", tech_stack=["Go"])], skill_proficiencies=[SkillProficiency("Python", "expert")],
        )
        self.storage.save_profile("A@x.com", profile.to_saved_dict())
        data = self.storage.saved_profile("a@x.com")
        self.assertNotIn("SECRET RESUME", str(data))
        restored = UserProfile.from_dict({**data, "field_from_the_future": 1})
        self.assertEqual(restored.to_prompt_context(), profile.to_prompt_context())
        self.storage.delete_profile("a@x.com")
        self.assertIsNone(self.storage.saved_profile("a@x.com"))


class SeenJobsTests(StorageCase):
    def test_first_visit_is_the_baseline_then_only_additions_are_new(self) -> None:
        self.assertEqual(self.storage.mark_seen("a@x.com", ["1", "2"]), set())
        self.assertEqual(self.storage.mark_seen("a@x.com", ["1", "2", "3"]), {"3"})
        self.assertEqual(self.storage.mark_seen("a@x.com", ["1", "2", "3"]), set())
        self.assertEqual(self.storage.mark_seen("b@x.com", ["9"]), set())

    def test_hidden_jobs_are_per_user_and_reversible(self) -> None:
        self.storage.hide_job("a@x.com", "1")
        self.assertEqual(self.storage.hidden_job_keys("A@x.com"), {"1"})
        self.assertEqual(self.storage.hidden_job_keys("b@x.com"), set())
        self.storage.unhide_all("a@x.com")
        self.assertEqual(self.storage.hidden_job_keys("a@x.com"), set())


class MatchingOpeningsTests(StorageCase):
    def test_excluded_jobs_free_their_place_in_the_company_cap(self) -> None:
        self.board([listing(n) for n in range(1, 8)])
        profile = UserProfile(preferred_job_titles=["Backend Engineer"], preferred_location="Bangalore")
        config = AppConfig(
            platforms=["Direct employers"], max_jobs_per_platform=0,
            excluded_job_keys=frozenset({"https://jobs.lever.co/acme/1"}),
        )
        jobs, notes = matching_openings(config, profile, SOURCE_REGISTRY, self.storage)
        self.assertEqual(notes, [])
        self.assertEqual(len(jobs), 5)
        self.assertNotIn("https://jobs.lever.co/acme/1", [j.key for j in jobs])


class ClosedJobTests(StorageCase):
    def closed(self, *urls, company="Acme"):
        rows = [{"company": company, "job_key": u} for u in urls]
        return closed_job_keys(rows, self.storage)

    def test_only_jobs_missing_from_their_own_feed_are_closed(self) -> None:
        self.board([listing(101), listing(202)])
        gone = "https://jobs.lever.co/acme/303"
        self.assertEqual(
            self.closed(gone, "https://jobs.lever.co/acme/101", "https://jobs.lever.co/acme/101/apply",
                        "https://www.linkedin.com/jobs/view/5", "backend engineer|acme"),
            {gone},
        )
        self.assertEqual(self.closed(gone, company="Someone Else"), set())

    def test_empty_or_failing_feed_proves_nothing(self) -> None:
        self.board([])
        self.assertEqual(self.closed("https://jobs.lever.co/acme/303"), set())

    def test_unreachable_feed_proves_nothing(self) -> None:
        self.board(error=ConnectionError())
        self.assertEqual(self.closed("https://jobs.lever.co/acme/303"), set())


class AgeTests(unittest.TestCase):
    def test_edited_listing_shows_its_original_age(self) -> None:
        job = JobPosting(posted_days_ago=2, raw_metadata={"open_days": 200})
        self.assertIn("Posted 200 days ago, updated 2d ago ⚠️", age_label(job))
        self.assertEqual(age_label(JobPosting(posted_days_ago=1)), "🕒 Posted 1 day ago")
        self.assertEqual(age_label(JobPosting()), "")

    def test_greenhouse_keeps_both_dates(self) -> None:
        item = _normalise("greenhouse", "X", {"updated_at": "2026-12-01", "first_published": "2026-01-01"})
        self.assertEqual((item["posted"], item["first_published"]), ("2026-12-01", "2026-01-01"))

    def test_follow_up_after_a_quiet_week(self) -> None:
        now = time.time()
        row = {"status": "Applied", "updated_at": now - 8 * 86400}
        self.assertTrue(needs_follow_up(row, now))
        self.assertFalse(needs_follow_up({**row, "updated_at": now - 86400}, now))
        self.assertFalse(needs_follow_up({**row, "status": "Rejected"}, now))


class LocationWordTests(unittest.TestCase):
    def test_places_match_whole_words_only(self) -> None:
        self.assertFalse(location_matches("Indianapolis, Indiana, USA", False, "India"))
        self.assertFalse(location_matches("Remote - Indiana", True, "Bengaluru"))
        self.assertFalse(location_matches("Remote - Malaysia", True, "India"))
        self.assertTrue(location_matches("IN - Bangalore; India", False, "India"))
        self.assertTrue(location_matches("Remote - Asia", True, "India"))


class CatchAllTitleTests(unittest.TestCase):
    def relevant(self, title, *wanted):
        return title_relevance(title, wanted) >= 0.5

    def test_generic_software_titles_fit_specific_software_roles(self) -> None:
        for title in ("Senior Software Engineer", "SDE III", "Member of Technical Staff", "Software Engineer, Payments",
                      "Senior Software Engineer - Full Stack"):
            with self.subTest(title=title):
                self.assertTrue(self.relevant(title, "Backend Engineer"))
                self.assertTrue(self.relevant(title, "Python Developer"))
                self.assertLess(title_relevance(title, ["Backend Engineer"]), 1.0)

    def test_other_specialties_and_professions_do_not(self) -> None:
        for title in ("Principal Software Engineer - macOS", "Software Engineer, Kernel", "Software Engineer in Test",
                      "Principal UI Software Engineer", "Engineering Manager"):
            with self.subTest(title=title):
                self.assertFalse(self.relevant(title, "Backend Engineer"))
        for wanted in ("Accountant", "Product Manager", "Mechanical Engineer", "Data Engineer"):
            with self.subTest(wanted=wanted):
                self.assertFalse(self.relevant("Senior Software Engineer", wanted))


if __name__ == "__main__":
    unittest.main()
