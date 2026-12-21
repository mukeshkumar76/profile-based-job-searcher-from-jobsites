"""Corporate ATS cross-verification engine.

For each job we simulate a secondary search (via public search-engine HTML
endpoints) for ``"<company> careers <job title>"`` and check whether a result
pointing to the company's own careers domain exists. If the company's career
site is reachable and mentions the role, the job is considered ATS-verified
(i.e. a real, currently-open requisition). If no corporate careers link can be
found at all, the job is left as ``ats_verified=None`` (unknown) rather than
falsely flagged.

Resilience design
-----------------
Search backends (DuckDuckGo HTML, DuckDuckGo Lite, Mojeek, Bing) are probed
one shot per query with a short connect timeout, and each backend has its own
circuit breaker:

* A backend that fails (connection reset, connect timeout, HTTP 429/5xx, or a
  soft-block zero-result page) ``BACKEND_MAX_FAILURES`` times is put into
  cooldown for ``BACKEND_COOLDOWN`` seconds and skipped.
* When *every* backend is in cooldown, requests stop immediately and the ATS
  cross-check is skipped for the remaining jobs (logged once) -- the pipeline
  advances instead of appearing stuck.
"""

from __future__ import annotations

import base64
import logging
import re
import threading
import time
from typing import Dict, List, Optional, Tuple

import requests

from core.models import JobPosting
from utils.web_utils import (
    RETRYABLE_STATUS,
    build_session,
    clean_text,
    fetch_html,
    parse_html,
    safe_text,
)

logger = logging.getLogger(__name__)

# Per-request timeouts. The connect part is deliberately short (3s) so an
# unreachable backend fails in seconds instead of freezing the pipeline; the
# read part allows normal slow-but-alive pages to complete.
CONNECT_TIMEOUT = 3
READ_TIMEOUT = 8
SEARCH_TIMEOUT = (CONNECT_TIMEOUT, READ_TIMEOUT)

# Minimum interval (seconds) between successive search-engine requests.
MIN_SEARCH_INTERVAL = 0.8

# Circuit breaker: after this many consecutive failures a backend is cooled
# down for this many seconds and skipped. 3 failures (instead of 2) gives
# transient soft-blocks a chance to recover before tripping the breaker.
BACKEND_MAX_FAILURES = 3
BACKEND_COOLDOWN = 300.0

# Global wall-clock budget (seconds) for one ``verify()`` call's network I/O.
# Guarantees the ghost-filter phase always advances even if a remote host hangs.
VERIFY_TIME_BUDGET = 45.0

# Common corporate ATS / careers domains. A result whose host contains one of
# these tokens is treated as a direct employer careers page.
CAREERS_HOST_HINTS = (
    "jobs.lever.co",
    "jobs.greenhouse.io",
    "careers.",
    ".workday",
    "ghuser",
    "apply.",
    "/careers",
    "taleo",
    "successfactors",
    "icims",
    "jobvite",
    "ashby",
)

# Job-board / aggregator hosts that must NEVER be treated as a corporate
# careers page. Their URLs frequently contain "jobs.", "/jobs", "apply." etc.
# (e.g. in.indeed.com/jobs, www.naukri.com/...-jobs, linkedin.com/jobs/),
# which would otherwise satisfy ``CAREERS_HOST_HINTS`` and produce a false
# `ats_verified=False` (ghost) verdict when the listing text is absent from
# the job-board search page.
JOB_BOARD_HOST_BLOCKLIST = (
    "indeed.",
    "naukri.",
    "linkedin.",
    "hirist.",
    "shine.",
    "foundit.",
    "monster.",
    "glassdoor.",
    "timesjobs.",
    "internshala.",
    "cutshort.",
    "wellfound.",
    "builtin.",
    "ziprecruiter.",
    "simplyhired.",
    "careerbuilder.",
    "upwork.",
    "freelancer.",
)


