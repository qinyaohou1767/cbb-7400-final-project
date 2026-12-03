"""Reproduce the current 13-rule detection, control-alert and runtime evaluation.

Historical results and labels are read-only. Run development successfully before
test; the test set has been accessed in previous project work and is not an
untouched holdout. Reserve patients are never used here.
"""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import platform
import random
import statistics
import subprocess
import sys
from time import perf_counter_ns
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZipFile

from evaluate import DATA_DIR, metrics, score_case
from fhir_auditor import audit_bundle, to_operation_outcome
from fhir_json import loads as loads_fhir, dumps as dumps_fhir
from observation_rules import is_laboratory, has_usable_loinc, duplicate_key, negative_glucose


ROOT = Path(__file__).resolve().parents[1]
SEED = 7400
NEW_RULES = {
    "missing_observation_loinc": ("/code", "business-rule"),
    "duplicate_observation": ("", "duplicate"),
    "implausible_observation_value": ("/valueQuantity/value", "value"),
}
PER_CATEGORY = {"development": 5, "test": 25}
LOCAL_SYSTEM = "https://cbb7400.example/fhir/CodeSystem/local-lab-tests"
ABSENT = {"$absent": True}


def exact(value):
    """An order-independent JSON fingerprint retaining Decimal representation."""
    if isinstance(value, Decimal):
        return ("decimal", value.as_tuple())
    if isinstance(value, dict):
        return ("object", tuple(sorted((k, exact(v)) for k, v in value.items())))
    if isinstance(value, list):
        return ("array", tuple(map(exact, value)))
    return (type(value).__name__, value)


def source_hashes():
    names = ["auditor/evaluate_current.py", "auditor/evaluate.py", "auditor/evaluate_experiment_7.py",
             "auditor/fhir_auditor.py", "auditor/fhir_json.py", "auditor/observation_rules.py",
             "auditor/data/observation-rule-policy.json", "auditor/data/rxnorm-rxcuis.txt.gz",
             "auditor/data/rxnorm-source.json", "auditor/test_fhir_json.py"]
    return {name: sha256((ROOT / name).read_bytes()).hexdigest() for name in names}


def rank(*parts):
    return sha256(("7400|current-observation-v1|" + "|".join(parts)).encode()).hexdigest()


def patch_parent(bundle, pointer):
    if not pointer.startswith("/"):
        raise ValueError("Patch must use an absolute JSON Pointer.")
    *parts, last = [p.replace("~1", "/").replace("~0", "~") for p in pointer[1:].split("/")]
    parent = bundle
    for part in parts:
        parent = parent[int(part)] if isinstance(parent, list) else parent[part]
    key = int(last) if isinstance(parent, list) else last
    return parent, key


def apply_case(raw, case):
    """Apply recorded edits to a fresh source and prove all other values survive."""
    original = loads_fhir(raw)
    if sha256(raw).hexdigest() != case["source_bundle_sha256"]:
        raise ValueError("Case source checksum differs.")
    patient_ids = [e["resource"].get("id") for e in original["entry"]
                   if e.get("resource", {}).get("resourceType") == "Patient"]
    if patient_ids != [case["patient_id"]]:
        raise ValueError("Case source patient differs.")
    target = case.get("observation", case.get("target_resource"))
    variant = loads_fhir(raw)
    added = [e for e in case["changes"] if e["op"] == "add"]
    if not added:
        entry = original["entry"][target["entry_index"]]
        resource = entry["resource"]
        if (entry.get("fullUrl") != target["full_url"] or resource.get("id") != target["resource_id"]
                or resource.get("resourceType") != target.get("resource_type", "Observation")):
            raise ValueError("Case target identity differs.")
    inverse = []
    for edit in case["changes"]:
        parent, key = patch_parent(variant, edit["path"])
        if edit["op"] == "add":
            if (len(case["changes"]) != 1 or not isinstance(parent, list) or parent is not variant["entry"]
                    or key != len(parent) or edit.get("before") != ABSENT):
                raise ValueError("Only one explicit new trailing Bundle entry may be added.")
            new = deepcopy(edit["value"])
            full_url = new.get("fullUrl")
            resource = new.get("resource", {})
            if (not full_url or full_url in {e.get("fullUrl") for e in parent}
                    or resource.get("id") in {e.get("resource", {}).get("id") for e in parent}
                    or full_url != target["full_url"] or resource.get("id") != target["resource_id"]
                    or target["entry_index"] != key or resource.get("resourceType") != "Observation"):
                raise ValueError("Added Observation identity is missing, colliding or inconsistent.")
            parent.append(new)
            inverse.append((edit["path"], "remove", None))
        else:
            if exact(parent[key]) != exact(edit["before"]):
                raise ValueError("Recorded patch before value differs.")
            inverse.append((edit["path"], "restore", deepcopy(parent[key])))
            if edit["op"] == "replace" and exact(edit["before"]) != exact(edit["value"]):
                parent[key] = deepcopy(edit["value"])
            elif edit["op"] == "remove" and not isinstance(parent, list):
                del parent[key]
            else:
                raise ValueError("Unsupported or ineffective patch.")
    # The JSON actually passed into detection must preserve all decimal tuples.
    serialized = dumps_fhir(variant)
    restored = loads_fhir(serialized)
    if exact(restored) != exact(variant):
        raise ValueError("Variant serialization changed decimal precision.")
    restored_original = deepcopy(restored)
    for pointer, operation, value in reversed(inverse):
        parent, key = patch_parent(restored_original, pointer)
        if operation == "remove":
            del parent[key]
        else:
            parent[key] = value
    if exact(restored_original) != exact(original):
        raise ValueError("Changes escaped the recorded injection locations.")
    return restored


