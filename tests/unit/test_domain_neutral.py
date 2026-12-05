"""The product has no built-in business domain: no active application until one is set up, and every domain
word in prompts, messages and the studio comes from the application's own knowledge files."""
import re
from pathlib import Path

import pytest
import yaml

from src.config import ROOT, get_config, list_apps, load_config, reset_config, save_active_app
from src.config.vocabulary import FALLBACK, _vocabulary, domain_vocabulary
from src.llm.prompts import PromptRegistry
from src.observability import ReportBoxError
from src.tools.new_app import clean_terms, create_application, suggest_app_id

SAMPLE = ROOT / "knowledge" / "private_banking"


def sample_words() -> set[str]:
    """Words that only make sense in the Private Banking sample: its measures, things, tables and name."""
    glossary = yaml.safe_load((SAMPLE / "glossary.yaml").read_text(encoding="utf-8"))
    words = {t["term"] for t in glossary["terms"] if t.get("kind") in ("measure", "entity")}
    words |= {t["maps_to"].split(".")[1] for t in glossary["terms"] if t.get("maps_to")}  # table names
    words |= {"private banking", "net new assets", "assets under management", "aum_value", "nna_value"}
    return words


def pattern(words) -> re.Pattern:
    # "_" separates words too, so a term inside an identifier (top_items_by_aum) is found
    return re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
                      + r")(?![a-z0-9])", re.I)


# --------------------------------------------------------------------------- no built-in application
def test_the_product_ships_with_no_active_application(config_dir, monkeypatch):
    shipped = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text(encoding="utf-8"))
    assert shipped["active_app"] == ""
    assert "config/active_app.local" in (ROOT / ".gitignore").read_text(encoding="utf-8")  # a choice is never shipped
    monkeypatch.delenv("RB__SETTINGS__ACTIVE_APP")
    reset_config()
    with pytest.raises(ReportBoxError) as error:
        load_config()
    assert error.value.code == "RB-CFG-006" and "Setup page" in error.value.message


def test_choosing_an_application_is_saved_locally_not_in_the_shipped_settings(config_dir, monkeypatch):
    monkeypatch.delenv("RB__SETTINGS__ACTIVE_APP")
    before = (config_dir / "settings.yaml").read_text(encoding="utf-8")
    save_active_app("private_banking")
    assert (config_dir / "active_app.local").read_text(encoding="utf-8").strip() == "private_banking"
    assert (config_dir / "settings.yaml").read_text(encoding="utf-8") == before  # the shipped file stays blank
    monkeypatch.delenv("RB__SETTINGS__ACTIVE_APP")
    reset_config()
    assert load_config().app.app_id == "private_banking"


def test_a_new_application_is_created_from_what_the_user_enters(config_dir, tmp_path, monkeypatch):
    monkeypatch.delenv("RB__SETTINGS__ACTIVE_APP")
    terms = [{"term": "units sold", "kind": "measure", "maps_to": "sales.orders.quantity", "synonyms": "volume, units"},
             {"term": "store", "kind": "dimension", "maps_to": "sales.stores.name", "definition": "Point of sale"},
             {"term": "stock on hand", "kind": "measure", "maps_to": "sales.stock.on_hand"},
             {"term": "good stores", "kind": "", "maps_to": ""},  # no target, no definition: must be clarified
             {"term": "", "kind": "measure"}]
    written = create_application(
        "retail_sales", "Retail Sales", description="Store sales and stock.", root=tmp_path, terms=terms,
        connection={"host": "db", "database": "sales", "user": "reader", "password_env": "SALES_DB_PASSWORD",
                    "schemas": ["sales"]},
        balance_columns="stock.on_hand", snapshot_columns="stock.stock_date", pii_columns="customers.email")
    assert {"private_banking", "retail_sales"} <= set(list_apps())  # other local applications may exist too
    config = get_config()
    assert config.app.app_id == "retail_sales" and config.app.database_profile == "retail_sales_db"
    assert config.databases["retail_sales_db"].password_env == "SALES_DB_PASSWORD"
    assert "# ReportBox database connection profiles" in written["databases"].read_text(encoding="utf-8")
    glossary = yaml.safe_load(written["glossary"].read_text(encoding="utf-8"))["terms"]
    assert [t["term"] for t in glossary] == ["units sold", "store", "stock on hand", "good stores"]
    assert glossary[0]["synonyms"] == ["volume", "units"] and glossary[3]["ambiguous"] is True
    policy = yaml.safe_load(written["policy"].read_text(encoding="utf-8"))
    assert policy["balance_columns"] == ["stock.on_hand"] and policy["pii_columns"] == ["customers.email"]
    assert "Store sales and stock." in written["overview"].read_text(encoding="utf-8")


