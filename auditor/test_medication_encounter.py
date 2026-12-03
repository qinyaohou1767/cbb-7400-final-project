"""Regression checks for RxNorm, medication references and Encounter periods."""

import unittest

from fhir_auditor import RXNORM_SYSTEM, audit_bundle, is_reversed_period, rxnorm_codes, to_operation_outcome


DRUG = "urn:uuid:00000000-0000-4000-8000-000000000001"
PATIENT = "urn:uuid:00000000-0000-4000-8000-000000000002"
REQUEST = "urn:uuid:00000000-0000-4000-8000-000000000003"


def entry(url, kind, **fields):
    return {"fullUrl": url, "resource": {"resourceType": kind, **fields}}


def audit(*entries):
    return audit_bundle({"resourceType": "Bundle", "type": "transaction", "entry": list(entries)})


def drug_code(code, system=RXNORM_SYSTEM):
    return {"coding": [{"system": system, "code": code}]}


class MedicationTests(unittest.TestCase):
    def test_inline_active_or_historical_rxcui_and_unknown(self):
        known = "197361"
        self.assertIn(known, rxnorm_codes())
        self.assertEqual(audit(entry(REQUEST, "MedicationRequest", medicationCodeableConcept=drug_code(known))), [])
        findings = audit(entry(REQUEST, "MedicationRequest", medicationCodeableConcept=drug_code("999999999")))
        self.assertEqual([f.category for f in findings], ["unknown_medication_rxcui"])
        self.assertEqual(findings[0].json_pointer, "/entry/0/resource/medicationCodeableConcept/coding/0/code")

    def test_shared_medication_coding_is_audited_once(self):
        request = entry(REQUEST, "MedicationRequest", medicationReference={"reference": DRUG})
        second = entry("urn:uuid:00000000-0000-4000-8000-000000000004", "MedicationRequest",
                       medicationReference={"reference": DRUG})
        medication = entry(DRUG, "Medication", code=drug_code("123", "https://example.test/drugs"))
        findings = audit(request, second, medication)
        self.assertEqual([f.category for f in findings], ["missing_medication_rxnorm"])
        self.assertEqual(findings[0].resource_full_url, DRUG)
        self.assertEqual(findings[0].json_pointer, "/entry/2/resource/code")

    def test_unresolved_local_and_wrong_resource_type_are_distinct(self):
        request = entry(REQUEST, "MedicationRequest", medicationReference={"reference": DRUG})
        self.assertEqual([f.category for f in audit(request)], ["broken_medication_reference"])
        wrong = entry(DRUG, "Patient", id="wrong-type")
        self.assertEqual([f.category for f in audit(request, wrong)], ["wrong_medication_reference_target"])
        external = entry(REQUEST, "MedicationRequest", medicationReference={"reference": "https://example.test/Medication/1"})
        self.assertEqual(audit(external), [])

    def test_contained_and_same_server_relative_references(self):
        request = entry(REQUEST, "MedicationRequest", medicationReference={"reference": "#m"},
                        contained=[{"resourceType": "Medication", "id": "m", "code": drug_code("197361")}])
        self.assertEqual(audit(request), [])
        relative = entry("https://example.test/fhir/MedicationRequest/2", "MedicationRequest",
                         medicationReference={"reference": "Medication/1"})
        med = entry("https://example.test/fhir/Medication/1", "Medication", code=drug_code("999999999"))
        self.assertEqual([f.category for f in audit(relative, med)], ["unknown_medication_rxcui"])


class EncounterTests(unittest.TestCase):
    def test_required_fields_and_export_location_for_absent_node(self):
        findings = audit(entry(PATIENT, "Encounter"))
        self.assertEqual([f.category for f in findings], ["missing_encounter_status", "missing_encounter_class"])
        self.assertEqual([f.json_pointer for f in findings], ["/entry/0/resource/status", "/entry/0/resource/class"])
        self.assertTrue(all(issue["expression"] == ["Bundle.entry[0].resource"]
                            for issue in to_operation_outcome(findings)["issue"]))

    def test_offset_normalization_partial_dates_and_missing_end(self):
        self.assertFalse(is_reversed_period("2020-01-01T15:00:00+05:00", "2020-01-01T10:00:00Z"))
        self.assertTrue(is_reversed_period("2020-01-01T15:01:00+05:00", "2020-01-01T10:00:00Z"))
        self.assertTrue(is_reversed_period("2020-01-01T10:00:00.0000002Z", "2020-01-01T10:00:00.0000001Z"))
        self.assertFalse(is_reversed_period("2020-01-01T10:00:00.2Z", "2020-01-01T10:00:00Z"))
        self.assertFalse(is_reversed_period("2020-02", "2020-02-05"))
        self.assertTrue(is_reversed_period("2020-03", "2020-02"))
        self.assertFalse(is_reversed_period("2020-01-01T15:00:00Z", None))
        self.assertFalse(is_reversed_period("2020-01-01T15:00:00+00:99", "2020-01-01T10:00:00Z"))


if __name__ == "__main__":
    unittest.main()
