"""Conservative project policies for laboratory coding and repeated results.

These are data-quality warnings, not general FHIR validation constraints.  The
policy and its source references are recorded in data/observation-rule-policy.json.
This module deliberately has no dependency on Finding or the core auditor.
"""

from datetime import datetime
from decimal import Decimal
import math
import re


LOINC_SYSTEM = "http://loinc.org"
UCUM_SYSTEM = "http://unitsofmeasure.org"
CATEGORY_SYSTEM = "http://terminology.hl7.org/CodeSystem/observation-category"
RESULT_STATUSES = frozenset({"final", "amended", "corrected"})
FULL_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:Z|[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00))"
)
VALUE_FIELDS = frozenset({
    "valueQuantity", "valueCodeableConcept", "valueString", "valueBoolean",
    "valueInteger", "valueRange", "valueRatio", "valueSampledData", "valueTime",
    "valueDateTime", "valuePeriod",
})


def _codings(concept):
    items = concept.get("coding") if isinstance(concept, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def is_laboratory(resource):
    """Only the explicitly coded HL7 laboratory category is in this policy."""
    categories = resource.get("category")
    return isinstance(categories, list) and any(
        coding.get("system") == CATEGORY_SYSTEM and coding.get("code") == "laboratory"
        for concept in categories for coding in _codings(concept)
    )


def has_usable_loinc(resource):
    """Check coding presence, not LOINC membership or semantic correctness."""
    return any(coding.get("system") == LOINC_SYSTEM and _nonblank(coding.get("code"))
               for coding in _codings(resource.get("code")))


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return False
    if isinstance(value, Decimal):
        return value.is_finite()
    return not isinstance(value, float) or math.isfinite(value)


def negative_glucose(resource):
    """Identify an impossible exact negative blood glucose mass concentration.

    No inference is made about positive clinical extremes or other units/codes.
    A comparator such as '<' represents a bound rather than an exact result.
    """
    quantity = resource.get("valueQuantity")
    status = resource.get("status")
    return (
        isinstance(status, str) and status in RESULT_STATUSES
        and any(coding.get("system") == LOINC_SYSTEM and coding.get("code") == "2339-0"
                for coding in _codings(resource.get("code")))
        and isinstance(quantity, dict)
        and quantity.get("system") == UCUM_SYSTEM
        and quantity.get("code") == "mg/dL"
        and "comparator" not in quantity
        and _finite_number(quantity.get("value"))
        and quantity["value"] < 0
    )


def _reference(value):
    return isinstance(value, dict) and _nonblank(value.get("reference"))


def _freeze(value):
    """Hash clinical JSON without discarding decimal precision or key identity."""
    if isinstance(value, dict):
        return ("object", tuple((key, _freeze(item)) for key, item in sorted(value.items())))
    if isinstance(value, list):
        return ("array", tuple(_freeze(item) for item in value))
    if isinstance(value, Decimal):
        return ("decimal", value.as_tuple())
    # bool must stay distinct from int because Python otherwise treats True == 1.
    return (type(value).__name__, value)


def duplicate_key(resource):
    """Return a key only for fully timed, coded, contextualized result payloads.

    Equality is intentionally strict: all clinical fields must match, including
    status, coding, effective time, result, context and any identifiers. Only the
    resource id, metadata and generated narrative are excluded. This identifies
    candidates for source review, not records that are safe to delete.
    """
    status = resource.get("status")
    if not isinstance(status, str) or status not in RESULT_STATUSES:
        return None
    if not _reference(resource.get("subject")):
        return None
    if not any(_reference(resource.get(field)) for field in ("encounter", "specimen")):
        return None
    codings = _codings(resource.get("code"))
    if not any(_nonblank(coding.get("system")) and _nonblank(coding.get("code")) for coding in codings):
        return None
    timestamp = resource.get("effectiveDateTime")
    if not isinstance(timestamp, str) or not FULL_TIMESTAMP.fullmatch(timestamp):
        return None
    try:
        datetime.fromisoformat(timestamp[:-1] + "+00:00" if timestamp.endswith("Z") else timestamp)
    except (ValueError, OverflowError):
        return None
    values = [resource[field] for field in VALUE_FIELDS if field in resource]
    if len(values) != 1 or values[0] is None or values[0] == "" or values[0] == {}:
        return None
    if "valueQuantity" in resource:
        quantity = resource["valueQuantity"]
        if not isinstance(quantity, dict) or not _finite_number(quantity.get("value")):
            return None
    clinical = {key: value for key, value in resource.items() if key not in {"id", "meta", "text"}}
    return _freeze(clinical)


def observation_issues(resource, index, seen_measurements, check_duplicates=True):
    """Yield (category, pointer suffix, expression suffix, explanation) tuples."""
    if is_laboratory(resource) and not has_usable_loinc(resource):
        yield (
            "missing_observation_loinc", "/code", ".code" if "code" in resource else "",
            "This laboratory Observation has no usable LOINC coding. "
            "The project requires LOINC for laboratory observations; core FHIR R4 "
            "does not universally require this terminology.",
        )
    if negative_glucose(resource):
        yield (
            "implausible_observation_value", "/valueQuantity/value", ".value.value",
            f"LOINC 2339-0 has an exact glucose mass concentration of "
            f"{resource['valueQuantity']['value']} mg/dL, below the physical lower bound of zero. "
            "Verify the original result; this is not a clinical reference-range check.",
        )
    key = duplicate_key(resource) if check_duplicates else None
    if key is not None:
        if key in seen_measurements:
            yield (
                "duplicate_observation", "", "",
                f"This Observation repeats the clinical payload of Bundle.entry[{seen_measurements[key]}], "
                "including subject, code, exact effective timestamp, result and context. "
                "It may be a duplicate measurement and requires source review.",
            )
        else:
            seen_measurements[key] = index
