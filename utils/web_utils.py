"""Shared web-access helpers: HTTP sessions, Selenium stealth driver, date parsing."""

from __future__ import annotations

import logging
import random
import re
import time
from datetime import datetime, timedelta
from typing import Optional

import requests
from bs4 import BeautifulSoup

from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

from config import (
    DEFAULT_HEADERS,
    SELENIUM_IMPLICIT_WAIT,
    SELENIUM_PAGE_LOAD_TIMEOUT,
    SELENIUM_SCRIPT_TIMEOUT,
    USER_AGENTS,
)

logger = logging.getLogger(__name__)

# Regex patterns for relative date strings used across job boards.
_RELATIVE_DAY_PATTERNS = [
    (re.compile(r"just\s*(now|posted|published)", re.I), 0),
    (re.compile(r"today", re.I), 0),
    (re.compile(r"(\d+)\+?\s*(?:day)s?\s*ago", re.I), None),  # numeric captured
    (re.compile(r"(\d+)\s*(?:hr|hour)s?\s*ago", re.I), None),
    (re.compile(r"(\d+)\s*(?:min|minute)s?\s*ago", re.I), None),
    (re.compile(r"(\d+)\s*(?:week|wk)s?\s*ago", re.I), None),
    (re.compile(r"(\d+)\s*(?:month|mo)s?\s*ago", re.I), None),
]

# Number of retries for transient network errors / rate limiting.
MAX_RETRIES = 3
# Backoff base (seconds) between retries.
RETRY_BACKOFF = 2.0
# Status codes that warrant a retry (transient / rate-limit).
RETRYABLE_STATUS = {429, 500, 502, 503, 504}

ACCESS_CHALLENGE_MARKERS = (
    "captcha",
    "access denied",
    "forbidden",
    "cloudflare",
    "robot check",
    "verify you are human",
    "unusual traffic",
    "security check",
    "challenge-platform",
    "please enable cookies",
)


def detect_login_wall(html: str = "", url: str = "") -> Optional[str]:
    """Detect a real login form or login/auth URL, not ordinary login navigation."""
    url_lower = (url or "").lower()
    if any(token in url_lower for token in ("nlogin", "/login", "/auth", "signin", "sign-in")):
        return "Login required: complete sign-in in the browser"
    if not html:
        return None
    soup = BeautifulSoup(html, "lxml")
    for form in soup.select("form"):
        if form.select("input[type='password']"):
            return "Login required: complete sign-in in the browser"
    return None


def detect_access_challenge(html: str = "", status_code: Optional[int] = None) -> Optional[str]:
    """Return a clear access problem for an HTTP or browser response."""
    if status_code == 403:
        return "HTTP 403: access denied by the job site"
    if status_code == 429:
        return "HTTP 429: rate limited by the job site"

    if not html:
        return None
    soup = BeautifulSoup(html, "lxml")
    visible_text = (soup.get_text(" ", strip=True) or "").lower()
    for marker in ACCESS_CHALLENGE_MARKERS:
        if marker in visible_text:
            return f"Access challenge detected: {marker}"
    return None


def random_user_agent() -> str:
    return random.choice(USER_AGENTS)


