# FHIR Clinical Data Quality and Interoperability Auditor

CBB 7400 final project. This local Python application audits selected FHIR R4
Bundle fields, explains each finding, and exports a FHIR `OperationOutcome`.
The bundled study uses frozen Synthea synthetic records, with deterministic
error injections and paired original controls.

## Run locally

Python 3.8 or newer is sufficient for the auditor, web application and study
scripts. They use the standard library and the included RxNorm snapshot.
Run these commands from this directory:

```sh
python3 -B auditor/web_app.py --port 8765
```

Open <http://127.0.0.1:8765/>. Upload a FHIR Bundle JSON file of up to 50 MiB,
run the audit, inspect each finding and download the OperationOutcome.
The service binds to this computer's loopback interface.

For command-line use:

```sh
python3 -B auditor/fhir_auditor.py experiment-prep/development-01/invalid-status.json
python3 -B auditor/fhir_auditor.py experiment-prep/development-01/invalid-status.json --format operation-outcome
```

The audit leaves the input unchanged. Findings include the rule category,
severity, resource identity, JSON Pointer, FHIRPath expression, explanation
and suggested review action. A report with no findings still contains one
informational OperationOutcome issue.

## Rule scope

| Checks | Actual scope |
|---|---|
| Observation status | Supplied status values in the R4 allowed set |
| Patient reference | Unresolved patient-type UUID subjects in transaction Bundles |
| Glucose unit | LOINC 2339-0 paired with selected incompatible UCUM length units |
| Medication terminology | Missing RxNorm coding and RxCUIs absent from the frozen current/historical snapshot |
| Medication reference | Missing local Medication target or a target of the wrong resource type |
| Encounter fields | Missing status/class and a reliably comparable reversed period |
| Laboratory coding | Explicit laboratory-category Observations without a usable LOINC coding |
| Duplicate Observation | Later copies with identical clinical payload and strong matching time/context evidence |
| Glucose plausibility | Negative numeric glucose concentration for LOINC 2339-0 in UCUM mg/dL, within the documented policy |

These are 13 rule categories. Laboratory coding, duplicates and negative
glucose are project data-quality warnings requiring human review. The tool
does not establish clinical correctness, validate every FHIR requirement,
validate the full LOINC catalog, or detect general clinical outliers.
Detailed policy and primary-source references for the three new categories
are in [observation-rule-policy.json](auditor/data/observation-rule-policy.json).

## Automatic repair

The CLI can repair an Observation's broken patient UUID only when its local
Encounter and confirmed DiagnosticReport evidence agree on a unique Patient:

```sh
python3 -B auditor/fhir_repair.py experiment-prep/development-01/broken-patient-reference.json --output /tmp/cbb7400-repaired.json
```

Use a new output filename; existing files are protected from overwriting.
Inspect `applied`, `declined` and `failed`. Other categories require review.
The repair function does not read the source archive or evaluation labels.
JSON reading and writing preserve Decimal precision, including trailing zeros.
In the expanded study it restored 5/5 attempted development cases and 25/25
attempted test cases exactly, with no failed or inexact repairs. Coverage is
5/65 and 25/325 (7.69%); the other 60/300 cases require manual review. All
20/80 unmodified controls had no applied or failed repairs. The denominator
differs from the earlier ten-category study's 10% coverage.

## Verify the implementation

```sh
python3 -B -m unittest discover -s auditor
python3 -B auditor/reproduction/test_precision_io.py
```

The HTTP regression tests bind an ephemeral loopback port. Run them in an
environment that permits local server sockets.

## Reproduce the current study

Use a new output directory to preserve earlier evidence. Development must pass
before test, with identical source and policy hashes:

```sh
python3 -B auditor/evaluate_current.py --split development --output-dir /tmp/cbb7400-study --benchmark
python3 -B auditor/evaluate_current.py --split test --output-dir /tmp/cbb7400-study --benchmark
python3 -B auditor/evaluate_current_repair.py --split development --output-dir /tmp/cbb7400-study
python3 -B auditor/evaluate_current_repair.py --split test --output-dir /tmp/cbb7400-study
python3 -B auditor/benchmark_current.py --study-dir /tmp/cbb7400-study --output-dir /tmp/cbb7400-benchmark
```

Each split writes new-category truth JSONL, detection/background results and raw
timings. The detection results include all ten historical categories and the
three additions: 65 development variants and 325 test variants. Scoring removes
findings already present in each original control, then matches the injected
category, resource fullUrl and JSON Pointer. Extra findings count as false
positives within this controlled injection benchmark. Background alerts are
reported separately and require source review.

