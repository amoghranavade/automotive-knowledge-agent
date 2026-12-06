# Extra benchmarks (parser robustness, verifier fault injection, SHACL negative tests)

These are the inputs and outputs behind the parser, verifier and SHACL results in the final report. Source run: `run-rules-v2` (configuration C, rules mode).

## Reproduce

```bash
clickless-evaluate --output evaluation/run-rules-v2
python scripts/run_extra_benchmarks.py --run evaluation/run-rules-v2
```

## 1. Parser robustness (20 newly worded requests)

Input: `reworded_requests.json` (request text and gold slots). Per-request output: `parser_reworded_results.csv`.

Fully correct: **17 of 20** (85%); macro-F1 **0.98**.

| Slot | Precision | Recall | F1 |
|---|---|---|---|
| max_price | 0.94 | 0.85 | 0.90 |
| max_mileage | 1.00 | 1.00 | 1.00 |
| min_year | 1.00 | 1.00 | 1.00 |
| body_style | 1.00 | 1.00 | 1.00 |
| drivetrain | 1.00 | 1.00 | 1.00 |

## 2. Claim-verifier fault injection

Every candidate that configuration C returned across the 60 requests (394; the evaluation asks for up to 10 per request, the app shows 3) gets one planted error at a time. Output: `verifier_fault_injection.csv`.

Clean candidates passed: **394 of 394**. Planted errors caught: **3,808 of 3,808**.

| Planted error | Caught / planted |
|---|---|
| card price +$1 | 394 / 394 |
| card mileage +1 mi | 394 / 394 |
| card star rating +0.5 | 364 / 364 |
| card recall count +1 | 394 / 394 |
| claim with no citation | 394 / 394 |
| claim citing an unknown record | 394 / 394 |
| claim states a wrong price | 394 / 394 |
| claim states a wrong mileage | 394 / 394 |
| claim states a wrong star rating | 394 / 394 |
| sibling-year review used in score | 292 / 292 |

These are the ten error types the verifier is built to check; errors of other kinds (for example a wrong claim with no number in it) are outside this test.

## 3. SHACL negative tests

A three-variant subset of the catalog is exported to RDF, one field is corrupted at a time, and the result is validated against `data/shapes.ttl`. Output: `shacl_negative_tests.csv`. Clean subset conforms: **True**. Corruptions rejected: **7 of 7**.

| Corruption | Outcome |
|---|---|
| listing price set to 0 | rejected by SHACL |
| listing mileage set to -5 | rejected by SHACL |
| listing missing source URL | rejected by SHACL |
| listing missing capture time | rejected by SHACL |
| car model year set to 1890 | rejected by SHACL |
| recall missing component | rejected by SHACL |
| opinion polarity 'great' | rejected by SHACL |
