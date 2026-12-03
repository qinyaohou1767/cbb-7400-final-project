"""Injection integrity and development-before-test gate regression checks."""

from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from evaluate_current import apply_case, candidates, exact, verify_gate
from fhir_auditor import audit_bundle
from fhir_json import dumps, loads


class CurrentInjectionTests(unittest.TestCase):
    def setUp(self):
        self.bundle = {"resourceType": "Bundle", "type": "transaction", "entry": [
            {"fullUrl": "urn:uuid:11111111-1111-1111-1111-111111111111",
             "resource": {"resourceType": "Patient", "id": "patient"}},
            {"fullUrl": "urn:uuid:22222222-2222-2222-2222-222222222222",
             "resource": {"resourceType": "Observation", "id": "glucose", "status": "final",
                          "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category", "code": "laboratory"}]}],
                          "code": {"coding": [{"system": "http://loinc.org", "code": "2339-0"}]},
                          "subject": {"reference": "Patient/patient"}, "encounter": {"reference": "Encounter/enc"},
                          "effectiveDateTime": "2020-01-02T03:04:05Z",
                          "valueQuantity": {"value": Decimal("120.00"), "system": "http://unitsofmeasure.org", "code": "mg/dL"},
                          "extension": [{"url": "https://example.test/precision", "valueDecimal": Decimal("1.234567890123456789")} ]},
             "request": {"method": "POST", "url": "Observation"}},
        ]}
        self.raw = dumps(self.bundle).encode()
        self.patient = {"patient_id": "patient", "split": "development", "archive_member": "fixture.json",
                        "bundle_sha256": sha256(self.raw).hexdigest()}
        self.options = candidates(self.patient, self.bundle)
        for category, case in self.options.items():
            case["case_id"] = "fixture-" + category
            case["control_id"] = "fixture-original"

    def test_three_independent_mutations_match_their_own_truth(self):
        for category, case in self.options.items():
            with self.subTest(category=category):
                variant = apply_case(self.raw, case)
                findings = audit_bundle(variant)
                self.assertEqual([f.category for f in findings], [category])
                self.assertEqual(findings[0].json_pointer, case["expected_issue"]["primary_json_pointer"])
                self.assertEqual(exact(loads(dumps(variant))), exact(variant))
        self.assertEqual(exact(loads(self.raw)), exact(self.bundle))
        self.assertEqual(len(self.options), 3)

    def test_rejects_wrong_source_patient_target_and_before_value(self):
        case = self.options["implausible_observation_value"]
        for path, value in ((["source_bundle_sha256"], "wrong"), (["patient_id"], "other"),
                            (["target_resource", "resource_id"], "other"),
                            (["changes", 0, "before"], Decimal("120.0"))):
            with self.subTest(path=path):
                bad = deepcopy(case)
                parent = bad
                for step in path[:-1]:
                    parent = parent[step]
                parent[path[-1]] = value
                with self.assertRaises(ValueError):
                    apply_case(self.raw, bad)

    def test_duplicate_has_new_identity_and_rejects_collision_or_nonappend(self):
        case = self.options["duplicate_observation"]
        variant = apply_case(self.raw, case)
        copy = variant["entry"][-1]
        original = variant["entry"][1]
        self.assertNotEqual(copy["fullUrl"], original["fullUrl"])
        self.assertNotEqual(copy["resource"]["id"], original["resource"]["id"])
        self.assertEqual(copy["resource"]["valueQuantity"]["value"].as_tuple(), Decimal("120.00").as_tuple())
        collision = deepcopy(case)
        collision["changes"][0]["value"]["fullUrl"] = original["fullUrl"]
        with self.assertRaisesRegex(ValueError, "identity"):
            apply_case(self.raw, collision)
        middle = deepcopy(case)
        middle["changes"][0]["path"] = "/entry/1"
        with self.assertRaisesRegex(ValueError, "trailing"):
            apply_case(self.raw, middle)

    def test_gate_requires_successful_matching_development_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            with self.assertRaisesRegex(ValueError, "before test"):
                verify_gate(output, "test", {"code": "abc"}, "manifest", "archive")
            record = {"source_hashes": {"code": "abc"}, "manifest_sha256": "manifest",
                      "archive_sha256": "archive", "acceptance_passed": True}
            path = output / "development-results.json"
            path.write_text(dumps(record))
            verify_gate(output, "test", {"code": "abc"}, "manifest", "archive")
            with self.assertRaisesRegex(ValueError, "different"):
                verify_gate(output, "test", {"code": "changed"}, "manifest", "archive")
            record["acceptance_passed"] = False
            path.write_text(dumps(record))
            with self.assertRaisesRegex(ValueError, "unsuccessful"):
                verify_gate(output, "test", {"code": "abc"}, "manifest", "archive")


if __name__ == "__main__":
    unittest.main()
