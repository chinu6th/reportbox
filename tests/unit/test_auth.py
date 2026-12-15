"""Sign-in and roles: who may do what, separation of duties in the workflow, and the gated studio and PROD app."""
import pytest
from streamlit.testing.v1 import AppTest

from src.auth import Principal, Role, check_not_own_request, load_access, require, resolve_role
from src.config import ROOT
from src.observability import ReportBoxError
from src.ui import support
from tests.unit.test_workflow import env  # noqa: F401  (fixture)

APP = str(ROOT / "src" / "ui" / "app.py")
PROD = str(ROOT / "src" / "ui" / "prod_app.py")
USERS = """
users:
  ada@acme.test: admin
  bob@acme.test: approver
  cara@acme.test: approver
  vic@acme.test: viewer
domains:
  acme.test: requester
"""


@pytest.fixture
def signed_in(tmp_path, monkeypatch):
    """Sign-in on, with a users file; returns a function that logs a user into an AppTest."""
    users = tmp_path / "users.yaml"
    users.write_text(USERS, encoding="utf-8")
    monkeypatch.setenv("RB__SETTINGS__AUTH__ENABLED", "true")
    monkeypatch.setenv("RB__SETTINGS__AUTH__USERS_FILE", str(users))

    def login(at, email, name=None):
        at.user = {"is_logged_in": True, "email": email, "name": name or email.split("@")[0].capitalize()}
        return at

    return login


# --------------------------------------------------------------------------- roles
def test_roles_come_from_email_then_domain_then_the_default(tmp_path):
    path = tmp_path / "users.yaml"
    path.write_text(USERS, encoding="utf-8")
    access = load_access(path)
    assert resolve_role("Ada@ACME.test", access) is Role.ADMIN            # case does not matter
    assert resolve_role("dan@acme.test", access) is Role.REQUESTER        # domain
    assert resolve_role("eve@other.test", access) is None                 # not listed, no default
    assert resolve_role("eve@other.test", access, "viewer") is Role.VIEWER
    assert load_access(tmp_path / "missing.yaml") == {"users": {}, "domains": {}}
    path.write_text("users:\n  x@y.z: superuser\n", encoding="utf-8")
    with pytest.raises(ReportBoxError, match="unknown role"):
        load_access(path)


def test_each_role_includes_the_ones_below_it():
    requester = Principal("r@x", "R", Role.REQUESTER)
    assert requester.can("request") and requester.can("run_catalog")
    assert not requester.can("approve") and not requester.can("administer")
    with pytest.raises(ReportBoxError) as error:
        require(requester, "approve")
    assert error.value.code == "RB-AUTH-002"
    assert Principal("a@x", "A", Role.ADMIN).can("approve")
    with pytest.raises(ReportBoxError) as error:
        check_not_own_request("Bob@acme.test", "bob@acme.test")
    assert error.value.code == "RB-AUTH-003"


