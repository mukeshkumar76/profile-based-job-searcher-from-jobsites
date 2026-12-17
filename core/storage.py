"""SQLite persistence: response cache, accounts & credits, application tracker.

A single SQLite file (``DATA_DIR/app.db``) keeps deployment to one container
with one mounted volume. Every call opens a short-lived connection, which is
safe across Streamlit's script threads; WAL mode lets readers and the single
writer proceed concurrently.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set

from config import DATA_DIR

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    email TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    credits INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS saved_jobs (
    email TEXT NOT NULL,
    job_key TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    url TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    score INTEGER,
    status TEXT NOT NULL DEFAULT 'Saved',
    notes TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    PRIMARY KEY (email, job_key)
);
CREATE TABLE IF NOT EXISTS saved_profiles (
    email TEXT PRIMARY KEY,
    profile TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS seen_jobs (
    email TEXT NOT NULL,
    job_key TEXT NOT NULL,
    seen_at REAL NOT NULL,
    PRIMARY KEY (email, job_key)
);
CREATE TABLE IF NOT EXISTS hidden_jobs (
    email TEXT NOT NULL,
    job_key TEXT NOT NULL,
    PRIMARY KEY (email, job_key)
);
CREATE TABLE IF NOT EXISTS kits (
    email TEXT NOT NULL,
    job_key TEXT NOT NULL,
    kit TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (email, job_key)
);
CREATE TABLE IF NOT EXISTS alerts (
    email TEXT PRIMARY KEY,
    address TEXT NOT NULL,
    every_days INTEGER NOT NULL,
    include_remote INTEGER NOT NULL DEFAULT 1,
    token TEXT NOT NULL UNIQUE,
    checked_at REAL NOT NULL DEFAULT 0,
    attempted_at REAL NOT NULL DEFAULT 0,
    sent_at REAL,
    last_error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS alerted_jobs (
    email TEXT NOT NULL,
    job_key TEXT NOT NULL,
    alerted_at REAL NOT NULL,
    PRIMARY KEY (email, job_key)
);
CREATE TABLE IF NOT EXISTS job_sites (
    email TEXT PRIMARY KEY,
    sites TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS closed_accounts (
    email_hash TEXT PRIMARY KEY,
    closed_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ledger_email ON ledger(email);
CREATE TABLE IF NOT EXISTS source_health (
    source TEXT PRIMARY KEY,
    last_ok_at REAL,
    last_count INTEGER,
    last_error TEXT NOT NULL DEFAULT '',
    last_error_at REAL,
    consecutive_failures INTEGER NOT NULL DEFAULT 0
);
"""

# Expired cache rows are kept this long so a source that is temporarily down
# (rate limit, outage, network blip) can still be served from its last good copy.
STALE_RETENTION_SECONDS = 7 * 24 * 3600

# Jobs not seen for this long are forgotten; they have long since closed.
SEEN_RETENTION_SECONDS = 90 * 24 * 3600

TRACKER_STATUSES = ["Saved", "Applied", "Interviewing", "Offer", "Rejected"]


def _email_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()


class InsufficientCredits(RuntimeError):
    """Raised when an account cannot pay for an action."""