def build_session(extra_headers: Optional[dict] = None) -> requests.Session:
    """Build a ``requests`` session with sensible, browser-like defaults."""
    session = requests.Session()
    headers = dict(DEFAULT_HEADERS)
    headers["User-Agent"] = random_user_agent()
    if extra_headers:
        headers.update(extra_headers)
    session.headers.update(headers)
    # Retry adapter for transient network errors.
    try:
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry

        retry = Retry(
            total=MAX_RETRIES,
            connect=MAX_RETRIES,
            read=MAX_RETRIES,
            backoff_factor=RETRY_BACKOFF,
            status_forcelist=list(RETRYABLE_STATUS),
            allowed_methods=frozenset(["GET", "HEAD", "OPTIONS"]),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
    except Exception:  # pragma: no cover - urllib3 may be unavailable
        logger.debug("Could not configure retry adapter.")
    return session


def fetch_html(
    url: str,
    session: Optional[requests.Session] = None,
    timeout: int = 20,
    headers: Optional[dict] = None,
) -> str:
    """GET a URL and return its text, raising on non-2xx after retries."""
    own_session = session is None
    sess = session or build_session()
    try:
        last_exc: Optional[Exception] = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = sess.get(url, timeout=timeout, headers=headers)
                if response.status_code in RETRYABLE_STATUS and attempt < MAX_RETRIES:
                    time.sleep(RETRY_BACKOFF * (attempt + 1))
                    continue
                challenge = detect_access_challenge(response.text, response.status_code)
                if challenge:
                    raise RuntimeError(challenge)
                response.raise_for_status()
                return response.text
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_exc = exc
                if attempt < MAX_RETRIES:
                    time.sleep(RETRY_BACKOFF * (attempt + 1))
                    continue
                raise
        if last_exc:
            raise last_exc
        raise RuntimeError("fetch_html failed after retries")
    finally:
        if own_session:
            sess.close()


def parse_html(html: str) -> BeautifulSoup:
    if html is None:
        html = ""
    return BeautifulSoup(html, "lxml")


def create_selenium_driver(headless: bool = True):
    """Create a hardened, stealthy Chrome Selenium driver.

    Returns ``None`` if Selenium / chromedriver are unavailable so callers can
    fall back to a requests-based path instead of crashing.
    """
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
    except ImportError:
        logger.warning("Selenium is not installed; falling back to requests-only.")
        return None

    options = Options()
    # Explicitly locate Chrome so Selenium Manager can find it even when it is
    # not on PATH (common on Windows where Chrome lives in Program Files).
    import os
    for chrome_path in (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ):
        if os.path.exists(chrome_path):
            options.binary_location = chrome_path
            break
    if headless:
        options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--window-size=1920,1080")
    options.add_argument(f"--user-agent={random_user_agent()}")
    # Anti-detection flags
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--disable-extensions")
    options.add_argument("--disable-notifications")
    options.add_argument("--disable-popup-blocking")
    options.add_argument("--ignore-certificate-errors")
    options.add_argument("--lang=en-US,en")
    options.add_argument("--incognito")
    options.add_argument("--disable-features=IsolateOrigins,site-per-process")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    # Enable performance logging so scrapers can intercept XHR responses
    # (e.g. Hirist's gladiator.hirist.tech API).
    options.set_capability(
        "goog:loggingPrefs", {"performance": "ALL", "browser": "ALL"}
    )
    # Reduce bot detection via a realistic profile.
    prefs = {
        "credentials_enable_service": False,
        "profile.password_manager_enabled": False,
        "profile.default_content_setting_values.notifications": 2,
    }
    options.add_experimental_option("prefs", prefs)

    try:
        service = Service()  # rely on chromedriver in PATH / Selenium Manager
        driver = webdriver.Chrome(service=service, options=options)
    except Exception as exc:  # pragma: no cover - environment dependent
        logger.warning("Could not start Selenium Chrome: %s", exc)
        return None

    driver.set_page_load_timeout(SELENIUM_PAGE_LOAD_TIMEOUT)
    driver.set_script_timeout(SELENIUM_SCRIPT_TIMEOUT)
    driver.implicitly_wait(SELENIUM_IMPLICIT_WAIT)

    # Patch navigator.webdriver to reduce bot detection.
    try:
        driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument",
            {
                "source": (
                    "Object.defineProperty(navigator, 'webdriver', "
                    "{get: () => undefined});"
                )
            },
        )
    except Exception:  # pragma: no cover
        pass

    # Set Chrome client-hint headers so headless Chrome sends the same
    # Sec-Ch-Ua / Sec-Fetch-* headers as a real browser. Their absence is a
    # strong bot signal that triggers 403s on bot-protected job boards.
    try:
        driver.execute_cdp_cmd(
            "Network.setExtraHTTPHeaders",
            {
                "headers": {
                    "Sec-Ch-Ua": '"Chromium";v="130", "Google Chrome";v="130", "Not?A_Brand";v="99"',
                    "Sec-Ch-Ua-Mobile": "?0",
                    "Sec-Ch-Ua-Platform": '"Windows"',
                    "Sec-Fetch-Dest": "document",
                    "Sec-Fetch-Mode": "navigate",
                    "Sec-Fetch-Site": "none",
                    "Sec-Fetch-User": "?1",
                }
            },
        )
    except Exception:  # pragma: no cover
        pass
    return driver


def parse_relative_date(text: str) -> Optional[datetime]:
    """Parse a human relative date string (e.g. '3 days ago') into a datetime."""
    if not text:
        return None
    text = text.strip()
    now = datetime.utcnow()

    for pattern, fixed_value in _RELATIVE_DAY_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        if fixed_value is not None:
            return now - timedelta(days=fixed_value)
        # numeric group
        try:
            number = int(match.group(1))
        except (ValueError, IndexError):
            continue
        if "hr" in pattern.pattern or "hour" in pattern.pattern:
            return now - timedelta(hours=number)
        if "min" in pattern.pattern:
            return now - timedelta(minutes=number)
        if "week" in pattern.pattern or "wk" in pattern.pattern:
            return now - timedelta(weeks=number)
        if "month" in pattern.pattern or "mo" in pattern.pattern:
            return now - timedelta(days=number * 30)
        return now - timedelta(days=number)

    # Try absolute date formats as a fallback.
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%B %d, %Y", "%d %B %Y"):
        try:
            return datetime.strptime(text.strip(), fmt)
        except ValueError:
            continue
    return None


def days_since(text: str) -> Optional[int]:
    """Return the number of days since the given relative/absolute date string."""
    parsed = parse_relative_date(text)
    if not parsed:
        return None
    delta = (datetime.utcnow() - parsed).days
    return max(delta, 0)


def safe_text(node) -> str:
    """Safely extract stripped text from a BeautifulSoup node."""
    if node is None:
        return ""
    return node.get_text(separator=" ", strip=True)


def clean_text(text: str) -> str:
    """Collapse whitespace in scraped text."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def login_to_site(
    driver,
    login_url: str,
    email_selector: str,
    password_selector: str,
    submit_selector: str,
    email: str,
    password: str,
    wait_for_url_contains: str = "",
    timeout: int = 30,
):
    if not email or not password:
        raise RuntimeError("Missing site credentials.")

    driver.get(login_url)
    challenge = detect_access_challenge(driver.page_source or "")
    if challenge:
        raise RuntimeError(challenge)
    WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, email_selector))
    )

    driver.find_element(By.CSS_SELECTOR, email_selector).clear()
    driver.find_element(By.CSS_SELECTOR, email_selector).send_keys(email)

    driver.find_element(By.CSS_SELECTOR, password_selector).clear()
    driver.find_element(By.CSS_SELECTOR, password_selector).send_keys(password)

    driver.find_element(By.CSS_SELECTOR, submit_selector).click()

    if wait_for_url_contains:
        WebDriverWait(driver, timeout).until(
            lambda d: wait_for_url_contains in d.current_url.lower()
        )

    return driver