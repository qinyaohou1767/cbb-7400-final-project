"""Run targeted data-quality checks on a FHIR R4 Bundle."""

import argparse
from calendar import monthrange
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from functools import lru_cache
import gzip
import json
from pathlib import Path
import re

from fhir_json import loads as loads_fhir
from observation_rules import observation_issues


OBSERVATION_STATUSES = frozenset({
    "registered", "preliminary", "final", "amended", "corrected",
    "cancelled", "entered-in-error", "unknown",
})
PATIENT_SUBJECT_TYPES = (None, "Patient", "http://hl7.org/fhir/StructureDefinition/Patient")
UUID_URN = re.compile(r"urn:uuid:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
LOINC_SYSTEM = "http://loinc.org"
UCUM_SYSTEM = "http://unitsofmeasure.org"
BLOOD_GLUCOSE_MASS_CONCENTRATION = "2339-0"
# Explicitly scoped to common UCUM length units. Other unit codes are outside this rule's coverage.
UCUM_LENGTH_UNITS = frozenset({"m", "cm", "mm", "km", "um", "nm", "[in_i]", "[ft_i]"})
RXNORM_SYSTEM = "http://www.nlm.nih.gov/research/umls/rxnorm"
RXNORM_CODES = Path(__file__).with_name("data") / "rxnorm-rxcuis.txt.gz"
TIMESTAMP = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]+))?"
    r"(Z|[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00))"
)
PARTIAL_DATE = re.compile(r"([0-9]{4})(?:-([0-9]{2})(?:-([0-9]{2}))?)?")
FHIR_RELATIVE_REFERENCE = re.compile(r"[A-Za-z]+/[A-Za-z0-9.-]{1,64}")


@dataclass(frozen=True)
class Rule:
    category: str
    severity: str
    issue_code: str
    kind: str
    json_pointer_suffix: str
    expression_suffix: str
    review_action: str


STATUS_RULE = Rule(
    "invalid_observation_status", "error", "code-invalid", "fhir-r4-conformance",
    "/status", ".status", "Confirm the correct status in the source system.",
)
REFERENCE_RULE = Rule(
    "broken_patient_reference", "error", "not-found", "bundle-reference-integrity",
    "/subject/reference", ".subject.reference",
    "Verify the patient identity and supply or restore the matching Patient reference.",
)
UNIT_RULE = Rule(
    "incompatible_observation_unit", "warning", "value", "project-data-quality",
    "/valueQuantity/code", ".value.code",
    "Check the original result and its unit before correcting the coding or the number.",
)
MISSING_RXNORM_RULE = Rule(
    "missing_medication_rxnorm", "warning", "business-rule", "project-data-quality",
    "", "", "Check the source medication and add a verified RxNorm coding if available.",
)
UNKNOWN_RXNORM_RULE = Rule(
    "unknown_medication_rxcui", "warning", "code-invalid", "project-data-quality",
    "", "", "Verify the RxCUI and terminology version against the source medication.",
)
BROKEN_MEDICATION_RULE = Rule(
    "broken_medication_reference", "error", "not-found", "bundle-reference-integrity",
    "/medicationReference/reference", ".medication.reference",
    "Verify the prescribed medication and supply or restore the referenced Medication resource.",
)
MEDICATION_TARGET_RULE = Rule(
    "wrong_medication_reference_target", "error", "structure", "fhir-r4-conformance",
    "/medicationReference/reference", ".medication.reference",
    "Verify the prescription and point the reference to a Medication resource.",
)
ENCOUNTER_STATUS_RULE = Rule(
    "missing_encounter_status", "error", "required", "fhir-r4-conformance",
    "/status", "", "Confirm and populate the encounter status from the source record.",
)
ENCOUNTER_CLASS_RULE = Rule(
    "missing_encounter_class", "error", "required", "fhir-r4-conformance",
    "/class", "", "Confirm the encounter setting and populate the class Coding.",
)
ENCOUNTER_PERIOD_RULE = Rule(
    "reversed_encounter_period", "error", "invariant", "fhir-r4-conformance",
    "/period/end", ".period.end", "Check both timestamps and their time zones in the source record.",
)
OBSERVATION_DATA_RULES = {
    "missing_observation_loinc": Rule(
        "missing_observation_loinc", "warning", "business-rule", "project-data-quality",
        "/code", ".code", "Review the source laboratory test and add a verified LOINC coding.",
    ),
    "duplicate_observation": Rule(
        "duplicate_observation", "warning", "duplicate", "project-data-quality",
        "", "", "Compare the original measurements and their identifiers before merging or removing records.",
    ),
    "implausible_observation_value": Rule(
        "implausible_observation_value", "warning", "value", "project-data-quality",
        "/valueQuantity/value", ".value.value", "Check the original glucose result, sign and unit; do not infer a replacement value.",
    ),
}


