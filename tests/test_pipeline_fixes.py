import unittest
from unittest import mock

from config import AppConfig
from core.ghost_job_filter import GhostJobFilter
from core.llm_client import GroqClient, LLMError
from core.matcher import JobMatcher
from core.models import JobPosting, UserProfile


class SalaryPatternTests(unittest.TestCase):
    def test_rupee_and_en_dash_ranges_are_detected(self) -> None:
        for text in (
            "CTC ₹10 LPA - ₹15 LPA. Apply now.",
            "12 LPA – 18 LPA, apply now.",
            "$120k — $150k. Apply now.",
        ):
            with self.subTest(text=text):
                job = JobPosting(description=text)
                self.assertTrue(GhostJobFilter._has_salary_and_next_steps(job))


class AgeFilterTests(unittest.TestCase):
    def _flags(self, posted_days_ago):
        config = AppConfig(enable_ats_cross_check=False)
        job = JobPosting(
            title="Engineer", company="Acme", posted_days_ago=posted_days_ago
        )
        return [f.reason for f in GhostJobFilter(config)._evaluate(job)]

    def test_unknown_date_is_not_flagged_as_old(self) -> None:
        self.assertEqual(self._flags(None), [])

    def test_boundary_and_older_jobs(self) -> None:
        self.assertEqual(self._flags(14), [])
        self.assertEqual(self._flags(15), ["Older than 14 days"])


class SafeIntTests(unittest.TestCase):
    def test_coerces_llm_style_values(self) -> None:
        self.assertEqual(GroqClient._safe_int(4), 4)
        self.assertEqual(GroqClient._safe_int("4-5"), 4)
        self.assertEqual(GroqClient._safe_int("~6 people"), 6)
        self.assertEqual(GroqClient._safe_int(None), 0)
        self.assertEqual(GroqClient._safe_int("unknown"), 0)


class MatcherTests(unittest.TestCase):
    def test_counts_failures_reports_progress_and_filters(self) -> None:
        dims = {
            name: {"score": 90, "detail": ""}
            for name in (
                "technical_skills",
                "project_relevance",
                "experience_seniority",
                "domain_expertise",
                "soft_leadership",
            )
        }
        client = mock.Mock()
        client.smart_score_match.side_effect = [
            {"dimensions": dims},
            LLMError("rate limited"),
        ]
        matcher = JobMatcher(client, concurrency=1)
        progress = []
        jobs = [JobPosting(title="A"), JobPosting(title="B")]

        with mock.patch("core.matcher.time.sleep"):
            results = matcher.match(
                UserProfile(), jobs, progress_cb=lambda d, t: progress.append((d, t))
            )

        self.assertEqual([r.job.title for r in results], ["A"])
        self.assertEqual(matcher.failed_count, 1)
        self.assertEqual(progress, [(1, 2), (2, 2)])

    def test_parallel_scoring_keeps_every_result(self) -> None:
        def score(_profile, job_context):
            value = 90 if "Good" in job_context else 10
            return {"dimensions": {"technical_skills": {"score": value},
                                   "project_relevance": {"score": value},
                                   "experience_seniority": {"score": value},
                                   "domain_expertise": {"score": value},
                                   "soft_leadership": {"score": value}}}

        client = mock.Mock()
        client.smart_score_match.side_effect = score
        jobs = [JobPosting(title=f"Good {i}") for i in range(6)] + [JobPosting(title="Weak")]
        matcher = JobMatcher(client, concurrency=4)
        with mock.patch("core.matcher.MATCH_SCORE_INTERVAL", 0):
            results = matcher.match(UserProfile(), jobs)
        self.assertEqual(len(results), 6)
        self.assertEqual(client.smart_score_match.call_count, 7)
        # A single pasted job is scored even when it is a weak match.
        self.assertEqual(matcher.score(UserProfile(), JobPosting(title="Weak")).score, 10)


if __name__ == "__main__":
    unittest.main()
