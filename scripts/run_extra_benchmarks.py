"""Extra benchmarks reported in the final paper (no LLM or human labels needed).

1. Parser robustness: 20 newly worded requests with gold slots
   (docs/evaluation/benchmarks/reworded_requests.json), per-slot precision/recall/F1.
2. Claim-verifier fault injection: plant one error at a time in every candidate that
   configuration C returned in a clickless-evaluate run, and count how many are caught.
3. SHACL negative tests: corrupt one field at a time in a three-variant subset of the
   catalog and check that validation rejects it.

Writes JSON and CSV files to docs/evaluation/benchmarks/. Only counts, request text and
car-model IDs are written; no listing links, prices of individual listings or locations.

    clickless-evaluate --output evaluation/run-rules-v2
    python scripts/run_extra_benchmarks.py --run evaluation/run-rules-v2
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import statistics as st
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from clickless.graph.semantic import validate_rdf, write_rdf
from clickless.parser import parse
from clickless.verifier import VerificationError, verify_candidate

ROOT = Path(__file__).resolve().parents[1]
SLOTS = ("max_price", "max_mileage", "min_year", "body_style", "drivetrain")


# ---------------------------------------------------------------- 1. parser robustness
def _norm(slot: str, value: Any) -> Any:
    if value is None:
        return None
    return str(value).lower() if slot in ("body_style", "drivetrain") else float(value)


def parser_robustness(cases: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    tp, fp, fn = Counter(), Counter(), Counter()
    rows, exact = [], 0
    for case in cases:
        try:
            predicted = parse(case["query"])[0].to_dict()
        except Exception:  # a crash counts as predicting nothing
            predicted = {}
        correct = True
        for slot in SLOTS:
            gold, pred = _norm(slot, case["gold"].get(slot)), _norm(slot, predicted.get(slot))
            if gold == pred:
                if gold is not None:
                    tp[slot] += 1
                continue
            correct = False
            if pred is not None:
                fp[slot] += 1
            if gold is not None:
                fn[slot] += 1
        exact += correct
        rows.append({"query": case["query"], "fully_correct": correct,
                     **{f"gold_{s}": case["gold"].get(s) for s in SLOTS},
                     **{f"pred_{s}": predicted.get(s) for s in SLOTS}})
    per_slot = {}
    for slot in SLOTS:
        p = tp[slot] / (tp[slot] + fp[slot]) if tp[slot] + fp[slot] else 1.0
        r = tp[slot] / (tp[slot] + fn[slot]) if tp[slot] + fn[slot] else 1.0
        per_slot[slot] = {"precision": round(p, 3), "recall": round(r, 3),
                          "f1": round(2 * p * r / (p + r), 3) if p + r else 0.0}
    summary = {"cases": len(cases), "fully_correct": exact, "exact_match_rate": round(exact / len(cases), 3),
               "per_slot": per_slot, "macro_f1": round(st.mean(v["f1"] for v in per_slot.values()), 3)}
    return summary, rows


# ---------------------------------------------------------------- 2. verifier fault injection
def _first_claim(c: dict[str, Any]) -> dict[str, Any]:
    return (c["pros"] or c["cautions"])[0]


def _wrong_stars(c: dict[str, Any]) -> float:
    return 1.0 if c.get("safety_rating") not in (1, 1.0) else 2.0


def _mark_scoring_review_indirect(c: dict[str, Any]) -> bool:
    review_ids = {e["id"] for e in c["evidence"] if e["type"] == "review"}
    targets = [i for i in c.get("scoring_evidence_ids", []) if i in review_ids]
    if not targets:
        return False
    for evidence in c["evidence"]:
        if evidence["id"] == targets[0]:
            evidence["indirect"] = True
    return True


# name -> (applies to candidate?, mutate in place)
FAULTS: dict[str, tuple[Callable[[dict], bool], Callable[[dict], Any]]] = {
    "card price +$1": (lambda c: True, lambda c: c.__setitem__("price", c["price"] + 1)),
    "card mileage +1 mi": (lambda c: True, lambda c: c.__setitem__("mileage", c["mileage"] + 1)),
    "card star rating +0.5": (lambda c: c.get("safety_rating") is not None,
                              lambda c: c.__setitem__("safety_rating", c["safety_rating"] + 0.5)),
    "card recall count +1": (lambda c: True, lambda c: c.__setitem__("recall_count", c["recall_count"] + 1)),
    "claim with no citation": (lambda c: bool(c["pros"] or c["cautions"]),
                               lambda c: _first_claim(c).__setitem__("evidence_ids", [])),
    "claim citing an unknown record": (lambda c: bool(c["pros"] or c["cautions"]),
                                       lambda c: _first_claim(c).__setitem__("evidence_ids", ["made-up-record-001"])),
    "claim states a wrong price": (lambda c: bool(c["pros"] or c["cautions"]),
                                   lambda c: _first_claim(c).__setitem__("text", _first_claim(c)["text"] + f" Listed at ${c['price'] + 1:,}.")),
    "claim states a wrong mileage": (lambda c: bool(c["pros"] or c["cautions"]),
                                     lambda c: _first_claim(c).__setitem__("text", _first_claim(c)["text"] + f" Only {c['mileage'] + 1000:,} miles.")),
    "claim states a wrong star rating": (lambda c: bool(c["pros"] or c["cautions"]),
                                         lambda c: _first_claim(c).__setitem__("text", _first_claim(c)["text"] + f" Rated {_wrong_stars(c):g} stars.")),
    "sibling-year review used in score": (lambda c: True, _mark_scoring_review_indirect),
}


def fault_injection(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    clean_pass = 0
    results = {name: {"caught": 0, "planted": 0} for name in FAULTS}
    for candidate in candidates:
        try:
            verify_candidate(copy.deepcopy(candidate))
            clean_pass += 1
        except VerificationError:
            pass
        for name, (applies, mutate) in FAULTS.items():
            faulty = copy.deepcopy(candidate)
            if not applies(faulty) or mutate(faulty) is False:
                continue
            results[name]["planted"] += 1
            try:
                verify_candidate(faulty)
            except VerificationError:
                results[name]["caught"] += 1
    return {"candidates": len(candidates), "clean_candidates_passed": clean_pass, "faults": results,
            "total_caught": sum(v["caught"] for v in results.values()),
            "total_planted": sum(v["planted"] for v in results.values())}


# ---------------------------------------------------------------- 3. SHACL negative tests
def _subset(catalog: dict[str, Any], n: int = 3) -> dict[str, Any]:
    keep = {v["id"] for v in catalog["vehicles"][:n]}
    out = {k: ([x for x in v if x.get("vehicle_id") in keep] if isinstance(v, list) else v) for k, v in catalog.items()}
    out["vehicles"] = [v for v in catalog["vehicles"] if v["id"] in keep]
    return out


def _first(cat: dict[str, Any], key: str, pred: Callable[[dict], bool] = lambda x: True) -> dict[str, Any]:
    return next(x for x in cat[key] if pred(x))


CORRUPTIONS: dict[str, Callable[[dict], Any]] = {
    "listing price set to 0": lambda k: _first(k, "listings").__setitem__("price", 0),
    "listing mileage set to -5": lambda k: _first(k, "listings").__setitem__("mileage", -5),
    "listing missing source URL": lambda k: _first(k, "listings").__setitem__("source_url", None),
    "listing missing capture time": lambda k: _first(k, "listings").__setitem__("captured_at", None),
    "car model year set to 1890": lambda k: k["vehicles"][0].__setitem__("year", 1890),
    "recall missing component": lambda k: _first(k, "recalls").__setitem__("component", None),
    "opinion polarity 'great'": lambda k: _first(k, "reviews", lambda r: r["aspects"])["aspects"][0].__setitem__("polarity", "great"),
}


def _conforms(catalog: dict[str, Any], shapes: Path) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "subset.ttl"
        write_rdf(catalog, path)
        return validate_rdf(path, shapes)[0]


def shacl_negative(catalog: dict[str, Any], shapes: Path) -> dict[str, Any]:
    subset = _subset(catalog)
    results = {"clean_subset_conforms": _conforms(subset, shapes), "corruptions": {}}
    for name, corrupt in CORRUPTIONS.items():
        broken = copy.deepcopy(subset)
        corrupt(broken)
        try:
            outcome = "accepted" if _conforms(broken, shapes) else "rejected by SHACL"
        except Exception as error:  # the export itself refused the record
            outcome = f"rejected at export ({type(error).__name__})"
        results["corruptions"][name] = outcome
    results["rejected"] = sum(v != "accepted" for v in results["corruptions"].values())
    return results


# ---------------------------------------------------------------- main
def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", type=Path, required=True, help="folder written by clickless-evaluate")
    ap.add_argument("--catalog", type=Path, default=ROOT / "data/processed/catalog.json")
    ap.add_argument("--shapes", type=Path, default=ROOT / "data/shapes.ttl")
    ap.add_argument("--requests", type=Path, default=ROOT / "docs/evaluation/benchmarks/reworded_requests.json")
    ap.add_argument("--out", type=Path, default=ROOT / "docs/evaluation/benchmarks")
    ap.add_argument("--configuration", default="C")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    parser_summary, parser_rows = parser_robustness(json.loads(args.requests.read_text(encoding="utf-8")))
    _write_csv(args.out / "parser_reworded_results.csv", parser_rows)

    records = [json.loads(line) for line in (args.run / "system_results.jsonl").open(encoding="utf-8")]
    candidates = [c for r in records if r["configuration"] == args.configuration for c in r["result"]["candidates"]]
    faults = fault_injection(candidates)
    _write_csv(args.out / "verifier_fault_injection.csv",
               [{"planted_error": k, **v} for k, v in faults["faults"].items()])

    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    shacl = shacl_negative(catalog, args.shapes)
    _write_csv(args.out / "shacl_negative_tests.csv",
               [{"corruption": k, "outcome": v} for k, v in shacl["corruptions"].items()])

    result = {"source_run": args.run.name, "configuration": args.configuration,
              "parser_robustness": parser_summary, "verifier_fault_injection": faults, "shacl_negative_tests": shacl}
    (args.out / "extra_benchmarks.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Parser: {parser_summary['fully_correct']}/{parser_summary['cases']} fully correct, macro-F1 {parser_summary['macro_f1']}")
    print(f"Verifier: {faults['total_caught']}/{faults['total_planted']} planted errors caught; "
          f"{faults['clean_candidates_passed']}/{faults['candidates']} clean candidates passed")
    print(f"SHACL: {shacl['rejected']}/{len(shacl['corruptions'])} corruptions rejected; clean subset conforms: {shacl['clean_subset_conforms']}")
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
