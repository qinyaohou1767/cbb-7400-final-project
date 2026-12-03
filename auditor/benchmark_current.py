"""Measure the current auditor independently of detection and repair scoring.

Use after other project evaluation processes finish to avoid competing project
workloads. Ordinary OS scheduling and background applications remain uncontrolled.
"""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from evaluate import DATA_DIR
from evaluate_current import benchmark_current, source_hashes


def run(study_dir, output_dir):
    code = source_hashes()
    result_path = study_dir / "test-results.json"
    detection_bytes = result_path.read_bytes()
    detection = json.loads(detection_bytes)
    if detection["source_hashes"] != code or not detection["acceptance_passed"]:
        raise ValueError("A successful current-source test evaluation is required.")
    manifest_raw = (DATA_DIR / "patient_split.json").read_bytes()
    manifest = json.loads(manifest_raw)
    archive_path = DATA_DIR / manifest["dataset"]["local_snapshot"]
    if (sha256(manifest_raw).hexdigest() != detection["manifest_sha256"]
            or sha256(archive_path.read_bytes()).hexdigest() != detection["archive_sha256"]):
        raise ValueError("Study source data differs.")
    controls = {row["patient_id"]: row for row in detection["background"]["controls"]}
    patients = [row for row in manifest["patients"] if row["split"] == "test"]
    sources, fixtures = {}, []
    with ZipFile(archive_path) as archive:
        for patient in patients:
            raw = archive.read(patient["archive_member"])
            if sha256(raw).hexdigest() != patient["bundle_sha256"]:
                raise ValueError("Benchmark fixture checksum differs.")
            patient_id = patient["patient_id"]
            sources[patient_id] = raw
            fixtures.append({"patient_id": patient_id, "resource_count": controls[patient_id]["resource_count"],
                             "byte_count": len(raw)})
    summary, timings = benchmark_current(sources, fixtures)
    if source_hashes() != code or result_path.read_bytes() != detection_bytes:
        raise ValueError("Source or fixture selection evidence changed during the benchmark.")
    report = {"run_at_utc": datetime.now(timezone.utc).isoformat(), "split": "test",
              "source_hashes": code, "benchmark_script_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
              "detection_sha256": sha256(detection_bytes).hexdigest(),
              "archive_sha256": detection["archive_sha256"],
              "execution_note": "Standalone benchmark with other project evaluation jobs not computing. OS scheduling and unrelated background applications are uncontrolled. Fifty repeated measurements per bin come from five fixtures; they are not fifty independent patients.",
              **summary}
    output_dir.mkdir(parents=True, exist_ok=False)
    with (output_dir / "summary.json").open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    with (output_dir / "timings.jsonl").open("x", encoding="utf-8") as output:
        for row in timings:
            output.write(json.dumps(row) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        parser.error("Output directory exists; preserve it and choose a new location.")
    try:
        result = run(args.study_dir, args.output_dir)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(json.dumps({size: {key: value for key, value in data.items() if key != "fixtures"}
                      for size, data in result["bins"].items()}, indent=2))


if __name__ == "__main__":
    main()