def candidate(patient, entry, index, category, changes, target=None):
    suffix, issue_code = NEW_RULES[category]
    resource = entry["resource"]
    target = target or {"entry_index": index, "resource_type": "Observation",
                        "resource_id": resource["id"], "full_url": entry["fullUrl"]}
    return {
        "split": patient["split"], "patient_id": patient["patient_id"],
        "source_bundle": patient["archive_member"], "source_bundle_sha256": patient["bundle_sha256"],
        "target_resource": target, "changes": changes,
        "expected_issue": {"category": category, "severity": "warning", "issue_code": issue_code,
                           "kind": "project-data-quality",
                           "primary_json_pointer": f"/entry/{target['entry_index']}/resource{suffix}"},
    }


def candidates(patient, bundle):
    best = {}
    entries = bundle["entry"]
    for index, entry in enumerate(entries):
        resource = entry.get("resource", {})
        if resource.get("resourceType") != "Observation" or not entry.get("fullUrl") or not resource.get("id"):
            continue
        prefix = f"/entry/{index}/resource"
        choices = []
        if is_laboratory(resource) and has_usable_loinc(resource):
            before = resource["code"]
            local = deepcopy(before)
            for coding in local.get("coding", []):
                if isinstance(coding, dict) and coding.get("system") == "http://loinc.org":
                    coding["system"] = LOCAL_SYSTEM
            choices.append(candidate(patient, entry, index, "missing_observation_loinc",
                                     [{"op": "replace", "path": prefix + "/code", "before": before, "value": local}]))
        if duplicate_key(resource) is not None:
            copy_entry = deepcopy(entry)
            identity = str(uuid5(NAMESPACE_URL, f"cbb7400|current-observation-v1|{patient['patient_id']}|{resource['id']}"))
            copy_entry["fullUrl"] = "urn:uuid:" + identity
            copy_entry["resource"]["id"] = identity
            request = copy_entry.get("request", {})
            if request.get("url") == "Observation/" + resource["id"]:
                request["url"] = "Observation/" + identity
            target = {"entry_index": len(entries), "resource_type": "Observation", "resource_id": identity,
                      "full_url": copy_entry["fullUrl"]}
            choices.append(candidate(patient, entry, index, "duplicate_observation",
                                     [{"op": "add", "path": f"/entry/{len(entries)}", "before": ABSENT,
                                       "value": copy_entry}], target))
        quantity = resource.get("valueQuantity", {})
        value = quantity.get("value")
        if isinstance(value, (int, Decimal)) and not isinstance(value, bool) and value >= 0:
            negative = deepcopy(resource)
            negative["valueQuantity"]["value"] = Decimal("-1.00")
            if negative_glucose(negative):
                choices.append(candidate(patient, entry, index, "implausible_observation_value",
                                         [{"op": "replace", "path": prefix + "/valueQuantity/value",
                                           "before": value, "value": Decimal("-1.00")}]))
        for option in choices:
            category = option["expected_issue"]["category"]
            order = rank(category, patient["patient_id"], entry["fullUrl"])
            if category not in best or order < best[category][0]:
                best[category] = (order, option)
    return {category: option for category, (_, option) in best.items()}


