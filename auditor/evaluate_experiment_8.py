"""Score Bundle-only repair against frozen variants and an independent FHIR R4 validator."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fhir_json import loads as loads_fhir, dumps as dumps_fhir
from evaluate import DATA_DIR, make_variant
from evaluate_experiment_7 import apply_case, source_bundle, source_hashes
from fhir_auditor import REFERENCE_RULE
from fhir_repair import repair_bundle


VALIDATOR_FLAGS = ["-version", "4.0.1", "-tx", "n/a", "-no-download", "-output", "json"]
VALIDATOR_RELEASE = "https://github.com/gofhir/validator/releases/tag/v2.2.0"
RELEASE_ARCHIVE_SHA256 = "0fa3e0ff94330c7bf099ea13b6a7c2f7c0dc3f8b334246c6f5d0a562ad2ebcab"
CASE_COUNTS = {"development": 5, "test": 25}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def load_cases(data_dir, split, inputs):
    previous = data_dir / ("development-validation/auditor-results.json"
                           if split == "development" else "test-results.json")
    extended = data_dir / "experiment-7" / f"{split}-results.json"
    old_results, new_results = (json.loads(path.read_bytes()) for path in (previous, extended))
    if any(inputs[key] != new_results[key] for key in ("manifest_sha256", "archive_sha256")):
        raise ValueError("The split or archive differs from the inputs used in experiment 7.")
    if any(inputs["source_hashes"][name] != value for name, value in new_results["source_hashes"].items()):
        raise ValueError("The existing auditor, vocabulary or mutation code differs from experiment 7.")
    label_sources = [
        (data_dir / f"{split}_cases.jsonl", old_results["label_sha256"], make_variant),
        (data_dir / "experiment-7" / f"{split}-cases.jsonl", new_results["case_labels_sha256"], apply_case),
    ]
    grouped = defaultdict(list)
    category_counts = Counter()
    case_ids = set()
    inputs["label_sha256"] = {}
    for path, expected, mutate in label_sources:
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != expected:
            raise ValueError(f"Frozen case labels differ in {path}.")
        inputs["label_sha256"][str(path.relative_to(data_dir))] = expected
        for line in raw.splitlines():
            case = json.loads(line)
            if case["split"] != split or case["case_id"] in case_ids:
                raise ValueError(f"Invalid split or duplicate case ID for {case['case_id']}.")
            case_ids.add(case["case_id"])
            category_counts[case["expected_issue"]["category"]] += 1
            grouped[case["patient_id"]].append((case, mutate))

    if len(category_counts) != 10 or set(category_counts.values()) != {CASE_COUNTS[split]}:
        raise ValueError(f"Unexpected cohort for {split}: {dict(category_counts)}.")
    return grouped


def target_path(pointer):
    match = re.fullmatch(r"/entry/(\d+)/resource/subject/reference", pointer)
    if not match:
        raise ValueError(f"Unexpected broken patient reference location: {pointer}.")
    return f"Bundle.entry[{match[1]}].resource.subject"


def summarize_validation(report, expression):
    errors = [issue for issue in report["issues"] if issue["severity"] in {"error", "fatal"}]
    if report["valid"] != (not errors):
        raise ValueError("Validator pass flag disagrees with the reported error severities.")
    summary = {key: report[key] for key in ("valid", "errors", "warnings", "info")}
    summary["example_errors"] = errors[:2]
    if expression:
        locations = {expression, f"{expression}.reference"}
        issues = [issue for issue in report["issues"]
                  if locations.intersection(issue.get("expression", []))
                  and (issue["severity"] in {"error", "fatal"}
                       or (issue["severity"] == "warning" and issue["code"] == "not-found"))]
        summary["target_reference_valid"] = not issues
        summary["target_reference_issues"] = issues
    return summary


def validation_batch(validator, jobs):
    command = [str(validator), *VALIDATOR_FLAGS, *(str(path) for _, _, _, path in jobs)]
    process = subprocess.run(command, capture_output=True, check=False, timeout=180,
                             env={**os.environ, "GOMAXPROCS": "2"})
    if process.returncode not in (0, 1):
        raise ValueError(f"Validator exited with {process.returncode}: {process.stderr.decode()[-1500:]}")
    reports = json.loads(process.stdout)
    if [report["resource"] for report in reports] != [str(path) for _, _, _, path in jobs]:
        raise ValueError("Validator report paths do not match its input files.")
    return [(index, stage, summarize_validation(report, expression))
            for (index, stage, expression, _), report in zip(jobs, reports)]


def validate_files(validator, jobs, case_results, workers):
    batches = [jobs[start:start + 6] for start in range(0, len(jobs), 6)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(validation_batch, validator, batch) for batch in batches]
        for number, future in enumerate(futures, 1):
            for index, stage, report in future.result():
                case_results[index]["validator"][stage] = report
            if number % 4 == 0 or number == len(batches):
                print(f"Independent validation: {number}/{len(batches)} batches.", flush=True)
    for case in case_results:
        validator_result = case["validator"]
        if not case["bundle_changed"]:
            validator_result["after"] = validator_result["before"]


def stage_case(directory, jobs, results, case, original, variant):
    repaired = repair_bundle(variant)
    expected = case["expected_issue"]
    category = expected["category"]
    pointer = expected["primary_json_pointer"]
    target = case.get("observation", case.get("target_resource"))
    expression = target_path(pointer) if category == REFERENCE_RULE.category else None
    attempted = bool(repaired.applied or repaired.failed)
    changed = repaired.bundle != variant
    exact = attempted and changed and repaired.bundle == original
    if changed != bool(repaired.applied):
        raise ValueError(f"Repair trace disagrees with output for {case['case_id']}.")
    declines = [decision for decision in repaired.declined
                if (decision["finding"]["category"], decision["finding"]["json_pointer"])
                == (category, pointer)]
    if not attempted and not declines:
        declines = [{"reason": "The auditor did not emit the annotated target finding."}]

    case_index = len(results)
    results.append({
        "case_id": case["case_id"], "patient_id": case["patient_id"],
        "category": category, "json_pointer": pointer, "resource": target,
        "injected_edits": case["changes"], "attempted": attempted, "bundle_changed": changed,
        "exact": exact, "applied": repaired.applied, "failed": repaired.failed, "declined": declines,
        "validator": {"after_reuses_before_for_unchanged_bundle": not changed},
    })
    stages = {"before": variant}
    if changed:
        stages["after"] = repaired.bundle
    for stage, bundle in stages.items():
        path = directory / f"{case_index:03d}-{stage}.json"
        with path.open("w", encoding="utf-8") as output:
            output.write(dumps_fhir(bundle))
        jobs.append((case_index, stage, expression, path))


def rate(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "rate": numerator / denominator if denominator else None}


def pass_rates(rows, field):
    return {stage: rate(sum(row["validator"][stage][field] for row in rows), len(rows))
            for stage in ("before", "after")}


def metrics(rows):
    attempts = [case for case in rows if case["attempted"]]
    reference_rows = [case for case in rows if case["category"] == REFERENCE_RULE.category]
    return {
        "coverage": rate(len(attempts), len(rows)),
        "exact_repair_rate": rate(sum(case["exact"] for case in attempts), len(attempts)),
        "abstained": len(rows) - len(attempts),
        "failed": sum(bool(case["failed"]) for case in rows),
        "incorrect": sum(case["bundle_changed"] and not case["exact"] for case in rows),
        "full_bundle_validation_pass_rate": pass_rates(rows, "valid"),
        "full_bundle_validation_pass_rate_among_attempts": pass_rates(attempts, "valid"),
        "target_reference_validation_pass_rate": pass_rates(reference_rows, "target_reference_valid"),
    }


def run(data_dir, split, validator, workers):
    source_dir = Path(__file__).resolve().parent
    code_hashes = source_hashes()
    code_hashes.update({name: digest(source_dir / name) for name in (
        "fhir_repair.py", "evaluate_experiment_8.py", "test_fhir_repair.py")})
    manifest_path = data_dir / "patient_split.json"
    manifest = json.loads(manifest_path.read_bytes())
    archive_path = data_dir / manifest["dataset"]["local_snapshot"]
    inputs = {"source_hashes": code_hashes, "manifest_sha256": digest(manifest_path),
              "archive_sha256": digest(archive_path)}
    if inputs["archive_sha256"] != manifest["dataset"]["sha256"]:
        raise ValueError("Synthea archive differs from the frozen manifest.")
    grouped = load_cases(data_dir, split, inputs)
    patients = {row["patient_id"]: row for row in manifest["patients"] if row["split"] == split}
    if len(patients) != manifest["split"]["counts"][split] or not grouped.keys() <= patients.keys():
        raise ValueError(f"The frozen patients do not match the {split} case labels.")

    validator_info = {
        "release": VALIDATOR_RELEASE, "release_archive_sha256": RELEASE_ARCHIVE_SHA256,
        "binary_sha256": digest(validator),
        "version_banner": subprocess.check_output([str(validator), "-v"], text=True).strip(),
        "flags": VALIDATOR_FLAGS, "platform": platform.platform(),
        "full_bundle_pass": "The independent FHIR R4 validator reports no errors or fatal issues.",
        "target_reference_pass": "At the exact Observation.subject path, no error, fatal issue or "
                                 "not-found warning is emitted by the independent validator.",
    }
    results, control_changes = [], []
    with TemporaryDirectory(prefix=f"fhir-repair-{split}-") as temp, ZipFile(archive_path) as archive:
        directory = Path(temp)
        jobs = []
        for patient_id, patient in patients.items():
            raw = source_bundle(archive, patient)
            original = loads_fhir(raw)
            control = repair_bundle(original)
            if control.applied or control.failed or original != control.bundle:
                control_changes.append({"patient_id": patient_id, "applied": control.applied,
                                        "failed": control.failed, "changed": original != control.bundle})
            for case, mutate in grouped.get(patient_id, ()):
                if case["source_bundle_sha256"] != patient["bundle_sha256"]:
                    raise ValueError(f"Unexpected original Bundle for {case['case_id']}.")
                stage_case(directory, jobs, results, case, original, mutate(raw, case))
        print(f"{split}: {len(results)} variants, {len(patients)} original controls, "
              f"{len(jobs)} full Bundles queued for independent validation.", flush=True)
        validate_files(validator, jobs, results, workers)

    categories = sorted({case["category"] for case in results})
    return {
        "experiment": 8, "split": split, "inputs": inputs, "validator": validator_info,
        "scoring": {"coverage": "Attempted variants / all injected variants.",
                    "exact_repair_rate": "Attempts restoring the entire parsed original / attempted variants.",
                    "unchanged_variants": "One validator run is reused for both stages if the Bundle is identical."},
        "original_bundle_count": len(patients), "paired_original_count": len(grouped),
        "original_controls_with_repair_activity": control_changes,
        "overall": metrics(results),
        "per_category": {category: metrics([case for case in results if case["category"] == category])
                         for category in categories},
        "failures": [case["case_id"] for case in results if case["failed"]],
        "incorrect_repairs": [case["case_id"] for case in results if case["bundle_changed"] and not case["exact"]],
        "case_results": sorted(results, key=lambda case: case["case_id"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", required=True, choices=tuple(CASE_COUNTS))
    parser.add_argument("--validator", type=Path, required=True, help="GoFHIR validator executable")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=3)
    args = parser.parse_args()
    output_dir = args.data_dir / "experiment-8"
    if args.split == "test":
        development = json.loads((output_dir / "development-results.json").read_bytes())
        reference = development["per_category"][REFERENCE_RULE.category]
        if (development["split"] != "development" or development["failures"]
                or development["incorrect_repairs"] or development["original_controls_with_repair_activity"]
                or reference["coverage"]["rate"] != 1 or reference["exact_repair_rate"]["rate"] != 1
                or reference["target_reference_validation_pass_rate"]["after"]["rate"] != 1):
            parser.error("The development results did not pass the repair safety gate.")
        if (any(digest(Path(__file__).resolve().with_name(name)) != development["inputs"]["source_hashes"][name]
                for name in ("fhir_repair.py", "evaluate_experiment_8.py", "test_fhir_repair.py"))
                or digest(args.validator) != development["validator"]["binary_sha256"]):
            parser.error("The repair, evaluator, tests or validator differ from the development run.")
    result = run(args.data_dir, args.split, args.validator.resolve(), args.workers)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"{args.split}-results.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    print(json.dumps(result["overall"], indent=2))
    print(f"Saved {path}")


if __name__ == "__main__":
    main()