# ---------------------------------------------------------------------------
# Per-backend result parsers
# ---------------------------------------------------------------------------
def _extract_links(nodes, limit: int) -> List[Tuple[str, str]]:
    results: List[Tuple[str, str]] = []
    for node in nodes:
        href = node.get("href", "")
        text = clean_text(safe_text(node))
        if href and text:
            results.append((text, href))
        if len(results) >= limit:
            break
    return results


def _parse_ddg_html(soup, limit: int) -> List[Tuple[str, str]]:
    nodes = soup.select("a.result__a") or soup.select(
        'a[data-testid="result-title-a"]'
    )
    return _extract_links(nodes, limit)


def _parse_ddg_lite(soup, limit: int) -> List[Tuple[str, str]]:
    nodes = soup.select("a.result-link") or soup.select("td.result-snippet a")
    return _extract_links(nodes, limit)


def _parse_mojeek(soup, limit: int) -> List[Tuple[str, str]]:
    nodes = soup.select("ul.results-standard li h2 a") or soup.select("a.title")
    return _extract_links(nodes, limit)


def _bing_redirect_target(href: str) -> Optional[str]:
    """Decode Bing's ``/ck/a?...&u=a1<base64>`` redirect back to the real URL."""
    if "bing.com/ck/a" not in href:
        return None
    match = re.search(r"[?&]u=a1([A-Za-z0-9_-]+)", href)
    if not match:
        return None
    try:
        encoded = match.group(1)
        padded = encoded + "=" * (-len(encoded) % 4)
        return base64.urlsafe_b64decode(padded).decode("utf-8", "ignore")
    except Exception:  # pragma: no cover - malformed base64
        return None


def _parse_bing(soup, limit: int) -> List[Tuple[str, str]]:
    results: List[Tuple[str, str]] = []
    for node in soup.select("li.b_algo h2 a"):
        href = node.get("href", "")
        text = clean_text(safe_text(node))
        if not text:
            continue
        real_url = _bing_redirect_target(href) or href
        results.append((text, real_url))
        if len(results) >= limit:
            break
    return results


# ---------------------------------------------------------------------------
# Backend registry (name -> request + parser)
# ---------------------------------------------------------------------------
Backend = Dict[str, object]


def _make_backends() -> List[Backend]:
    return [
        {
            "name": "duckduckgo_html",
            "method": "POST",
            "url": "https://html.duckduckgo.com/html/",
            "payload": lambda q: {"data": {"q": q, "kl": "us-en"}},
            "parse": _parse_ddg_html,
            "failures": 0,
            "cooldown_until": 0.0,
        },
        {
            "name": "duckduckgo_lite",
            "method": "POST",
            "url": "https://lite.duckduckgo.com/lite/",
            "payload": lambda q: {"data": {"q": q}},
            "parse": _parse_ddg_lite,
            "failures": 0,
            "cooldown_until": 0.0,
        },
        {
            "name": "mojeek",
            "method": "GET",
            "url": "https://www.mojeek.com/search",
            "payload": lambda q: {"params": {"q": q}},
            "parse": _parse_mojeek,
            "failures": 0,
            "cooldown_until": 0.0,
        },
        {
            "name": "bing",
            "method": "GET",
            "url": "https://www.bing.com/search",
            "payload": lambda q: {"params": {"q": q, "setlang": "en"}},
            "parse": _parse_bing,
            "failures": 0,
            "cooldown_until": 0.0,
        },
    ]


# Thread-safe throttle shared across verifier instances so concurrent or
# cascading verifications never burst the search backend.
_throttle_lock = threading.Lock()
_last_search_ts = 0.0

# Logged once when all backends trip, to avoid spamming the log per job.
_all_down_logged = False


