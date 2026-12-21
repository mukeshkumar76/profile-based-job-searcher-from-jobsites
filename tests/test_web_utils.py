import unittest

from utils.web_utils import detect_access_challenge, detect_login_wall


class AccessChallengeTests(unittest.TestCase):
    def test_detects_forbidden_status(self) -> None:
        self.assertEqual(
            detect_access_challenge("", 403),
            "HTTP 403: access denied by the job site",
        )

    def test_detects_rate_limit_status(self) -> None:
        self.assertEqual(
            detect_access_challenge("", 429),
            "HTTP 429: rate limited by the job site",
        )

    def test_detects_visible_captcha_text(self) -> None:
        html = "<html><body><h1>Verify you are human</h1></body></html>"
        result = detect_access_challenge(html)
        self.assertIsNotNone(result)
        self.assertIn("verify you are human", result.lower())

    def test_allows_normal_job_page(self) -> None:
        html = "<html><body><h1>Python Developer Jobs</h1></body></html>"
        self.assertIsNone(detect_access_challenge(html))

    def test_detects_login_wall(self) -> None:
        html = '<html><body><form><input type="password"></form></body></html>'
        result = detect_login_wall(html)
        self.assertIsNotNone(result)
        self.assertIn("sign-in", result.lower())


if __name__ == "__main__":
    unittest.main()
