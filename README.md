# FHIR Clinical Data Quality and Interoperability Auditor

This CBB 7400 final project audits FHIR R4 Bundles for 13 categories of
data-quality, reference-integrity, and conformance issues. It includes a local
browser interface, a command-line auditor, and a repair tool for one narrowly
defined Patient reference error. The evaluation uses frozen synthetic Synthea
records and pairs each injected error with its original Bundle.

## Run the auditor

Run the commands from the repository root. The auditor, web app, and Python
evaluation scripts use the Python 3.8+ standard library and bundled data.

```sh
python3 -B auditor/web_app.py --port 8765
```

The server listens on the loopback interface. Open [the local auditor](http://127.0.0.1:8765/).

Choose or drop a Bundle JSON file up to 50 MiB and select **Run audit**.
Expand a finding to see its explanation and suggested review action. Select
**Download OperationOutcome** to save the FHIR report.

The demo includes one example per rule and an original without findings.
Files ending in `-outcome.json` contain the expected audit exports.
Try the [invalid status example](demo/invalid_observation_status.json), the
[original Bundle](demo/original.json), or another file in the [demo manifest](demo/manifest.json).

### Command line

```sh
python3 -B auditor/fhir_auditor.py demo/invalid_observation_status.json
python3 -B auditor/fhir_auditor.py demo/invalid_observation_status.json --format operation-outcome
```

The default JSON report includes the finding count, rule category, severity,
resource identifiers, JSON Pointer, FHIRPath expression, explanation, and
suggested review action. A zero-finding `OperationOutcome` contains one
informational issue.

## What the auditor checks

| Category group | Rules |
| --- | --- |
| Observation status | A supplied status outside the FHIR R4 value set. |
| Patient reference | An unresolved Patient subject UUID on an Observation in a transaction Bundle. |
| Glucose unit | LOINC `2339-0` paired with a selected UCUM length unit. |
| Medication terminology | Missing usable RxNorm coding or an RxCUI absent from the bundled current and historical snapshot. Covers coded MedicationRequests and their resolved Medication resources. |
| Medication reference | A missing contained or Bundle-local UUID target, or a resolved target with the wrong resource type. |
| Encounter fields | Missing status, missing class, or an end time reliably determined to precede the start time. |
| Laboratory coding | An explicitly laboratory-coded Observation without a nonblank LOINC code. |
| Duplicate Observation | A later copy of the same clinical payload with a precise effective time, subject reference, and encounter or specimen reference. Applies outside history Bundles. |
| Glucose plausibility | A negative exact concentration for LOINC `2339-0` in UCUM `mg/dL` on a `final`, `amended`, or `corrected` Observation. |

The laboratory coding, duplicate Observation, and glucose plausibility rules
flag records for source review. See the [Observation rule policy](auditor/data/observation-rule-policy.json)
and [RxNorm snapshot metadata](auditor/data/rxnorm-source.json).

## Repair a broken Patient reference

The repair CLI changes an Observation's broken subject UUID only when its
local Encounter and confirmed DiagnosticReport evidence identify the same
unique Patient. It writes a separate Bundle, preserves decimal precision,
and prints an audit trail with `applied`, `declined`, and `failed` entries.
Other findings require manual review.

```sh
repair_dir=$(mktemp -d /tmp/cbb7400-repair.XXXXXX)
python3 -B auditor/fhir_repair.py demo/broken_patient_reference.json \
  --output "$repair_dir/repaired.json"
```

## Study results

The study draws from 112 synthetic patients, with 20 assigned to development,
80 to test, and 12 to reserve. Each variant stays in its source patient's
split. The study uses previously accessed test patients and leaves the reserve
cohort unused. See the [frozen Synthea archive](experiment-prep/synthea-r4.zip)
and [split manifest](experiment-prep/patient_split.json).

| Archived results | Development | Test |
| --- | ---: | ---: |
| Injected issues detected | 65/65 | 325/325 |
| Additional findings after subtracting original controls | 0 | 0 |
| Exact restorations among attempted repairs | 5/5 | 25/25 |
| Repair coverage among injected cases | 5/65 (7.69%) | 25/325 (7.69%) |
| Duplicate candidates in original Bundles | 7 across 1/20 Bundles | 21 across 3/80 Bundles |

Detection scoring subtracts findings in each original Bundle and then matches
the injected issue by category, resource `fullUrl`, and JSON Pointer.
Precision, recall, and F1 were all 1.0 on the controlled injections. The
repair evaluation compares the entire parsed Bundle, including decimal
precision. Source review traced the 28 background duplicate candidates to
shared results in overlapping metabolic panels. Their clinical intent
remains unresolved.
See the [study summary](experiment-prep/current-version/summary.json) and
[background review](experiment-prep/current-version/background-review.json).

The archived runtime benchmark measured in-memory JSON parsing, auditing, and
`OperationOutcome` creation and serialization on an Apple M2 with Python
3.8.10. Each size bin used five Bundles, with three warmups and ten timed
repetitions per Bundle. See the
[benchmark report](experiment-prep/current-version/benchmark/summary.json)
and [raw timings](experiment-prep/current-version/benchmark/timings.jsonl).

| Bundle size | Resources | Mean (ms) | p95 (ms) |
| --- | ---: | ---: | ---: |
| Small | 196–338 | 8.502 | 26.210 |
| Medium | 700–720 | 21.323 | 37.120 |
| Large | 5,924–11,472 | 419.987 | 587.607 |

## Run tests and reproduce the study

The test suite includes HTTP checks that need permission to listen on a local
loopback port.

```sh
python3 -B -m unittest discover -s auditor
python3 -B auditor/reproduction/test_precision_io.py
```

Run the following commands in order. The test evaluations require successful
development results from the same source revision. The temporary directory
keeps new results, timings, and demo exports beside one another. Full-Bundle
round-trip and inverse-edit checks can take several minutes.

```sh
study_root=$(mktemp -d /tmp/cbb7400-study.XXXXXX)
python3 -B auditor/evaluate_current.py --split development --output-dir "$study_root/study"
python3 -B auditor/evaluate_current.py --split test --output-dir "$study_root/study"
python3 -B auditor/evaluate_current_repair.py --split development --output-dir "$study_root/study"
python3 -B auditor/evaluate_current_repair.py --split test --output-dir "$study_root/study"
python3 -B auditor/export_demo.py --study-dir "$study_root/study" --output-dir "$study_root/demo"
python3 -B auditor/benchmark_current.py --study-dir "$study_root/study" --output-dir "$study_root/benchmark"
python3 -B auditor/reproduction/check_demo_http.py --demo-dir "$study_root/demo" \
  --report "$study_root/demo-http.json"
```

### Independent HL7 validation

The archived run used the HL7 Java Validator 7.0.8 with FHIR R4 4.0.1, US Core
6.1.0, and an offline package cache. A Bundle passed when it had zero
`error` or `fatal` diagnostics. The pass count was **200/325 before and after
repair**. All 25 Bundles with an applied Patient reference repair passed
both times. The run validated 350 distinct full Bundles and reused the
before-repair result for the 300 pairs with identical inputs. See the
[validation summary](experiment-prep/current-version/hl7/summary.json) and
[case results](experiment-prep/current-version/hl7/test-results.json).

To rerun the archived comparison, use revision `acaeba4`, which matches the
recorded source and input checksums. Supply Java on your PATH, the pinned
validator JAR and US Core package, and a directory with the populated
`.fhir/packages` cache. The validation summary records the required checksums
and package versions. The command below extracts the matching source and data
into a temporary directory.

```sh
hl7_root=$(mktemp -d /tmp/cbb7400-hl7.XXXXXX)
mkdir "$hl7_root/source"
git archive acaeba4 auditor experiment-prep | tar -xf - -C "$hl7_root/source"
python3 -B "$hl7_root/source/auditor/reproduction/validate_current_hl7.py" \
  --validator /path/to/validator_cli.jar \
  --us-core /path/to/us-core-6.1.0.tgz \
  --java-home /path/to/validator-home \
  --scratch "$hl7_root/scratch" \
  --output-dir "$hl7_root/results"
```

Uses publicly available data from the U.S. National Library of Medicine, NIH,
HHS. NLM assumes no responsibility for this product and does not endorse it.
