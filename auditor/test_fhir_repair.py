from copy import deepcopy
import unittest
from unittest.mock import patch

from fhir_auditor import audit_bundle
from fhir_repair import repair_bundle


def urn(number):
    return f"urn:uuid:00000000-0000-0000-0000-{number:012d}"


def reference(number):
    return {"reference": urn(number)}


def entry(number, resource_type, **fields):
    return {"fullUrl": urn(number), "resource": {"resourceType": resource_type, **fields}}


def fixture():
    return {"resourceType": "Bundle", "type": "transaction", "entry": [
        entry(1, "Patient"),
        entry(2, "Encounter", subject=reference(1), status="finished",
              **{"class": {"code": "AMB"}}),
        entry(3, "Observation", subject=reference(9), encounter=reference(2), status="final"),
        entry(4, "DiagnosticReport", result=[reference(3)], encounter=reference(2),
              subject=reference(1), status="final"),
    ]}


class RepairTests(unittest.TestCase):
    def test_repairs_only_subject_reference_without_mutating_input(self):
        bundle = fixture()
        expected = deepcopy(bundle)
        expected["entry"][2]["resource"]["subject"] = reference(1)
        result = repair_bundle(bundle)
        self.assertEqual(result.bundle, expected)
        self.assertEqual(bundle, fixture())
        self.assertEqual(result.applied[0]["json_pointer"], "/entry/2/resource/subject/reference")
        self.assertEqual(result.applied[0]["evidence"],
                         ("/entry/1/resource/subject/reference", "/entry/3/resource/subject/reference"))
        self.assertFalse(repair_bundle(result.bundle).applied)

    def test_abstains_without_a_backlink_even_if_only_one_patient_exists(self):
        bundle = fixture()
        bundle["entry"][3]["resource"]["result"] = [reference(2)]
        self.assertEqual(repair_bundle(bundle).bundle, bundle)
        self.assertFalse(repair_bundle(bundle).applied)

    def test_conflicting_or_duplicate_evidence_leaves_bundle_unchanged(self):
        for conflict in ("patient", "encounter", "type", "duplicate"):
            with self.subTest(conflict=conflict):
                bundle = fixture()
                entries = bundle["entry"]
                if conflict == "duplicate":
                    entries.append(deepcopy(entries[0]))
                else:
                    report = entries[3]["resource"]
                    if conflict == "patient":
                        entries.append(entry(5, "Patient"))
                        report["subject"] = reference(5)
                    elif conflict == "encounter":
                        report["encounter"] = reference(5)
                    else:
                        report["subject"]["type"] = "Group"
                result = repair_bundle(bundle)
                self.assertEqual(result.bundle, bundle)
                self.assertFalse(result.applied)

    def test_unrelated_audit_findings_are_preserved(self):
        bundle = fixture()
        bundle["entry"][2]["resource"]["status"] = "completed"
        result = repair_bundle(bundle)
        self.assertEqual(len(result.applied), 1)
        self.assertEqual(result.bundle["entry"][2]["resource"]["status"], "completed")
        self.assertEqual([finding.category for finding in audit_bundle(result.bundle)],
                         ["invalid_observation_status"])

    def test_post_repair_audit_failure_rolls_back(self):
        bundle = fixture()
        findings = audit_bundle(bundle)
        with patch("fhir_repair.audit_bundle", side_effect=[findings, findings]):
            result = repair_bundle(bundle)
        self.assertEqual(result.bundle, bundle)
        self.assertFalse(result.applied)
        self.assertEqual(len(result.failed), 1)


if __name__ == "__main__":
    unittest.main()
