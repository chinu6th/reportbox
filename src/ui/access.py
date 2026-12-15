"""Sign-in gate and the signed-in user, shared by the studio and the PROD app.

Settings ``auth.enabled: false``: no sign-in; everyone is an admin under the name typed in the sidebar.
``auth.enabled: true``: users sign in with OIDC through Streamlit (``st.login``); the provider is configured in
``.streamlit/secrets.toml`` under ``[auth]`` (one provider, or named ones such as ``[auth.google]``), and the role
comes from the users file (src/auth.py). No workflow or LLM code is imported, so the PROD app can use it.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping

import streamlit as st

from src.auth import Principal, Role, load_access, resolve_role
from src.config import resolve_path
from src.ui.brand import brand_logo

ROLE_COLORS = {Role.VIEWER: "gray", Role.REQUESTER: "blue", Role.APPROVER: "violet", Role.ADMIN: "orange"}


def stop_with_page(render: Callable[[], None], title: str, url_path: str) -> None:
    """Show one screen instead of the app and stop. It is run as a hidden navigation page: an entry script that
    uses st.navigation elsewhere shows nothing in the browser if a run stops without calling it."""
    st.navigation([st.Page(render, title=title, url_path=url_path)], position="hidden").run()
    st.stop()


def _providers() -> list[str] | None:
    """Named providers from secrets [auth.<name>]; [] for a single unnamed provider; None when not configured."""
    try:
        auth = st.secrets["auth"]
    except Exception:  # noqa: BLE001 - no secrets file, or no [auth] section
        return None
    data = auth.to_dict() if hasattr(auth, "to_dict") else dict(auth)
    return [name for name, value in data.items() if isinstance(value, Mapping)]


def _signed_in() -> bool:
    try:
        return bool(st.user.is_logged_in)
    except (AttributeError, KeyError):  # no [auth] configured: nobody can be signed in
        return False


def render_sign_in() -> None:
    brand_logo()
    with st.container(horizontal_alignment="center"):
        st.space("large")
        st.title("Sign in to ReportBox", anchor=False, text_alignment="center")
        st.caption("From a business question to a verified report.", text_alignment="center")
        providers = _providers()
        if providers is None:
            st.error("Sign-in is turned on (settings auth.enabled) but no identity provider is configured. "
                     "Add an [auth] section to .streamlit/secrets.toml.", title="Sign-in is not configured",
                     icon=":material/key_off:")
            return
        for name in providers or [""]:
            label = f"Continue with {name.capitalize()}" if name else "Sign in"
            if st.button(label, type="primary", icon=":material/login:", key=f"login_{name or 'default'}",
                         width=320):
                st.login(name) if name else st.login()


def render_no_access(email: str) -> None:
    brand_logo()
    st.error(f"{email or 'This account'} has no access to ReportBox. Ask your administrator to add you.",
             title="No access (RB-AUTH-001)", icon=":material/block:")
    st.button("Sign out", icon=":material/logout:", on_click=st.logout, key="logout_no_access")


def current_principal(settings) -> Principal:
    """The signed-in user, or stops the page with the sign-in screen. Without sign-in: an admin under the typed name.
    ``settings``: config.settings, or load_settings() before any application is set up."""
    auth = settings.auth
    if not auth.enabled:
        name = (st.session_state.get("reviewer") or "").strip() or "studio-user"
        principal = Principal(id=name, name=name, role=Role.ADMIN)
    else:
        if not _signed_in():
            stop_with_page(render_sign_in, "Sign in", "signin")
        email = str(st.user.get("email") or "").strip().lower()
        role = resolve_role(email, load_access(resolve_path(auth.users_file)), auth.default_role)
        if role is None:
            stop_with_page(lambda: render_no_access(email), "No access", "no-access")
        principal = Principal(id=email, name=str(st.user.get("name") or email), role=role, signed_in=True)
    st.session_state.principal = principal
    return principal


def require_page(principal: Principal, action: str, what: str) -> None:
    """Stop a page the user's role may not open."""
    if not principal.can(action):
        st.warning(f"Your role ({principal.role.label.lower()}) cannot open {what}. Ask an administrator if you need it.",
                   title="Not available for your role", icon=":material/lock:")
        st.stop()


def render_account(principal: Principal) -> None:
    """Sidebar card: who is signed in, their role, and sign out."""
    if not principal.signed_in:
        return
    with st.container(border=True):
        st.markdown(f"**{principal.name}**")
        st.caption(principal.id)
        with st.container(horizontal=True, vertical_alignment="center"):
            st.badge(principal.role.label, icon=":material/badge:", color=ROLE_COLORS[principal.role])
            st.button("Sign out", icon=":material/logout:", on_click=st.logout, key="logout", type="tertiary")
