"""The benchmark's result-set comparison (eval/run_eval.py) and the benchmark file itself."""
import importlib.util

import yaml

from src.config import ROOT

spec = importlib.util.spec_from_file_location("run_eval", ROOT / "eval" / "run_eval.py")
run_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_eval)
GOLD = [{"segment": "HNW", "total": 100.004}, {"segment": "UHNW", "total": 250.0}]


def test_match_ignores_names_order_and_extra_columns():
    result = [{"seg": "uhnw", "aum": 250.0, "n": 3}, {"seg": "HNW", "aum": 100.0, "n": 9}]
    assert run_eval.compare(result, GOLD, ["total"]) == (True, "all compared columns match")


def test_mismatches_are_reported():
    assert run_eval.compare(GOLD[:1], GOLD, ["total"])[0] is False                      # row count
    wrong = [{"segment": "HNW", "total": 100.0}, {"segment": "UHNW", "total": 260.0}]
    ok, detail = run_eval.compare(wrong, GOLD, ["total"])
    assert not ok and "total" in detail
    assert run_eval.compare([], [], ["total"]) == (True, "both empty")


def test_benchmark_is_well_formed():
    data = yaml.safe_load((ROOT / "eval" / "benchmark.yaml").read_text(encoding="utf-8"))
    ids = [c["id"] for c in data["cases"]]
    assert len(ids) == len(set(ids)) and len(ids) >= 18
    for case in data["cases"]:
        assert case["expect"] in ("sql", "clarify", "blocked", "refuse", "no_sql")
        assert ("question" in case) and isinstance(case.get("seen"), bool)
        if case["expect"] == "sql":
            assert case["gold_sql"].strip().upper().startswith(("SELECT", "WITH")) and case["compare"]
            assert all(col in case["gold_sql"] for col in case["compare"])
    assert sum(1 for c in data["cases"] if c["expect"] == "sql" and not c["seen"]) >= 10  # held-out set
