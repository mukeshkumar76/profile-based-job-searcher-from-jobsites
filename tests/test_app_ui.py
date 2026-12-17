"""Runs the real Streamlit app against a fake employer board and no AI calls."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import streamlit as st
from streamlit.testing.v1 import AppTest

from core.auth import LOCAL_EMAIL, CurrentUser
from core.llm_client import LLMError
from core.models import MatchResult, UserProfile
from core.storage import Storage
from tests.test_openings import ACME, listing

APP = str(Path(__file__).resolve().parent.parent / "app.py")
PROFILE = UserProfile(
    core_skills=["Python"], preferred_job_titles=["Backend Engineer"], preferred_location="Bengaluru"
)


class AppTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.jobs = [listing(101), listing(202)]
        boards = "core.sources.employer_boards."
        for target, value in (
            ("core.storage.DATA_DIR", Path(tmp.name)),
            ("core.auth.auth_configured", lambda: False),
            ("config.GROQ_API_KEY", "test-key"),
            ("config.VERIFIED_SOURCES", ["Direct employers"]),
            ("core.openings.VERIFIED_SOURCES", ["Direct employers"]),
            ("core.alerts.SMTP_HOST", ""),
            ("core.llm_client.GroqClient.generate_application_kit", self.draft_kit),
            ("core.llm_client.GroqClient.tailor_resume", lambda _, *a: {
                "summary": "Python engineer.", "rewrites": [{"n": 1, "text": "Led 40 engineers"}]}),
            (boards + "load_employers", lambda: [ACME]),
            ("core.openings.load_employers", lambda: [ACME]),
            (boards + "EmployerBoardsSource.refresh_all", lambda self, force=True, workers=8: {}),
            (boards + "EmployerBoardsSource.fetch_board", lambda _, employer, force=False: list(self.jobs)),
            ("core.matcher.JobMatcher.score", lambda _, profile, job: MatchResult(job=job, score=81)),
            ("core.matcher.JobMatcher._score_one", lambda _, ctx, job: MatchResult(job=job, score=81)),
        ):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        st.cache_resource.clear()
        self.addCleanup(st.cache_resource.clear)
        self.storage = Storage(Path(tmp.name) / "app.db")

    def draft_kit(self, *_) -> dict:
        self.kits_drafted = getattr(self, "kits_drafted", 0) + 1
        return {
            "cover_letter": f"Letter {self.kits_drafted}", "resume_bullets": ["Cut cost from $9 to $5"],
            "interview_questions": [{"question": "Why us?", "answer_tip": ""}], "outreach_message": "Hi",
        }

    def open_app(self, tab: str = "", **state) -> AppTest:
        app = AppTest.from_file(APP, default_timeout=60)
        for key, value in {**({"default_tab": tab} if tab else {}), **state}.items():
            app.session_state[key] = value
        app.run()
        self.check(app)
        return app

    def check(self, app: AppTest) -> None:
        self.assertEqual([e.value for e in app.exception], [])

    def click(self, app: AppTest, label: str) -> None:
        next(b for b in app.button if label in b.label).click().run()
        self.check(app)

    @staticmethod
    def text(app: AppTest) -> str:
        return "\n".join(e.value for kind in (app.markdown, app.info, app.warning, app.caption) for e in kind)

    def save_profile(self) -> None:
        self.storage.save_profile(LOCAL_EMAIL, PROFILE.to_saved_dict())

    def test_first_time_user_gets_an_upload_form_and_no_feed(self) -> None:
        app = self.open_app()
        self.assertNotIn("live openings for", self.text(app))
        self.assertTrue(next(b for b in app.button if "Find my matches" in b.label).disabled)

    def test_returning_user_sees_only_additions_as_new(self) -> None:
        self.save_profile()
        self.assertIn("0 new · 2 live openings for Backend Engineer in Bengaluru", self.text(self.open_app()))
        self.jobs.append(listing(303))
        self.storage.hide_job(LOCAL_EMAIL, "https://jobs.lever.co/acme/101")
        self.assertIn("1 new · 2 live openings", self.text(self.open_app()))

    def test_search_without_upload_then_hide_and_save(self) -> None:
        self.save_profile()
        app = self.open_app()
        self.click(app, "Find my matches")
        self.assertEqual(len(app.session_state.match_results), 2)
        self.click(app, "Not interested")  # first enabled control is a result card's
        self.assertEqual(len(self.storage.hidden_job_keys(LOCAL_EMAIL)), 1)
        self.click(app, "Find my matches")
        self.assertEqual(len(app.session_state.match_results), 1)
        self.click(app, "📌 Save to tracker")
        self.assertEqual(len(self.storage.saved_jobs(LOCAL_EMAIL)), 1)

    def test_deleting_the_profile_forgets_it(self) -> None:
        self.save_profile()
        app = self.open_app()
        self.click(app, "Delete my saved profile")
        self.assertIsNone(self.storage.saved_profile(LOCAL_EMAIL))
        self.assertNotIn("profile", app.session_state)

    def test_tracker_flags_closed_and_quiet_applications(self) -> None:
        for number, status in ((909, "Saved"), (101, "Applied")):
            url = f"https://jobs.lever.co/acme/{number}"
            self.storage.save_job(LOCAL_EMAIL, url, f"Role {number}", "Acme", url)
            self.storage.update_saved_job(LOCAL_EMAIL, url, status, "")
        with self.storage._connect() as conn:
            conn.execute("UPDATE saved_jobs SET updated_at = ?", (time.time() - 10 * 86400,))
        app = self.open_app("📋 My applications")
        text = self.text(app)
        self.assertIn("No longer listed by the employer:** Role 909 (Acme)", text)
        self.assertIn("days on Role 101 (Acme)", text)

    def test_unsuitable_openings_are_set_aside_but_reachable(self) -> None:
        self.jobs.append(listing(303, description="- 12+ years of experience"))
        self.storage.save_profile(LOCAL_EMAIL, {**PROFILE.to_saved_dict(), "years_of_experience": 4})
        app = self.open_app()
        self.assertIn("2 live openings", self.text(app))
        self.assertIn("1 more set aside", self.text(app))
        next(t for t in app.toggle if t.label == "Show those too").set_value(True).run()
        self.check(app)
        self.assertIn("asks for 12+ yrs experience", app.dataframe[0].value["Why set aside"].tolist())

    def test_needs_are_saved_with_the_profile(self) -> None:
        self.save_profile()
        app = self.open_app()
        next(n for n in app.number_input if "0 = any" in n.label).set_value(25.0)
        app.main.selectbox[0].set_value("60 days")
        self.click(app, "Save changes")
        saved = self.storage.saved_profile(LOCAL_EMAIL)
        self.assertEqual((saved["min_salary_lpa"], saved["notice_period_days"]), (25.0, 60))

    def test_kit_is_kept_with_the_tracked_job(self) -> None:
        self.save_profile()
        app = self.open_app()
        self.click(app, "Find my matches")
        self.click(app, "✍️ Application kit")
        row = self.storage.saved_jobs(LOCAL_EMAIL)[0]
        self.assertEqual((row["score"], row["description"]), (81, "Python"))
        # A new session still has it, without drafting (or charging for) it again.
        app = self.open_app("📋 My applications", workspace_job=row["job_key"])
        self.assertEqual([t.value for t in app.text_area if t.label == "Cover letter"], ["Letter 1"])
        self.click(app, "Draft again")
        self.assertEqual([t.value for t in app.text_area if t.label == "Cover letter"], ["Letter 2"])

    def test_resume_is_tailored_and_never_stored(self) -> None:
        self.save_profile()
        self.storage.save_job(LOCAL_EMAIL, "k", "Role", "Acme", "", description="Python role")
        app = self.open_app(
            "📋 My applications", workspace_job="k",
            resume_text="Asha Rao\nSUMMARY\nCoder\nEXPERIENCE\nEngineer\n• Led 4 engineers",
        )
        self.click(app, "📄 Tailor my resume")
        self.click(app, "Suggest changes for this job")
        self.assertEqual([c.label for c in app.checkbox if c.label.startswith("**")], ["**Summary**"])
        self.assertIn("1 suggestion(s) dropped", self.text(app))
        with self.storage._connect() as conn:
            self.assertFalse([line for line in conn.iterdump() if "Asha Rao" in line])

    def test_alerts_can_be_turned_on_and_stopped_from_the_email(self) -> None:
        self.save_profile()
        with mock.patch.multiple("core.alerts", SMTP_HOST="smtp.example", ALERT_FROM="a@b.com"), \
                mock.patch("core.alerts.send_due_alerts", return_value={}):
            app = self.open_app()
            next(t for t in app.text_input if t.label == "Email address").set_value("nope")
            self.click(app, "Turn on")
            self.assertIsNone(self.storage.alert(LOCAL_EMAIL))
            next(t for t in app.text_input if t.label == "Email address").set_value("me@x.com")
            self.click(app, "Turn on")
            self.assertEqual(self.storage.alert(LOCAL_EMAIL)["address"], "me@x.com")
        app = AppTest.from_file(APP, default_timeout=60)
        app.query_params["unsubscribe"] = self.storage.alert(LOCAL_EMAIL)["token"]
        app.run()
        self.assertIsNotNone(self.storage.alert(LOCAL_EMAIL))  # opening the link is not enough
        self.click(app, "Stop my job alert emails")
        self.assertIsNone(self.storage.alert(LOCAL_EMAIL))

    def test_hosted_users_pay_once_and_get_failures_refunded(self) -> None:
        me = "a@x.com"
        self.storage.ensure_user(me, signup_credits=5)
        self.storage.save_profile(me, PROFILE.to_saved_dict())
        self.storage.save_job(me, "k", "Role", "Acme", "", description="Python role")
        state = {"workspace_job": "k", "resume_text": "Asha Rao\nEXPERIENCE\nEngineer\n• Led 4 engineers"}
        signed_in = CurrentUser(me, "A", hosted=True, is_admin=False)
        with mock.patch("core.auth.current_user", lambda: signed_in):
            app = self.open_app("📋 My applications", **state)
            with mock.patch("core.llm_client.GroqClient.generate_application_kit", side_effect=LLMError("down")):
                self.click(app, "Application kit (1 credit)")
            self.assertEqual(self.storage.credits(me), 5)
            self.assertIsNone(self.storage.kit(me, "k"))
            self.click(app, "Application kit (1 credit)")
            self.assertEqual(self.storage.credits(me), 4)
            self.click(app, "📄 Tailor my resume")
            self.click(app, "Suggest changes for this job (1 credit)")
            app.run()
            self.open_app("📋 My applications", **state)  # opening it again is free
            self.assertEqual(self.storage.credits(me), 3)


if __name__ == "__main__":
    unittest.main()
