"""Repair a broken Observation patient reference when two local sources agree."""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import asdict, dataclass
import json
from pathlib import Path

from fhir_json import dumps as dumps_fhir

from fhir_auditor import (
    PATIENT_SUBJECT_TYPES, REFERENCE_RULE, audit_bundle, is_uuid_urn, load_bundle, reference_key,
)


CONFIRMED_REPORT_STATUSES = {"final", "amended", "corrected", "appended"}


@dataclass(frozen=True)
class Repair:
    category: str
    json_pointer: str
    before: str
    value: str
    evidence: tuple


@dataclass(frozen=True)
class RepairResult:
    bundle: dict
    applied: list
    declined: list
    failed: list


def literal_reference(resource, field):
    element = resource.get(field)
    value = element.get("reference") if isinstance(element, dict) else None
    return value if isinstance(value, str) and value else None


def patient_subject(resource):
    subject = resource.get("subject")
    if isinstance(subject, dict) and subject.get("type") in PATIENT_SUBJECT_TYPES:
        return literal_reference(resource, "subject")
    return None


def index_evidence(entries):
    by_url = {}
    report_indexes = defaultdict(set)
    for index, entry in enumerate(entries):
        full_url = entry.get("fullUrl")
        resource = entry.get("resource", {})
        if isinstance(full_url, str) and resource:
            key = reference_key(full_url)
            by_url[key] = None if key in by_url else index
        status = resource.get("status")
        if (resource.get("resourceType") != "DiagnosticReport" or not isinstance(status, str)
                or status not in CONFIRMED_REPORT_STATUSES):
            continue
        items = resource.get("result")
        for item in items if isinstance(items, list) else []:
            value = item.get("reference") if isinstance(item, dict) else None
            if isinstance(value, str):
                report_indexes[reference_key(value)].add(index)
    return by_url, report_indexes


def propose_subject_repair(finding, entries, by_url, report_indexes):
    index = int(finding.json_pointer.split("/")[2])
    entry = entries[index]
    observation = entry["resource"]
    full_url = entry.get("fullUrl")
    subject = observation["subject"]
    if (not is_uuid_urn(full_url) or by_url.get(reference_key(full_url)) != index
            or observation.get("focus") or set(subject) - {"reference", "type"}):
        return None, "Observation identity or subject metadata requires manual review."

    encounter_ref = literal_reference(observation, "encounter")
    encounter_index = by_url.get(reference_key(encounter_ref))
    if encounter_index is None:
        return None, "The Observation has no uniquely resolvable local Encounter."
    encounter = entries[encounter_index]["resource"]
    patient_reference = patient_subject(encounter)
    patient_index = by_url.get(reference_key(patient_reference))
    if (encounter.get("resourceType") != "Encounter" or encounter.get("status") == "entered-in-error"
            or patient_index is None or entries[patient_index]["resource"].get("resourceType") != "Patient"):
        return None, "The Encounter does not identify a unique local Patient."

    reports = sorted(report_indexes.get(reference_key(full_url), ()))
    if not reports:
        return None, "No confirmed DiagnosticReport lists this Observation as one of its results."
    for report_index in reports:
        report = entries[report_index]["resource"]
        if (by_url.get(reference_key(literal_reference(report, "encounter"))) != encounter_index
                or by_url.get(reference_key(patient_subject(report))) != patient_index):
            return None, "The DiagnosticReport and Encounter do not agree on a resolved patient and encounter."

    evidence = [f"/entry/{encounter_index}/resource/subject/reference"]
    evidence.extend(f"/entry/{report_index}/resource/subject/reference" for report_index in reports)
    return Repair(finding.category, finding.json_pointer, subject["reference"],
                  entries[patient_index]["fullUrl"], tuple(evidence)), None


def finding_key(finding):
    return finding.category, finding.resource_full_url, finding.json_pointer


def repair_bundle(bundle):
    """Return a separate repaired Bundle when evidence supports a change, plus a trace."""
    original_findings = audit_bundle(bundle)
    entries = bundle.get("entry", [])
    by_url, report_indexes = index_evidence(entries)
    candidates, declined = [], []
    for finding in original_findings:
        if finding.category == REFERENCE_RULE.category:
            repair, reason = propose_subject_repair(finding, entries, by_url, report_indexes)
        else:
            repair, reason = None, "There is no automatic repair policy for this finding."
        if repair:
            candidates.append((finding, repair))
        else:
            declined.append({"finding": asdict(finding), "reason": reason})
    if not candidates:
        return RepairResult(bundle, [], declined, [])

    revised = deepcopy(bundle)
    for _, repair in candidates:
        index = int(repair.json_pointer.split("/")[2])
        revised["entry"][index]["resource"]["subject"]["reference"] = repair.value

    before = Counter(map(finding_key, original_findings))
    after = Counter(map(finding_key, audit_bundle(revised)))
    if after - before or any(after[finding_key(finding)] for finding, _ in candidates):
        failed = [{"repair": asdict(repair), "reason": "Post-repair audit failed; original Bundle retained."}
                  for _, repair in candidates]
        return RepairResult(bundle, [], declined, failed)
    return RepairResult(revised, [asdict(repair) for _, repair in candidates], declined, [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="Input FHIR R4 Bundle JSON")
    parser.add_argument("--output", type=Path, required=True, help="New output Bundle file")
    args = parser.parse_args()
    try:
        result = repair_bundle(load_bundle(args.bundle))
        with args.output.open("x", encoding="utf-8") as output:
            output.write(dumps_fhir(result.bundle))
            output.write("\n")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({"output": str(args.output), "applied": result.applied,
                      "declined": result.declined, "failed": result.failed}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
