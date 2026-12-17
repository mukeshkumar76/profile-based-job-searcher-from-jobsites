import unittest

from core.models import JobPosting, UserProfile
from core.preferences import (
    annual_pay_inr,
    experience_label,
    find_salary,
    max_notice_days,
    misfit_reasons,
    required_experience,
    split_by_preferences,
)
from core.sources.employer_boards import _add_requirements


def lakhs(salary):
    pay = annual_pay_inr(salary)
    return pay and tuple(round(v / 100_000) for v in pay)


class ParsingTests(unittest.TestCase):
    def test_experience(self) -> None:
        for text, expected in (
            ("- 5+ years of experience in Python\n- 3+ years with Go experience", (5, None)),
            ("Experience: 3–5 years in product", (3, 5)),
            ("- Have 4+ years building APIs", (4, None)),
            ("We bring 20 years of experience to every client", None),
            ("Founded 12 years ago. Security updates for up to 15 years.", None),
            ("Join our team", None),
        ):
            self.assertEqual(required_experience(text), expected, text)

    def test_experience_in_the_title_wins(self) -> None:
        job = JobPosting(title="SDE 2 (3-5 yrs)", description="- 1+ years of experience")
        self.assertEqual(experience_label(job), "3-5 yrs")

    def test_pay(self) -> None:
        for text, expected in (
            ("12-18 LPA", (12, 18)),
            ("₹3,850,000—₹5,500,000 INR", (38, 55)),
            ("₹50,000 - ₹80,000", (6, 10)),  # monthly
            ("INR 60,000-90,000 per month salary", (7, 11)),
            ("$150K – $250K", (135, 225)),
            ("$150-200K", (135, 180)),
            ("$40 - $60 per hour", (75, 112)),
            ("ARS 147M - ARS 171M", None),
            ("", None),
        ):
            self.assertEqual(lakhs(text), expected, text)

    def test_only_pay_is_read_from_descriptions(self) -> None:
        self.assertEqual(find_salary("Pay range:\n$133,100—$210,600 USD"), "$133,100—$210,600 USD")
        self.assertEqual(find_salary("loan offerings ranging from ₹50,000 to ₹5 Lakh"), "")
        self.assertEqual(find_salary("we manage $10M - $20M budgets"), "")

    def test_notice(self) -> None:
        for text, expected in (
            ("Notice period: up to 30 days", 30),
            ("Joining: Immediate joiners only", 15),
            ("able to join within 2 weeks", 14),
            ("discuss notice period and salary expectations", None),
            ("This role may not be immediately available", None),
        ):
            self.assertEqual(max_notice_days(text), expected, text)

    def test_pay_at_the_end_of_a_long_listing_is_kept(self) -> None:
        item = {"description": "word " * 3000 + "\nSalary: ₹30,00,000 - ₹45,00,000", "salary": ""}
        _add_requirements(item)
        self.assertEqual(lakhs(item["salary"]), (30, 45))
        self.assertLessEqual(len(item["description"]), 6000)


class FitTests(unittest.TestCase):
    def reasons(self, job: dict, **profile):
        return misfit_reasons(JobPosting(title="Engineer", **job), UserProfile(**profile))

    def test_only_clear_conflicts_count(self) -> None:
        eight = {"description": "- 8+ years of experience"}
        self.assertTrue(self.reasons(eight, years_of_experience=5))
        self.assertFalse(self.reasons(eight, years_of_experience=7))  # worth a try
        self.assertFalse(self.reasons(eight, years_of_experience=0))  # unknown, not zero
        self.assertTrue(self.reasons(eight, years_of_experience=0, seniority_level="junior"))
        self.assertTrue(self.reasons({"description": "0-2 years of experience"}, years_of_experience=9))

    def test_pay_and_notice(self) -> None:
        self.assertTrue(self.reasons({"salary": "10-15 LPA"}, min_salary_lpa=20))
        self.assertFalse(self.reasons({"salary": "15-25 LPA"}, min_salary_lpa=20))
        self.assertFalse(self.reasons({"salary": ""}, min_salary_lpa=20))
        self.assertFalse(self.reasons({"salary": "₹5,00,000 per year (Adzuna estimate)"}, min_salary_lpa=20))
        urgent = {"description": "Immediate joiners only"}
        self.assertTrue(self.reasons(urgent, notice_period_days=60))
        self.assertFalse(self.reasons(urgent, notice_period_days=0))
        self.assertFalse(self.reasons(urgent))

    def test_split_explains_why(self) -> None:
        good, bad = JobPosting(title="A"), JobPosting(title="B", salary="5-6 LPA")
        fitting, conflicting = split_by_preferences([good, bad], UserProfile(min_salary_lpa=10))
        self.assertEqual((fitting, conflicting), ([good], [bad]))
        self.assertIn("₹6 lakh", bad.raw_metadata["misfit"])


if __name__ == "__main__":
    unittest.main()
