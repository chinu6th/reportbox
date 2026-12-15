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


# --------------------------------------------------------------------------- deleting an application
def _new_app(tmp_path, app_id="retail_sales"):
    return create_application(
        app_id, "Retail Sales", root=tmp_path, activate=False,
        connection={"host": "db", "database": "sales", "user": "reader", "password_env": "SALES_DB_PASSWORD"})


def test_a_wrongly_created_application_can_be_deleted(config_dir, tmp_path, monkeypatch):
    from src.tools.new_app import delete_application

    monkeypatch.delenv("RB__SETTINGS__ACTIVE_APP")
    for key in ("REPORTS_DIR", "VECTOR_STORE_DIR"):
        monkeypatch.setenv(f"RB__SETTINGS__PATHS__{key}", str(tmp_path / key.lower()))
    databases_before = (config_dir / "databases.yaml").read_text(encoding="utf-8")
    written = _new_app(tmp_path)
    save_active_app("retail_sales")
    (tmp_path / "vector_store_dir" / "retail_sales" / "chroma").mkdir(parents=True)

    result = delete_application("retail_sales", actor="alice", root=tmp_path)

    assert "retail_sales" not in list_apps() and "private_banking" in list_apps()
    assert not written["overview"].parent.exists() and not (tmp_path / "vector_store_dir" / "retail_sales").exists()
    assert (config_dir / "databases.yaml").read_text(encoding="utf-8").rstrip() == databases_before.rstrip()
    assert yaml.safe_load((config_dir / "databases.yaml").read_text(encoding="utf-8"))  # still valid YAML
    assert result["was_active"] and not result["not_removed"]
    remaining = list_apps()
    if len(remaining) == 1:  # the only application left becomes active, so the studio opens normally
        assert result["now_active"] == remaining[0] and get_config().app.app_id == remaining[0]
        assert (config_dir / "active_app.local").read_text(encoding="utf-8").strip() == remaining[0]
    else:  # several left: none is active and the studio opens Setup to choose
        assert result["now_active"] is None
        with pytest.raises(ReportBoxError) as error:
            get_config()
        assert error.value.code == "RB-CFG-006"
    audit = (tmp_path / "audit" / "audit.jsonl").read_text(encoding="utf-8")
    assert '"event": "app.deleted"' in audit and '"actor": "alice"' in audit


def test_with_several_applications_left_none_is_chosen_for_the_user(config_dir, tmp_path, monkeypatch):
    from src.tools.new_app import delete_application

    monkeypatch.delenv("RB__SETTINGS__ACTIVE_APP")
    _new_app(tmp_path, "retail_sales")
    _new_app(tmp_path, "store_ops")
    save_active_app("retail_sales")
    result = delete_application("retail_sales", root=tmp_path)
    assert result["was_active"] and result["now_active"] is None
    with pytest.raises(ReportBoxError) as error:
        get_config()
    assert error.value.code == "RB-CFG-006"


def test_deleting_keeps_shared_profiles_and_frozen_reports_unless_asked(config_dir, tmp_path, monkeypatch):
    from src.tools.new_app import application_footprint, delete_application

    monkeypatch.setenv("RB__SETTINGS__PATHS__REPORTS_DIR", str(tmp_path / "reports"))
    create_application("shared_one", "Shared", root=tmp_path, activate=False, database_profile="pb_postgres")
    (tmp_path / "reports" / "shared_one" / "monthly_view" / "1.0.0").mkdir(parents=True)

    footprint = application_footprint("shared_one", root=tmp_path)
    assert footprint["database_profile"] is None and footprint["database_profile_kept"] == "pb_postgres"
    with pytest.raises(ReportBoxError) as error:
        delete_application("shared_one", root=tmp_path)
    assert "frozen report" in error.value.message and "shared_one" in list_apps()  # nothing removed

    delete_application("shared_one", delete_reports=True, root=tmp_path)
    assert "shared_one" not in list_apps() and not (tmp_path / "reports" / "shared_one").exists()
    assert "pb_postgres" in yaml.safe_load((config_dir / "databases.yaml").read_text(encoding="utf-8"))
    with pytest.raises(ReportBoxError):
        delete_application("shared_one", root=tmp_path)  # unknown application


def test_the_setup_page_deletes_an_application_after_typed_confirmation(config_dir, tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("RB__SETTINGS__PATHS__VECTOR_STORE_DIR", str(tmp_path / "vector_store"))
    monkeypatch.setenv("RB__SETTINGS__PATHS__REPORTS_DIR", str(tmp_path / "reports"))
    _new_app(tmp_path)
    at = AppTest.from_file(str(ROOT / "src" / "ui" / "app.py"), default_timeout=90).run()
    at.switch_page("app_pages/setup.py").run()
    assert not at.exception, at.exception
    at.selectbox(key="setup_delete_app").select("retail_sales").run()
    assert any("retail_sales_db" in m.value for m in at.markdown)  # what will be removed is listed
    at.text_input(key="setup_delete_confirm").set_value("wrong")
    next(b for b in at.button if b.label == "Delete application").click().run()
    assert "retail_sales" in list_apps()
    at.text_input(key="setup_delete_confirm").set_value("retail_sales")
    next(b for b in at.button if b.label == "Delete application").click().run()
    assert not at.exception, at.exception
    assert "retail_sales" not in list_apps()
    assert any("was deleted" in s.value for s in at.success)
