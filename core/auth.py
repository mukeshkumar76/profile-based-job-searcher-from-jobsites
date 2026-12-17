"""User identity for the Streamlit app.

Hosted mode: when ``.streamlit/secrets.toml`` contains an ``[auth]`` section,
users sign in with Streamlit's built-in OIDC login (Google, Microsoft, Auth0,
Okta, ...) and are billed with credits.

Local mode: without ``[auth]``, the app runs as a single local user with
unlimited usage, which is convenient for development and personal use.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import streamlit as st

from config import ADMIN_EMAILS

LOCAL_EMAIL = "local@localhost"


@dataclass
class CurrentUser:
    email: str
    name: str
    hosted: bool
    is_admin: bool

    @property
    def billed(self) -> bool:
        """Whether actions cost credits for this user."""
        return self.hosted and not self.is_admin


def auth_configured() -> bool:
    try:
        return "auth" in st.secrets
    except Exception:  # noqa: BLE001 - no secrets file at all
        return False


def current_user() -> Optional[CurrentUser]:
    """Return the signed-in user, or ``None`` when sign-in is required."""
    if not auth_configured():
        return CurrentUser(LOCAL_EMAIL, "Local user", hosted=False, is_admin=True)
    if not st.user.get("is_logged_in", False):
        return None
    email = str(st.user.get("email") or "").strip().lower()
    # Credits are tied to the email, so an unverified address must not count.
    if not email or st.user.get("email_verified") is False:
        return None
    name = str(st.user.get("name") or email.split("@")[0])
    return CurrentUser(email, name, hosted=True, is_admin=email in ADMIN_EMAILS)