@dataclass(frozen=True)
class Finding:
    category: str
    severity: str
    issue_code: str
    kind: str
    resource_id: str
    resource_full_url: str
    json_pointer: str
    expression: str
    explanation: str
    review_action: str


def load_bundle(path):
    """Read the input without changing it."""
    with path.open(encoding="utf-8-sig") as source:
        return loads_fhir(source.read())


def has_coding(concept, system, code):
    if not isinstance(concept, dict) or not isinstance(concept.get("coding"), list):
        return False
    return any(isinstance(coding, dict) and coding.get("system") == system
               and coding.get("code") == code for coding in concept["coding"])


def is_uuid_urn(value):
    return isinstance(value, str) and UUID_URN.fullmatch(value) is not None


def reference_key(value):
    return value.lower() if is_uuid_urn(value) else value


def make_finding(rule, index, entry, explanation, pointer=None, expression=None, resource=None):
    target = entry["resource"] if resource is None else resource
    pointer = rule.json_pointer_suffix if pointer is None else pointer
    expression = rule.expression_suffix if expression is None else expression
    return Finding(
        rule.category, rule.severity, rule.issue_code, rule.kind,
        target.get("id", ""), entry.get("fullUrl", ""),
        f"/entry/{index}/resource{pointer}", f"Bundle.entry[{index}].resource{expression}",
        explanation, rule.review_action,
    )


@lru_cache(maxsize=1)
def rxnorm_codes():
    with gzip.open(RXNORM_CODES, "rt", encoding="ascii") as source:
        return frozenset(line.strip() for line in source)


def check_rxnorm(concept, index, entry, target, pointer, expression, present):
    codings = concept.get("coding") if isinstance(concept, dict) else None
    items = codings if isinstance(codings, list) else []
    coded = [(i, c["code"]) for i, c in enumerate(items)
             if isinstance(c, dict) and c.get("system") == RXNORM_SYSTEM
             and isinstance(c.get("code"), str) and c["code"].strip()]
    if not coded:
        yield make_finding(MISSING_RXNORM_RULE, index, entry,
                           "The medication concept has no usable RxNorm coding.",
                           pointer, expression if present else expression.rsplit(".", 1)[0], target)
        return
    for i, code in coded:
        if code not in rxnorm_codes():
            yield make_finding(UNKNOWN_RXNORM_RULE, index, entry,
                               f"RxCUI {code!r} is absent from the frozen current and historical RxNorm snapshot.",
                               f"{pointer}/coding/{i}/code", f"{expression}.coding[{i}].code", target)


