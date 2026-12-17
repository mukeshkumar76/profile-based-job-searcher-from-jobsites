"""Common scaffolding for verified job sources (official public APIs).

Sources share the scraper interface (``with Source(config) as s:
s.search(profile) -> ScrapeResult``) so the pipeline treats both alike, but
they never drive a browser and always identify themselves honestly.
"""

from __future__ import annotations

import abc
import html
import logging
import re
from datetime import date, datetime, timezone
from typing import Any, Callable, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from config import REQUEST_TIMEOUT, SOURCE_USER_AGENT, AppConfig
from core.models import ScrapeResult, UserProfile
from core.storage import Storage

logger = logging.getLogger(__name__)


class JobSource(abc.ABC):
    platform_name: str = "Source"

    def __init__(self, config: AppConfig, storage: Optional[Storage] = None) -> None:
        self.config = config
        self.storage = storage or Storage()
        self._session = build_api_session()

    @abc.abstractmethod
    def search(self, profile: UserProfile) -> ScrapeResult:
        """Return jobs relevant to ``profile``."""

    def get_json(self, url: str, params: Optional[dict] = None) -> Any:
        response = self._session.get(url, params=params, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        return response.json()

    def cached_fetch(
        self,
        cache_key: str,
        ttl_seconds: int,
        fetch: Callable[[], Any],
        health_key: Optional[str] = None,
        force: bool = False,
    ) -> Tuple[Any, bool]:
        """Return ``(value, is_stale)`` for ``cache_key``.

        A fresh cached value is returned as-is. Otherwise ``fetch()`` runs; on
        success the value is cached and the source is marked healthy. When the
        live call fails, the last good copy is served (``is_stale=True``) so a
        rate limit or outage at one source never empties the results; the
        error is re-raised only when there is nothing to fall back to.
        """
        if not force:
            cached = self.storage.cache_get(cache_key)
            if cached is not None:
                return cached, False
        try:
            value = fetch()
        except Exception as exc:  # noqa: BLE001 - classified below
            if health_key:
                self.storage.record_source_error(health_key, describe_error(exc))
            stale = self.storage.cache_get(cache_key, allow_stale=True)
            if stale is not None:
                logger.warning("%s unavailable (%s); serving last good copy", cache_key, exc)
                return stale, True
            raise
        self.storage.cache_set(cache_key, value, ttl_seconds)
        if health_key:
            count = len(value) if isinstance(value, (list, dict)) else 0
            self.storage.record_source_ok(health_key, count)
        return value, False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self._session.close()
        return False


def build_api_session() -> requests.Session:
    """HTTP session for public job APIs.

    Retries transient failures (connection resets, 429 rate limits, 5xx) with
    exponential backoff and honours ``Retry-After``. Identifies the app
    honestly: these are documented public APIs, not pages to be scraped.
    """
    session = requests.Session()
    retry = Retry(
        total=3,
        connect=3,
        read=2,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "POST"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_maxsize=16)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": SOURCE_USER_AGENT, "Accept": "application/json"})
    return session


def describe_error(exc: Exception) -> str:
    """Short, user-presentable description of a fetch failure (never the URL,
    which may carry an API key)."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status == 404:
        return "board not found (404): the company may have moved ATS"
    if status == 429:
        return "rate limited (429)"
    if status:
        return f"HTTP {status}"
    if isinstance(exc, requests.exceptions.Timeout):
        return "timed out"
    if isinstance(exc, requests.exceptions.ConnectionError):
        return "connection failed"
    return type(exc).__name__


_HIDDEN_MARKUP = re.compile(r"<!--.*?-->|<(script|style|template)\b.*?</\1\s*>", re.I | re.S)
# Attribute values may contain ">", so quoted values are skipped as a whole.
_ATTRIBUTES = r"""(?:"[^"]*"|'[^']*'|[^>"'])*"""
_LIST_ITEM = re.compile(rf"<li\b{_ATTRIBUTES}>", re.I)
_BLOCK_END = re.compile(r"</(?:p|div|h[1-6]|ul|ol|li|tr|table|section)\s*>|<br\b[^>]*>", re.I)
_ANY_TAG = re.compile(rf"</?[a-z!]{_ATTRIBUTES}>", re.I)


def html_to_text(markup: str, max_len: int = 6000) -> str:
    """Convert (possibly HTML-escaped) job-description HTML to readable text.

    List items become "- " bullets so the ghost filter's requirement checks can
    still count them.
    """
    if not markup:
        return ""
    if "&lt;" in markup:
        markup = html.unescape(markup)
    # Plain substitution rather than an HTML parser: a refresh converts over
    # 10,000 descriptions, and a parser would starve the UI of CPU meanwhile.
    text = _HIDDEN_MARKUP.sub("", markup)
    text = _LIST_ITEM.sub("\n- ", text)
    text = _BLOCK_END.sub("\n", text)
    text = html.unescape(_ANY_TAG.sub("", text))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    return text[:max_len]


def parse_iso_date(value: Any) -> Optional[date]:
    """Parse ISO-8601 strings or epoch milliseconds into a UTC date."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc).date()
        text = str(value).replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc)
        return parsed.date()
    except (ValueError, OverflowError, OSError):
        return None


def days_ago(posted: Optional[date]) -> Optional[int]:
    if posted is None:
        return None
    return max((datetime.now(timezone.utc).date() - posted).days, 0)
