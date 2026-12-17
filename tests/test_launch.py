"""Safeguards a paying customer relies on."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.auth import CurrentUser
from core.llm_client import GroqClient, LLMError
from core.resume_builder import parse_resume
from core.storage import Storage
from tests import test_app_ui as ui

ME = "a@x.com"


class HostedTests(unittest.TestCase):
    setUp = ui.AppTests.setUp
    draft_kit = ui.AppTests.draft_kit
    open_app, check, click, text = ui.AppTests.open_app, ui.AppTests.check, ui.AppTests.click, staticmethod(ui.AppTests.text)

    def sign_in(self) -> None:
        self.storage.ensure_user(ME, signup_credits=5)
        self.storage.save_profile(ME, ui.PROFILE.to_saved_dict())
        patcher = mock.patch("core.auth.current_user", lambda: CurrentUser(ME, "Asha Rao", True, False))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_refuses_to_run_without_sign_in_when_hosted(self) -> None:
        with mock.patch("config.REQUIRE_SIGN_IN", True):
            app = self.open_app()
        self.assertIn("Sign-in isn't set up", app.error[0].value)
        self.assertEqual(len(app.button), 0)
        self.assertEqual(self.storage.list_users(), [])

    def test_search_is_refunded_when_no_job_could_be_scored(self) -> None:
        self.sign_in()

        def fail(matcher, _, job):
            return matcher._fallback_result(job, "down")

        app = self.open_app()
        with mock.patch("core.matcher.JobMatcher._score_one", fail):
            self.click(app, "Find my matches (1 credit)")
        self.assertEqual(self.storage.credits(ME), 5)
        self.click(app, "Find my matches (1 credit)")
        self.assertEqual(self.storage.credits(ME), 4)

    def test_unexpected_failures_are_refunded_too(self) -> None:
        self.sign_in()
        self.storage.save_job(ME, "k", "Role", "Acme", "", description="Python role")
        app = self.open_app("📋 My applications", workspace_job="k")
        with mock.patch("core.llm_client.GroqClient.generate_application_kit", side_effect=TypeError("odd reply")):
            self.click(app, "Application kit (1 credit)")
        self.assertEqual(self.storage.credits(ME), 5)
        self.assertNotIn("odd reply", app.error[0].value)

    def test_letter_is_signed(self) -> None:
        self.sign_in()
        self.storage.save_job(ME, "role|acme", "Role", "Acme", "", description="Python role")
        app = self.open_app("📋 My applications", workspace_job="role|acme")
        kit = {**self.draft_kit(), "cover_letter": "Hello\n\nSincerely,"}
        with mock.patch("core.llm_client.GroqClient.generate_application_kit", return_value=kit):
            self.click(app, "Application kit (1 credit)")
        self.assertTrue(self.storage.kit(ME, "role|acme")["cover_letter"].endswith("Sincerely,\nAsha Rao"))

    def test_deleting_the_account_erases_everything(self) -> None:
        self.sign_in()
        self.storage.save_job(ME, "k", "Role", "Acme", "")
        self.storage.set_alert(ME, ME, 1)
        app = self.open_app("💳 Account")
        self.assertTrue(next(b for b in app.button if "Delete my account" in b.label).disabled)
        app.checkbox(key="delete_account_sure").check().run()
        with mock.patch("streamlit.logout") as logout:
            self.click(app, "Delete my account")
            logout.assert_called_once()
        self.open_app(account_deleted=True)  # a rerun before the sign-out completes
        with self.storage._connect() as conn:
            self.assertFalse([line for line in conn.iterdump() if ME in line])
        self.storage.ensure_user(ME, signup_credits=5)
        self.assertEqual(self.storage.credits(ME), 0)  # no second sign-up bonus


class JobSiteTests(unittest.TestCase):
    setUp = ui.AppTests.setUp
    draft_kit = ui.AppTests.draft_kit
    open_app, check, click, text = (
        ui.AppTests.open_app, ui.AppTests.check, ui.AppTests.click, staticmethod(ui.AppTests.text)
    )

    def test_sites_can_be_removed_added_and_are_remembered(self) -> None:
        self.storage.save_profile(ui.LOCAL_EMAIL, ui.PROFILE.to_saved_dict())
        app = self.open_app()
        sites = app.multiselect(key="job_sites")
        self.assertEqual(len(sites.value), 9)
        sites.set_value(["LinkedIn", "https://www.reed.co.uk/jobs", "not a site", "naukri.com"]).run()
        self.check(app)
        expected = ["LinkedIn", "reed.co.uk", "Naukri"]
        self.assertEqual(app.session_state.job_sites, expected)
        self.assertIn("isn't a website address", self.text(app))
        app = self.open_app()  # a later visit
        self.assertEqual(app.session_state.job_sites, expected)
        self.assertIn("site%3Areed.co.uk", self.text(app))
        self.assertNotIn("glassdoor.co.in", self.text(app))

    def test_removing_every_site_is_respected(self) -> None:
        self.storage.save_profile(ui.LOCAL_EMAIL, ui.PROFILE.to_saved_dict())
        self.storage.set_job_sites(ui.LOCAL_EMAIL, [])
        app = self.open_app()
        self.assertEqual(app.session_state.job_sites, [])
        self.click(app, "Find my matches")
        self.assertEqual(len(app.session_state.match_results), 2)


class SafeguardTests(unittest.TestCase):
    def test_a_job_heading_never_joins_the_bullet_above(self) -> None:
        bullet = "• Cut PostgreSQL query latency by 40% with indexing and Redis caching"
        heading = "Software Engineer, Sample Retail, Pune, 2019 - 2022"
        for text in (
            f"Asha Rao\nEXPERIENCE\n{bullet}\n{heading}\n• Built services",        # PDF
            f"Asha Rao\n\nEXPERIENCE\n\n{bullet}\n\nSample Retail, Pune\n\n• Built services",  # Word
        ):
            lines = [line.text for line in parse_resume(text).sections[0].lines]
            self.assertEqual(len(lines), 3, lines)

    def reply(self, content: str, status: int = 200):
        response = mock.Mock(status_code=status, text="org_secret details", headers={})
        response.json.return_value = {"choices": [{"message": {"content": content}}]}
        client = GroqClient(f"key-{status}")
        client._session = mock.Mock(**{"post.return_value": response})
        return client

    def test_placeholders_are_removed_from_letters(self) -> None:
        kit = self.reply('{"cover_letter": "Hi\\n\\nSincerely,\\n[Your Name]", "outreach_message": "Hi [Name], hello"}').generate_application_kit("p", "j")
        self.assertEqual(kit["cover_letter"], "Hi\n\nSincerely,")
        self.assertEqual(kit["outreach_message"], "Hi, hello")

    def test_customers_never_see_raw_api_errors(self) -> None:
        for client in (self.reply("", 400), self.reply("", 401), self.reply('{"cover_letter": "cut o')):
            with self.assertRaises(LLMError) as caught:
                client.generate_application_kit("p", "j")
            self.assertNotRegex(str(caught.exception), "org_secret|cut o")

    def test_sender_may_be_just_a_name(self) -> None:
        env = {**os.environ, "ALERT_FROM": "RealRole", "SMTP_USER": "me@x.com"}
        output = subprocess.run(
            [sys.executable, "-c", "import config; print(config.ALERT_FROM)"],
            env=env, capture_output=True, text=True, cwd=Path(__file__).resolve().parent.parent,
        ).stdout.strip()
        self.assertEqual(output, "RealRole <me@x.com>")

    def test_backup_is_a_complete_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = Storage(Path(tmp) / "app.db")
            storage.grant(ME, 7, "pack")
            storage.backup(Path(tmp) / "copies" / "b.db")
            self.assertEqual(Storage(Path(tmp) / "copies" / "b.db").credits(ME), 7)


if __name__ == "__main__":
    unittest.main()
