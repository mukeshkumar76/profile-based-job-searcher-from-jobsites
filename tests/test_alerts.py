import sqlite3
import time
import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

from core import alerts
from core.models import JobPosting, UserProfile
from core.storage import Storage
from tests.test_openings import StorageCase, listing

ME = "a@x.com"
PROFILE = UserProfile(core_skills=["Python"], preferred_job_titles=["Backend Engineer"], preferred_location="Bengaluru")


class AlertTests(StorageCase):
    def setUp(self) -> None:
        super().setUp()
        self.jobs = [listing(101)]
        self.board(self.jobs)
        for target, value in (
            ("core.openings.VERIFIED_SOURCES", ["Direct employers"]),
            ("core.alerts.ALERT_FROM", "jobs@app.example"),
            ("core.alerts.APP_URL", "https://app.example"),
        ):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.storage.save_profile(ME, PROFILE.to_saved_dict())
        self.storage.mark_seen(ME, ["https://jobs.lever.co/acme/101"])
        self.storage.set_alert(ME, ME, 1)
        self.sent = []

    def run_alerts(self, send=None):
        return alerts.send_due_alerts(self.storage, force=True, send=send or self.sent.append)

    def test_each_opening_is_emailed_once(self) -> None:
        self.assertEqual(self.run_alerts(), {ME: "nothing new"})
        self.jobs.append(listing(202))
        self.run_alerts()
        self.run_alerts()
        self.assertEqual(len(self.sent), 1)
        body = self.sent[0].get_body(("plain",)).get_content()
        self.assertIn("jobs.lever.co/acme/202", body)
        self.assertNotIn("acme/101", body)

    def test_emailing_keeps_the_new_flag_in_the_app(self) -> None:
        self.jobs.append(listing(202))
        self.run_alerts()
        new = self.storage.mark_seen(ME, [j["url"] for j in self.jobs])
        self.assertEqual(new, {"https://jobs.lever.co/acme/202"})

    def test_hidden_tracked_and_unsuitable_jobs_are_left_out(self) -> None:
        self.jobs += [listing(n) for n in (202, 303)] + [listing(404, description="- 12+ years of experience")]
        profile = UserProfile.from_dict({**PROFILE.to_saved_dict(), "years_of_experience": 4})
        self.storage.save_profile(ME, profile.to_saved_dict())
        self.storage.hide_job(ME, "https://jobs.lever.co/acme/202")
        self.storage.save_job(ME, "https://jobs.lever.co/acme/303", "t", "c", "u")
        self.assertEqual(self.run_alerts(), {ME: "nothing new"})

    def test_failed_send_is_retried_with_the_same_jobs(self) -> None:
        self.jobs.append(listing(202))

        def fail(_):
            raise alerts.EmailError("mail server down")

        self.run_alerts(send=fail)
        self.assertIn("mail server down", self.storage.alert(ME)["last_error"])
        self.run_alerts()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.storage.alert(ME)["last_error"], "")

    def test_two_senders_cannot_both_claim_an_alert(self) -> None:
        self.assertTrue(self.storage.claim_alert(ME, 3600))
        self.assertFalse(self.storage.claim_alert(ME, 3600))

    def test_schedule(self) -> None:
        def at(day, hour):
            return datetime(2026, 12, day, hour, tzinfo=ZoneInfo(alerts.ALERT_TIMEZONE)).timestamp()

        daily = {"checked_at": at(1, 20), "every_days": 1}
        with mock.patch("core.alerts.ALERT_HOUR", 8):
            self.assertFalse(alerts.is_due(daily, at(1, 23)))
            self.assertFalse(alerts.is_due(daily, at(2, 7)))
            self.assertTrue(alerts.is_due(daily, at(2, 8)))
            self.assertFalse(alerts.is_due({**daily, "every_days": 7}, at(7, 9)))
            self.assertTrue(alerts.is_due({**daily, "every_days": 7}, at(8, 9)))

    def test_stop_link_and_profile_deletion(self) -> None:
        self.assertFalse(self.storage.delete_alert_by_token("wrong"))
        self.assertTrue(self.storage.delete_alert_by_token(self.storage.alert(ME)["token"]))
        self.assertIsNone(self.storage.alert(ME))
        self.storage.set_alert(ME, ME, 7)
        self.storage.delete_profile(ME)
        self.assertIsNone(self.storage.alert(ME))


class EmailTests(unittest.TestCase):
    def test_listing_text_cannot_inject_headers_or_html(self) -> None:
        profile = UserProfile(preferred_job_titles=["Engineer\r\nBcc: x@y.com"])
        job = JobPosting(title="<script>x</script>", company="A&B", url="javascript:alert(1)")
        message = alerts.build_email("a@x.com", profile, [job], "tok")
        self.assertIsNone(message["Bcc"])
        html = message.get_body(("html",)).get_content()
        self.assertNotIn("<script>", html)
        self.assertNotIn("javascript:", html)
        self.assertIn("/?unsubscribe=tok", html)

    def test_password_is_never_sent_unencrypted(self) -> None:
        server = mock.MagicMock()
        server.__enter__.return_value = server
        server.has_extn.return_value = False
        with mock.patch.multiple(
            "core.alerts", SMTP_HOST="h", SMTP_PORT=587, SMTP_USER="u", SMTP_PASSWORD="p", ALERT_FROM="f@x.com"
        ), mock.patch("smtplib.SMTP", return_value=server), self.assertRaises(alerts.EmailError):
            alerts.send_email(alerts.build_email("a@x.com", PROFILE, []))
        server.login.assert_not_called()

    def test_addresses(self) -> None:
        self.assertTrue(alerts.valid_address("a.b+c@x.co.in"))
        for bad in ("", "a@b", "a@x.com, b@x.com", "a b@x.com", "a@x.com\nBcc: b@x.com"):
            self.assertFalse(alerts.valid_address(bad), bad)


class KitStorageTests(StorageCase):
    def test_kit_lives_and_dies_with_its_job(self) -> None:
        self.storage.save_job(ME, "k", "t", "c", "u", score=70, description="jd")
        self.storage.save_kit(ME, "k", {"cover_letter": "hi"})
        self.assertEqual(self.storage.kit(ME, "k"), {"cover_letter": "hi"})
        self.assertIsNone(self.storage.kit("b@x.com", "k"))
        self.storage.save_job(ME, "k", "t", "c", "u")  # saving again loses nothing
        row = self.storage.saved_jobs(ME)[0]
        self.assertEqual((row["score"], row["description"]), (70, "jd"))
        self.storage.delete_saved_job(ME, "k")
        self.assertIsNone(self.storage.kit(ME, "k"))

    def test_older_databases_are_upgraded(self) -> None:
        path = self.storage.db_path.with_name("old.db")
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE saved_jobs (email TEXT, job_key TEXT, title TEXT, company TEXT, url TEXT, "
            "location TEXT DEFAULT '', score INTEGER, status TEXT DEFAULT 'Saved', notes TEXT DEFAULT '', "
            "updated_at REAL, PRIMARY KEY (email, job_key))"
        )
        conn.execute("INSERT INTO saved_jobs (email, job_key, title, company, url, updated_at) VALUES (?,?,?,?,?,?)",
                     (ME, "k", "t", "c", "u", time.time()))
        conn.commit()
        conn.close()
        self.assertEqual(Storage(path).saved_jobs(ME)[0]["description"], "")


if __name__ == "__main__":
    unittest.main()
