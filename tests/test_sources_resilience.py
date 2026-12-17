"""Tests for source resilience, new sources and the job-site link builder."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

from config import AppConfig
from core.models import UserProfile
from core.prerank import is_india_preference
from core.sources.employer_boards import (
    EmployerBoardsSource,
    _normalise,
    board_key,
    smartrecruiters_description,
)
from core.sources.himalayas import HimalayasSource, parse_results
from core.storage import Storage
from utils.job_search import external_search_links


class TempStorageCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self._tmp.name) / "t.db")

    def tearDown(self) -> None:
        self._tmp.cleanup()


class StaleCacheTests(TempStorageCase):
    def test_expired_value_is_kept_for_stale_reads(self) -> None:
        self.storage.cache_set("k", [1], ttl_seconds=-5)
        self.assertIsNone(self.storage.cache_get("k"))
        self.assertEqual(self.storage.cache_get("k", allow_stale=True), [1])

    def test_health_tracks_failures_and_recovery(self) -> None:
        self.storage.record_source_error("board:x", "HTTP 503")
        self.storage.record_source_error("board:x", "HTTP 503")
        row = self.storage.source_health()[0]
        self.assertEqual(row["consecutive_failures"], 2)
        self.storage.record_source_ok("board:x", 12)
        row = self.storage.source_health()[0]
        self.assertEqual((row["consecutive_failures"], row["last_count"]), (0, 12))

    def test_cached_fetch_serves_last_good_copy_when_source_fails(self) -> None:
        source = EmployerBoardsSource(AppConfig(), self.storage)
        value, stale = source.cached_fetch("key", 60, lambda: ["fresh"], health_key="h")
        self.assertEqual((value, stale), (["fresh"], False))
        boom = mock.Mock(side_effect=requests.exceptions.ConnectionError("reset"))
        value, stale = source.cached_fetch("key", 60, boom, health_key="h", force=True)
        self.assertEqual((value, stale), (["fresh"], True))
        self.assertEqual(self.storage.source_health()[0]["last_error"], "connection failed")
        with self.assertRaises(requests.exceptions.ConnectionError):
            source.cached_fetch("other", 60, boom)


class SmartRecruitersTests(unittest.TestCase):
    def test_normalise_list_item(self) -> None:
        item = _normalise("smartrecruiters", "Swiggy", {
            "id": "600", "name": "Backend Engineer", "company": {"identifier": "SWIGGY"},
            "releasedDate": "2026-12-01T08:00:00Z",
            "location": {"fullLocation": "bengaluru, , India", "remote": False},
        })
        self.assertEqual(item["url"], "https://jobs.smartrecruiters.com/SWIGGY/600")
        self.assertEqual(item["location"], "bengaluru, India")
        self.assertEqual(item["description"], "")
        self.assertIsNone(_normalise("smartrecruiters", "X", {"name": "No id"}))

    def test_description_from_sections(self) -> None:
        text = smartrecruiters_description({"jobAd": {"sections": {
            "jobDescription": {"title": "Job Description", "text": "<ul><li>Build APIs</li></ul>"},
            "qualifications": {"title": "Qualifications", "text": "<p>5 years Go</p>"},
        }}})
        self.assertIn("- Build APIs", text)
        self.assertIn("5 years Go", text)

    def test_board_key_includes_country_filter(self) -> None:
        self.assertEqual(board_key({"ats": "smartrecruiters", "board": "bosch", "country": "IN"}),
                         "smartrecruiters:bosch:in")
        self.assertEqual(board_key({"ats": "lever", "board": "cred"}), "lever:cred")


class HimalayasTests(TempStorageCase):
    PAYLOAD = {"jobs": [
        {"title": "REMOTE (INDIA):  Backend   Engineer", "companyName": "Acme",
         "applicationLink": "https://himalayas.app/companies/acme/jobs/backend",
         "locationRestrictions": ["India"], "pubDate": int(time.time()) - 86400,
         "expiryDate": int(time.time()) + 86400, "description": "<p>Python APIs</p>",
         "minSalary": 2000000, "maxSalary": 3000000, "currency": "INR", "salaryPeriod": "year"},
        {"title": "Expired role", "companyName": "Old", "applicationLink": "https://h/x",
         "expiryDate": int(time.time()) - 10},
        {"title": "Sales Executive", "companyName": "Corp", "applicationLink": "https://h/s",
         "locationRestrictions": []},
    ]}

    def test_parse_skips_expired_and_keeps_apply_link(self) -> None:
        jobs = parse_results(self.PAYLOAD)
        self.assertEqual([j.title for j in jobs], ["REMOTE (INDIA): Backend Engineer", "Sales Executive"])
        self.assertEqual(jobs[0].url, "https://himalayas.app/companies/acme/jobs/backend")
        self.assertEqual(jobs[0].location, "Remote - India")
        self.assertEqual(jobs[0].posted_days_ago, 1)
        self.assertEqual(jobs[0].salary, "INR 2,000,000-3,000,000 per year")
        self.assertEqual(jobs[1].location, "Remote - Worldwide")

    def test_search_filters_titles_and_uses_india_country(self) -> None:
        profile = UserProfile(preferred_job_titles=["Backend Engineer"], preferred_location="Bengaluru")
        source = HimalayasSource(AppConfig(), self.storage)
        with mock.patch.object(source, "get_json", return_value=self.PAYLOAD) as get_json:
            result = source.search(profile)
        self.assertEqual([j.company for j in result.jobs], ["Acme"])
        self.assertEqual(get_json.call_args.kwargs["params"]["country"], "India")


class SiteLinkTests(unittest.TestCase):
    def test_links_cover_major_sites_with_prefilled_query(self) -> None:
        profile = UserProfile(preferred_job_titles=["Python Developer"], preferred_location="Bengaluru or Remote")
        links = {link["site"]: link["url"] for link in external_search_links(profile)}
        for site in ("Naukri", "LinkedIn", "Indeed", "Glassdoor", "FoundIt", "Shine", "Hirist", "Monster"):
            self.assertIn(site, links)
        self.assertEqual(links["Naukri"], "https://www.naukri.com/python-developer-jobs-in-bengaluru")
        self.assertIn("keywords=Python+Developer&location=Bengaluru", links["LinkedIn"])

    def test_india_preference(self) -> None:
        self.assertTrue(is_india_preference("Pune or Remote"))
        self.assertTrue(is_india_preference("India"))
        self.assertFalse(is_india_preference("Remote"))
        self.assertFalse(is_india_preference("London"))


if __name__ == "__main__":
    unittest.main()
