"""Validate all frozen, unmodified development Bundles with the official HL7 CLI."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile


DEFINITIONS = Path(__file__).resolve().with_name("definitions")
EXTENSION = "http://synthetichealth.github.io/synthea/disability-adjusted-life-years"
FLAGS = ["-version", "4.0.1", "-tx", "n/a", "-no-http-access",
         "-disable-default-resource-fetcher", "-show-message-ids"]
VERSION = "FHIR Validation tool Version 7.0.8"
JAR_SHA256 = "c7c901a978bf9edc8511ffc957cdfa64bda72c500c6461cfe97a254d97759407"
US_CORE_SHA256 = "2a2604f037d10e43f76b1a9a9b34053682e9c74f2448a159f31302652005aae5"


def digest(raw):
    return sha256(raw).hexdigest()


def stage(source, temp):
    manifest_raw = (source / "patient_split.json").read_bytes()
    manifest = json.loads(manifest_raw)
    archive_path = source / manifest["dataset"]["local_snapshot"]
    archive_hash = digest(archive_path.read_bytes())
    if archive_hash != manifest["dataset"]["sha256"]:
        raise ValueError("The Synthea archive differs from the frozen manifest.")
    cohort = [p for p in manifest["patients"] if p["split"] == "development"]
    if len(cohort) != manifest["split"]["counts"]["development"] or len(cohort) != 20:
        raise ValueError("Unexpected development cohort size.")
    jobs = []
    with ZipFile(archive_path) as archive:
        for rank, patient in enumerate(cohort, 1):
            raw = archive.read(patient["archive_member"])
            if digest(raw) != patient["bundle_sha256"]:
                raise ValueError(f"Original Bundle checksum mismatch for development rank {rank}.")
            bundle = json.loads(raw)
            if bundle.get("resourceType") != "Bundle" or len(bundle["entry"]) != patient["bundle_entry_count"]:
                raise ValueError(f"Wrong resource or entry count for development rank {rank}.")
            path = temp / f"dev-{rank:02d}.json"
            path.write_bytes(raw)
            jobs.append((path, {"case_id": path.stem, "entries": len(bundle["entry"]),
                                "source_sha256": digest(raw), "patient_id": patient["patient_id"]}))
    return jobs, {"archive_sha256": archive_hash, "manifest_sha256": digest(manifest_raw)}


def extension_value(resource, ending):
    return next((value for ext in resource.get("extension", [])
                 if ext["url"].endswith(ending)
                 for key, value in ext.items() if key in {"valueString", "valueCode"}), None)


def summarize(source, outcome):
    if outcome.get("resourceType") != "OperationOutcome":
        raise ValueError("HL7 did not return an OperationOutcome.")
    if extension_value(outcome, "/operationoutcome-file") != str(source):
        raise ValueError(f"Official outcome filename does not match {source.name}.")
    version = extension_value(outcome, "/validator-version")
    if version is None or not version.startswith(VERSION):
        raise ValueError(f"Unexpected validator version: {version}.")
    counts, error_counts, warning_counts = Counter(), Counter(), Counter()
    errors, warnings = {}, {}
    for issue in outcome["issue"]:
        severity = issue["severity"]
        description = issue.get("details", {}).get("text", issue.get("diagnostics", ""))
        if "Returned validation messages may be incomplete or inaccurate" in description:
            raise ValueError(f"The validator did not complete for {source.name}.")
        issue_id = extension_value(issue, "/operationoutcome-message-id") or issue["code"]
        counts[severity] += 1
        details = {"message": description, "location": issue.get("expression", []),
                   "operation_outcome_code": issue["code"]}
        if severity in {"error", "fatal"}:
            error_counts[issue_id] += 1
            errors.setdefault(issue_id, details)
        elif severity == "warning":
            warning_counts[issue_id] += 1
            warnings.setdefault(issue_id, details)
    return {"status": "failed" if error_counts else "passed", "counts_by_severity": dict(counts),
            "uncapped": True, "validator_banner": version,
            "errors": {k: {"count": n, **errors[k]} for k, n in error_counts.items()},
            "warnings": {k: {"count": n, **warnings[k]} for k, n in warning_counts.items()}}


def run_case(args, job):
    source, metadata = job
    result_path = source.with_suffix(".outcome.json")
    log_path = source.with_suffix(".log")
    command = [
        "java", "-Xmx2000m", "-XX:ActiveProcessorCount=2", f"-Duser.home={args.java_home}",
        "-jar", str(args.jar), *FLAGS, "-ig", str(args.us_core),
        "-ig", str(DEFINITIONS), "-output", str(result_path), str(source),
    ]
    with log_path.open("wb") as log:
        completed = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=1200)
    if completed.returncode not in (0, 1) or not result_path.exists():
        raise RuntimeError(f"HL7 validation failed to run for {source.name}. See {log_path}.")
    outcome = json.loads(result_path.read_bytes())
    report = {**metadata, **summarize(source, outcome)}
    print(f"{source.stem} {report['status']} {report['counts_by_severity']}", flush=True)
    return report


def stage_controls(temp):
    positive = {"resourceType": "PaymentReconciliation", "status": "active", "created": "2020-01-01",
                "paymentDate": "2020-01-01", "paymentAmount": {"value": 1, "currency": "USD"}}
    negative = {**positive, "paymentAmount": {"value": 1, "currency": "ZZZ"}}
    controls = {
        "known-currency": positive, "invalid-currency": negative,
        "decimal-extension": {"resourceType": "Patient",
                              "extension": [{"url": EXTENSION, "valueDecimal": 1.25}]},
        "invalid-extension-type": {"resourceType": "Patient",
                                   "extension": [{"url": EXTENSION, "valueString": "wrong type"}]},
    }
    jobs = []
    for name, resource in controls.items():
        path = temp / f"control-{name}.json"
        path.write_text(json.dumps(resource), encoding="utf-8")
        jobs.append((path, {"case_id": name}))
    return jobs


def aggregate(rows, group):
    families = {}
    for row in rows:
        for key, issue in row[group].items():
            family = families.setdefault(key, {"bundles": 0, "issues": 0,
                                                "example_case_id": row["case_id"],
                                                "example": issue["message"],
                                                "location": issue["location"]})
            family["bundles"] += 1
            family["issues"] += issue["count"]
    return dict(sorted(families.items(), key=lambda item: (-item[1]["bundles"], item[0])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "jar", "us-core", "java-home", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--workers", type=int, default=2, choices=(1, 2, 3))
    args = parser.parse_args()
    if digest(args.jar.read_bytes()) != JAR_SHA256 or digest(args.us_core.read_bytes()) != US_CORE_SHA256:
        parser.error("The validator or US Core archive differs from the pinned version.")
    with TemporaryDirectory(prefix="cbb7400-hl7-dev-") as directory, ThreadPoolExecutor(args.workers) as pool:
        temp = Path(directory).resolve()
        jobs, source_hashes = stage(args.source, temp)
        controls = list(pool.map(lambda job: run_case(args, job), stage_controls(temp)))
        control_status = {row["case_id"]: row["status"] for row in controls}
        if control_status != {"known-currency": "passed", "invalid-currency": "failed",
                              "decimal-extension": "passed", "invalid-extension-type": "failed"}:
            raise ValueError(f"Definition controls did not discriminate valid and invalid values: {control_status}.")
        rows = list(pool.map(lambda job: run_case(args, job), jobs))
    passed = sum(row["status"] == "passed" for row in rows)
    report = {"scope": "Frozen development originals only", "inputs": source_hashes,
              "configuration": {"flags": FLAGS, "validation_timeout": None,
                                "threshold": "no error or fatal", "validator_sha256": JAR_SHA256,
                                "us_core_sha256": US_CORE_SHA256,
                                "definitions_sha256": {p.name: digest(p.read_bytes())
                                                       for p in sorted(DEFINITIONS.glob("*.json"))}},
              "passed": passed, "total": len(rows), "pass_rate": passed / len(rows),
              "control_results": controls, "errors": aggregate(rows, "errors"),
              "warnings": aggregate(rows, "warnings"), "cases": rows}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Uncapped official validation: {passed}/{len(rows)} passed. Saved {args.output}.", flush=True)


if __name__ == "__main__":
    main()
