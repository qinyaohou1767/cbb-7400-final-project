"""Score the FHIR auditor against the frozen paired Synthea cases."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
from zipfile import ZipFile

from fhir_json import loads as loads_fhir, dumps as dumps_fhir
from fhir_auditor import audit_bundle, load_bundle


DATA_DIR = Path(__file__).resolve().parents[1] / "experiment-prep"
VARIANT_FILES = {
    "status": "invalid-status.json",
    "reference": "broken-patient-reference.json",
    "unit": "incompatible-unit.json",
}


def finding_key(finding):
    return finding.category, finding.resource_full_url, finding.json_pointer


def expected_key(case):
    expected = case["expected_issue"]
    target = case["target_resource"] if "target_resource" in case else case["observation"]
    return expected["category"], target["full_url"], expected["primary_json_pointer"]


def score_case(case, control_findings, variant_findings):
    """Match one new finding to the injection, preserving duplicate and extra findings."""
    existing = Counter(map(finding_key, control_findings))
    target = expected_key(case)
    matched = None
    false_positives = []
    for finding in variant_findings:
        key = finding_key(finding)
        if existing[key]:
            existing[key] -= 1
        elif key == target and matched is None:
            matched = finding
        else:
            false_positives.append(asdict(finding))

    expected = case["expected_issue"]
    return {
        "case_id": case["case_id"],
        "control_id": case["control_id"],
        "patient_id": case["patient_id"],
        "resource_full_url": target[1],
        "expected_issue": expected,
        "changes": case["changes"],
        "detected": matched is not None,
        "matched_finding": asdict(matched) if matched else None,
        "classification_matches": (
            (matched.severity, matched.issue_code, matched.kind)
            == (expected["severity"], expected["issue_code"], expected["kind"])
        ) if matched else None,
        "baseline_finding_count": len(control_findings),
        "false_positives": false_positives,
    }


def metrics(counts):
    tp, fp, fn = (counts[name] for name in ("tp", "fp", "fn"))
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
    }


def make_variant(source, case):
    """Apply the recorded replacements to a fresh parse of the original Bundle."""
    bundle = loads_fhir(source)
    observation = case["observation"]
    index = observation["entry_index"]
    entry = bundle["entry"][index]
    resource = entry["resource"]
    if (entry.get("fullUrl") != observation["full_url"] or resource.get("resourceType") != "Observation"
            or resource.get("id") != observation["resource_id"]):
        raise ValueError(f"Target Observation does not match for {case['case_id']}.")

    prefix = f"/entry/{index}/resource/"
    expected = case["expected_issue"]
    paths = [change["path"] for change in case["changes"]]
    if (paths != [expected["primary_json_pointer"], *expected["related_json_pointers"]]
            or len(paths) != len(set(paths)) or any(not path.startswith(prefix) for path in paths)):
        raise ValueError(f"Unexpected patch locations for {case['case_id']}.")

    for change in case["changes"]:
        path = change["path"]
        if change["op"] != "replace":
            raise ValueError(f"Unexpected patch operation for {case['case_id']} at {path}.")
        *ancestors, key = path[len(prefix):].split("/")
        parent = resource
        for step in ancestors:
            parent = parent[step]
        before = parent[key]
        if (not isinstance(before, str) or before != change["before"]
                or not isinstance(change["value"], str) or before == change["value"]):
            raise ValueError(f"Patch precondition failed for {case['case_id']} at {path}.")
        parent[key] = change["value"]
    return bundle


def group_cases(cases, split, metadata, catalog, patients):
    if len(cases) != metadata["case_count"] or len({case["case_id"] for case in cases}) != len(cases):
        raise ValueError(f"Case count or unique IDs do not match the frozen {split} split.")
    groups = defaultdict(list)
    for case in cases:
        case_id = case["case_id"]
        group, suffix = case_id.rsplit("-", 1)
        patient = patients[case["patient_id"]]
        rule = catalog[case["expected_issue"]["category"]]
        if (case["split"] != split or patient["split"] != split or case["control_id"] != f"{group}-original"
                or not re.fullmatch(fr"{split}-[0-9]+", group) or suffix != rule["case_suffix"]
                or case["source_bundle"] != patient["archive_member"]
                or case["source_bundle_sha256"] != patient["bundle_sha256"]
                or case["expected_target_issue_count"] != 1
                or case["expected_target_issue_count_in_original_at_this_location"] != 0):
            raise ValueError(f"Case {case_id} conflicts with the frozen {split} manifest.")
        groups[group].append(case)

    if (len(groups) != metadata["paired_control_count"]
            or len({case["patient_id"] for case in cases}) != len(groups)):
        raise ValueError(f"Pairing or distinct patient count does not match for {split}.")
    for group, paired in groups.items():
        categories = Counter(case["expected_issue"]["category"] for case in paired)
        identities = {(case["patient_id"], case["observation"]["full_url"]) for case in paired}
        if categories != Counter(dict.fromkeys(catalog, 1)) or len(identities) != 1:
            raise ValueError(f"Expected one Observation and one variant per category for {group}.")
    if len(groups) != metadata["cases_per_category"]:
        raise ValueError(f"Per-category case count does not match for {split}.")
    return groups


def evaluate(data_dir, split="development"):
    if split not in ("development", "test"):
        raise ValueError("Choose development or test.")
    source_paths = [Path(__file__), Path(__file__).with_name("fhir_auditor.py"),
                    Path(__file__).with_name("fhir_json.py")]
    for relative in ("observation_rules.py", "data/observation-rule-policy.json"):
        path = Path(__file__).parent / relative
        if path.exists():
            source_paths.append(path)
    code_hashes = {path.name: sha256(path.read_bytes()).hexdigest() for path in source_paths}
    manifest_bytes = (data_dir / "patient_split.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    metadata = manifest["case_selection"]["case_files"][split]
    labels = (data_dir / metadata["file"]).read_bytes()
    label_hash = sha256(labels).hexdigest()
    if label_hash != metadata["sha256"]:
        raise ValueError(f"Label checksum does not match the frozen {split} manifest.")
    cases = [json.loads(line) for line in labels.splitlines() if line.strip()]
    patient_rows = manifest["patients"]
    patients = {row["patient_id"]: row for row in patient_rows}
    split_counts = Counter(row["split"] for row in patient_rows)
    if len(patients) != len(patient_rows) or split_counts != manifest["split"]["counts"]:
        raise ValueError("Patient IDs or split counts in the manifest are inconsistent.")
    groups = group_cases(cases, split, metadata, manifest["rule_catalog"], patients)

    archive = data_dir / manifest["dataset"]["local_snapshot"]
    archive_hash = sha256(archive.read_bytes()).hexdigest()
    if archive_hash != manifest["dataset"]["sha256"]:
        raise ValueError("Synthea archive checksum does not match the frozen manifest.")

    baseline = {}
    per_category = defaultdict(Counter)
    case_results = []
    with ZipFile(archive) as bundles:
        for group, paired in groups.items():
            source = bundles.read(paired[0]["source_bundle"])
            if sha256(source).hexdigest() != paired[0]["source_bundle_sha256"]:
                raise ValueError(f"Original Bundle checksum does not match for {group}.")
            original = loads_fhir(source)
            patient_ids = [entry["resource"].get("id") for entry in original["entry"]
                           if entry.get("resource", {}).get("resourceType") == "Patient"]
            if patient_ids != [paired[0]["patient_id"]]:
                raise ValueError(f"Original Bundle Patient does not match for {group}.")
            if split == "development" and (data_dir / group / "original.json").read_bytes() != source:
                raise ValueError(f"Saved development original differs from the frozen source for {group}.")
            control_findings = audit_bundle(original)
            baseline[group] = [asdict(finding) for finding in control_findings]
            for case in paired:
                variant = make_variant(source, case)
                if split == "development":
                    suffix = case["case_id"].rsplit("-", 1)[1]
                    saved = load_bundle(data_dir / group / VARIANT_FILES[suffix])
                    # Compare independently of object key order while retaining
                    # the Decimal exponents preserved by the FHIR serializer.
                    preserved = lambda value: json.loads(dumps_fhir(value), parse_float=lambda token: ("decimal", token))
                    if preserved(saved) != preserved(variant):
                        raise ValueError(f"Saved development variant differs from its patch for {case['case_id']}.")
                    variant = saved
                result = score_case(case, control_findings, audit_bundle(variant))
                per_category[case["expected_issue"]["category"]]["tp" if result["detected"] else "fn"] += 1
                for finding in result["false_positives"]:
                    per_category[finding["category"]]["fp"] += 1
                case_results.append(result)

    if any(sha256(path.read_bytes()).hexdigest() != code_hashes[path.name] for path in source_paths):
        raise ValueError("Auditor or evaluator source changed during the run.")
    overall = Counter()
    for counts in per_category.values():
        overall.update(counts)
    return {
        "split": split,
        "manifest_sha256": sha256(manifest_bytes).hexdigest(),
        "source_archive_sha256": archive_hash,
        "label_sha256": label_hash,
        "auditor_source_sha256": code_hashes["fhir_auditor.py"],
        "evaluator_source_sha256": code_hashes["evaluate.py"],
        "source_hashes": code_hashes,
        "original_bundle_count": len(baseline),
        "variant_bundle_count": len(case_results),
        "baseline_finding_counts": {group: len(findings) for group, findings in sorted(baseline.items())},
        "baseline_findings": baseline,
        "scoring": "Subtract paired-control findings. Match one new finding by category, target fullUrl "
                   "and JSON Pointer within each case. Extra new findings count as false positives.",
        "overall_micro": metrics(overall),
        "per_category": {category: metrics(counts) for category, counts in sorted(per_category.items())},
        "false_positives": [{"case_id": result["case_id"], **finding}
                            for result in case_results for finding in result["false_positives"]],
        "false_negatives": [{key: result[key] for key in ("case_id", "patient_id", "resource_full_url",
                                                         "expected_issue", "changes")}
                            for result in case_results if not result["detected"]],
        "case_results": case_results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "test"), default="development")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR,
                        help="Directory containing the frozen split, source ZIP, and case labels")
    args = parser.parse_args()
    try:
        result = evaluate(args.data_dir, args.split)
    except (OSError, ValueError, KeyError, IndexError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