def select_cases(pool, split):
    cases = []
    for category in NEW_RULES:
        available = [patient[category] for patient in pool if category in patient]
        available.sort(key=lambda row: rank(split, category, row["patient_id"]))
        if len(available) < PER_CATEGORY[split]:
            raise ValueError(f"Insufficient eligible patients for {split}/{category}: {len(available)}.")
        for number, case in enumerate(available[:PER_CATEGORY[split]], 1):
            cases.append({"case_id": f"{split}-current-{category}-{number:02d}",
                          "control_id": f"{split}-{case['patient_id']}-original", **case})
    return cases


def verify_gate(output_dir, split, hashes, manifest_digest, archive_digest):
    if split != "test":
        return
    path = output_dir / "development-results.json"
    if not path.exists():
        raise ValueError("Run development successfully in this output directory before test.")
    development = loads_fhir(path.read_bytes())
    if (development["source_hashes"] != hashes or development["manifest_sha256"] != manifest_digest
            or development["archive_sha256"] != archive_digest or not development["acceptance_passed"]):
        raise ValueError("Development evidence is unsuccessful or belongs to different source/data hashes.")


def summarize(results):
    counts = defaultdict(Counter)
    for row in results:
        category = row["expected_issue"]["category"]
        counts[category]["tp" if row["detected"] else "fn"] += 1
        for finding in row["false_positives"]:
            counts[finding["category"]]["fp"] += 1
    total = Counter()
    for value in counts.values():
        total.update(value)
    return {"overall_micro": metrics(total), "per_category": {k: metrics(v) for k, v in sorted(counts.items())}}


