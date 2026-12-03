"""Check repair coverage and exact restoration for the current detection study.

This evaluates local repair behavior only. It does not run an independent FHIR
validator or imply new official HL7 pass rates.
"""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from evaluate import DATA_DIR
from evaluate_current import ROOT, apply_case, exact, source_hashes
from fhir_json import loads, dumps
from fhir_repair import repair_bundle


def hashes():
    result = source_hashes()
    for name in ("auditor/fhir_repair.py", "auditor/evaluate_current_repair.py"):
        result[name] = sha256((ROOT / name).read_bytes()).hexdigest()
    return result


def diff_paths(before, after, pointer=""):
    """Return changed JSON locations, retaining numeric representation differences."""
    if exact(before) == exact(after):
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        paths = []
        for key in sorted(before.keys() | after.keys()):
            child = pointer + "/" + key.replace("~", "~0").replace("/", "~1")
            paths.extend(diff_paths(before[key], after[key], child)
                         if key in before and key in after else [child])
        return paths
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        return [path for index, (left, right) in enumerate(zip(before, after))
                for path in diff_paths(left, right, f"{pointer}/{index}")]
    return [pointer]


def summarize(rows):
    attempted = sum(row["attempted"] for row in rows)
    restored = sum(row["attempted"] and row["exact_original_restored"] for row in rows)
    return {
        "variant_count": len(rows), "attempted_cases": attempted,
        "applied_cases": sum(bool(row["applied"]) for row in rows),
        "failed_cases": sum(bool(row["failed"]) for row in rows),
        "manual_review_cases": sum(not row["attempted"] for row in rows),
        "coverage": attempted / len(rows) if rows else None,
        "exact_original_restored": restored,
        "exact_repair_rate": restored / attempted if attempted else None,
        "applied_without_exact_restoration": sum(bool(row["applied"]) and not row["exact_original_restored"] for row in rows),
    }


def repair_policy_checks(rows):
    """Gate this frozen injection study against loss or expansion of repair scope."""
    expected = [row for row in rows if row["category"] == "broken_patient_reference"]
    other = [row for row in rows if row["category"] != "broken_patient_reference"]
    restored = [row for row in expected if row["attempted"] and row["applied"]
                and not row["failed"] and row["exact_original_restored"]]
    return {
        "expected_repair_category": "broken_patient_reference",
        "expected_repair_cases": len(expected),
        "expected_repair_cases_restored": len(restored),
        "all_expected_repairs_restored": bool(expected) and len(restored) == len(expected),
        "other_categories_unattempted": all(not row["attempted"] for row in other),
    }


