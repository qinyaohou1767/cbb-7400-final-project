"""Generate and score the paired MedicationRequest and Encounter cases."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZipFile

from fhir_json import loads as loads_fhir
from evaluate import DATA_DIR, metrics, score_case
from fhir_auditor import RXNORM_CODES, RXNORM_SYSTEM, audit_bundle, rxnorm_codes


RULES = {
    "missing_medication_rxnorm": ("warning", "business-rule", "project-data-quality"),
    "unknown_medication_rxcui": ("warning", "code-invalid", "project-data-quality"),
    "broken_medication_reference": ("error", "not-found", "bundle-reference-integrity"),
    "wrong_medication_reference_target": ("error", "structure", "fhir-r4-conformance"),
    "missing_encounter_status": ("error", "required", "fhir-r4-conformance"),
    "missing_encounter_class": ("error", "required", "fhir-r4-conformance"),
    "reversed_encounter_period": ("error", "invariant", "fhir-r4-conformance"),
}
RXNORM_CATEGORIES = {"missing_medication_rxnorm", "unknown_medication_rxcui"}
LOCAL_DRUG_SYSTEM = "https://cbb7400.example/fhir/CodeSystem/local-medications"
PER_CATEGORY = {"development": 5, "test": 25}
SEED = 7400


def rank(*parts):
    return sha256(f"{SEED}|experiment-7|{'|'.join(parts)}".encode()).hexdigest()


def patch(path, before, value=None, remove=False):
    if remove:
        return {"op": "remove", "path": path, "before": before}
    return {"op": "replace", "path": path, "before": before, "value": value}


def candidate(patient, entries, index, category, representation, expected_suffix, change, request_index=None):
    entry = entries[index]
    resource = entry["resource"]
    severity, issue_code, kind = RULES[category]
    result = {
        "patient_id": patient["patient_id"], "source_bundle": patient["archive_member"],
        "source_bundle_sha256": patient["bundle_sha256"], "split": patient["split"],
        "representation": representation,
        "target_resource": {"entry_index": index, "resource_type": resource["resourceType"],
                            "resource_id": resource["id"], "full_url": entry["fullUrl"]},
        "changes": [change],
        "expected_issue": {"category": category, "severity": severity, "issue_code": issue_code,
                           "kind": kind, "primary_json_pointer": f"/entry/{index}/resource{expected_suffix}"},
    }
    if request_index is not None:
        result["medication_request_full_url"] = entries[request_index]["fullUrl"]
    return result


def eligible_cases(bundle, patient, known_codes, unknown_code):
    entries = bundle["entry"]
    url_index = {entry["fullUrl"]: i for i, entry in enumerate(entries) if "fullUrl" in entry and "resource" in entry}
    patient_entry = url_index[patient["patient_full_url"]]
    if (bundle["type"] != "transaction" or entries[patient_entry]["resource"].get("id") != patient["patient_id"]):
        raise ValueError("Study source is not the expected original transaction Bundle.")

    best = {}

    def consider(result):
        category = result["expected_issue"]["category"]
        mode = result["representation"]
        key = category, mode
        order = rank(patient["patient_id"], category, mode, result["target_resource"]["full_url"])
        if key not in best or order < best[key][0]:
            best[key] = (order, result)

    for index, entry in enumerate(entries):
        resource = entry.get("resource", {})
        if not entry.get("fullUrl") or not resource.get("id"):
            continue
        prefix = f"/entry/{index}/resource"
        if resource.get("resourceType") == "MedicationRequest":
            concept = resource.get("medicationCodeableConcept")
            target, mode, suffix = index, "inline", "/medicationCodeableConcept"
            if not isinstance(concept, dict):
                medication = resource.get("medicationReference")
                reference = medication.get("reference") if isinstance(medication, dict) else None
                if not isinstance(reference, str) or not reference.startswith("urn:uuid:"):
                    continue
                target = url_index.get(reference)
                if target is None or entries[target]["resource"].get("resourceType") != "Medication":
                    continue
                identity = f"urn:cbb7400:experiment-7:missing-medication:{patient['patient_id']}:{resource['id']}"
                missing = f"urn:uuid:{uuid5(NAMESPACE_URL, identity)}"
                if missing in url_index:
                    raise ValueError("Injected dangling medication reference already exists.")
                path = f"{prefix}/medicationReference/reference"
                for category, new in (("broken_medication_reference", missing),
                                      ("wrong_medication_reference_target", patient["patient_full_url"])):
                    consider(candidate(patient, entries, index, category, "reference", "/medicationReference/reference",
                                       patch(path, reference, new)))
                concept = entries[target]["resource"].get("code", {})
                mode, suffix = "reference", "/code"

            codings = concept.get("coding") if isinstance(concept, dict) else None
            if not isinstance(codings, list):
                continue
            rx = [(i, coding) for i, coding in enumerate(codings)
                  if isinstance(coding, dict) and coding.get("system") == RXNORM_SYSTEM and coding.get("code")]
            if len(rx) != 1 or rx[0][1]["code"] not in known_codes:
                continue
            i, coding = rx[0]
            coding_path = f"{suffix}/coding/{i}"
            path = f"/entry/{target}/resource{coding_path}"
            consider(candidate(patient, entries, target, "missing_medication_rxnorm", mode, suffix,
                               patch(f"{path}/system", coding["system"], LOCAL_DRUG_SYSTEM), index))
            consider(candidate(patient, entries, target, "unknown_medication_rxcui", mode, f"{coding_path}/code",
                               patch(f"{path}/code", coding["code"], unknown_code), index))

        elif resource.get("resourceType") == "Encounter":
            for field in ("status", "class"):
                if resource.get(field) and not (field == "status" and resource.get("_status")):
                    consider(candidate(patient, entries, index, f"missing_encounter_{field}", "encounter", f"/{field}",
                                       patch(f"{prefix}/{field}", resource[field], remove=True)))
            period = resource.get("period")
            if not isinstance(period, dict):
                continue
            start, end = period.get("start"), period.get("end")
            if not (isinstance(start, str) and isinstance(end, str)):
                continue
            try:
                beginning = datetime.fromisoformat(start.replace("Z", "+00:00"))
                ending = datetime.fromisoformat(end.replace("Z", "+00:00"))
            except ValueError:
                continue
            if beginning.tzinfo is not None and ending.tzinfo is not None and beginning <= ending:
                early = (beginning - timedelta(hours=1)).isoformat()
                consider(candidate(patient, entries, index, "reversed_encounter_period", "encounter", "/period/end",
                                   patch(f"{prefix}/period/end", end, early)))

    return {key: value for key, (_, value) in best.items()}


def select_cases(pool, split):
    per_category = PER_CATEGORY[split]
    cases = []
    for category in RULES:
        if category in RXNORM_CATEGORIES:
            modes = [("reference", per_category // 2), ("inline", per_category - per_category // 2)]
        elif category.endswith("medication_reference") or category == "wrong_medication_reference_target":
            modes = [("reference", per_category)]
        else:
            modes = [("encounter", per_category)]
        selected = []
        for mode, quota in modes:
            seen = {case["patient_id"] for case in selected}
            eligible = [options[(category, mode)] for options in pool if (category, mode) in options
                        and options[(category, mode)]["patient_id"] not in seen]
            eligible.sort(key=lambda case: rank(split, category, mode, case["patient_id"]))
            if len(eligible) < quota:
                raise ValueError(f"Only {len(eligible)} eligible patients for {split}/{category}/{mode}; need {quota}.")
            selected.extend(eligible[:quota])
        for n, case in enumerate(selected, 1):
            cases.append({"case_id": f"{split}-{category}-{n:02d}",
                          "control_id": f"{split}-{case['patient_id']}-original", **case})
    return cases


def apply_case(source, case):
    bundle = loads_fhir(source)
    target = case["target_resource"]
    entry = bundle["entry"][target["entry_index"]]
    if (entry["fullUrl"] != target["full_url"] or entry["resource"]["id"] != target["resource_id"]
            or entry["resource"]["resourceType"] != target["resource_type"]):
        raise ValueError(f"Wrong source target for {case['case_id']}.")
    for edit in case["changes"]:
        *parts, key = edit["path"].split("/")[1:]
        parent = bundle
        for part in parts:
            parent = parent[int(part)] if isinstance(parent, list) else parent[part]
        if parent[key] != edit["before"]:
            raise ValueError(f"Original field differs for {case['case_id']}.")
        if edit["op"] == "remove":
            del parent[key]
        elif edit["op"] == "replace" and edit["value"] != edit["before"]:
            parent[key] = edit["value"]
        else:
            raise ValueError(f"Invalid mutation for {case['case_id']}.")
    return bundle


def source_bundle(archive, patient):
    raw = archive.read(patient["archive_member"])
    if sha256(raw).hexdigest() != patient["bundle_sha256"]:
        raise ValueError(f"Source Bundle digest differs for {patient['patient_id']}.")
    return raw


def source_hashes():
    files = [Path(__file__), Path(__file__).with_name("evaluate.py"), Path(__file__).with_name("fhir_auditor.py"),
             RXNORM_CODES, RXNORM_CODES.with_name("rxnorm-source.json")]
    return {path.name: sha256(path.read_bytes()).hexdigest() for path in files}


def run(split):
    hashes = source_hashes()
    manifest_raw = (DATA_DIR / "patient_split.json").read_bytes()
    manifest = json.loads(manifest_raw)
    original_path = DATA_DIR / manifest["dataset"]["local_snapshot"]
    archive_hash = sha256(original_path.read_bytes()).hexdigest()
    if archive_hash != manifest["dataset"]["sha256"]:
        raise ValueError("Original Synthea archive checksum differs from the frozen manifest.")
    rxnorm_info = json.loads(RXNORM_CODES.with_name("rxnorm-source.json").read_bytes())
    known_codes = rxnorm_codes()
    unknown_code = rxnorm_info["injection_control"]["code"]
    if (rxnorm_info["snapshot_sha256"] != hashes[RXNORM_CODES.name] or unknown_code in known_codes
            or rxnorm_info["injection_control"]["nlm_history_status"] != "UNKNOWN"
            or len(known_codes) != rxnorm_info["unique_rxcui_count"]):
        raise ValueError("RxNorm snapshot or known-negative RxCUI differs from its provenance record.")
    patients = {p["patient_id"]: p for p in manifest["patients"] if p["split"] == split}
    if len(patients) != manifest["split"]["counts"][split]:
        raise ValueError(f"Unexpected original patient count for {split}.")

    with ZipFile(original_path) as archive:
        pool = [eligible_cases(json.loads(source_bundle(archive, p)), p, known_codes, unknown_code)
                for p in patients.values()]
        cases = select_cases(pool, split)
        paired = defaultdict(list)
        for case in cases:
            paired[case["patient_id"]].append(case)
        controls = {}
        results = []
        for patient_id, variants in paired.items():
            raw = source_bundle(archive, patients[patient_id])
            baseline = audit_bundle(json.loads(raw))
            controls[patient_id] = dict(Counter(finding.category for finding in baseline))
            for case in variants:
                result = score_case(case, baseline, audit_bundle(apply_case(raw, case)))
                result["representation"] = case["representation"]
                results.append(result)

    scores = defaultdict(Counter)
    false_positives, false_negatives = [], []
    for result in results:
        category = result["expected_issue"]["category"]
        scores[category]["tp" if result["detected"] else "fn"] += 1
        if not result["detected"]:
            false_negatives.append({key: result[key] for key in
                                    ("case_id", "patient_id", "resource_full_url", "expected_issue", "changes")})
        for extra in result["false_positives"]:
            scores[extra["category"]]["fp"] += 1
            false_positives.append({"case_id": result["case_id"], **extra})
    overall = Counter()
    for score in scores.values():
        overall.update(score)
    if source_hashes() != hashes:
        raise ValueError("Auditor, evaluator or RxNorm snapshot changed during the run.")
    return cases, {
        "experiment": 7, "split": split, "source_hashes": hashes,
        "manifest_sha256": sha256(manifest_raw).hexdigest(), "archive_sha256": archive_hash,
        "rxnorm_version": rxnorm_info["version"], "selection_seed": SEED,
        "available_original_patients": len(patients), "audited_original_patient_count": len(controls),
        "variants_per_category": PER_CATEGORY[split], "variant_bundle_count": len(cases),
        "scoring": "Paired-control subtraction. Match one new finding by category, fullUrl and JSON Pointer. "
                   "Extra new findings, including duplicates, are false positives for the injection benchmark.",
        "representation_by_category": {category: dict(Counter(case["representation"] for case in cases
                                             if case["expected_issue"]["category"] == category)) for category in RULES},
        "overall_micro": metrics(overall), "per_category": {c: metrics(scores[c]) for c in sorted(scores)},
        "baseline_finding_counts_by_patient": controls, "false_positives": false_positives,
        "false_negatives": false_negatives, "case_results": sorted(results, key=lambda row: row["case_id"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "test"), required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    cases, result = run(args.split)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    labels = "".join(json.dumps(case, separators=(",", ":")) + "\n" for case in cases).encode()
    result["case_labels_sha256"] = sha256(labels).hexdigest()
    (args.output_dir / f"{args.split}-cases.jsonl").write_bytes(labels)
    (args.output_dir / f"{args.split}-results.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"split": args.split, "variant_count": result["variant_bundle_count"],
                      "controls": result["audited_original_patient_count"],
                      "overall_micro": result["overall_micro"], "per_category": result["per_category"]}, indent=2))


if __name__ == "__main__":
    main()