def run(split, output_dir, benchmark=False):
    hashes = source_hashes()
    manifest_raw = (DATA_DIR / "patient_split.json").read_bytes()
    manifest = json.loads(manifest_raw)
    manifest_digest = sha256(manifest_raw).hexdigest()
    archive_path = DATA_DIR / manifest["dataset"]["local_snapshot"]
    archive_digest = sha256(archive_path.read_bytes()).hexdigest()
    if archive_digest != manifest["dataset"]["sha256"]:
        raise ValueError("Frozen archive checksum differs from manifest.")
    verify_gate(output_dir, split, hashes, manifest_digest, archive_digest)
    patients = [row for row in manifest["patients"] if row["split"] == split]
    if len(patients) != manifest["split"]["counts"][split]:
        raise ValueError("Unexpected source patient count.")
    patient_index = {p["patient_id"]: p for p in patients}
    # Read the original labels without regenerating their historical selection.
    frozen_paths = [DATA_DIR / ("development_cases.jsonl" if split == "development" else "test_cases.jsonl"),
                    DATA_DIR / "experiment-7" / f"{split}-cases.jsonl"]
    frozen = []
    label_hashes = {}
    for path in frozen_paths:
        raw = path.read_bytes()
        label_hashes[str(path.relative_to(ROOT))] = sha256(raw).hexdigest()
        frozen.extend(loads_fhir(line) for line in raw.splitlines() if line.strip())
    metadata = manifest["case_selection"]["case_files"][split]
    if label_hashes[str(frozen_paths[0].relative_to(ROOT))] != metadata["sha256"]:
        raise ValueError("Frozen base labels differ from manifest.")
    historical = loads_fhir((DATA_DIR / "experiment-7" / f"{split}-results.json").read_bytes())
    # The historical file has no label hash. Independently assert its selection
    # and exact edits against the archived case_results, rather than old code hashes.
    old_cases = {r["case_id"]: r for r in historical["case_results"]}
    extended = frozen[metadata["case_count"]:]
    if (len(frozen) != 10 * PER_CATEGORY[split] or len(extended) != 7 * PER_CATEGORY[split]
            or len({case["case_id"] for case in frozen}) != len(frozen)):
        raise ValueError("Unexpected frozen label count or repeated case identity.")
    for case in extended:
        old = old_cases.get(case["case_id"])
        if (old is None or exact(case["changes"]) != exact(old["changes"])
                or exact(case["expected_issue"]) != exact(old["expected_issue"])
                or case["target_resource"]["full_url"] != old["resource_full_url"]):
            raise ValueError("Frozen experiment-7 truth differs from archived evidence.")
    sources, controls, control_rows, pool, fixture_rows = {}, {}, [], [], []
    with ZipFile(archive_path) as archive:
        for patient in patients:
            patient_id = patient["patient_id"]
            raw = archive.read(patient["archive_member"])
            if sha256(raw).hexdigest() != patient["bundle_sha256"]:
                raise ValueError("Patient source checksum differs.")
            bundle = loads_fhir(raw)
            if [e["resource"].get("id") for e in bundle["entry"] if e.get("resource", {}).get("resourceType") == "Patient"] != [patient_id]:
                raise ValueError("Unexpected Patient identity in original Bundle.")
            findings = audit_bundle(bundle)
            resources = [e["resource"] for e in bundle["entry"] if "resource" in e]
            observations = [r for r in resources if r.get("resourceType") == "Observation"]
            controls[patient_id] = findings
            sources[patient_id] = raw
            pool.append(candidates(patient, bundle))
            control_rows.append({"patient_id": patient_id, "source_bundle": patient["archive_member"],
                                 "source_bundle_sha256": patient["bundle_sha256"],
                                 "resource_count": len(resources), "observation_count": len(observations),
                                 "laboratory_observation_count": sum(is_laboratory(r) for r in observations),
                                 "duplicate_eligible_observation_count": sum(duplicate_key(r) is not None for r in observations),
                                 "finding_count": len(findings), "findings": [asdict(f) for f in findings]})
            fixture_rows.append({"patient_id": patient_id, "resource_count": len(resources), "byte_count": len(raw)})
        new_cases = select_cases(pool, split)
        case_results = []
        for case in frozen + new_cases:
            patient = patient_index.get(case["patient_id"])
            if (patient is None or case["split"] != split or case["source_bundle"] != patient["archive_member"]
                    or case["source_bundle_sha256"] != patient["bundle_sha256"]):
                raise ValueError("Case patient/split/source identity differs from frozen manifest.")
            variant = apply_case(sources[case["patient_id"]], case)
            result = score_case(case, controls[case["patient_id"]], audit_bundle(variant))
            result["truth_origin"] = "new-observation-v1" if case in new_cases else "historical-frozen"
            result["serialized_precision_verified"] = True
            case_results.append(result)
    totals = Counter()
    by_category = Counter()
    for control in control_rows:
        totals.update({key: control[key] for key in ("resource_count", "observation_count", "laboratory_observation_count", "duplicate_eligible_observation_count", "finding_count")})
        by_category.update(f["category"] for f in control["findings"])
    alert_rate = 100 * totals["finding_count"] / totals["resource_count"] if totals["resource_count"] else None
    scores = summarize(case_results)
    timing_result, timing_rows = benchmark_current(sources, fixture_rows) if benchmark else (None, [])
    if source_hashes() != hashes:
        raise ValueError("Source or policy changed during evaluation.")
    result = {
        "evaluation": "current-observation-v1", "run_at_utc": datetime.now(timezone.utc).isoformat(), "split": split,
        "source_hashes": hashes, "manifest_sha256": manifest_digest, "archive_sha256": archive_digest,
        "historical_label_hashes": label_hashes, "selection_seed": SEED,
        "protocol": {"new_cases_per_category": PER_CATEGORY[split], "historical_variants": len(frozen),
                     "new_variants": len(new_cases), "development_before_test": True, "reserve_used": False,
                     "test_access_disclosure": "The test patients and historical cases were used in earlier project experiments. This is a version regression and controlled-injection evaluation, not an untouched clinical holdout.",
                     "scoring": "Subtract paired original findings by category/fullUrl/pointer; match one expected new finding, count each extra as an injection-benchmark FP. Background alerts require review and are not assumed false positives.",
                     "new_truth": "Independent original copies; missing LOINC replaces laboratory concept coding systems, duplicate appends equal clinical payload with a new resource identity, negative glucose replaces only value with -1.00. Deterministic SHA256 selection with one patient per category case."},
        "variant_bundle_count": len(case_results), **scores,
        "new_rule_scores": summarize([r for r in case_results if r["truth_origin"] == "new-observation-v1"]),
        "classification_mismatch_count": sum(r["classification_matches"] is False for r in case_results),
        "acceptance_passed": all(r["detected"] and not r["false_positives"] and r["classification_matches"] for r in case_results),
        "background": {"original_bundle_count": len(control_rows), **dict(totals),
                       "bundles_with_findings": sum(row["finding_count"] > 0 for row in control_rows),
                       "findings_per_100_resources": alert_rate, "by_category": dict(by_category),
                       "interpretation": "All alerts on unmodified synthetic controls are background alerts. Their correctness has not been established by these counts.",
                       "controls": control_rows},
        "benchmark": timing_result, "case_results": case_results,
    }
    return new_cases, result, timing_rows


