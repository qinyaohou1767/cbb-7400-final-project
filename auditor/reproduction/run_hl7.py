"""Portable entry point for the archived official-validator reproduction scripts."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", choices=("baseline", "experiment8"))
    parser.add_argument("--split", choices=("development", "test"), default="development")
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--validator", type=Path, required=True)
    parser.add_argument("--us-core", type=Path, required=True)
    parser.add_argument("--java-home", type=Path, required=True,
                        help="Java user.home containing the .fhir/packages cache")
    parser.add_argument("--output-dir", type=Path, required=True,
                        help="Candidate output directory, separate from frozen historical results")
    parser.add_argument("--scratch", type=Path, default=Path(tempfile.gettempdir()) / "cbb7400-handoff-hl7")
    parser.add_argument("--workers", type=int, choices=(1, 2), default=2)
    parser.add_argument("--heap-mb", type=int, default=1600)
    parser.add_argument("--prepare-only", action="store_true",
                        help="Verify sources, injected fields and decimal precision without launching Java")
    args = parser.parse_args()
    project = args.project.resolve()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(project / "auditor"))
    import importlib
    for module in ("fhir_json", "fhir_auditor", "evaluate", "evaluate_experiment_7",
                   "evaluate_experiment_8", "fhir_repair", "revalidate_experiment_8_hl7"):
        importlib.import_module(module)
    import rerun_precision_hl7 as run
    run.PROJECT = project
    run.DATA = project / "experiment-prep"
    run.ROOT = args.output_dir.resolve()
    run.DEFS = Path(__file__).resolve().with_name("definitions")
    run.SCRATCH = args.scratch.resolve()
    run.JAR = args.validator.resolve()
    run.US_CORE = args.us_core.resolve()
    run.JAVA_HOME = args.java_home.resolve()
    run.ThreadPoolExecutor = lambda _: ThreadPoolExecutor(args.workers)
    actual_run = subprocess.run

    def bounded_heap(command, **kwargs):
        command = [f"-Xmx{args.heap_mb}m" if token in ("-Xmx2000m", "-Xmx2100m") else token
                   for token in command]
        return actual_run(command, **kwargs)

    run.subprocess.run = bounded_heap
    if args.experiment == "baseline":
        if args.prepare_only or args.split != "development":
            parser.error("The original baseline entry point validates all 20 development originals.")
        import validate_development_baseline as baseline
        baseline.DEFINITIONS = run.DEFS
        sys.argv = [sys.argv[0], "--source", str(run.DATA), "--jar", str(run.JAR),
                    "--us-core", str(run.US_CORE), "--java-home", str(run.JAVA_HOME),
                    "--output", str(run.ROOT / "development-baseline-results.json"),
                    "--workers", str(args.workers)]
        baseline.main()
        return
    if args.prepare_only:
        config = {p.name: run.digest(p) for p in [
            *sorted((project / "auditor").glob("*.py")),
            *sorted(run.DEFS.glob("*.json")), Path(run.__file__)]}
        run.stage(args.split, config)
        return
    run.run(args.split)


if __name__ == "__main__":
    main()
