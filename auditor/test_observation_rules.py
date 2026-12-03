"""Boundary and counterexample checks for the three project Observation policies."""

from copy import deepcopy
from decimal import Decimal
import unittest

from fhir_auditor import audit_bundle, to_operation_outcome
from observation_rules import CATEGORY_SYSTEM, LOINC_SYSTEM, UCUM_SYSTEM, duplicate_key


def observation(**changes):
    result = {
        "resourceType": "Observation", "id": "measurement-1", "status": "final",
        "category": [{"coding": [{"system": CATEGORY_SYSTEM, "code": "laboratory"}]}],
        "code": {"coding": [{"system": LOINC_SYSTEM, "code": "2339-0"}]},
        "subject": {"reference": "Patient/p"}, "encounter": {"reference": "Encounter/e"},
        "effectiveDateTime": "2020-01-01T10:00:00Z",
        "valueQuantity": {"value": Decimal("100.00"), "system": UCUM_SYSTEM, "code": "mg/dL"},
    }
    result.update(changes)
    return result


def audit(*resources, kind="collection"):
    return audit_bundle({"resourceType": "Bundle", "type": kind,
                         "entry": [{"fullUrl": f"https://example.test/Observation/{i}", "resource": resource}
                                   for i, resource in enumerate(resources)]})


def categories(*resources, **kwargs):
    return [finding.category for finding in audit(*resources, **kwargs)]


class LaboratoryCodingTests(unittest.TestCase):
    def test_lab_missing_coding_is_project_warning_with_missing_node_expression(self):
        resource = observation()
        del resource["code"]
        finding, = audit(resource)
        self.assertEqual((finding.category, finding.severity, finding.kind, finding.issue_code),
                         ("missing_observation_loinc", "warning", "project-data-quality", "business-rule"))
        self.assertEqual(finding.json_pointer, "/entry/0/resource/code")
        self.assertEqual(finding.expression, "Bundle.entry[0].resource")
        self.assertIn("core FHIR R4", finding.explanation)

    def test_display_only_and_blank_loinc_are_missing_but_local_plus_loinc_is_valid(self):
        for code in ({}, {"text": "Glucose"}, {"coding": [{"system": LOINC_SYSTEM, "code": " "}]},
                     {"coding": [{"system": "https://example.test/lab", "code": "GLU"}]}):
            self.assertEqual(categories(observation(code=code)), ["missing_observation_loinc"])
        code = {"coding": [{"system": "https://example.test/lab", "code": "GLU"},
                           {"system": LOINC_SYSTEM, "code": "2339-0"}]}
        self.assertEqual(categories(observation(code=code)), [])

    def test_questionnaire_vital_signs_uncategorized_and_display_text_are_not_inferred_as_labs(self):
        for category in ([], [{"text": "laboratory"}],
                         [{"coding": [{"system": CATEGORY_SYSTEM, "code": "survey"}]}],
                         [{"coding": [{"system": CATEGORY_SYSTEM, "code": "vital-signs"}]}],
                         [{"coding": [{"system": "https://example.test", "code": "laboratory"}]}]):
            self.assertEqual(categories(observation(code={}, category=category)), [])

    def test_coding_presence_does_not_claim_terminology_membership(self):
        resource = observation(code={"coding": [{"system": LOINC_SYSTEM, "code": "unknown-code"}]})
        self.assertEqual(categories(resource), [])


