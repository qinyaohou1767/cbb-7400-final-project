"""Export small development-only demo Bundles from the current study labels."""

import argparse
from collections import defaultdict
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from evaluate import DATA_DIR, score_case
from evaluate_current import apply_case, exact, source_hashes
from fhir_auditor import audit_bundle, to_operation_outcome
from fhir_json import loads, dumps


def export(study_dir, output_dir):
    evidence = loads((study_dir / "development-results.json").read_bytes())
    code = source_hashes()
    if evidence["source_hashes"] != code or not evidence["acceptance_passed"]:
        raise ValueError("Successful development evidence must match the current source.")
    label_paths = [DATA_DIR / "development_cases.jsonl", DATA_DIR / "experiment-7" / "development-cases.jsonl",
                   study_dir / "development-cases.jsonl"]
    cases = [loads(line) for path in label_paths for line in path.read_bytes().splitlines() if line.strip()]
    case_evidence = {row["case_id"]: row for row in evidence["case_results"]}
    if len(cases) != len(case_evidence) or len({c["case_id"] for c in cases}) != len(cases):
        raise ValueError("Development demo labels do not match the scored case count.")
    for case in cases:
        scored = case_evidence.get(case["case_id"])
        if (case["split"] != "development" or scored is None
                or case["patient_id"] != scored["patient_id"]
                or exact(case["changes"]) != exact(scored["changes"])
                or case["expected_issue"] != scored["expected_issue"]):
            raise ValueError("Demo labels differ from scored development evidence.")
    by_category = defaultdict(list)
    for case in cases:
        by_category[case["expected_issue"]["category"]].append(case)
    if len(by_category) != 13:
        raise ValueError("Expected all 13 current categories in the development study.")
    rendered, rows = {}, []
    with ZipFile(DATA_DIR / "synthea-r4.zip") as archive:
        for category, options in sorted(by_category.items()):
            case = min(options, key=lambda c: (archive.getinfo(c["source_bundle"]).file_size, c["case_id"]))
            raw = archive.read(case["source_bundle"])
            original = loads(raw)
            variant = apply_case(raw, case)
            findings = audit_bundle(variant)
            score = score_case(case, audit_bundle(original), findings)
            if not score["detected"] or score["false_positives"] or not score["classification_matches"]:
                raise ValueError("Demo did not reproduce its controlled injection detection.")
            filename = category + ".json"
            content = (dumps(variant) + "\n").encode("utf-8")
            rendered[filename] = content
            rendered[category + "-outcome.json"] = (dumps(to_operation_outcome(findings)) + "\n").encode("utf-8")
            rows.append({"file": filename, "case_id": case["case_id"], "category": category,
                         "byte_count": len(content), "sha256": sha256(content).hexdigest(),
                         "source_bundle": case["source_bundle"], "source_bundle_sha256": case["source_bundle_sha256"],
                         "expected_issue": case["expected_issue"], "findings": [asdict(f) for f in findings]})
        smallest = min(cases, key=lambda c: (archive.getinfo(c["source_bundle"]).file_size, c["case_id"]))
        raw = archive.read(smallest["source_bundle"])
        rendered["original.json"] = raw
        baseline = [asdict(f) for f in audit_bundle(loads(raw))]
    if source_hashes() != code:
        raise ValueError("Source changed during demo export.")
    manifest = {"split": "development", "selection": "Smallest eligible frozen development Bundle per category; no reserve or test patients.",
                "source_hashes": code, "exporter_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
                "original": {"file": "original.json", "sha256": sha256(rendered["original.json"]).hexdigest(), "findings": baseline},
                "demos": rows}
    rendered["manifest.json"] = (dumps(manifest) + "\n").encode("utf-8")
    output_dir.mkdir(parents=True, exist_ok=False)
    for filename, content in rendered.items():
        with (output_dir / filename).open("xb") as destination:
            destination.write(content)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        parser.error("Demo directory already exists; use a new directory.")
    try:
        result = export(args.study_dir, args.output_dir)
    except (OSError, ValueError, KeyError, IndexError) as exc:
        parser.error(str(exc))
    print(json.dumps({"demo_categories": len(result["demos"]),
                      "bundle_bytes": sum(row["byte_count"] for row in result["demos"])}, indent=2))


if __name__ == "__main__":
    main()
