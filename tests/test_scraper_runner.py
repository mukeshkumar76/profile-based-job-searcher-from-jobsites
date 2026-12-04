import threading
import time
import unittest

from config import AppConfig
from core.models import JobPosting, ScrapeResult, UserProfile
from core.scraper_runner import scrape_platforms


class ConcurrentScraperTests(unittest.TestCase):
    def test_runs_in_parallel_but_returns_results_in_selection_order(self) -> None:
        lock = threading.Lock()
        barrier = threading.Barrier(2)
        active = 0
        peak_active = 0
        caller_thread = threading.get_ident()
        callback_threads = []
        completed_counts = []

        def make_scraper(platform):
            class FakeScraper:
                def __init__(self, _config):
                    pass

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc_value, traceback):
                    return False

                def search(self, _profile):
                    nonlocal active, peak_active
                    with lock:
                        active += 1
                        peak_active = max(peak_active, active)
                    if platform in {"First", "Second"}:
                        barrier.wait(timeout=2)
                    time.sleep(0.01)
                    with lock:
                        active -= 1
                    return ScrapeResult(
                        platform=platform,
                        jobs=[JobPosting(title=platform)],
                    )

            return FakeScraper

        def on_progress(completed, _total, _platform, _result):
            callback_threads.append(threading.get_ident())
            completed_counts.append(completed)

        platforms = ["First", "Second", "Third"]
        results = scrape_platforms(
            platforms,
            {platform: make_scraper(platform) for platform in platforms},
            AppConfig(),
            UserProfile(),
            max_workers=2,
            progress_cb=on_progress,
        )

        self.assertEqual([result.platform for result in results], platforms)
        self.assertEqual(peak_active, 2)
        self.assertEqual(completed_counts, [1, 2, 3])
        self.assertEqual(callback_threads, [caller_thread] * 3)

    def test_unregistered_platform_is_reported_without_stopping_other_scrapers(self) -> None:
        class FakeScraper:
            def __init__(self, _config):
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return False

            def search(self, _profile):
                return ScrapeResult(platform="Available")

        results = scrape_platforms(
            ["Missing", "Available"],
            {"Available": FakeScraper},
            AppConfig(),
            UserProfile(),
            max_workers=2,
        )

        self.assertEqual([result.platform for result in results], ["Missing", "Available"])
        self.assertEqual(results[0].errors, ["No scraper registered for Missing."])
        self.assertEqual(results[1].errors, [])

    def test_scraper_exception_is_logged_and_reported_as_platform_error(self) -> None:
        class FailingScraper:
            def __init__(self, _config):
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return False

            def search(self, _profile):
                raise RuntimeError("site unavailable")

        with self.assertLogs("core.scraper_runner", level="ERROR"):
            results = scrape_platforms(
                ["Failing"],
                {"Failing": FailingScraper},
                AppConfig(),
                UserProfile(),
                max_workers=1,
            )

        self.assertEqual(
            results[0].errors,
            ["Failing scraper crashed: site unavailable"],
        )


if __name__ == "__main__":
    unittest.main()
