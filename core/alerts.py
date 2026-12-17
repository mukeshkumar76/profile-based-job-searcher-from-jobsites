"""Email alerts: new openings that fit a saved profile, daily or weekly.

Run inside the app by a background thread and, if preferred, from cron with
``python manage.py send-alerts``. Both may run at once: each alert is claimed
atomically before it is processed. Needs only an SMTP account and uses no AI.
"""

from __future__ import annotations

import logging
import re
import smtplib
import ssl
import time
from datetime import datetime
from email.message import EmailMessage
from html import escape
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from config import (
    ALERT_FROM,
    ALERT_HOUR,
    ALERT_TIMEZONE,
    APP_URL,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_USER,
    AppConfig,
)
from core.models import JobPosting, UserProfile
from core.openings import default_platforms, matching_openings
from core.preferences import experience_label, split_by_preferences
from core.sources import SOURCE_REGISTRY
from core.storage import Storage

logger = logging.getLogger(__name__)

FREQUENCIES = {"Every day": 1, "Every week": 7}
MAX_JOBS_PER_EMAIL = 15
# After a failed send, wait this long before trying the same alert again.
RETRY_SECONDS = 3600
_ADDRESS = re.compile(r"[^@\s<>,;\"]+@[^@\s<>,;\"]+\.[A-Za-z]{2,}")


class EmailError(RuntimeError):
    """The message could not be handed to the mail server."""


def email_configured() -> bool:
    return bool(SMTP_HOST and ALERT_FROM)


def valid_address(address: str) -> bool:
    return bool(_ADDRESS.fullmatch(address.strip()))


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------
def send_email(message: EmailMessage) -> None:
    if not email_configured():
        raise EmailError("Email is not set up: add SMTP_HOST, SMTP_USER and SMTP_PASSWORD to .env.")
    context = ssl.create_default_context()
    try:
        if SMTP_PORT == 465:
            server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30, context=context)
        else:
            server = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30)
        with server:
            encrypted = SMTP_PORT == 465
            if not encrypted:
                server.ehlo()
                if server.has_extn("starttls"):
                    server.starttls(context=context)
                    server.ehlo()
                    encrypted = True
            if SMTP_USER and SMTP_PASSWORD:
                if not encrypted:
                    raise EmailError("The mail server offers no encryption, so the password was not sent.")
                server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(message)
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailError(
            "The mail server rejected the username or password. "
            "Gmail needs an app password, not your normal one."
        ) from exc
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailError(f"Could not send the email ({type(exc).__name__}).") from exc


def build_email(
    address: str, profile: UserProfile, jobs: List[JobPosting], token: str = "", new: bool = True
) -> EmailMessage:
    """The alert itself, as plain text with an HTML alternative."""
    role = " ".join((profile.preferred_job_titles or ["your profile"])[0].split())
    count = f"{len(jobs)} {'new ' if new else ''}opening{'s' if len(jobs) != 1 else ''}"
    shown = jobs[:MAX_JOBS_PER_EMAIL]
    unsubscribe = f"{APP_URL}/?unsubscribe={token}" if token else APP_URL

    text = [f"{count} for {role}", ""]
    rows = []
    for job in shown:
        facts = " | ".join(f for f in (
            job.company, job.location, job.salary,
            f"asks for {experience_label(job)}" if experience_label(job) else "",
        ) if f)
        credit = " (via Himalayas)" if job.platform == "Himalayas" else " (via Adzuna)" if job.platform == "Adzuna" else ""
        text += [job.title, f"  {facts}{credit}", f"  {job.url}", ""]
        link = escape(job.url, quote=True) if job.url.lower().startswith(("http://", "https://")) else ""
        rows.append(
            f'<p style="margin:0 0 16px"><a href="{link}" style="font-size:16px;font-weight:600;color:#4338ca">'
            f"{escape(job.title)}</a><br><span style=\"color:#444\">{escape(facts + credit)}</span></p>"
        )
    more = len(jobs) - len(shown)
    if more:
        text += [f"and {more} more in the app.", ""]
        rows.append(f"<p>and {more} more in the app.</p>")
    text += [f"See them all: {APP_URL}", f"Stop these emails: {unsubscribe}"]

    message = EmailMessage()
    message["Subject"] = f"{count} for {role}"
    message["From"] = ALERT_FROM
    message["To"] = address
    if token:
        message["List-Unsubscribe"] = f"<{unsubscribe}>"
    message.set_content("\n".join(text))
    message.add_alternative(
        '<div style="font-family:Arial,sans-serif;max-width:600px;margin:auto">'
        f"<h2>{escape(count)} for {escape(role)}</h2>{''.join(rows)}"
        f'<p><a href="{escape(APP_URL, quote=True)}">See them all in the app</a></p>'
        f'<p style="font-size:12px;color:#666">You asked for these alerts. '
        f'<a href="{escape(unsubscribe, quote=True)}" style="color:#666">Stop these emails</a></p></div>',
        subtype="html",
    )
    return message


