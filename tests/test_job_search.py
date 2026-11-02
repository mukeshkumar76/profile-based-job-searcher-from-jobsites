import csv
import io
import unittest

from core.models import JobPosting, MatchResult, UserProfile
from utils.job_search import apply_search_preferences, matches_csv


class SearchPreferenceTests(unittest.TestCase):
    def test_overrides_resume_profile_when_provided(self) -> None:
        profile = UserProfile(
            core_skills=["Java"],
            preferred_job_titles=["Developer"],
            preferred_location="Delhi",
        )

        apply_search_preferences(
            profile,
            " Backend Engineer, Python Developer ",
            " Python, Django ",
            " Bengaluru ",
        )

        self.assertEqual(
            profile.preferred_job_titles,
            ["Backend Engineer", "Python Developer"],
        )
        self.assertEqual(profile.core_skills, ["Python", "Django"])
        self.assertEqual(profile.preferred_location, "Bengaluru")

    def test_empty_overrides_keep_resume_profile(self) -> None:
        profile = UserProfile(
            core_skills=["Java"],
            preferred_job_titles=["Developer"],
            preferred_location="Delhi",
        )

        apply_search_preferences(profile, " , ", "", " ")

        self.assertEqual(profile.preferred_job_titles, ["Developer"])
        self.assertEqual(profile.core_skills, ["Java"])
        self.assertEqual(profile.preferred_location, "Delhi")


class MatchExportTests(unittest.TestCase):
    def test_csv_includes_matches_and_neutralizes_formulas(self) -> None:
        result = MatchResult(
            job=JobPosting(
                title='=HYPERLINK("https://example.test")',
                company="Acme",
                platform="Example",
                location="Remote",
                url="https://example.test/job/1",
            ),
            score=82,
            justification="Strong skill match",
        )

        content = matches_csv([result])
        rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))

        self.assertEqual(rows[0][0], "Job Title")
        self.assertEqual(
            rows[1][0],
            "'=HYPERLINK(\"https://example.test\")",
        )
        self.assertEqual(rows[1][4], "82")
        self.assertEqual(rows[1][8], "https://example.test/job/1")


if __name__ == "__main__":
    unittest.main()
