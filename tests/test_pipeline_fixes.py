import threading
import time
import unittest
from unittest import mock

from config import AppConfig
from core.ghost_job_filter import GhostJobFilter
from core.llm_client import AzureOpenAIClient, LLMError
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

    def test_board_salary_field_counts_as_salary_signal(self) -> None:
        job = JobPosting(
            description="Apply now through the company careers page.",
            salary_text="₹10-15 LPA",
        )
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

    def test_older_job_skips_expensive_ats_check(self) -> None:
        verifier = mock.Mock()
        job = JobPosting(
            title="Engineer",
            company="Acme",
            posted_days_ago=15,
        )

        flags = GhostJobFilter(
            AppConfig(enable_ats_cross_check=True),
            ats_verifier=verifier,
        )._evaluate(job)

        self.assertEqual([flag.reason for flag in flags], ["Older than 14 days"])
        verifier.verify.assert_not_called()


class SafeIntTests(unittest.TestCase):
    def test_coerces_llm_style_values(self) -> None:
        self.assertEqual(AzureOpenAIClient._safe_int(4), 4)
        self.assertEqual(AzureOpenAIClient._safe_int("4-5"), 4)
        self.assertEqual(AzureOpenAIClient._safe_int("~6 people"), 6)
        self.assertEqual(AzureOpenAIClient._safe_int(None), 0)
        self.assertEqual(AzureOpenAIClient._safe_int("unknown"), 0)


class AzureOpenAIClientTests(unittest.TestCase):
    def test_posts_to_v1_deployment_endpoint_with_api_key(self) -> None:
        client = AzureOpenAIClient(
            "test-key",
            "https://example.openai.azure.com/openai/v1/",
            "astra-deployment",
        )
        response = mock.Mock(
            status_code=200,
            headers={},
            text="",
        )
        response.json.return_value = {
            "choices": [{"message": {"content": '{"ok": true}'}}]
        }

        with mock.patch.object(client._session, "post", return_value=response) as post:
            content = client._chat("system", "user", 100)

        self.assertEqual(content, '{"ok": true}')
        self.assertEqual(
            post.call_args.args[0],
            "https://example.openai.azure.com/openai/v1/chat/completions",
        )
        self.assertEqual(client._session.headers["api-key"], "test-key")
        self.assertEqual(post.call_args.kwargs["json"]["model"], "astra-deployment")
        self.assertEqual(
            post.call_args.kwargs["json"]["max_completion_tokens"],
            100,
        )
        self.assertNotIn("max_tokens", post.call_args.kwargs["json"])
        self.assertNotIn("temperature", post.call_args.kwargs["json"])
        self.assertNotIn("api-version", post.call_args.args[0])

    def test_worker_threads_receive_independent_http_sessions(self) -> None:
        client = AzureOpenAIClient(
            "test-key",
            "https://example.openai.azure.com",
            "astra-deployment",
        )
        sessions = []
        lock = threading.Lock()

        def capture_session():
            with lock:
                sessions.append(client._get_session())

        workers = [threading.Thread(target=capture_session) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=2)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(len(sessions), 2)
        self.assertIsNot(sessions[0], sessions[1])
        self.assertIsNot(sessions[0], client._session)
        self.assertIsNot(sessions[1], client._session)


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
        def score_job(_profile_context, job_context):
            if "Job Title: B" in job_context:
                raise LLMError("rate limited")
            return {"dimensions": dims}

        client.smart_score_match.side_effect = score_job
        matcher = JobMatcher(client)
        progress = []
        jobs = [JobPosting(title="A"), JobPosting(title="B")]

        results = matcher.match(
            UserProfile(), jobs, progress_cb=lambda d, t: progress.append((d, t))
        )

        self.assertEqual([r.job.title for r in results], ["A"])
        self.assertEqual(matcher.failed_count, 1)
        self.assertEqual(progress, [(1, 2), (2, 2)])

    def test_scoring_is_parallel_and_callbacks_run_on_caller_thread(self) -> None:
        barrier = threading.Barrier(2)
        main_thread = threading.get_ident()
        callback_threads = []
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

        def score_job(_profile_context, _job_context):
            barrier.wait(timeout=2)
            return {"dimensions": dims}

        client.smart_score_match.side_effect = score_job
        matcher = JobMatcher(client, max_workers=2)
        results = matcher.match(
            UserProfile(),
            [JobPosting(title="First"), JobPosting(title="Second")],
            progress_cb=lambda _done, _total: callback_threads.append(
                threading.get_ident()
            ),
        )

        self.assertEqual([result.job.title for result in results], ["First", "Second"])
        self.assertEqual(callback_threads, [main_thread, main_thread])


class GhostFilterConcurrencyTests(unittest.TestCase):
    def test_ats_checks_run_concurrently_and_report_progress_on_caller_thread(self) -> None:
        lock = threading.Lock()
        barrier = threading.Barrier(2)
        active = 0
        peak_active = 0
        main_thread = threading.get_ident()
        callback_threads = []

        class FakeVerifier:
            def verify(self, _job):
                nonlocal active, peak_active
                with lock:
                    active += 1
                    peak_active = max(peak_active, active)
                barrier.wait(timeout=2)
                time.sleep(0.01)
                with lock:
                    active -= 1
                return None

            def close(self):
                pass

        jobs = [
            JobPosting(
                title=f"Engineer {index}",
                company="Acme",
                posted_days_ago=1,
            )
            for index in range(2)
        ]
        ghost_filter = GhostJobFilter(AppConfig(enable_ats_cross_check=True))

        with mock.patch("core.ghost_job_filter.ATSVerifier", FakeVerifier):
            clean, ghost = ghost_filter.filter(
                jobs,
                progress_cb=lambda _done, _total: callback_threads.append(
                    threading.get_ident()
                ),
            )

        self.assertEqual(clean, jobs)
        self.assertEqual(ghost, [])
        self.assertEqual(peak_active, 2)
        self.assertEqual(callback_threads, [main_thread, main_thread])


if __name__ == "__main__":
    unittest.main()
