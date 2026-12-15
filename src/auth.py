"""Who may do what: roles, permissions and separation of duties.

Roles are ordered; each role may do everything the roles below it may do:

    viewer     run approved catalog reports (PROD app)
    requester  ask for new reports in the studio, see their own requests and the case log
    approver   approve or reject SQL and reports of other people, save reports to the catalog
    admin      Admin and Setup pages: configuration, applications, deletion

With settings ``auth.enabled: false`` (local development) there is no sign-in: everyone is an admin acting
under the name they type, as before. With it on, users sign in through OIDC (the UI uses Streamlit's
st.login) and get their role from the users file (``auth.users_file``)::

    users:                        # exact email -> role
      alice@example.com: admin
    domains:                      # anyone signed in from this domain -> role
      example.com: requester

An email entry wins over its domain; anyone else gets ``auth.default_role`` ("" means no access).
No Streamlit and no LLM code here: the workflow and the PROD runtime use it too.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Any

import yaml

from .observability.errors import AUTH_FORBIDDEN, AUTH_OWN_REQUEST, CFG_INVALID, ReportBoxError


class Role(IntEnum):
    VIEWER = 1
    REQUESTER = 2
    APPROVER = 3
    ADMIN = 4

    @property
    def label(self) -> str:
        return self.name.capitalize()


# The lowest role allowed to do each action.
PERMISSIONS: dict[str, Role] = {
    "run_catalog": Role.VIEWER,
    "request": Role.REQUESTER,
    "view_case_log": Role.REQUESTER,
    "approve": Role.APPROVER,
    "save_to_catalog": Role.APPROVER,
    "review_others": Role.APPROVER,
    "administer": Role.ADMIN,
}


@dataclass(frozen=True)
class Principal:
    """The person using the app. ``id`` is what approvals and the audit trail record (the email when signed in)."""
    id: str
    name: str
    role: Role
    signed_in: bool = False

    def can(self, action: str) -> bool:
        return self.role >= PERMISSIONS[action]


def parse_role(value: Any) -> Role | None:
    text = str(value or "").strip().upper()
    return Role[text] if text in Role.__members__ else None


def load_access(path: Path) -> dict[str, dict[str, Role]]:
    """Read the users file. A missing file means nobody is listed (default_role still applies)."""
    if not path.is_file():
        return {"users": {}, "domains": {}}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as error:
        raise ReportBoxError(CFG_INVALID, f"Users file {path.name} is not valid YAML: {error}") from error
    access: dict[str, dict[str, Role]] = {"users": {}, "domains": {}}
    for section in access:
        for key, value in (raw.get(section) or {}).items():
            role = parse_role(value)
            if role is None:
                raise ReportBoxError(CFG_INVALID, f"Users file {path.name}: '{key}' has unknown role '{value}' "
                                                  f"(use one of {', '.join(r.name.lower() for r in Role)})")
            access[section][str(key).strip().lower().lstrip("@")] = role
    return access


def resolve_role(email: str, access: dict[str, dict[str, Role]], default_role: str = "") -> Role | None:
    email = (email or "").strip().lower()
    if not email:
        return None
    if email in access["users"]:
        return access["users"][email]
    domain = email.rsplit("@", 1)[-1] if "@" in email else ""
    if domain and domain in access["domains"]:
        return access["domains"][domain]
    return parse_role(default_role)


def require(principal: Principal, action: str) -> None:
    if not principal.can(action):
        raise ReportBoxError(AUTH_FORBIDDEN, f"{principal.role.label} cannot {action.replace('_', ' ')}; "
                                             f"it needs the {PERMISSIONS[action].label.lower()} role",
                             actor=principal.id, action=action)


def check_not_own_request(actor: str, requested_by: str | None) -> None:
    """Separation of duties: the person who started a request may not approve it."""
    if requested_by and actor.strip().lower() == requested_by.strip().lower():
        raise ReportBoxError(AUTH_OWN_REQUEST, "You started this request, so another approver must review it",
                             actor=actor)