@pytest.mark.parametrize("kwargs,message", [
    ({"app_id": "Bad Id"}, "lower-case"),
    ({"app_id": "private_banking"}, "already exists"),
    ({"database_profile": "nope"}, "existing database profile"),
    ({"connection": {"host": "h", "database": "d", "user": "u", "password_env": "lowercase"}}, "upper case"),
    ({"connection": {"host": "h", "database": "d"}}, "missing"),
])
def test_bad_application_input_is_refused_before_anything_is_written(config_dir, tmp_path, kwargs, message):
    args = {"app_id": "retail_sales", "display_name": "Retail", "database_profile": "pb_postgres", **kwargs}
    before = list_apps()
    with pytest.raises(ReportBoxError) as error:
        create_application(args.pop("app_id"), args.pop("display_name"), root=tmp_path, **args)
    assert message in error.value.message
    assert not (tmp_path / "knowledge").exists() and list_apps() == before


def test_helpers_for_ids_and_terms():
    assert suggest_app_id("Retail Sales & Stock") == "retail_sales_stock" and suggest_app_id("2024 Plan") == "app_2024_plan"
    assert clean_terms([{"term": " x ", "maps_to": "a.b", "kind": "bogus"}]) == [{"term": "x", "maps_to": "a.b"}]


# --------------------------------------------------------------------------- vocabulary
def test_vocabulary_comes_from_the_glossary_and_policy():
    words = domain_vocabulary(get_config())
    assert words["balances"] == ["AUM"] and "revenue" in words["flows"] and "segment" in words["dimensions"]
    assert words["snapshot"] == "month-end" and words["measure_a"] != words["measure_b"]


def test_kinds_are_inferred_when_the_glossary_does_not_declare_them(tmp_path):
    (tmp_path / "g.yaml").write_text(yaml.safe_dump({"terms": [
        {"term": "balance", "maps_to": "s.f.bal"}, {"term": "as-of date", "maps_to": "s.d.day"},
        {"term": "client", "maps_to": "s.clients"}, {"term": "colour", "maps_to": "s.f.colour"}]}), encoding="utf-8")
    (tmp_path / "p.yaml").write_text(yaml.safe_dump({"balance_columns": ["f.bal"], "snapshot_columns": ["d.day"]}),
                                     encoding="utf-8")
    words = _vocabulary(str(tmp_path / "g.yaml"), str(tmp_path / "p.yaml"), (1,), "X")
    assert (words["balances"], words["times"], words["entities"], words["dimensions"]) == \
        (["balance"], ["as-of date"], ["client"], [])


def test_an_empty_glossary_gives_neutral_placeholders():
    words = _vocabulary(None, None, (), "New app")
    assert words["measures"] == [] and words["measure_a"] == FALLBACK["measure_a"] and words["snapshot"] == "snapshot date"


# --------------------------------------------------------------------------- no domain words in the product
def test_prompts_name_no_sample_domain_term_when_the_application_has_none():
    empty, banned = _vocabulary(None, None, (), "New app"), pattern(sample_words())
    for prompt_set in ("default", "demo_override"):
        registry = PromptRegistry(ROOT / "prompts", prompt_set)
        for prompt_id in registry.ids():
            template = registry.get(prompt_id).template
            rendered = registry.render(prompt_id, **{v: "<v>" for v in template.variables if v != "domain"},
                                       domain=empty)
            found = sorted({m.group(0) for m in banned.finditer(rendered.system + rendered.user)})
            assert not found, f"{prompt_set}/{prompt_id} names {found}"


def test_prompts_take_their_examples_from_the_application_glossary():
    rendered = PromptRegistry(ROOT / "prompts").render(
        "sql_generator.draft", app_name="A", dialect="d", requirement={}, mapping={}, context="", feedback="", n=1)
    assert "e.g. revenue, NNA" in rendered.system and "e.g. AUM" in rendered.system


def test_no_sample_domain_term_in_code_or_product_config():
    banned = pattern(sample_words())
    files = [p for p in (ROOT / "src").rglob("*.py")] + [ROOT / "config" / "advice.yaml", ROOT / "config" / "settings.yaml"]
    hits = [f"{p.relative_to(ROOT)}:{i}: {m.group(0)}" for p in files
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) for m in banned.finditer(line)]
    assert hits == [], "Domain words belong in knowledge/<app>/, not in code:\n" + "\n".join(hits)


# --------------------------------------------------------------------------- the Setup page
def test_without_an_application_the_studio_shows_only_setup_and_choosing_one_opens_it(config_dir, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.delenv("RB__SETTINGS__ACTIVE_APP")
    reset_config()
    at = AppTest.from_file(str(ROOT / "src" / "ui" / "app.py"), default_timeout=90).run()
    assert not at.exception, at.exception
    assert [h.value for h in at.subheader][:1] == ["Set up your application"]
    choose = at.selectbox(key="setup_choose")
    choose.select(next(o for o in choose.options if "(private_banking)" in o)).run()  # other local apps may exist
    next(b for b in at.button if b.label == "Use this application").click().run()
    assert not at.exception, at.exception
    assert (config_dir / "active_app.local").read_text(encoding="utf-8").strip() == "private_banking"