The complete evaluation performs full-Bundle Decimal roundtrip and inverse-edit
checks for each variant and can take several minutes. This offline study work
is separate from the auditor runtime benchmark.

The archived continuation evidence is in `experiment-prep/current-version/`.
Development detected 65/65 controlled injections and test detected 325/325,
with zero additional findings after paired-control subtraction. Precision,
recall and F1 are 1.0 for these defined injection cases. This measures the
covered mutations on synthetic records, with previously used test patients.

Unmodified controls produced 7 duplicate candidates in 1/20 development Bundles
and 21 in 3/80 test Bundles. LLM-assisted source review found shared results in
overlapping comprehensive/basic metabolic panels. Their clinical intent remains
unresolved; they are neither confirmed data errors nor labeled false positives.
See `background-review.json` for all 28 source-evidence reviews.

Benchmark timings include Decimal parsing, auditing, OperationOutcome creation
and serialization; they exclude disk, ZIP decompression, the browser and the
independent Java validator. Each size bin has five fixtures with ten repeated
measurements each, after three warmups per fixture.
Run the standalone benchmark after other project evaluation jobs finish. Its
archived report is `experiment-prep/current-version/benchmark/summary.json`, with
raw measurements in `benchmark/timings.jsonl`. Use that report for final runtime
figures; the timings embedded in detection runs remain separate run records.

| Bundle size | Resources | Mean ms | p95 ms |
|---|---:|---:|---:|
| Small | 196–338 | 8.502 | 26.210 |
| Medium | 700–720 | 21.323 | 37.120 |
| Large | 5,924–11,472 | 419.987 | 587.607 |

This run used Apple M2 (8 CPUs, 16 GiB RAM), macOS 27.0.1 and Python 3.8.10.
Other project evaluation workers were not computing during timing; unrelated
OS/application load was uncontrolled. Execution details are saved beside the report.

`demo/` contains one development-only Bundle per rule category, expected
OperationOutcomes, an original control and a manifest. Start the web server and
select any category JSON file to demonstrate its finding. The files ending in
`-outcome.json` are expected exports, rather than upload inputs. To regenerate:

```sh
python3 -B auditor/export_demo.py --study-dir /tmp/cbb7400-study --output-dir /tmp/cbb7400-demo
```

## Data and evidence

`experiment-prep/synthea-r4.zip` is the frozen source archive (SHA-256
`171d47ce7583069da5b86d2b9c9511d02c6c2dd8d368c8caddf91e7c82779c89`).
`patient_split.json` assigns 112 patients to development (20), test (80) and
reserve (12). Variants inherit the source patient's split. The continuation
does not use reserve records. The test set was used in earlier experiments;
updated results are regression evaluations on that previously accessed set.

## Official HL7 validation

HL7 Java Validator 7.0.8 validated all 325 test variants in the thirteen-rule
study with FHIR R4 4.0.1, US Core 6.1.0, and the offline package cache. A full
Bundle passed if it had no `error` or `fatal` diagnostics.

| Test cohort | Passed before repair | Passed after repair |
|---|---:|---:|
| All thirteen categories | 200/325 (61.54%) | 200/325 (61.54%) |
| Cases with an applied patient-reference repair | 25/25 (100%) | 25/25 (100%) |

The validator processed 350 complete inputs, including all 325 before-repair
Bundles and 25 changed after-repair Bundles. For the other 300 cases, the paired
inputs had identical bytes and shared the same official result. The
[study index](experiment-prep/current-version/summary.json) and
[official validation summary](experiment-prep/current-version/hl7/summary.json)
link the archived case results, diagnostics, and checksums.

To reproduce the current run, use
`python3 -B auditor/reproduction/validate_current_hl7.py --help` and the command
in section 17.7 of [HANDOFF.md](HANDOFF.md). Section 9 lists the Java Validator,
US Core package, and cache required to run it. The ten-rule study remains
available in [the historical archive](experiment-prep/experiment-8/precision-hl7/precision-hl7-test-summary.json).

## Remaining work

The core evaluation for the current course project is complete. Follow-up
research includes clinician review of the 28 background duplicate candidates,
validation on the 12 unused Synthea reserve patients or an independent clinical
dataset, and the proposal's optional unsupervised anomaly-detection comparison.
A full browser regression of the final source snapshot is a software acceptance
task. The course submission still needs the two-page report, ten-minute
presentation, member-confirmed contributions, and code packaging.

Uses publicly available data from the U.S. National Library of Medicine, NIH,
HHS. NLM assumes no responsibility for this product and does not endorse it.
