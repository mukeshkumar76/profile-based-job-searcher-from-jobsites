import unittest

from bs4 import BeautifulSoup

from utils.job_details import (
    extract_company_rating_from_card,
    extract_company_rating_from_mapping,
    extract_salary,
    extract_salary_from_mapping,
)


class SalaryExtractionTests(unittest.TestCase):
    def test_extracts_lpa_bracket(self) -> None:
        self.assertEqual(
            extract_salary("Compensation: ₹10 - 15 LPA"),
            ("₹10 - 15 LPA", 10.0, 15.0),
        )

    def test_extracts_lakh_shorthand(self) -> None:
        self.assertEqual(
            extract_salary("Salary: ₹10L - ₹15L"),
            ("₹10L - ₹15L", 10.0, 15.0),
        )

    def test_converts_monthly_inr_to_annual_lpa(self) -> None:
        self.assertEqual(
            extract_salary("Salary ₹50,000 - ₹80,000 per month"),
            ("₹50,000 - ₹80,000", 6.0, 9.6),
        )

    def test_leaves_ambiguous_inr_bracket_un_normalized(self) -> None:
        salary_text, low, high = extract_salary("₹50000 - ₹80000")
        self.assertEqual(salary_text, "₹50000 - ₹80000")
        self.assertIsNone(low)
        self.assertIsNone(high)

    def test_does_not_treat_experience_range_as_salary(self) -> None:
        self.assertEqual(extract_salary("Requires 3-5 years of experience"), ("", None, None))

    def test_extracts_structured_inr_annual_salary_range(self) -> None:
        data = {
            "baseSalary": {
                "currency": "INR",
                "value": {
                    "minValue": 1_000_000,
                    "maxValue": 1_500_000,
                    "unitText": "YEAR",
                },
            }
        }
        salary = extract_salary_from_mapping(data)
        self.assertIsNotNone(salary)
        self.assertEqual(salary[1:], (10.0, 15.0))


class CompanyRatingExtractionTests(unittest.TestCase):
    def test_reads_rating_from_rating_marked_card_element(self) -> None:
        card = BeautifulSoup(
            '<div><span class="company-rating">4.2</span></div>', "html.parser"
        ).div
        self.assertEqual(extract_company_rating_from_card(card), (4.2, 5.0))

    def test_reads_employer_rating_from_structured_data(self) -> None:
        data = {
            "hiringOrganization": {
                "name": "Example Co",
                "aggregateRating": {"ratingValue": 8.4, "bestRating": 10},
            }
        }
        self.assertEqual(extract_company_rating_from_mapping(data), (4.2, 5.0))


if __name__ == "__main__":
    unittest.main()
