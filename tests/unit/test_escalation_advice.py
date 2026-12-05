"""An escalated request explains, in business words, why it stopped and what to change for the next attempt."""
import pytest

from src.workflow.advice import diagnose, load_advice

DATE_HINT = load_advice()["date_hint"].format(snapshot="snapshot date")

GLOSSARY = """
version: g1
terms:
  - term: AUM
    maps_to: public.fact_portfolio.aum_value
  - term: email
    maps_to: public.dim_customer.email
  - term: NNA
    maps_to: public.fact_portfolio.nna_value
"""
NO_CANDIDATE = "No SQL candidate passed validation, even after repair."
BALANCE = ("RB-SQL-009: SUM of balance public.fact_portfolio.aum_value across several snapshot dates; restrict to one "
           "date or group by the snapshot date before aggregating further")


@pytest.fixture
def glossary(tmp_path):
    path = tmp_path / "glossary.yaml"
    path.write_text(GLOSSARY, encoding="utf-8")
    return str(path)


def requirement(**fields):
    base = {"measures": ["AUM"], "dimensions": ["customer"], "filters": [], "time_scope": None, "limit": 10}
    return {**base, **fields}


def candidates(*reasons):
    return [{"candidate_id": f"m1-d{i}", "pruned": True, "prune_reason": r} for i, r in enumerate(reasons)]


def test_a_balance_summed_over_time_asks_for_a_date_in_business_words(glossary):
    # seen live: "ranked list of customers by AUM" with no date; every candidate summed AUM over 24 month-ends
    d = diagnose({"escalation": NO_CANDIDATE, "requirement": requirement(),
                  "candidates": candidates(BALANCE, f"{BALANCE}; {BALANCE}", BALANCE)}, glossary_file=glossary)
    first = d["problems"][0]
    assert first["kind"] == "balance_over_time" and first["who"] == "you" and first["attempts"] == 3
    assert "AUM is a balance" in first["problem"] and "has no date" in first["problem"]
    assert "aum_value" not in first["problem"] and "as of" in first["fix"]
    assert d["headline"].startswith("3 candidate queries were written and checked")
    assert d["suggestion"] == f"AUM by customer as of {DATE_HINT}, top 10."
    assert d["understood"]["Period"] == "not given"
    assert "RB-SQL-009" in d["feedback"] and d["retry_helps"]


def test_with_a_period_the_balance_advice_names_it(glossary):
    d = diagnose({"escalation": NO_CANDIDATE, "requirement": requirement(time_scope={"description": "2024"}),
                  "candidates": candidates(BALANCE)}, glossary_file=glossary)
    assert 'For "2024", AUM would be added up' in d["problems"][0]["problem"]
    assert d["suggestion"].endswith("for 2024, top 10.")


def test_a_blocked_field_goes_to_the_data_owner_and_leaves_the_suggestion(glossary):
    blocked = "RB-SQL-008: column public.dim_customer.email is blocked by policy pb-policy-3"
    d = diagnose({"escalation": NO_CANDIDATE, "candidates": candidates(blocked),
                  "requirement": requirement(dimensions=["customer", "email"])}, glossary_file=glossary)
    problem = d["problems"][0]
    assert problem["kind"] == "blocked_field" and problem["who"] == "data owner" and "email" in problem["problem"]
    assert "email" not in d["suggestion"] and "customer" in d["suggestion"]


def test_unknown_columns_and_a_wide_request_suggest_smaller_reports(glossary):
    d = diagnose({"escalation": NO_CANDIDATE, "glossary": None,
                  "requirement": requirement(measures=["AUM", "NNA", "revenue", "margin", "clients"]),
                  "candidates": candidates("RB-SQL-007: Unknown column: nna_value",
                                           "RB-SQL-007: Column 'region' could not be resolved for table: 'r'.")},
                 glossary_file=glossary)
    kinds = [p["kind"] for p in d["problems"]]
    assert kinds == ["unknown_field", "too_broad"]
    assert "NNA and region" in d["problems"][0]["problem"]
    assert d["suggestion"].startswith("AUM, NNA, revenue by customer")


@pytest.mark.parametrize("reason,kind,who", [
    ("Best SQL candidate scored 0.31, below the minimum 0.55; the request may need clarification.", "low_score", "you"),
    ("No mapping of the request to the available schema passed the checks.", "mapping", "you"),
    ("No approved definition exists for: churn. A formula will not be invented.", "undefined", "data owner"),
    ("Cannot ground this request in the knowledge base: weak evidence for 'x'", "grounding", "data owner"),
    ("The SQL was rejected 2 times. Please rephrase or clarify the request.", "rejected", "you"),
])
def test_other_escalations_get_advice_too(reason, kind, who):
    d = diagnose({"escalation": reason, "requirement": requirement(time_scope={"description": "2024-12-31"})})
    assert [(p["kind"], p["who"]) for p in d["problems"]] == [(kind, who)]
    assert d["retry_helps"] and d["suggestion"]


def test_a_service_outage_says_rewording_will_not_help():
    d = diagnose({"escalation": "SQL generation failed: [RB-LLM-005] SQL search stopped before drafting",
                  "error_code": "RB-LLM-005", "requirement": requirement(), "candidates": candidates(BALANCE)})
    assert [p["kind"] for p in d["problems"]] == ["service"]
    assert not d["retry_helps"] and d["suggestion"] == "" and d["feedback"] == ""


def test_unrecognised_sql_errors_still_give_a_checklist():
    d = diagnose({"escalation": NO_CANDIDATE, "requirement": requirement(time_scope={"description": "Q1 2024"}),
                  "candidates": candidates("something odd")})
    assert d["problems"][0]["kind"] == "unclear" and "period as dates" in d["problems"][0]["fix"]


def test_a_verification_failure_names_the_checks_and_who_acts():
    # seen live: an RM scorecard whose SQL was fine; the report writer drew a stacked bar with nothing to stack
    reason = ("The report still fails verification after 2 fix attempt(s): chart_shape [chart 2]: stacked_bar needs a "
              "series column or several y columns; claimed_values: claimed value(s) not found in the data: 0.0 (insight 3)")
    problem = diagnose({"escalation": reason, "requirement": requirement()})["problems"][0]
    assert problem["who"] == "system" and problem["fields"] == ["chart_shape", "claimed_values"]
    assert "a chart type did not fit the data and a number in an insight" in problem["problem"]
    assert "Your request is probably fine" in problem["fix"]
    truncated = "The report still fails verification after 2 fix attempt(s): dataset_complete: result was truncated"
    problem = diagnose({"escalation": truncated, "requirement": requirement()})["problems"][0]
    assert problem["who"] == "you" and "top-N" in problem["fix"]


def test_every_message_lives_in_the_advice_file_and_fills_in():
    advice = load_advice()
    for kind, text in advice["problems"].items():
        assert {"who", "problem", "fix"} <= set(text), kind
        assert text["who"] in ("you", "data owner", "system", "try later"), kind