def audit_medication_request(index, entries, indexed_urls, checked_medications):
    entry = entries[index]
    request = entry["resource"]
    concept = request.get("medicationCodeableConcept")
    if isinstance(concept, dict):
        yield from check_rxnorm(concept, index, entry, request, "/medicationCodeableConcept", ".medication", True)
        return
    medication = request.get("medicationReference")
    reference = medication.get("reference") if isinstance(medication, dict) else None
    if not isinstance(reference, str) or not reference:
        return

    contained_index = None
    if reference.startswith("#"):
        contained = request.get("contained", [])
        matches = [(i, item) for i, item in enumerate(contained if isinstance(contained, list) else [])
                   if isinstance(item, dict) and item.get("id") == reference[1:]]
        if len(matches) > 1:
            return
        if not matches:
            yield make_finding(BROKEN_MEDICATION_RULE, index, entry, f"No contained resource matches {reference!r}.")
            return
        contained_index, target = matches[0]
        target_index = index
    else:
        key = reference_key(reference)
        full_url = entry.get("fullUrl")
        if FHIR_RELATIVE_REFERENCE.fullmatch(reference) and isinstance(full_url, str):
            base = re.fullmatch(r"(https?://.+)/MedicationRequest/[A-Za-z0-9.-]{1,64}", full_url)
            if base:
                key = f"{base[1]}/{reference}"
        if key not in indexed_urls and is_uuid_urn(reference):
            yield make_finding(BROKEN_MEDICATION_RULE, index, entry, f"No Bundle entry matches {reference!r}.")
            return
        target_index = indexed_urls.get(key)
        if target_index is None:
            return
        target = entries[target_index]["resource"]

    if target.get("resourceType") != "Medication":
        yield make_finding(MEDICATION_TARGET_RULE, index, entry,
                           f"The medication reference resolves to {target.get('resourceType')!r}; it requires Medication.")
        return
    identity = (target_index, contained_index)
    if identity in checked_medications:
        return
    checked_medications.add(identity)
    pointer, expression = "/code", ".code"
    if contained_index is not None:
        pointer = f"/contained/{contained_index}{pointer}"
        expression = f".contained[{contained_index}]{expression}"
    yield from check_rxnorm(target.get("code"), target_index, entries[target_index], target,
                            pointer, expression, "code" in target)


def date_time_key(match):
    timestamp, fraction, offset = match.groups()
    value = datetime.fromisoformat(timestamp + ("+00:00" if offset == "Z" else offset))
    return value.astimezone(timezone.utc), (fraction or "").rstrip("0")


def date_bounds(match):
    year, month, day = match.groups()
    year = int(year)
    low_month, high_month = (int(month), int(month)) if month else (1, 12)
    low = date(year, low_month, int(day or 1))
    high = date(year, high_month, int(day) if day else monthrange(year, high_month)[1])
    return low, high


def is_reversed_period(start, end):
    if not isinstance(start, str) or not isinstance(end, str):
        return False
    start_time, end_time = TIMESTAMP.fullmatch(start), TIMESTAMP.fullmatch(end)
    start_date, end_date = PARTIAL_DATE.fullmatch(start), PARTIAL_DATE.fullmatch(end)
    try:
        if start_time and end_time:
            start_key, end_key = date_time_key(start_time), date_time_key(end_time)
            if start_key[0] == end_key[0] and bool(start_time[2]) != bool(end_time[2]):
                return False
            return start_key > end_key
        if start_date and end_date:
            return date_bounds(start_date)[0] > date_bounds(end_date)[1]
    except (ValueError, OverflowError):
        return False
    return False


def audit_encounter(index, entry):
    resource = entry["resource"]
    if resource.get("status") in (None, "") and not resource.get("_status"):
        yield make_finding(ENCOUNTER_STATUS_RULE, index, entry, "FHIR R4 Encounter requires status.")
    if resource.get("class") in (None, {}):
        yield make_finding(ENCOUNTER_CLASS_RULE, index, entry, "FHIR R4 Encounter requires class.")
    period = resource.get("period")
    if isinstance(period, dict) and is_reversed_period(period.get("start"), period.get("end")):
        yield make_finding(ENCOUNTER_PERIOD_RULE, index, entry,
                           f"Encounter period ends at {period['end']!r}, before it starts at {period['start']!r}.")


