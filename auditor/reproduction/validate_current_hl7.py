"""Run the official HL7 Validator on the frozen thirteen-rule test cohort."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from hashlib import sha256
import gzip
import json
from pathlib import Path
import re
import subprocess
import sys
from zipfile import ZipFile


AUDITOR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AUDITOR))

from evaluate_current import ROOT, apply_case, exact, patch_parent, source_hashes
from evaluate_current_repair import hashes as repair_hashes
from fhir_json import dumps, loads
from fhir_repair import repair_bundle
from revalidate_experiment_8_hl7 import parse_outcomes, write_json
from rerun_precision_hl7 import FLAGS, JAR_SHA256, US_CORE_SHA256


DATA = ROOT / "experiment-prep"
STUDY = DATA / "current-version"
DEFINITIONS = Path(__file__).with_name("definitions").resolve()


def digest(path):
    with path.open("rb") as source:
        hasher = sha256()
        for block in iter(lambda: source.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def historical_staged_inputs(directory):
    """Read input hashes from the previously completed ten-rule staging checkpoints."""
    if directory is None:
        return {}
    inputs = {}
    for checkpoint in directory.glob("validation-*.json"):
        record = json.loads(checkpoint.read_bytes())
        for path, job in record["jobs"].items():
            name = Path(path).name
            require(name not in inputs and path in record["reports"], f"Unexpected prior checkpoint: {name}")
            source = directory / name
            require(digest(source) == job["sha256"], f"Prior staged input checksum differs: {name}")
            inputs[name] = source
    require(len(inputs) == 275, "Expected all 275 staged inputs from the ten-rule study.")
    return inputs


def stage(scratch, prior_staged):
    detection_path = STUDY / "test-results.json"
    repair_path = STUDY / "test-repair-results.json"
    detection = loads(detection_path.read_bytes())
    repair = json.loads(repair_path.read_bytes())
    require(detection["acceptance_passed"] and repair["acceptance_passed"]
            and detection["source_hashes"] == source_hashes()
            and repair["source_hashes"] == repair_hashes()
            and repair["detection_sha256"] == digest(detection_path),
            "Current source, detection and repair evidence do not match.")
    manifest_path = DATA / "patient_split.json"
    manifest = json.loads(manifest_path.read_bytes())
    archive_path = DATA / manifest["dataset"]["local_snapshot"]
    require(digest(manifest_path) == detection["manifest_sha256"]
            and digest(archive_path) == detection["archive_sha256"] == manifest["dataset"]["sha256"],
            "Frozen manifest or archive checksum differs.")
    evidence = {str(path.relative_to(ROOT)): digest(path) for path in
                (detection_path, repair_path, manifest_path, archive_path)}
    labels = []
    for name, expected in repair["label_sha256"].items():
        raw = (ROOT / name).read_bytes()
        require(sha256(raw).hexdigest() == expected, f"Label checksum differs for {name}.")
        evidence[name] = expected
        labels.extend(loads(line) for line in raw.splitlines() if line.strip())

    detected = {row["case_id"]: row for row in detection["case_results"]}
    repaired = {row["case_id"]: row for row in repair["case_results"]}
    cases = {case["case_id"]: case for case in labels}
    counts = Counter(case["expected_issue"]["category"] for case in labels)
    require(len(labels) == len(cases) == 325 and cases.keys() == detected.keys() == repaired.keys()
            and len(counts) == 13 and set(counts.values()) == {25}, "Unexpected test cohort.")
    patients = {p["patient_id"]: p for p in manifest["patients"] if p["split"] == "test"}
    directory = scratch / "inputs"
    directory.mkdir(exist_ok=True)
    jobs, rows = {}, []
    prior_inputs = historical_staged_inputs(prior_staged)
    prior_used = set()
    # Stage the largest inputs first so that the most expensive batches can run first.
    labels.sort(key=lambda case: patients[case["patient_id"]]["bundle_entry_count"], reverse=True)
    with ZipFile(archive_path) as archive:
        for case in labels:
            case_id = case["case_id"]
            scored, prior = detected[case_id], repaired[case_id]
            patient = patients[case["patient_id"]]
            issue = case["expected_issue"]
            require(case["split"] == "test" and case["source_bundle"] == patient["archive_member"]
                    and case["source_bundle_sha256"] == patient["bundle_sha256"]
                    and issue == scored["expected_issue"] and exact(case["changes"]) == exact(scored["changes"])
                    and scored["patient_id"] == prior["patient_id"] == case["patient_id"],
                    f"Frozen inputs differ from the study evidence for {case_id}.")
            raw = archive.read(patient["archive_member"])
            prior_before = prior_inputs.get(f"{case_id}--before.json")
            if prior_before:
                require(sha256(raw).hexdigest() == patient["bundle_sha256"] and not prior["failed"]
                        and scored["truth_origin"] == "historical-frozen", f"Invalid prior staged case: {case_id}")
                before_bytes = prior_before.read_bytes()
                prior_used.add(prior_before.name)
                applied = prior["applied"]
                after_bytes = before_bytes
                if applied:
                    prior_after = prior_inputs[f"{case_id}--after.json"]
                    after_bytes = prior_after.read_bytes()
                    prior_used.add(prior_after.name)
                # Reverse the recorded edits in memory to check all cached fields against the
                # frozen original, including the Decimal representation. Java sees the staged bytes.
                before = loads(before_bytes)
                for edit in case["changes"]:
                    parent, key = patch_parent(before, edit["path"])
                    if edit["op"] == "remove":
                        require(key not in parent, f"Missing cached removal for {case_id}.")
                    else:
                        require(edit["op"] == "replace" and exact(parent[key]) == exact(edit["value"]),
                                f"Wrong cached mutation for {case_id}.")
                    parent[key] = edit["before"]
                require(exact(before) == exact(loads(raw)), f"Unexpected cached edits for {case_id}.")
            else:
                before = apply_case(raw, case)
                before_bytes = dumps(before).encode()
                result = repair_bundle(before)
                applied = json.loads(json.dumps(result.applied))
                require(not result.failed and not prior["failed"] and applied == prior["applied"]
                        and len(result.declined) == prior["declined_count"]
                        and dumps(before).encode() == before_bytes,
                        f"Repair trace or input differs for {case_id}.")
                after_bytes = before_bytes if result.bundle is before else dumps(result.bundle).encode()
            require(bool(applied) == (after_bytes != before_bytes), f"Repair bytes differ for {case_id}.")
            if applied:
                require(exact(loads(after_bytes)) == exact(loads(raw)) and prior["exact_original_restored"],
                        f"Repaired Bundle does not exactly restore the original for {case_id}.")
            row = {"case_id": case_id, "category": issue["category"], "applied": applied,
                   "inputs": {}, "validator": {}}
            sides = {"before": before_bytes}
            if applied:
                sides["after"] = after_bytes
            for side, content in sides.items():
                filename = f"{case_id}--{side}.json"
                path = directory / filename
                path.write_bytes(content)
                row["inputs"][side] = {"file": filename, "sha256": sha256(content).hexdigest()}
                jobs[str(path)] = {"case_id": case_id, "side": side, "category": issue["category"],
                                   "pointer": issue["primary_json_pointer"], "entries": len(before["entry"])}
            if not applied:
                row["inputs"]["after"] = row["inputs"]["before"]
            rows.append(row)
            if len(rows) % 25 == 0:
                print(f"Staged {len(rows)}/325 paired cases", flush=True)
    require(sum(bool(row["applied"]) for row in rows) == 25 and len(jobs) == 350,
            "Expected 350 inputs: 325 before repair and 25 changed after repair.")
    require(prior_used == prior_inputs.keys(), "Some prior staged inputs do not belong to this cohort.")
    return jobs, rows, evidence, len(prior_used)


def batches_for(jobs):
    batch, entries = {}, 0
    for path, job in sorted(jobs.items(), key=lambda item: (-item[1]["entries"], item[0])):
        if batch and (entries + job["entries"] > 7000 or len(batch) == 12):
            yield batch
            batch, entries = {}, 0
        batch[path] = job
        entries += job["entries"]
    if batch:
        yield batch


def validate(batch_id, batch, args):
    stem = args.scratch / f"batch-{batch_id:03d}"
    output, log = stem.with_suffix(".txt"), stem.with_suffix(".log")
    largest = max(job["entries"] for job in batch.values())
    heap_mb = args.large_heap_mb if largest >= 6500 else args.heap_mb
    command = ["java", f"-Xmx{heap_mb}m", "-XX:ActiveProcessorCount=2",
               f"-Duser.home={args.java_home}", "-jar", str(args.validator), *FLAGS,
               "-ig", str(args.us_core), "-ig", str(DEFINITIONS),
               "-output-style", "compact", "-output", str(output), *batch]
    # Reuse completed outputs in the same scratch directory if an interrupted run resumes.
    signature = sha256(json.dumps([command, {p: digest(Path(p)) for p in batch}],
                                  sort_keys=True).encode()).hexdigest()
    completed = stem.with_suffix(".sha256")
    if completed.exists():
        require(completed.read_text().strip() == signature, f"Checkpoint inputs changed: {stem}")
    else:
        with log.open("wb") as stream:
            run = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=3600)
        require(run.returncode in (0, 1) and output.is_file(), f"Validator did not finish: {log}")
    log_text = log.read_text()
    version = log_text.splitlines()[0]
    packages = re.findall(r"^  Package Summary: (.+)$", log_text, re.MULTILINE)
    require("Version 7.0.8" in version and len(packages) == 1 and "Done. Times:" in log_text,
            f"Unexpected validator version or incomplete batch: {log}")
    reports = parse_outcomes(output, batch, version)
    require(all(not report["truncated"] for report in reports.values())
            and "Returned validation messages may be incomplete or inaccurate" not in output.read_text(),
            f"Truncated diagnostics: {output}")
    completed.write_text(signature + "\n")
    return reports, packages[0]


def pass_rates(rows):
    return {side: {"passed": sum(row["validator"][side]["valid"] for row in rows), "total": len(rows)}
            for side in ("before", "after")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("validator", "us-core", "java-home", "output-dir", "scratch"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=2, choices=(1, 2))
    parser.add_argument("--heap-mb", type=int, default=1600)
    parser.add_argument("--large-heap-mb", type=int, default=2100,
                        help="JVM heap for batches containing a Bundle with at least 6,500 entries")
    parser.add_argument("--prior-staged-inputs", type=Path,
                        help="Optional validated historical scratch files; only input bytes are reused")
    args = parser.parse_args()
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.resolve())
    args.scratch.mkdir(parents=True, exist_ok=True)
    if args.output_dir.exists():
        parser.error("Choose a new output directory to preserve completed evidence.")
    require(digest(args.validator) == JAR_SHA256 and digest(args.us_core) == US_CORE_SHA256,
            "Validator JAR or US Core package checksum differs from the historical configuration.")
    jobs, rows, evidence, cached_inputs = stage(args.scratch, args.prior_staged_inputs)
    config_hashes = {path: digest(ROOT / path) for path in (*repair_hashes(),
        "auditor/reproduction/validate_current_hl7.py", "auditor/reproduction/rerun_precision_hl7.py",
        "auditor/reproduction/validate_development_baseline.py", "auditor/revalidate_experiment_8_hl7.py")}
    definition_hashes = {path.name: digest(path) for path in sorted(DEFINITIONS.glob("*.json"))}
    start = datetime.now(timezone.utc)
    batches = list(batches_for(jobs))
    print(f"Validating {len(jobs)} complete inputs in {len(batches)} batches", flush=True)
    reports, packages_loaded = {}, set()
    with ThreadPoolExecutor(args.workers) as pool:
        futures = [pool.submit(validate, i, batch, args) for i, batch in enumerate(batches, 1)]
        for completed in as_completed(futures):
            batch_reports, packages = completed.result()
            reports.update(batch_reports)
            packages_loaded.add(packages)
            print(f"Validated {len(reports)}/{len(jobs)} complete inputs", flush=True)
    require(reports.keys() == jobs.keys() and len(packages_loaded) == 1,
            "Incomplete coverage or inconsistent loaded package versions.")
    require(all(digest(ROOT / name) == checksum for name, checksum in {**evidence, **config_hashes}.items())
            and all(digest(DEFINITIONS / name) == checksum for name, checksum in definition_hashes.items()),
            "Inputs or configuration changed during validation.")
    by_id = {row["case_id"]: row for row in rows}
    for path, job in jobs.items():
        by_id[job["case_id"]]["validator"][job["side"]] = reports[path]
    for row in rows:
        if not row["applied"]:
            row["validator"]["after"] = row["validator"]["before"]
    rows.sort(key=lambda row: row["case_id"])
    categories = sorted({row["category"] for row in rows})
    summary = {
        "study": "thirteen-rule current-observation-v1", "split": "test",
        "started_utc": start.isoformat(), "completed_utc": datetime.now(timezone.utc).isoformat(),
        "validator_banner": next(iter(reports.values()))["validator_banner"], "validator_flags": FLAGS,
        "validator_jar_sha256": JAR_SHA256, "us_core_sha256": US_CORE_SHA256,
        "packages": next(iter(packages_loaded)).strip("[]").split(", "),
        "definitions_sha256": definition_hashes, "source_sha256": config_hashes, "inputs_sha256": evidence,
        "workers": args.workers, "heap_mb": args.heap_mb, "large_heap_mb": args.large_heap_mb,
        "batches": len(batches), "historical_staged_files_revalidated": cached_inputs,
        "pass_definition": "No error or fatal diagnostic from the official complete-Bundle validation.",
        "distinct_inputs": len(jobs), "unchanged_pairs_reusing_before_result": len(rows) - 25,
        "all_diagnostics_complete": True, "pass": pass_rates(rows),
        "repaired_pass": pass_rates([row for row in rows if row["applied"]]),
        "pass_status_transitions": dict(Counter(
            f"{'pass' if row['validator']['before']['valid'] else 'fail'}_to_"
            f"{'pass' if row['validator']['after']['valid'] else 'fail'}" for row in rows)),
        "per_category": {category: pass_rates([row for row in rows if row["category"] == category])
                         for category in categories},
    }
    args.output_dir.mkdir(parents=True)
    write_json(args.output_dir / "test-results.json", {"cases": rows})
    for extension, name in (("txt", "compact-diagnostics.txt.gz"), ("log", "validator-logs.txt.gz")):
        with gzip.open(args.output_dir / name, "wt", encoding="utf-8") as destination:
            for batch_id in range(1, len(batches) + 1):
                destination.write(f"\n===== Batch {batch_id:03d} =====\n")
                destination.write((args.scratch / f"batch-{batch_id:03d}.{extension}").read_text())
    summary["output_sha256"] = {path.name: digest(path) for path in sorted(args.output_dir.iterdir())}
    write_json(args.output_dir / "summary.json", summary)
    print(json.dumps({"pass": summary["pass"], "repaired_pass": summary["repaired_pass"]}), flush=True)


if __name__ == "__main__":
    main()