# ---------------------------------------------------------------------------
# Choosing what to send, and when
# ---------------------------------------------------------------------------
def openings_for_alert(
    storage: Storage, alert: Dict[str, Any], profile: UserProfile
) -> Tuple[List[JobPosting], List[JobPosting]]:
    """``(every fitting opening, the ones the user does not know about yet)``."""
    email = alert["email"]
    config = AppConfig(
        platforms=default_platforms(),
        max_jobs_per_platform=0,
        include_remote=bool(alert["include_remote"]),
        excluded_job_keys=frozenset(storage.hidden_job_keys(email) | storage.saved_job_keys(email)),
    )
    jobs, _ = matching_openings(config, profile, SOURCE_REGISTRY, storage)
    jobs, _ = split_by_preferences(jobs, profile)
    known = storage.known_job_keys(email)
    return jobs, [j for j in jobs if j.key not in known]


def is_due(alert: Dict[str, Any], now: Optional[float] = None) -> bool:
    """Whether it is past the sending hour, enough days after the last check."""
    zone = ZoneInfo(ALERT_TIMEZONE)
    moment = datetime.fromtimestamp(time.time() if now is None else now, zone)
    last = datetime.fromtimestamp(alert["checked_at"], zone)
    return moment.hour >= ALERT_HOUR and (moment.date() - last.date()).days >= alert["every_days"]


def send_due_alerts(
    storage: Storage,
    force: bool = False,
    send: Callable[[EmailMessage], None] = send_email,
) -> Dict[str, str]:
    """Process every due alert and return ``{email: outcome}``.

    One user's failure never stops the others. A failed send is retried after
    ``RETRY_SECONDS`` with the same openings, so nothing is lost.
    """
    outcomes: Dict[str, str] = {}
    for alert in storage.alerts():
        email = alert["email"]
        if not (force or is_due(alert)) or not storage.claim_alert(email, 0 if force else RETRY_SECONDS):
            continue
        try:
            data = storage.saved_profile(email)
            if data is None:
                storage.delete_alert(email)
                continue
            profile = UserProfile.from_dict(data)
            current, new = openings_for_alert(storage, alert, profile)
            if new:
                send(build_email(alert["address"], profile, new, alert["token"]))
            storage.finish_alert(email, [j.key for j in current], sent=bool(new))
            outcomes[email] = f"sent {len(new)} new" if new else "nothing new"
        except EmailError as exc:
            storage.finish_alert(email, error=str(exc))
            outcomes[email] = f"failed: {exc}"
            logger.warning("Alert email failed: %s", exc)
        except Exception as exc:  # noqa: BLE001 - one user must not stop the rest
            storage.finish_alert(email, error=type(exc).__name__)
            outcomes[email] = f"failed: {type(exc).__name__}"
            logger.exception("Alert run failed")
    return outcomes
