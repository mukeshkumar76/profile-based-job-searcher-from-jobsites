import csv
import io
import unittest

from core.models import JobPosting, MatchResult, UserProfile
from utils.job_search import (
    apply_search_preferences,
    filter_jobs_by_market_preferences,
    matches_csv,
)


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
                salary_text="₹10-15 LPA",
                salary_min_lpa=10,
                salary_max_lpa=15,
                salary_source="Naukri",
                company_rating=4.2,
                company_rating_scale=5,
                company_rating_source="Glassdoor",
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
        self.assertEqual(rows[1][10], "₹10-15 LPA")
        self.assertEqual(rows[1][13], "Naukri")
        self.assertEqual(rows[1][14], "4.2")
        self.assertEqual(rows[1][15], "Glassdoor")

    def test_market_filters_keep_unknown_data_by_default(self) -> None:
        jobs = [
            JobPosting(
                title="A",
                salary_min_lpa=10,
                salary_max_lpa=15,
                company_rating=4.2,
            ),
            JobPosting(title="B", salary_min_lpa=5, salary_max_lpa=9, company_rating=4.8),
            JobPosting(title="C"),
        ]

        filtered = filter_jobs_by_market_preferences(
            jobs, minimum_salary_lpa=12, minimum_company_rating=4.0
        )
        self.assertEqual([job.title for job in filtered], ["A", "C"])

        filtered = filter_jobs_by_market_preferences(
            jobs,
            minimum_salary_lpa=12,
            minimum_company_rating=4.0,
            exclude_unknown_salary=True,
            exclude_unknown_rating=True,
        )
        self.assertEqual([job.title for job in filtered], ["A"])

    def test_duplicate_listing_can_fill_missing_market_details(self) -> None:
        retained = JobPosting(title="Engineer", company="Example")
        duplicate = JobPosting(
            title="Engineer",
            company="Example",
            salary_text="₹10-15 LPA",
            salary_min_lpa=10,
            salary_max_lpa=15,
            salary_source="Glassdoor",
            company_rating=4.2,
            company_rating_scale=5,
            company_rating_source="Glassdoor",
        )

        retained.merge_missing_market_details(duplicate)

        self.assertEqual(retained.salary_min_lpa, 10)
        self.assertEqual(retained.salary_source, "Glassdoor")
        self.assertEqual(retained.company_rating, 4.2)
        self.assertEqual(retained.company_rating_source, "Glassdoor")


if __name__ == "__main__":
    unittest.main()