def benchmark_current(sources, fixture_rows):
    ordered = sorted(fixture_rows, key=lambda row: (row["resource_count"], row["byte_count"], row["patient_id"]))
    middle = (len(ordered) - 5) // 2
    chosen = {"small": ordered[:5], "medium": ordered[middle:middle + 5], "large": ordered[-5:]}
    fixtures = [(size, row) for size, rows in chosen.items() for row in rows]
    def timed(raw):
        start = perf_counter_ns()
        outcome = to_operation_outcome(audit_bundle(loads_fhir(raw)))
        json.dumps(outcome, ensure_ascii=False, allow_nan=False)
        return (perf_counter_ns() - start) / 1_000_000
    for _, row in fixtures:
        for _ in range(3):
            timed(sources[row["patient_id"]])
    rng = random.Random(SEED)
    timings = []
    for repetition in range(10):
        sequence = list(fixtures)
        rng.shuffle(sequence)
        for size, row in sequence:
            timings.append({"size": size, **row, "repetition": repetition + 1,
                            "milliseconds": timed(sources[row["patient_id"]])})
    bins = {}
    for size in chosen:
        values = [r["milliseconds"] for r in timings if r["size"] == size]
        bins[size] = {"fixtures": chosen[size], "timing_count": len(values),
                      "mean_ms": statistics.mean(values),
                      "p95_ms": statistics.quantiles(values, n=100, method="inclusive")[94]}
    hardware = {"python": sys.version, "platform": platform.platform(), "machine": platform.machine(), "processor": platform.processor()}
    if sys.platform == "darwin":
        for name in ("hw.model", "hw.memsize", "hw.ncpu", "machdep.cpu.brand_string"):
            query = subprocess.run(["sysctl", "-n", name], capture_output=True, text=True)
            hardware[name] = query.stdout.strip() if query.returncode == 0 else "unavailable"
    return {"hardware": hardware, "warmups_per_fixture": 3, "repetitions_per_fixture": 10,
            "timing_scope": "In-memory UTF-8 JSON parse with Decimal, current audit, OperationOutcome construction and JSON serialization; excludes disk/ZIP, process startup, browser and Java Validator.",
            "selection": "Sort split patients by resource_count, byte_count, patient_id; 5 smallest, 5 central, 5 largest.",
            "p95_method": "inclusive linear interpolation",
            "sampling_note": "Each bin has repeated measurements from five fixed patient Bundles, not 50 independent patients.",
            "bins": bins}, timings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "test"), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--benchmark", action="store_true")
    args = parser.parse_args()
    prefix = args.output_dir / args.split
    paths = [Path(str(prefix) + suffix) for suffix in ("-cases.jsonl", "-results.json", "-timings.jsonl")]
    if any(path.exists() for path in paths):
        parser.error("Output already exists; use a new directory to preserve evaluation evidence.")
    try:
        cases, result, timings = run(args.split, args.output_dir, args.benchmark)
    except (ValueError, OSError, KeyError, IndexError) as exc:
        parser.error(str(exc))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    # Serialize all outputs before committing them; no partial result on data errors.
    rendered = ["".join(dumps_fhir(case) + "\n" for case in cases), dumps_fhir(result) + "\n",
                "".join(json.dumps(row) + "\n" for row in timings)]
    for path, content in zip(paths, rendered):
        with path.open("x", encoding="utf-8") as destination:
            destination.write(content)
    print(json.dumps({"split": args.split, "variants": result["variant_bundle_count"],
                      "acceptance_passed": result["acceptance_passed"], **result["overall_micro"]}, indent=2))
    if not result["acceptance_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