# --------------------------------------------------------------------------- workflow
def test_the_workflow_refuses_an_approval_by_the_person_who_asked(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RB__SETTINGS__AUTH__ENABLED", "true")
    workflow, model, adapter = env()
    status = workflow.start("Top 10 customers by AUM", requested_by="dan@acme.test")
    assert status.stage == "awaiting_sql_approval" and status.state["requested_by"] == "dan@acme.test"
    assert [s.request_id for s in workflow.open_requests()] == [status.request_id]

    with pytest.raises(ReportBoxError) as error:
        workflow.resume(status.request_id, {"decision": "approve", "actor": "dan@acme.test"})
    assert error.value.code == "RB-AUTH-003"
    assert workflow.status(status.request_id).stage == "awaiting_sql_approval"   # nothing ran

    status = workflow.resume(status.request_id, {"decision": "approve", "actor": "bob@acme.test"})
    assert status.stage == "awaiting_report_approval"
    with pytest.raises(ReportBoxError):
        workflow.resume(status.request_id, {"decision": "approve", "actor": "dan@acme.test"})
    assert workflow.resume(status.request_id, {"decision": "approve", "actor": "cara@acme.test"}).stage == "delivered"
    assert workflow.open_requests() == []


def test_with_sign_in_off_one_person_may_still_do_everything(env):  # noqa: F811
    workflow, model, adapter = env()
    status = workflow.start("Top 10 customers by AUM", requested_by="alice")
    assert workflow.resume(status.request_id, {"decision": "approve", "actor": "alice"}).stage == "awaiting_report_approval"


# --------------------------------------------------------------------------- studio and PROD app
@pytest.fixture
def studio(env, signed_in):  # noqa: F811
    workflow, model, adapter = env()
    support.WORKFLOW_FACTORY = lambda: workflow
    support.get_workflow.clear()
    yield workflow, signed_in
    support.WORKFLOW_FACTORY = lambda: support.ReportWorkflow(config=support.get_config())
    support.get_workflow.clear()


def page_titles(at):
    return [t.value for t in at.title]


def test_signed_out_users_see_only_the_sign_in_screen(signed_in):
    at = AppTest.from_file(APP, default_timeout=60)
    at.user = {"is_logged_in": False}
    at.run()
    assert not at.exception, at.exception
    assert page_titles(at) == ["Sign in to ReportBox"]
    assert at.error and "no identity provider is configured" in at.error[0].value   # no [auth] secrets in tests

    signed_in(at, "eve@other.test").run()
    assert at.error and "no access" in at.error[0].value


def test_a_requester_asks_and_an_approver_from_another_session_approves(studio):
    workflow, login = studio
    dan = login(AppTest.from_file(APP, default_timeout=90), "dan@acme.test").run()
    assert not dan.exception, dan.exception
    assert not any(t.label == "Your name (recorded on approvals)" for t in dan.text_input)  # identity is the login
    dan.text_area(key="req_text").set_value("Top 10 customers by AUM")
    next(b for b in dan.button if b.label == "Start").click().run()
    request_id = dan.session_state.request_id
    assert workflow.status(request_id).state["requested_by"] == "dan@acme.test"
    assert any("approver reviews this step" in i.value for i in dan.info)
    assert not any(b.label == "Approve" for b in dan.button)

    bob = login(AppTest.from_file(APP, default_timeout=90), "bob@acme.test").run()
    assert any("Waiting for review" in m.value for m in bob.markdown)
    bob.button(key=f"open_{request_id}").click().run()
    next(b for b in bob.button if b.label == "Approve").click().run()
    assert not bob.exception, bob.exception
    assert workflow.status(request_id).stage == "awaiting_report_approval"
    approvals = workflow.status(request_id).state["approvals"]
    assert approvals[-1]["actor"] == "bob@acme.test"


def test_pages_follow_the_role(studio):
    workflow, login = studio
    dan = login(AppTest.from_file(APP, default_timeout=60), "dan@acme.test").run()
    with pytest.raises(ValueError, match="Could not find a navigation page"):   # Admin is not even registered
        dan.switch_page("app_pages/admin.py")
    dan.switch_page("app_pages/case_log.py").run()
    assert not dan.exception, dan.exception
    vic = login(AppTest.from_file(APP, default_timeout=60), "vic@acme.test").run()
    assert any("reports app" in i.value for i in vic.info)
    ada = login(AppTest.from_file(APP, default_timeout=60), "ada@acme.test").run()
    ada.switch_page("app_pages/admin.py").run()
    assert not ada.exception, ada.exception and not ada.warning


def test_the_prod_app_needs_a_sign_in_too(signed_in):
    at = AppTest.from_file(PROD, default_timeout=30)
    at.user = {"is_logged_in": False}
    at.run()
    assert not at.exception, at.exception
    assert page_titles(at) == ["Sign in to ReportBox"]
    signed_in(at, "vic@acme.test").run()
    assert not at.exception, at.exception
    assert "ReportBox reports" in page_titles(at)
