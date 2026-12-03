"""Revalidate the exact experiment 8 cohort with the official HL7 FHIR Validator."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

from fhir_json import loads as loads_fhir, dumps as dumps_fhir
from evaluate import DATA_DIR
from evaluate_experiment_7 import source_bundle
from evaluate_experiment_8 import load_cases
from fhir_repair import repair_bundle


FLAGS = ("-version", "4.0.1", "-tx", "n/a", "-disable-default-resource-fetcher",
         "-no-http-access", "-show-message-ids")
CHECKSUMS = {
    "jar": "c7c901a978bf9edc8511ffc957cdfa64bda72c500c6461cfe97a254d97759407",
    "us_core": "2a2604f037d10e43f76b1a9a9b34053682e9c74f2448a159f31302652005aae5",
}
TRUNCATION = "Validation process exceeded maximum allowed time"
SYNTHEA_EXTENSION = "http://synthetichealth.github.io/synthea/"
ISSUE = re.compile(r"^\[-?\d+,\s*-?\d+\] (.*?): (Fatal|Error|Warning|Information|Success) - (.*)$")
SOURCE_LINE = re.compile(r"^(.+\.json) \d{2}:\d{2}:\d{2}$")
MESSAGE_ID = re.compile(r" \{([^{}]+)\}$")


def read_json(path):
    return json.loads(path.read_bytes())


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def bundle_bytes(bundle):
    return dumps_fhir(bundle).encode() + b"\n"


def stage(data_dir, split, scratch):
    report = read_json(data_dir / "experiment-8" / f"{split}-results.json")
    inputs = report["inputs"]
    manifest = read_json(data_dir / "patient_split.json")
    archive_path = data_dir / manifest["dataset"]["local_snapshot"]
    if sha256(archive_path.read_bytes()).hexdigest() != inputs["archive_sha256"]:
        raise ValueError("The archive differs from the experiment 8 archive.")
    if sha256((data_dir / "patient_split.json").read_bytes()).hexdigest() != inputs["manifest_sha256"]:
        raise ValueError("The patient manifest differs from experiment 8.")
    here = Path(__file__).resolve().parent
    for name, expected in inputs["source_hashes"].items():
        path = here / name if name.endswith(".py") else here / "data" / name
        if sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"The experiment 8 source has changed: {name}.")
    groups = load_cases(data_dir, split, inputs.copy())
    patient_index = {p["patient_id"]: p for p in manifest["patients"] if p["split"] == split}
    scores = {c["case_id"]: c for c in report["case_results"]}
    jobs = {}
    controls = []
    if split == "development":
        refs = {"conditional": "Practitioner?identifier=http://hl7.org/fhir/sid/us-npi|9999996892",
                "relative": "Practitioner/123",
                "broken-local": "urn:uuid:e5d189aa-7b83-4230-8d61-33370cc74d11"}
        for name, reference in refs.items():
            path = scratch / f"probe-{name}.json"
            path.write_bytes(bundle_bytes({
                "resourceType": "Bundle", "type": "transaction", "entry": [{
                    "fullUrl": "urn:uuid:2a34b2b5-0c16-a155-42db-ed61788719e7",
                    "resource": {"resourceType": "Observation", "status": "final",
                                 "code": {"text": "Test"}, "performer": [{"reference": reference}]},
                    "request": {"method": "POST", "url": "Observation"},
                }],
            }))
            jobs[str(path)] = {"probe": name, "entries": 1, "broken": reference}
            controls.append(name)

    with ZipFile(archive_path) as archive:
        for patient_id, cases in groups.items():
            raw = source_bundle(archive, patient_index[patient_id])
            original = loads_fhir(raw)
            for label, mutate in cases:
                case_id = label["case_id"]
                case = scores[case_id]
                before = mutate(raw, label)
                after = repair_bundle(before)
                if json.loads(json.dumps(after.applied)) != case["applied"]:
                    raise ValueError(f"The applied repair differs from experiment 8 for {case_id}.")
                changed = after.bundle != before
                if changed != case["bundle_changed"] or (changed and after.bundle != original):
                    raise ValueError(f"Unexpected repaired Bundle for {case_id}.")
                blobs = {"before": before}
                if changed:
                    blobs["after"] = after.bundle
                for side, bundle in blobs.items():
                    path = scratch / f"{case_id}--{side}.json"
                    encoded = bundle_bytes(bundle)
                    path.write_bytes(encoded)
                    jobs[str(path)] = {
                        "case_id": case_id, "side": side, "entries": len(bundle["entry"]),
                        "category": case["category"], "sha256": sha256(encoded).hexdigest(),
                        "pointer": case["json_pointer"],
                        "broken": label["changes"][0].get("value")
                        if case["category"] == "broken_patient_reference" else None,
                    }
    if {job["case_id"] for job in jobs.values() if "case_id" in job} != scores.keys():
        raise ValueError("The staged case set differs from experiment 8.")
    return jobs, scores, controls


def parse_outcomes(path, sources, version):
    """Read HL7 CLI compact outcomes keyed by their exact input filenames."""
    reports = {}
    current = None
    target_subject = None
    with path.open(encoding="utf-8") as stream:
        for raw in stream:
            line = raw.rstrip("\n")
            header = SOURCE_LINE.fullmatch(line)
            if header:
                source = header[1]
                if source not in sources or source in reports:
                    raise ValueError(f"Unexpected official validator outcome for {source}.")
                current = {"counts": Counter(), "error_counts_by_message_id": Counter(),
                           "error_examples": {}, "target_unresolved_issues": [], "truncated": False,
                           "target_hard_issues": [], "synthea_extension_error": None,
                           "validator_banner": version}
                reports[source] = current
                job = sources[source]
                index = re.match(r"/entry/(\d+)/", job.get("pointer", ""))
                target_subject = (f"Bundle.entry[{index[1]}]." if
                                  index and job["category"] == "broken_patient_reference" else None)
                continue
            issue = ISSUE.match(line)
            if not issue:
                continue
            if current is None:
                raise ValueError("Received an official diagnostic before its input filename.")
            location, severity, description = issue.groups()
            severity = severity.lower()
            message_id = MESSAGE_ID.search(description)
            key = message_id[1] if message_id else "unclassified"
            if message_id:
                description = description[:message_id.start()]
            current["counts"][severity] += 1
            if severity in {"fatal", "error"}:
                current["error_counts_by_message_id"][key] += 1
                example = {"location": location, "message": description}
                current["error_examples"].setdefault(key, example)
                if target_subject and location.startswith(target_subject) and location.endswith(
                        (".subject", ".subject.reference")):
                    current["target_hard_issues"].append({"message_id": key, **example})
                if key == "Extension_EXT_Unknown_NotHere" and SYNTHEA_EXTENSION in description:
                    current["synthea_extension_error"] = example
            if "URN reference is not locally contained within the bundle" in description:
                current["target_unresolved_issues"].append(
                    {"location": location, "message": description, "severity": severity})
            if description.startswith(TRUNCATION):
                current["truncated"] = True
    if set(reports) != sources.keys():
        raise ValueError(f"Missing validator results: {sources.keys() - reports.keys()}.")
    for source, report in reports.items():
        counts = report["counts"]
        report["valid"] = not (counts["fatal"] or counts["error"])
        job = sources[source]
        expected_ref = job.get("broken")
        target_index = (re.match(r"/entry/(\d+)/", job["pointer"])
                        if job.get("category") == "broken_patient_reference" else None)
        report["target_unresolved_issues"] = [
            warning for warning in report["target_unresolved_issues"]
            if expected_ref and expected_ref in warning["message"] and (
                not target_index or f"Bundle.entry[{target_index[1]}]." in warning["location"])
        ]
    return reports


def batches(jobs, bounded):
    # Limit the number of issues retained by each Java process during rendering.
    current, entries = [], 0
    for file in sorted(jobs, key=lambda path: jobs[path]["entries"], reverse=True):
        size = jobs[file]["entries"]
        if current and (len(current) >= (22 if bounded else 14)
                        or entries + size > (40000 if bounded else 13000)):
            yield current
            current, entries = [], 0
        current.append(file)
        entries += size
    if current:
        yield current


def run_batch(args, scratch, name, files, jobs, config, timeout_ms):
    output = scratch / f"{name}.txt"
    log = output.with_suffix(".log")
    checkpoint = output.with_suffix(".json")
    requested = {file: jobs[file] for file in files}
    if checkpoint.exists():
        prior = read_json(checkpoint)
        if prior["config"] != config or prior["sources"] != requested:
            raise ValueError(f"Checkpoint source or configuration has changed: {checkpoint}")
        return prior["reports"]
    command = ["java", "-Xmx1850m", "-XX:ActiveProcessorCount=2",
               f"-Duser.home={args.java_home}", "-jar", str(args.jar), *FLAGS,
               "-ig", str(args.us_core), "-output-style", "compact", "-output", str(output)]
    if timeout_ms:
        command.extend(("-validation-timeout", str(timeout_ms)))
    with log.open("wb") as stream:
        completed = subprocess.run(command + files, stdout=stream, stderr=subprocess.STDOUT, timeout=3600)
    if completed.returncode not in (0, 1) or not output.exists():
        raise RuntimeError(f"HL7 CLI did not produce results for {name}. See {log}.")
    with log.open(encoding="utf-8") as stream:
        version = stream.readline().strip()
    if "FHIR Validation tool Version 7.0.8" not in version:
        raise ValueError(f"Unexpected HL7 CLI version: {version}.")
    reports = parse_outcomes(output, requested, version)
    write_json(checkpoint, {"config": config, "sources": requested, "reports": reports})
    output.unlink()
    return reports


def resume_screening(scratch, jobs, config):
    reports = {}
    for checkpoint in [*scratch.glob("batch-*.json"), *scratch.glob("screen-*.json")]:
        prior = read_json(checkpoint)
        if prior["config"] != config:
            raise ValueError(f"Validation configuration differs in {checkpoint}.")
        for name, source in prior["sources"].items():
            if jobs.get(name) != source:
                raise ValueError(f"Staged source differs from the validation checkpoint for {name}.")
            reports[name] = prior["reports"][name]
    return reports


def batch_name(kind, number, files):
    digest = sha256("\n".join(files).encode()).hexdigest()[:12]
    return f"{kind}-{number:03d}-{digest}"


def unresolved(jobs, reports):
    return {path: jobs[path] for path, report in reports.items()
            if report["truncated"] and not report["synthea_extension_error"]}


def summarize(scores, jobs, reports):
    rows, probes = {}, {}
    for path, job in jobs.items():
        result = reports[path]
        if "probe" in job:
            probes[job["probe"]] = result
            continue
        case_id = job["case_id"]
        row = rows.setdefault(case_id, {"case_id": case_id, "category": job["category"],
                                        "target": job["pointer"], "entries": job["entries"]})
        row[job["side"]] = {"input_sha256": job["sha256"], **result}
    why = {"before": defaultdict(Counter), "after": defaultdict(Counter)}
    outcomes = Counter()
    for case_id, row in rows.items():
        row["changed"] = scores[case_id]["bundle_changed"]
        row["after_reuses_before"] = not row["changed"]
        if row["after_reuses_before"]:
            row["after"] = row["before"]
        outcomes[str((row["before"]["valid"], row["after"]["valid"]))] += 1
        for side in ("before", "after"):
            for key, count in row[side]["error_counts_by_message_id"].items():
                why[side][key]["issue_count"] += count
                why[side][key]["case_count"] += 1

    cohorts = {"all": list(rows.values()), "attempted": [row for row in rows.values() if row["changed"]]}
    return {
        "probes": probes,
        "pass": {name: {side: {"passed": sum(row[side]["valid"] for row in cohort), "total": len(cohort)}
                        for side in ("before", "after")} for name, cohort in cohorts.items()},
        "paired_pass_outcomes": dict(outcomes), "error_families": why,
        "truncated_decisions": {side: sum(row[side]["truncated"] for row in rows.values())
                                for side in ("before", "after")},
        "cases": sorted(rows.values(), key=lambda row: row["case_id"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", required=True, choices=("development", "test"))
    for option in ("jar", "us-core", "java-home", "scratch"):
        parser.add_argument(f"--{option}", required=True, type=Path)
    parser.add_argument("--workers", type=int, default=3, choices=(1, 2, 3))
    parser.add_argument("--diagnostic-timeout-ms", type=int, default=2500)
    args = parser.parse_args()
    config = {"flags": list(FLAGS), "package": "hl7.fhir.us.core#6.1.0",
              "pass_definition": "No error or fatal issues", "validator": "HL7 Java CLI 7.0.8",
              "diagnostic_timeout_ms": args.diagnostic_timeout_ms,
              "early_failure_policy": "An interrupted outcome decides failure only with an explicit hard "
                                      "error for an undefined Synthea extension. Remaining interrupted outcomes "
                                      "are repeated with no message limit."}
    for field, checksum in CHECKSUMS.items():
        actual = sha256(getattr(args, field).read_bytes()).hexdigest()
        if checksum is not None and actual != checksum:
            parser.error(f"Unexpected {field} checksum.")
        config[f"{field}_sha256"] = actual
    out_dir = DATA_DIR / "experiment-8"
    scratch = args.scratch.resolve() / args.split
    scratch.mkdir(parents=True, exist_ok=True)
    jobs, scores, probes = stage(DATA_DIR, args.split, scratch)
    if args.split == "test":
        development = read_json(out_dir / "hl7-development-results.json")
        if (development["configuration"] != config or not development["probes"]["conditional"]["valid"]
                or not development["probes"]["broken-local"]["target_unresolved_issues"]):
            parser.error("The official-validator development controls must pass before the formal run.")
    if len(probes) not in (0, 3):
        raise ValueError("Development controls were not staged.")

    reports = resume_screening(scratch, jobs, config)
    remaining = {path: job for path, job in jobs.items() if path not in reports}
    all_batches = list(batches(remaining, args.diagnostic_timeout_ms > 0))
    print(f"{args.split}: {len(scores)} paired cases and {len(jobs)} distinct inputs "
          f"with {len(reports)} cached and {len(all_batches)} remaining batches.", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_batch, args, scratch, batch_name("screen", number, files), files,
                               jobs, config, args.diagnostic_timeout_ms): number
                   for number, files in enumerate(all_batches, 1)}
        for future in as_completed(futures):
            reports.update(future.result())
            print(f"Completed batch {futures[future]}/{len(all_batches)}. "
                  f"{len(reports)}/{len(jobs)} distinct inputs validated.", flush=True)
        unsettled = unresolved(jobs, reports)
        retry_batches = list(batches(unsettled, True))
        retry_timeout = max(12000, 4 * args.diagnostic_timeout_ms)
        futures = {pool.submit(run_batch, args, scratch, batch_name("retry", number, files), files,
                               jobs, config, retry_timeout): number
                   for number, files in enumerate(retry_batches, 1)}
        for future in as_completed(futures):
            reports.update(future.result())
            print(f"Completed extended screening batch {futures[future]}/{len(retry_batches)}.", flush=True)
        detailed = unresolved(jobs, reports)
        # Recheck the smallest complete pair from each error class to recover
        # diagnostics beyond the limit without choosing based on error counts.
        smallest = {}
        for job in sorted(jobs.values(), key=lambda item: (item["entries"], item.get("case_id", ""))):
            if "category" in job:
                smallest.setdefault(job["category"], job["case_id"])
        detailed.update({path: job for path, job in jobs.items()
                         if job.get("case_id") in smallest.values()})
        detailed = {path: job for path, job in detailed.items() if reports[path]["truncated"]}
        detailed_batches = list(batches(detailed, False))
        futures = {pool.submit(run_batch, args, scratch, batch_name("detail", number, files), files,
                               jobs, config, 0): number
                   for number, files in enumerate(detailed_batches, 1)}
        for future in as_completed(futures):
            uncapped = future.result()
            for path, report in uncapped.items():
                limited = reports[path]
                if limited["synthea_extension_error"] and (report["valid"] or not report["synthea_extension_error"]):
                    raise ValueError(f"The complete result contradicts the early failure for {path}.")
            reports.update(uncapped)
            print(f"Completed detailed batch {futures[future]}/{len(detailed_batches)}.", flush=True)
    if any(report["truncated"] and (report["valid"] or not report["synthea_extension_error"])
           for report in reports.values()):
        raise ValueError("A capped result has no confirmed hard error.")
    result = {"split": args.split, "configuration": config,
              "distinct_input_count": len(jobs), **summarize(scores, jobs, reports)}
    result_path = out_dir / f"hl7-{args.split}-results.json"
    write_json(result_path, result)
    print(json.dumps(result["pass"]), flush=True)
    print(f"Saved {result_path}", flush=True)


if __name__ == "__main__":
    main()