def audit_bundle(bundle):
    """Audit Observation, MedicationRequest and Encounter data in Bundle entry order.

    The reference rule covers literal UUID URNs in transaction Bundles. It does
    not fetch targets or infer external and identifier-only references.
    """
    if not isinstance(bundle, dict) or bundle.get("resourceType") != "Bundle":
        raise ValueError("Expected a JSON object with resourceType 'Bundle'.")
    entries = bundle.get("entry", [])
    if not isinstance(entries, list):
        raise ValueError("Bundle.entry must be an array.")

    indexed_urls = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"Bundle.entry[{index}] must be an object.")
        if "resource" in entry and not isinstance(entry["resource"], dict):
            raise ValueError(f"Bundle.entry[{index}].resource must be an object.")
        full_url = entry.get("fullUrl")
        if entry.get("resource") and isinstance(full_url, str):
            key = reference_key(full_url)
            indexed_urls[key] = None if key in indexed_urls else index

    findings = []
    checked_medications = set()
    seen_measurements = {}
    for index, entry in enumerate(entries):
        resource = entry.get("resource", {})
        kind = resource.get("resourceType")
        if kind == "MedicationRequest":
            findings.extend(audit_medication_request(index, entries, indexed_urls, checked_medications))
        elif kind == "Encounter":
            findings.extend(audit_encounter(index, entry))
        if kind != "Observation":
            continue

        for category, pointer, expression, explanation in observation_issues(
                resource, index, seen_measurements, check_duplicates=bundle.get("type") != "history"):
            findings.append(make_finding(OBSERVATION_DATA_RULES[category], index, entry,
                                         explanation, pointer, expression))

        def add(rule, explanation):
            findings.append(make_finding(rule, index, entry, explanation))

        status = resource.get("status")
        if "status" in resource and (not isinstance(status, str) or status not in OBSERVATION_STATUSES):
            add(STATUS_RULE, f"Observation.status {status!r} is outside the FHIR R4 ObservationStatus value set.")

        subject = resource.get("subject")
        if bundle.get("type") == "transaction" and isinstance(subject, dict):
            reference = subject.get("reference")
            if (subject.get("type") in PATIENT_SUBJECT_TYPES and is_uuid_urn(reference)
                    and reference.lower() not in indexed_urls):
                add(REFERENCE_RULE, f"The subject UUID {reference!r} has no matching resource "
                                    "in this transaction Bundle.")

        quantity = resource.get("valueQuantity")
        if isinstance(quantity, dict) and quantity.get("system") == UCUM_SYSTEM:
            unit_code = quantity.get("code")
            if (isinstance(unit_code, str) and unit_code in UCUM_LENGTH_UNITS
                    and has_coding(resource.get("code"), LOINC_SYSTEM, BLOOD_GLUCOSE_MASS_CONCENTRATION)):
                add(UNIT_RULE, f"LOINC 2339-0 is a mass concentration, "
                               f"but UCUM {unit_code!r} measures length.")

    return findings


def to_operation_outcome(findings):
    """Serialize findings with FHIR R4 OperationOutcome issue fields."""
    issues = [{
        "severity": finding.severity,
        "code": finding.issue_code,
        "details": {"text": finding.explanation},
        "diagnostics": finding.review_action,
        "expression": [finding.expression],
    } for finding in findings]
    if not issues:
        issues = [{
            "severity": "information",
            "code": "informational",
            "details": {"text": "The supported audit rules reported no findings."},
        }]
    return {"resourceType": "OperationOutcome", "issue": issues}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="Path to a FHIR R4 Bundle JSON file")
    parser.add_argument("--format", choices=("json", "operation-outcome"), default="json",
                        help="Audit report or FHIR OperationOutcome (default: json)")
    args = parser.parse_args()
    try:
        findings = audit_bundle(load_bundle(args.bundle))
    except (OSError, ValueError) as exc:
        parser.error(f"{args.bundle}: {exc}")

    if args.format == "operation-outcome":
        result = to_operation_outcome(findings)
    else:
        result = {"finding_count": len(findings), "findings": [asdict(finding) for finding in findings]}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
