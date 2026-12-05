"""PROD catalog app (Streamlit AppTest, headless). The full run against the database is in
tests/integration/test_prod_runtime.py."""
from streamlit.testing.v1 import AppTest

from src.config import ROOT


def test_app_starts_with_an_empty_catalog():
    at = AppTest.from_file(str(ROOT / "src" / "ui" / "prod_app.py"), default_timeout=30).run()
    assert not at.exception
    assert at.title[0].value == "ReportBox reports"
    assert at.info and "No reports have been frozen" in at.info[0].value