class ATSVerifier:
    """Cross-checks a job posting against the employer's corporate careers page."""

    def __init__(self, session=None) -> None:
        self._session = session or build_session()
        self._backends: List[Backend] = _make_backends()
        # Session generation counter. Each rotate increments it and swaps in a
        # brand-new session (fresh socket pool + fresh User-Agent) so a broken
        # connection can never poison subsequent verifications.
        self._session_gen = 0

    def close(self) -> None:
        """Close this verifier's HTTP session after its worker has finished."""
        self._session.close()

    def verify(self, job: JobPosting) -> Optional[bool]:
        """Return True if a corporate careers page mentioning the role is found.

        Returns False only when a corporate careers page is found but does NOT
        mention the role. Returns None when no corporate page can be located
        (insufficient evidence to call it a ghost job).

        The method is network-bound but enforced by ``VERIFY_TIME_BUDGET``, so
        even a badly-behaving remote host cannot stall the calling pipeline.
        """
        if not job.company or not job.title:
            return None

        deadline = time.monotonic() + VERIFY_TIME_BUDGET
        query = f"{job.company} careers {job.title}"
        results = self._search(query, deadline=deadline)
        if not results:
            return None

        careers_url = self._find_careers_result(results, job.company)
        if not careers_url:
            return None

        page_text = self._fetch_careers_text(careers_url, deadline=deadline)
        if not page_text:
            # Found a careers domain but could not read it: inconclusive.
            return None

        return self._mentions_role(page_text, job.title, job.company)

    # ------------------------------------------------------------------
    def _search(self, query: str, limit: int = 8, deadline: Optional[float] = None):
        """Search across healthy backends, with per-backend circuit breakers.

        Each backend gets one shot per query. A backend that fails is recorded
        and rotated; once it fails ``BACKEND_MAX_FAILURES`` times it enters
        cooldown and is skipped. If every backend is in cooldown the search
        returns immediately (no network I/O) so the pipeline keeps advancing.
        """
        global _all_down_logged

        open_backends = [
            b for b in self._backends if self._is_open(b, time.monotonic())
        ]
        if not open_backends:
            if not _all_down_logged:
                logger.warning(
                    "All ATS search backends unavailable (%.0fs cooldown); "
                    "skipping ATS cross-check.",
                    BACKEND_COOLDOWN,
                )
                _all_down_logged = True
            return []
        # At least one backend is open again — reset the "all down" flag so a
        # future all-down event is logged again instead of being swallowed.
        _all_down_logged = False

        self._throttle()
        for backend in open_backends:
            if deadline is not None and time.monotonic() >= deadline:
                break
            name = str(backend["name"])
            try:
                results = self._query_backend(backend, query, limit)
                if results:
                    backend["failures"] = 0
                    return results
                # Zero results usually means a soft-block / challenge page.
                self._record_failure(backend, "no results (possible soft-block)")
                self._rotate_session()
            except (
                requests.ConnectionError,
                requests.Timeout,
                requests.TooManyRedirects,
            ) as exc:
                logger.debug(
                    "ATS search via %s failed for '%s': %s", name, query, exc
                )
                self._record_failure(backend, exc)
                # The kept-alive socket is dead after a reset; swap to a fresh
                # session/UA so the next attempt starts clean.
                self._rotate_session()
            except requests.HTTPError as exc:
                logger.debug(
                    "ATS search via %s HTTP error for '%s': %s", name, query, exc
                )
                self._record_failure(backend, exc)
                self._rotate_session()

            if deadline is not None and time.monotonic() >= deadline:
                break

        return []

    # ------------------------------------------------------------------
    def _query_backend(self, backend: Backend, query: str, limit: int):
        """Execute a single search against one backend and parse the results."""
        method = str(backend["method"])
        url = str(backend["url"])
        payload = backend["payload"]  # type: ignore[attr-defined]
        kwargs = payload(query)  # type: ignore[operator]
        parse = backend["parse"]  # type: ignore[attr-defined]

        if method == "POST":
            resp = self._session.post(url, timeout=SEARCH_TIMEOUT, **kwargs)
        else:
            resp = self._session.get(url, timeout=SEARCH_TIMEOUT, **kwargs)

        if resp.status_code in RETRYABLE_STATUS:
            raise requests.HTTPError(f"HTTP {resp.status_code} from {url}")
        resp.raise_for_status()

        soup = parse_html(resp.text)
        return parse(soup, limit)  # type: ignore[operator]

    # ------------------------------------------------------------------
    def _is_open(self, backend: Backend, now: float) -> bool:
        return float(backend["cooldown_until"]) <= now

    def _record_failure(self, backend: Backend, reason) -> None:
        """Increment a backend's failure count; trip the breaker if needed."""
        name = str(backend["name"])
        backend["failures"] = int(backend["failures"]) + 1  # type: ignore[arg-type]
        if int(backend["failures"]) >= BACKEND_MAX_FAILURES:  # type: ignore[arg-type]
            backend["cooldown_until"] = time.monotonic() + BACKEND_COOLDOWN
            backend["failures"] = 0  # type: ignore[assignment]
            logger.warning(
                "ATS search backend '%s' cooled down for %.0fs after failures: %s",
                name,
                BACKEND_COOLDOWN,
                reason,
            )
        else:
            logger.debug("ATS search backend '%s' failure (%d): %s",
                         name, backend["failures"], reason)

    def _rotate_session(self) -> None:
        """Replace the session with a fresh one (new UA, clean socket pool)."""
        self._session_gen += 1
        old = self._session
        self._session = build_session()
        try:
            old.close()
        except Exception:  # pragma: no cover - defensive
            pass

    def _throttle(self) -> None:
        """Space out search requests to avoid anti-bot connection resets."""
        global _last_search_ts
        with _throttle_lock:
            elapsed = time.monotonic() - _last_search_ts
            if elapsed < MIN_SEARCH_INTERVAL:
                time.sleep(MIN_SEARCH_INTERVAL - elapsed)
            _last_search_ts = time.monotonic()

    @staticmethod
    def _find_careers_result(results, company: str) -> Optional[str]:
        """Pick the first result that looks like the company's own careers page.

        Job-board / aggregator URLs are excluded first: their paths often
        contain "jobs" or "apply" (e.g. ``in.indeed.com/jobs``,
        ``naukri.com/...-jobs``) which would otherwise trigger a careers-page
        match and produce a false ``ats_verified=False`` verdict.
        """
        company_token = re.sub(r"[^a-z0-9]", "", company.lower())[:8]
        for text, href in results:
            combined = (href + " " + text).lower()
            if any(host in combined for host in JOB_BOARD_HOST_BLOCKLIST):
                continue
            if any(hint in combined for hint in CAREERS_HOST_HINTS):
                # Prefer results whose host also contains the company token.
                if company_token and company_token in combined:
                    return href
        # Fall back to any careers-looking result (job boards still excluded).
        for text, href in results:
            combined = (href + " " + text).lower()
            if any(host in combined for host in JOB_BOARD_HOST_BLOCKLIST):
                continue
            if any(hint in combined for hint in CAREERS_HOST_HINTS):
                return href
        return None

    def _fetch_careers_text(self, url: str, deadline: Optional[float] = None) -> str:
        read_timeout = READ_TIMEOUT
        if deadline is not None:
            read_timeout = max(5.0, min(read_timeout, deadline - time.monotonic()))
        try:
            html = fetch_html(
                url,
                self._session,
                timeout=(CONNECT_TIMEOUT, read_timeout),
            )
            soup = parse_html(html)
            return clean_text(safe_text(soup.body)) if soup.body else clean_text(
                safe_text(soup)
            )
        except Exception as exc:
            logger.debug("ATS careers fetch failed for %s: %s", url, exc)
            return ""

    @staticmethod
    def _mentions_role(text: str, title: str, company: str) -> bool:
        if not text:
            return False
        lowered = text.lower()
        # Tokenise the job title and require most distinctive tokens present.
        tokens = [
            t
            for t in re.split(r"[^a-z0-9+#.]+", title.lower())
            if len(t) > 2 and t not in {"the", "and", "for", "with", "senior", "junior"}
        ]
        if not tokens:
            return company.lower() in lowered
        matches = sum(1 for t in tokens if t in lowered)
        return matches >= max(1, len(tokens) // 2)