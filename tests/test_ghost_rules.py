import unittest

from config import AppConfig
from core.ghost_job_filter import GhostJobFilter
from core.models import JobPosting
from utils.web_utils import days_since


class RelativeDateTests(unittest.TestCase):
    def test_days_since(self) -> None:
        for text, expected in (("3 days ago", 3), ("today", 0), ("Just posted", 0)):
            with self.subTest(text=text):
                self.assertEqual(days_since(text), expected)


class GhostRuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.filter = GhostJobFilter(AppConfig(enable_ats_cross_check=False))

    def test_partitions_clean_and_ghost_jobs(self) -> None:
        clean, ghost = self.filter.filter([
            JobPosting(title="Old", company="Acme", posted_days_ago=45),
            JobPosting(title="Evergreen", company="Acme", posted_days_ago=2,
                       description="We are always hiring on a rolling basis"),
            JobPosting(title="Agency", company="XYZ", platform="Indeed",
                       posted_days_ago=2, is_agency=True),
            JobPosting(title="Good", company="Acme", posted_days_ago=2),
        ])
        self.assertEqual([j.title for j in clean], ["Good"])
        self.assertEqual([j.title for j in ghost], ["Old", "Evergreen", "Agency"])

    def test_staffing_firms_are_recognised_by_name(self) -> None:
        firms = ["Randstad Technologies", "Kelly Services Inc", "Teksystems"]
        clean, ghost = self.filter.filter([
            JobPosting(title="Dev", company=name, platform="LinkedIn", posted_days_ago=2)
            for name in firms + ["Acme Corp"]
        ])
        self.assertEqual([j.company for j in ghost], firms)
        self.assertEqual([j.company for j in clean], ["Acme Corp"])


if __name__ == "__main__":
    unittest.main()