def _evidence_name(path):
    # pathlib.is_relative_to is unavailable in Python 3.8, used on some machines.
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def evaluate(split, directory):
    code = hashes()
    detection_path = directory / f"{split}-results.json"
    detection_raw = detection_path.read_bytes()
    evidence_bytes = {detection_path: detection_raw}
    detection = loads(detection_raw)
    if detection["source_hashes"] != source_hashes() or not detection["acceptance_passed"]:
        raise ValueError("Run successful current-version detection for this source before repair evaluation.")
    if split == "test":
        development_path = directory / "development-repair-results.json"
        development_raw = development_path.read_bytes()
        evidence_bytes[development_path] = development_raw
        development = loads(development_raw)
        if development["source_hashes"] != code or not development["acceptance_passed"]:
            raise ValueError("Run successful development repair evaluation with the same source first.")
    manifest_path = DATA_DIR / "patient_split.json"
    manifest_raw = manifest_path.read_bytes()
    evidence_bytes[manifest_path] = manifest_raw
    manifest = json.loads(manifest_raw)
    archive_path = DATA_DIR / manifest["dataset"]["local_snapshot"]
    if (sha256(manifest_raw).hexdigest() != detection["manifest_sha256"]
            or sha256(archive_path.read_bytes()).hexdigest() != detection["archive_sha256"]):
        raise ValueError("Detection evidence belongs to different source data.")
    label_paths = [DATA_DIR / ("development_cases.jsonl" if split == "development" else "test_cases.jsonl"),
                   DATA_DIR / "experiment-7" / f"{split}-cases.jsonl",
                   directory / f"{split}-cases.jsonl"]
    label_bytes = {path: path.read_bytes() for path in label_paths}
    evidence_bytes.update(label_bytes)
    labels = {_evidence_name(path): sha256(raw).hexdigest() for path, raw in label_bytes.items()}
    cases = [loads(line) for raw in label_bytes.values() for line in raw.splitlines() if line.strip()]
    detection_rows = {row["case_id"]: row for row in detection["case_results"]}
    if len(cases) != len(detection_rows) or {row["case_id"] for row in cases} != set(detection_rows):
        raise ValueError("Repair labels do not match current detection case IDs.")
    patients = {p["patient_id"]: p for p in manifest["patients"] if p["split"] == split}
    grouped = defaultdict(list)
    for case in cases:
        patient = patients.get(case["patient_id"])
        scored = detection_rows[case["case_id"]]
        if (patient is None or case["split"] != split
                or case["source_bundle"] != patient["archive_member"]
                or case["source_bundle_sha256"] != patient["bundle_sha256"]
                or exact(case["changes"]) != exact(scored["changes"])
                or case["expected_issue"] != scored["expected_issue"]):
            raise ValueError("Case data or edits differ from detection evidence.")
        grouped[case["patient_id"]].append(case)
    rows, controls = [], []
    with ZipFile(archive_path) as archive:
        for patient_id, patient in patients.items():
            raw = archive.read(patient["archive_member"])
            if sha256(raw).hexdigest() != patient["bundle_sha256"]:
                raise ValueError("Original Bundle checksum differs.")
            original = loads(raw)
            original_exact = exact(original)
            control = repair_bundle(original)
            controls.append({"patient_id": patient_id, "applied_count": len(control.applied),
                             "failed_count": len(control.failed), "declined_count": len(control.declined),
                             "input_unchanged": exact(original) == original_exact,
                             "output_unchanged": exact(control.bundle) == original_exact})
            for case in grouped[patient_id]:
                variant = apply_case(raw, case)
                before = exact(variant)
                result = repair_bundle(variant)
                if exact(variant) != before:
                    raise ValueError("Repair mutated the input Bundle.")
                serialized = loads(dumps(result.bundle))
                if exact(serialized) != exact(result.bundle):
                    raise ValueError("Repair serialization changed Decimal precision.")
                changed = diff_paths(variant, serialized)
                applied_paths = sorted(repair["json_pointer"] for repair in result.applied)
                if sorted(changed) != applied_paths:
                    raise ValueError("Repair changed fields outside its applied trace.")
                rows.append({"case_id": case["case_id"], "patient_id": patient_id,
                             "category": case["expected_issue"]["category"],
                             "attempted": bool(result.applied or result.failed),
                             "applied": result.applied, "failed": result.failed,
                             "declined_count": len(result.declined),
                             "changed_paths": changed,
                             "exact_original_restored": exact(serialized) == original_exact,
                             "input_unchanged": True, "decimal_precision_verified": True})
    if code != hashes():
        raise ValueError("Source changed during repair evaluation.")
    if any(path.read_bytes() != raw for path, raw in evidence_bytes.items()):
        raise ValueError("Detection, labels or manifest changed during repair evaluation.")
    if sha256(archive_path.read_bytes()).hexdigest() != detection["archive_sha256"]:
        raise ValueError("Source archive changed during repair evaluation.")
    by_category = {category: summarize([row for row in rows if row["category"] == category])
                   for category in sorted({row["category"] for row in rows})}
    summary = summarize(rows)
    policy_checks = repair_policy_checks(rows)
    return {
        "evaluation": "current-observation-v1-repair", "split": split,
        "run_at_utc": datetime.now(timezone.utc).isoformat(), "source_hashes": code,
        "detection_sha256": sha256(detection_raw).hexdigest(),
        "label_sha256": labels, "overall": summary, "per_category": by_category,
        "repair_policy_checks": policy_checks,
        "original_controls": controls,
        "acceptance_passed": (summary["failed_cases"] == 0
                              and summary["applied_without_exact_restoration"] == 0
                              and policy_checks["all_expected_repairs_restored"]
                              and policy_checks["other_categories_unattempted"]
                              and all(row["input_unchanged"] and row["output_unchanged"]
                                      and row["applied_count"] == 0 and row["failed_count"] == 0 for row in controls)),
        "interpretation": "Coverage counts cases with an applied or failed repair attempt. Exact restoration compares the whole Bundle to its original, including Decimal tuples, ignoring whitespace and object key order. Background warnings may still require manual review. No independent HL7 validation was run in this continuation.",
        "case_results": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "test"), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    path = args.output_dir / f"{args.split}-repair-results.json"
    if path.exists():
        parser.error("Output already exists; preserve it and use a new study directory.")
    try:
        result = evaluate(args.split, args.output_dir.resolve())
        with path.open("x", encoding="utf-8") as output:
            output.write(dumps(result) + "\n")
    except (OSError, ValueError, KeyError, IndexError) as exc:
        parser.error(str(exc))
    print(json.dumps({"split": args.split, **result["overall"], "acceptance_passed": result["acceptance_passed"]}, indent=2))
    if not result["acceptance_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