class Storage:
    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path or DATA_DIR / "app.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
            # Columns added after the first release.
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(saved_jobs)")}
            for column in ("description", "salary"):
                if column not in existing:
                    conn.execute(f"ALTER TABLE saved_jobs ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            with conn:  # commits on success, rolls back on error
                yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Cache
    # ------------------------------------------------------------------
    def cache_get(self, key: str, allow_stale: bool = False) -> Any:
        """Return a cached value, or ``None`` when missing or expired.

        With ``allow_stale`` an expired (but retained) value is returned too;
        callers use this as a fallback when the live source is unavailable.
        """
        min_expiry = 0 if allow_stale else time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM cache WHERE key = ? AND expires_at > ?",
                (key, min_expiry),
            ).fetchone()
        return json.loads(row["value"]) if row else None

    def cache_set(self, key: str, value: Any, ttl_seconds: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO cache (key, value, expires_at) VALUES (?, ?, ?)",
                (key, json.dumps(value), time.time() + ttl_seconds),
            )
            conn.execute(
                "DELETE FROM cache WHERE expires_at <= ?",
                (time.time() - STALE_RETENTION_SECONDS,),
            )

    # ------------------------------------------------------------------
    # Source health (one row per job board / API)
    # ------------------------------------------------------------------
    def record_source_ok(self, source: str, count: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO source_health (source, last_ok_at, last_count, consecutive_failures) "
                "VALUES (?, ?, ?, 0) ON CONFLICT(source) DO UPDATE SET "
                "last_ok_at = excluded.last_ok_at, last_count = excluded.last_count, "
                "consecutive_failures = 0",
                (source, time.time(), count),
            )

    def record_source_error(self, source: str, error: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO source_health (source, last_error, last_error_at, consecutive_failures) "
                "VALUES (?, ?, ?, 1) ON CONFLICT(source) DO UPDATE SET "
                "last_error = excluded.last_error, last_error_at = excluded.last_error_at, "
                "consecutive_failures = consecutive_failures + 1",
                (source, error[:300], time.time()),
            )

    def source_health(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT source, last_ok_at, last_count, last_error, last_error_at, "
                "consecutive_failures FROM source_health ORDER BY source"
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Accounts & credits
    # ------------------------------------------------------------------
    def ensure_user(self, email: str, name: str = "", signup_credits: int = 0) -> None:
        """Create the account on first sign-in, granting the signup credits."""
        email = email.strip().lower()
        with self._connect() as conn:
            if signup_credits and conn.execute(
                "SELECT 1 FROM closed_accounts WHERE email_hash = ?", (_email_hash(email),)
            ).fetchone():
                signup_credits = 0  # deleting an account must not earn new free credits
            created = conn.execute(
                "INSERT OR IGNORE INTO users (email, name, credits, created_at) "
                "VALUES (?, ?, ?, ?)",
                (email, name, signup_credits, time.time()),
            ).rowcount
            if created and signup_credits:
                conn.execute(
                    "INSERT INTO ledger (email, delta, reason, created_at) VALUES (?, ?, ?, ?)",
                    (email, signup_credits, "signup bonus", time.time()),
                )

    def credits(self, email: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT credits FROM users WHERE email = ?", (email.strip().lower(),)
            ).fetchone()
        return int(row["credits"]) if row else 0

    def spend(self, email: str, amount: int, reason: str) -> None:
        """Atomically deduct credits or raise ``InsufficientCredits``."""
        email = email.strip().lower()
        with self._connect() as conn:
            updated = conn.execute(
                "UPDATE users SET credits = credits - ? WHERE email = ? AND credits >= ?",
                (amount, email, amount),
            ).rowcount
            if not updated:
                raise InsufficientCredits(f"Not enough credits for {reason}.")
            conn.execute(
                "INSERT INTO ledger (email, delta, reason, created_at) VALUES (?, ?, ?, ?)",
                (email, -amount, reason, time.time()),
            )

    def grant(self, email: str, amount: int, reason: str) -> int:
        """Add (or, with a negative amount, refund/remove) credits; returns the balance."""
        email = email.strip().lower()
        self.ensure_user(email)
        with self._connect() as conn:
            conn.execute(
                "UPDATE users SET credits = MAX(credits + ?, 0) WHERE email = ?",
                (amount, email),
            )
            conn.execute(
                "INSERT INTO ledger (email, delta, reason, created_at) VALUES (?, ?, ?, ?)",
                (email, amount, reason, time.time()),
            )
        return self.credits(email)

    def ledger(self, email: str, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT delta, reason, created_at FROM ledger WHERE email = ? "
                "ORDER BY id DESC LIMIT ?",
                (email.strip().lower(), limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_account(self, email: str) -> None:
        """Erase everything held about a user. Only a hash of the address stays,
        so that signing up again does not earn the free credits again."""
        email = email.strip().lower()
        with self._connect() as conn:
            for table in ("saved_jobs", "saved_profiles", "seen_jobs", "hidden_jobs", "kits",
                          "alerts", "alerted_jobs", "job_sites", "ledger", "users"):
                conn.execute(f"DELETE FROM {table} WHERE email = ?", (email,))
            conn.execute(
                "INSERT OR REPLACE INTO closed_accounts (email_hash, closed_at) VALUES (?, ?)",
                (_email_hash(email), time.time()),
            )

    def backup(self, target: Path) -> None:
        """Copy the live database safely (a plain file copy can miss recent writes)."""
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            copy = sqlite3.connect(target)
            try:
                conn.backup(copy)
            finally:
                copy.close()

    def list_users(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT email, name, credits, created_at FROM users ORDER BY created_at"
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Saved profile (opt-in) and the jobs each user has seen or hidden
    # ------------------------------------------------------------------
    def save_profile(self, email: str, profile: Dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO saved_profiles (email, profile, updated_at) VALUES (?, ?, ?)",
                (email.lower(), json.dumps(profile), time.time()),
            )

    def saved_profile(self, email: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT profile FROM saved_profiles WHERE email = ?", (email.lower(),)
            ).fetchone()
        return json.loads(row["profile"]) if row else None

    def delete_profile(self, email: str) -> None:
        """Forget the profile, its alerts and the jobs already seen with it."""
        with self._connect() as conn:
            for table in ("saved_profiles", "seen_jobs", "alerts", "alerted_jobs"):
                conn.execute(f"DELETE FROM {table} WHERE email = ?", (email.lower(),))

    def mark_seen(self, email: str, job_keys: Iterable[str]) -> Set[str]:
        """Record jobs as seen and return those that were not seen before.

        The first call sets the baseline and returns nothing: when everything
        is new, flagging it all would not help anyone.
        """
        email, keys, now = email.lower(), set(job_keys), time.time()
        with self._connect() as conn:
            seen = {
                row["job_key"]
                for row in conn.execute("SELECT job_key FROM seen_jobs WHERE email = ?", (email,))
            }
            conn.executemany(
                "INSERT OR REPLACE INTO seen_jobs (email, job_key, seen_at) VALUES (?, ?, ?)",
                [(email, key, now) for key in keys],
            )
            conn.execute("DELETE FROM seen_jobs WHERE seen_at < ?", (now - SEEN_RETENTION_SECONDS,))
        return keys - seen if seen else set()

    # ------------------------------------------------------------------
    # Email alerts
    # ------------------------------------------------------------------
    def set_alert(self, email: str, address: str, every_days: int, include_remote: bool = True) -> None:
        """Turn alerts on, or change them without resetting what was already sent."""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO alerts (email, address, every_days, include_remote, token, checked_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(email) DO UPDATE SET address = excluded.address, "
                "every_days = excluded.every_days, include_remote = excluded.include_remote, "
                "last_error = '', attempted_at = 0",
                (email.lower(), address, every_days, int(include_remote), secrets.token_urlsafe(24), time.time()),
            )

    def alert(self, email: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM alerts WHERE email = ?", (email.lower(),)).fetchone()
        return dict(row) if row else None

    def alerts(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM alerts ORDER BY email")]

    def delete_alert(self, email: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM alerts WHERE email = ?", (email.lower(),))

    def delete_alert_by_token(self, token: str) -> bool:
        """Unsubscribe from an email link; works without signing in."""
        with self._connect() as conn:
            return bool(conn.execute("DELETE FROM alerts WHERE token = ?", (token,)).rowcount)

    def claim_alert(self, email: str, retry_seconds: int) -> bool:
        """Atomically reserve an alert run, so two senders never send it twice."""
        now = time.time()
        with self._connect() as conn:
            return bool(conn.execute(
                "UPDATE alerts SET attempted_at = ? WHERE email = ? AND attempted_at <= ?",
                (now, email.lower(), now - retry_seconds),
            ).rowcount)

    def finish_alert(self, email: str, job_keys: Iterable[str] = (), sent: bool = False, error: str = "") -> None:
        """Record the outcome. ``job_keys`` are the openings now covered by alerts."""
        email, now = email.lower(), time.time()
        with self._connect() as conn:
            if error:
                conn.execute("UPDATE alerts SET last_error = ? WHERE email = ?", (error[:300], email))
                return
            conn.execute("UPDATE alerts SET checked_at = ?, last_error = '' WHERE email = ?", (now, email))
            if sent:
                conn.execute("UPDATE alerts SET sent_at = ? WHERE email = ?", (now, email))
            conn.executemany(
                "INSERT OR REPLACE INTO alerted_jobs (email, job_key, alerted_at) VALUES (?, ?, ?)",
                [(email, key, now) for key in set(job_keys)],
            )
            conn.execute("DELETE FROM alerted_jobs WHERE alerted_at < ?", (now - SEEN_RETENTION_SECONDS,))

    def known_job_keys(self, email: str) -> Set[str]:
        """Openings the user has already seen in the app or been emailed."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT job_key FROM seen_jobs WHERE email = ? UNION SELECT job_key FROM alerted_jobs WHERE email = ?",
                (email.lower(), email.lower()),
            )
            return {row["job_key"] for row in rows}

    # ------------------------------------------------------------------
    # Job sites the user wants search links for
    # ------------------------------------------------------------------
    def job_sites(self, email: str) -> Optional[List[str]]:
        """The user's own list, or ``None`` if they never changed it."""
        with self._connect() as conn:
            row = conn.execute("SELECT sites FROM job_sites WHERE email = ?", (email.lower(),)).fetchone()
        return json.loads(row["sites"]) if row else None

    def set_job_sites(self, email: str, sites: Iterable[str]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO job_sites (email, sites) VALUES (?, ?)",
                (email.lower(), json.dumps(list(sites))),
            )

    # ------------------------------------------------------------------
    # Hidden jobs
    # ------------------------------------------------------------------
    def hide_job(self, email: str, job_key: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO hidden_jobs (email, job_key) VALUES (?, ?)",
                (email.lower(), job_key),
            )

    def hidden_job_keys(self, email: str) -> Set[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT job_key FROM hidden_jobs WHERE email = ?", (email.lower(),))
            return {row["job_key"] for row in rows}

    def unhide_all(self, email: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM hidden_jobs WHERE email = ?", (email.lower(),))

    # ------------------------------------------------------------------
    # Application tracker
    # ------------------------------------------------------------------
    def save_job(
        self,
        email: str,
        job_key: str,
        title: str,
        company: str,
        url: str,
        location: str = "",
        score: Optional[int] = None,
        description: str = "",
        salary: str = "",
    ) -> None:
        """Track a job. The description is kept because listings get taken down."""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO saved_jobs (email, job_key, title, company, url, location, "
                "score, description, salary, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(email, job_key) DO UPDATE SET score = COALESCE(excluded.score, score), "
                "description = CASE WHEN excluded.description != '' THEN excluded.description ELSE description END, "
                "updated_at = excluded.updated_at",
                (email.lower(), job_key, title, company, url, location, score, description, salary, time.time()),
            )

    def set_job_description(self, email: str, job_key: str, description: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE saved_jobs SET description = ? WHERE email = ? AND job_key = ?",
                (description, email.lower(), job_key),
            )

    def saved_jobs(self, email: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT job_key, title, company, location, score, status, notes, url, "
                "description, salary, updated_at FROM saved_jobs WHERE email = ? ORDER BY updated_at DESC",
                (email.lower(),),
            ).fetchall()
        return [dict(r) for r in rows]

    def saved_job_keys(self, email: str) -> set:
        with self._connect() as conn:
            rows = conn.execute("SELECT job_key FROM saved_jobs WHERE email = ?", (email.lower(),))
            return {row["job_key"] for row in rows}

    def update_saved_job(self, email: str, job_key: str, status: str, notes: str) -> None:
        if status not in TRACKER_STATUSES:
            status = "Saved"
        with self._connect() as conn:
            conn.execute(
                "UPDATE saved_jobs SET status = ?, notes = ?, updated_at = ? "
                "WHERE email = ? AND job_key = ?",
                (status, notes, time.time(), email.lower(), job_key),
            )

    def delete_saved_job(self, email: str, job_key: str) -> None:
        """Remove a job and the application kit drafted for it."""
        with self._connect() as conn:
            for table in ("saved_jobs", "kits"):
                conn.execute(
                    f"DELETE FROM {table} WHERE email = ? AND job_key = ?", (email.lower(), job_key)
                )

    # ------------------------------------------------------------------
    # Application kits
    # ------------------------------------------------------------------
    def save_kit(self, email: str, job_key: str, kit: Dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO kits (email, job_key, kit, created_at) VALUES (?, ?, ?, ?)",
                (email.lower(), job_key, json.dumps(kit), time.time()),
            )

    def kit(self, email: str, job_key: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT kit FROM kits WHERE email = ? AND job_key = ?", (email.lower(), job_key)
            ).fetchone()
        return json.loads(row["kit"]) if row else None

    def kit_job_keys(self, email: str) -> Set[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT job_key FROM kits WHERE email = ?", (email.lower(),))
            return {row["job_key"] for row in rows}
