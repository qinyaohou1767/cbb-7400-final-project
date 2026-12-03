"""Regression checks for paired scoring and single-error injection."""

from collections import Counter
from dataclasses import replace
import json
import unittest

from evaluate import make_variant, metrics, score_case
from fhir_auditor import Finding


TARGET = Finding(
    category="invalid_observation_status", severity="error", issue_code="code-invalid",
    kind="fhir-r4-conformance", resource_id="example", resource_full_url="urn:uuid:example",
    json_pointer="/entry/0/resource/status", expression="Bundle.entry[0].resource.status",
    explanation="Test finding", review_action="Check source",
)


def case():
    return {
        "case_id": "development-01-status",
        "control_id": "development-01-original",
        "patient_id": "example-patient",
        "observation": {"full_url": TARGET.resource_full_url, "resource_id": "example", "entry_index": 0},
        "expected_issue": {"category": TARGET.category, "primary_json_pointer": TARGET.json_pointer,
                           "related_json_pointers": [], "severity": TARGET.severity,
                           "issue_code": TARGET.issue_code, "kind": TARGET.kind},
        "changes": [{"path": TARGET.json_pointer, "op": "replace", "before": "final", "value": "completed"}],
    }


class ScoringTests(unittest.TestCase):
    def test_existing_target_is_not_a_new_detection(self):
        result = score_case(case(), [TARGET], [TARGET])
        self.assertFalse(result["detected"])
        self.assertIsNone(result["matched_finding"])
        self.assertEqual(result["false_positives"], [])

    def test_correct_target_matches_once_and_background_is_removed(self):
        background = replace(TARGET, json_pointer="/entry/1/resource/status")
        result = score_case(case(), [background], [background, TARGET, TARGET])
        self.assertTrue(result["detected"])
        self.assertTrue(result["classification_matches"])
        self.assertEqual(len(result["false_positives"]), 1)
        self.assertEqual(result["false_positives"][0]["json_pointer"], TARGET.json_pointer)

    def test_wrong_location_wrong_resource_and_wrong_category_are_extras(self):
        shifted = replace(TARGET, json_pointer="/entry/1/resource/status")
        different = replace(TARGET, resource_full_url="urn:uuid:other")
        mislabeled = replace(TARGET, category="broken_patient_reference")
        result = score_case(case(), [], [shifted, different, mislabeled])
        self.assertFalse(result["detected"])
        self.assertEqual(len(result["false_positives"]), 3)

    def test_severity_disagreement_is_reported_separately_from_detection(self):
        result = score_case(case(), [], [replace(TARGET, severity="warning")])
        self.assertTrue(result["detected"])
        self.assertFalse(result["classification_matches"])

    def test_metrics_include_errors_and_undefined_precision(self):
        scores = metrics(Counter(tp=2, fp=1, fn=2))
        self.assertAlmostEqual(scores["precision"], 2 / 3)
        self.assertEqual(scores["recall"], 0.5)
        self.assertAlmostEqual(scores["f1"], 4 / 7)
        no_detections = metrics(Counter(fn=1))
        self.assertIsNone(no_detections["precision"])
        self.assertEqual(no_detections["f1"], 0)


class InjectionTests(unittest.TestCase):
    def setUp(self):
        self.source = {"resourceType": "Bundle", "type": "transaction", "entry": [
            {"fullUrl": TARGET.resource_full_url,
             "resource": {"resourceType": "Observation", "id": "example", "status": "final"}},
        ]}
        self.raw = json.dumps(self.source)

    def test_variant_uses_fresh_source_and_preserves_other_fields(self):
        first = make_variant(self.raw, case())
        second = make_variant(self.raw, case())
        self.assertEqual(first, second)
        self.assertEqual(first["entry"][0]["resource"]["status"], "completed")
        first["entry"][0]["resource"]["status"] = "final"
        self.assertEqual(first, self.source)

    def test_patch_rejects_wrong_original_value_or_wrong_target(self):
        bad_value = case()
        bad_value["changes"][0]["before"] = "amended"
        with self.assertRaisesRegex(ValueError, "precondition"):
            make_variant(self.raw, bad_value)
        bad_id = case()
        bad_id["observation"]["resource_id"] = "wrong"
        with self.assertRaisesRegex(ValueError, "Target Observation"):
            make_variant(self.raw, bad_id)


if __name__ == "__main__":
    unittest.main()
