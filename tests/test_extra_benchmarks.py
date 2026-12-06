"""The extra benchmarks behind the report's parser, verifier and SHACL results."""
import importlib.util
import json
from pathlib import Path

from clickless.service import recommend

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("run_extra_benchmarks", ROOT / "scripts" / "run_extra_benchmarks.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def test_parser_robustness_scores_slots():
    cases = [{"query": "SUV under $15,000 with AWD", "gold": {"max_price": 15000, "body_style": "suv", "drivetrain": "AWD"}},
             {"query": "sedan, twenty thousand dollars max", "gold": {"max_price": 20000, "body_style": "sedan"}}]
    summary, rows = bench.parser_robustness(cases)
    assert summary["cases"] == 2 and rows[0]["fully_correct"]
    assert summary["per_slot"]["body_style"]["f1"] == 1.0


def test_committed_request_set_has_gold_slots():
    cases = json.loads((ROOT / "docs/evaluation/benchmarks/reworded_requests.json").read_text(encoding="utf-8"))
    assert len(cases) == 20 and all(set(c["gold"]) == set(bench.SLOTS) for c in cases)


def test_fault_injection_catches_planted_errors(use_mini_catalog):
    result = recommend("Find a vehicle 2008 or newer under $20,000", live_nhtsa=False, use_model=False, configuration="C")
    report = bench.fault_injection(result["candidates"])
    assert report["clean_candidates_passed"] == report["candidates"] > 0
    assert report["total_caught"] == report["total_planted"] > 0


def test_shacl_rejects_corrupted_records(mini_catalog):
    report = bench.shacl_negative(mini_catalog, ROOT / "data" / "shapes.ttl")
    assert report["clean_subset_conforms"]
    assert report["rejected"] == len(bench.CORRUPTIONS)