class PlausibilityTests(unittest.TestCase):
    def test_negative_exact_glucose_and_export_path(self):
        resource = observation()
        resource["valueQuantity"]["value"] = Decimal("-0.000000000000000001")
        finding, = audit(resource)
        self.assertEqual(finding.category, "implausible_observation_value")
        self.assertEqual(finding.json_pointer, "/entry/0/resource/valueQuantity/value")
        self.assertEqual(to_operation_outcome([finding])["issue"][0]["expression"],
                         ["Bundle.entry[0].resource.value.value"])

    def test_zero_negative_zero_and_positive_extremes_are_not_claimed_invalid(self):
        for value in (0, Decimal("-0.00"), Decimal("0.0000000001"), Decimal("999999.99")):
            resource = observation()
            resource["valueQuantity"]["value"] = value
            self.assertEqual(categories(resource), [])

    def test_comparator_other_units_codes_nonfinal_and_nonnumeric_values_are_outside_scope(self):
        baseline = observation()
        baseline["valueQuantity"]["value"] = -1
        variants = []
        for key, value in (("comparator", "<"), ("code", "mmol/L"), ("system", "https://example.test"),
                           ("value", "-1"), ("value", True), ("value", None),
                           ("value", Decimal("NaN")), ("value", float("-inf"))):
            resource = deepcopy(baseline)
            resource["valueQuantity"][key] = value
            variants.append(resource)
        for status in ("preliminary", "registered", "cancelled", "entered-in-error"):
            variants.append(observation(status=status, valueQuantity=deepcopy(baseline["valueQuantity"])))
        variants.append(observation(code={"coding": [{"system": LOINC_SYSTEM, "code": "2345-7"}]},
                                    valueQuantity=deepcopy(baseline["valueQuantity"])))
        for resource in variants:
            self.assertNotIn("implausible_observation_value", categories(resource))

    def test_malformed_status_is_left_to_existing_status_rule(self):
        for status in ([], {}, None, True):
            resource = observation(status=status)
            resource["valueQuantity"]["value"] = -1
            self.assertEqual(categories(resource), ["invalid_observation_status"])


class DuplicateTests(unittest.TestCase):
    def test_exact_clinical_copy_flags_later_resource_once_and_preserves_inputs(self):
        first = observation()
        second = deepcopy(first)
        second.update(id="measurement-2", meta={"versionId": "2"}, text={"status": "generated"})
        third = deepcopy(second)
        third["id"] = "measurement-3"
        before = deepcopy([first, second, third])
        findings = audit(first, second, third)
        self.assertEqual([f.category for f in findings], ["duplicate_observation", "duplicate_observation"])
        self.assertEqual([f.json_pointer for f in findings], ["/entry/1/resource", "/entry/2/resource"])
        self.assertIn("Bundle.entry[0]", findings[0].explanation)
        self.assertEqual([first, second, third], before)

    def test_legitimate_repeats_with_different_time_value_status_context_or_identifier_are_kept(self):
        first = observation()
        for key, value in (
            ("effectiveDateTime", "2020-01-01T10:01:00Z"),
            ("valueQuantity", {"value": Decimal("101.00"), "system": UCUM_SYSTEM, "code": "mg/dL"}),
            ("status", "corrected"), ("encounter", {"reference": "Encounter/another"}),
            ("specimen", {"reference": "Specimen/another"}),
            ("identifier", [{"system": "https://example.test/lab", "value": "new-measurement"}]),
            ("method", {"text": "another assay"}),
        ):
            second = observation(**{key: value})
            self.assertNotIn("duplicate_observation", categories(first, second))

    def test_missing_context_code_value_subject_or_precise_timestamp_does_not_identify_duplicate(self):
        for key in ("subject", "encounter", "valueQuantity", "code", "effectiveDateTime"):
            resource = observation()
            del resource[key]
            self.assertIsNone(duplicate_key(resource))
        for timestamp in ("2020", "2020-01-01", "2020-01-01T10:00:00", "2020-02-30T10:00:00Z",
                          "2020-01-01T10:00:00+15:00"):
            self.assertIsNone(duplicate_key(observation(effectiveDateTime=timestamp)))

    def test_specimen_context_is_sufficient_but_history_versions_are_excluded(self):
        resource = observation(specimen={"reference": "Specimen/s"})
        del resource["encounter"]
        self.assertEqual(categories(resource, deepcopy(resource)), ["duplicate_observation"])
        self.assertEqual(categories(resource, deepcopy(resource), kind="history"), [])

    def test_decimal_precision_preserved_and_dictionary_order_ignored(self):
        first = observation()
        second = dict(reversed(list(deepcopy(first).items())))
        self.assertEqual(categories(first, second), ["duplicate_observation"])
        second["valueQuantity"]["value"] = Decimal("100.0")
        self.assertEqual(categories(first, second), [])


if __name__ == "__main__":
    unittest.main()
