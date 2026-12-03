"""Exercise the real local HTTP service; these are API, not browser, checks."""

import argparse
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
from threading import Thread
import unittest
from unittest.mock import patch

from fhir_auditor import audit_bundle, to_operation_outcome
from fhir_json import dumps as dumps_fhir, loads as loads_fhir
from web_app import ASSETS, AuditHandler, MAX_BUNDLE_BYTES


PATIENT = "urn:uuid:00000000-0000-4000-8000-000000000001"
MISSING = "urn:uuid:00000000-0000-4000-8000-000000000099"


def mixed_bundle():
    """Small independent fixture for established medication/Encounter checks."""
    return {
        "resourceType": "Bundle", "type": "transaction", "entry": [
            {"fullUrl": PATIENT, "resource": {"resourceType": "Patient", "id": "patient"}},
            {"fullUrl": "urn:uuid:00000000-0000-4000-8000-000000000002", "resource": {
                "resourceType": "Observation", "id": "observation", "status": "completed",
                "subject": {"reference": MISSING},
                "code": {"coding": [{"system": "http://loinc.org", "code": "2339-0"}]},
                "valueQuantity": {"value": Decimal("123.4500"), "system": "http://unitsofmeasure.org", "code": "cm"},
            }},
            {"resource": {"resourceType": "Encounter", "id": "encounter",
                          "period": {"start": "2020-02-02", "end": "2020-02-01"}}},
            {"resource": {"resourceType": "MedicationRequest", "id": "medication-missing-coding",
                          "medicationCodeableConcept": {"text": "source medication"}}},
            {"resource": {"resourceType": "MedicationRequest", "id": "medication-unknown-code",
                          "medicationCodeableConcept": {"coding": [{
                              "system": "http://www.nlm.nih.gov/research/umls/rxnorm", "code": "999999999"}]}}},
            {"resource": {"resourceType": "MedicationRequest", "id": "medication-missing-target",
                          "medicationReference": {"reference": MISSING}}},
            {"resource": {"resourceType": "MedicationRequest", "id": "medication-wrong-target",
                          "medicationReference": {"reference": PATIENT}}},
        ],
    }


def new_rules_bundle():
    observation = {
        "resourceType": "Observation", "id": "negative-glucose", "status": "final",
        "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                    "code": "laboratory"}]}],
        "code": {"coding": [{"system": "http://loinc.org", "code": "2339-0"}]},
        "subject": {"reference": "Patient/p"}, "encounter": {"reference": "Encounter/e"},
        "effectiveDateTime": "2020-01-01T10:00:00Z",
        "valueQuantity": {"value": Decimal("-1.000"), "system": "http://unitsofmeasure.org",
                          "code": "mg/dL", "unit": "mg/dL"},
    }
    missing_code = deepcopy(observation)
    missing_code["id"] = "missing-loinc"
    missing_code["code"] = {"coding": [{"system": "https://example.test/lab", "code": "glucose"}]}
    missing_code["valueQuantity"]["value"] = 100
    normal = deepcopy(observation)
    normal["id"] = "normal"
    normal["valueQuantity"]["value"] = Decimal("100.000")
    duplicate = deepcopy(normal)
    duplicate["id"] = "duplicate"
    return {"resourceType": "Bundle", "type": "collection", "entry": [
        {"fullUrl": "urn:uuid:00000000-0000-4000-8000-000000000011", "resource": observation},
        {"fullUrl": "urn:uuid:00000000-0000-4000-8000-000000000012", "resource": missing_code},
        {"fullUrl": "urn:uuid:00000000-0000-4000-8000-000000000013", "resource": normal},
        {"fullUrl": "urn:uuid:00000000-0000-4000-8000-000000000014", "resource": duplicate},
    ]}


class QuietHandler(AuditHandler):
    def log_message(self, *_args):
        pass


class WebAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        cls.thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def request(self, method, path, body=b"", content_type="application/json", length="auto"):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            connection.putrequest(method, path)
            if content_type is not None:
                connection.putheader("Content-Type", content_type)
            if length == "auto":
                connection.putheader("Content-Length", str(len(body)))
            elif length is not None:
                connection.putheader("Content-Length", str(length))
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def audit(self, bundle):
        status, headers, payload = self.request("POST", "/api/audit", dumps_fhir(bundle).encode("utf-8"))
        self.assertEqual(status, 200, payload)
        self.assertIn("application/json", headers["Content-Type"])
        return json.loads(payload)

    def assert_parity(self, bundle, response):
        expected = audit_bundle(bundle)
        self.assertEqual(response["findings"], [asdict(finding) for finding in expected])
        self.assertEqual(response["operation_outcome"], to_operation_outcome(expected))
        resources = [entry["resource"] for entry in bundle.get("entry", []) if "resource" in entry]
        self.assertEqual(response["resource_count"], len(resources))
        self.assertEqual(response["observation_count"], sum(r.get("resourceType") == "Observation" for r in resources))

    def test_config_and_static_assets(self):
        status, _, payload = self.request("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["max_bundle_bytes"], 50 * 1024 * 1024)
        for path, (_, content_type) in ASSETS.items():
            with self.subTest(path=path):
                status, headers, payload = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], content_type)
                self.assertTrue(payload)
        _, _, javascript = self.request("GET", "/app.js")
        for category in ("missing_observation_loinc", "duplicate_observation", "implausible_observation_value"):
            self.assertIn(category.encode(), javascript)

    def test_empty_bundle_has_informational_outcome(self):
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": []}
        response = self.audit(bundle)
        self.assert_parity(bundle, response)
        self.assertEqual(response["findings"], [])
        self.assertEqual(response["operation_outcome"]["issue"][0]["severity"], "information")

    def test_medication_encounter_and_observation_parity(self):
        bundle = mixed_bundle()
        response = self.audit(bundle)
        self.assert_parity(bundle, response)
        categories = {finding["category"] for finding in response["findings"]}
        self.assertEqual(categories, {
            "invalid_observation_status", "broken_patient_reference", "incompatible_observation_unit",
            "missing_medication_rxnorm", "unknown_medication_rxcui", "broken_medication_reference",
            "wrong_medication_reference_target", "missing_encounter_status", "missing_encounter_class",
            "reversed_encounter_period",
        })

    def test_decimal_precision_reaches_auditor_unchanged(self):
        bundle = mixed_bundle()
        bundle["entry"][1]["resource"]["valueQuantity"]["value"] = Decimal("1234567890.123456789012300")
        snapshot = deepcopy(bundle)
        with patch("web_app.audit_bundle", wraps=audit_bundle) as audit_call:
            response = self.audit(bundle)
        received = audit_call.call_args[0][0]["entry"][1]["resource"]["valueQuantity"]["value"]
        self.assertIsInstance(received, Decimal)
        self.assertEqual(received.as_tuple(), snapshot["entry"][1]["resource"]["valueQuantity"]["value"].as_tuple())
        self.assertEqual(bundle, snapshot)
        self.assert_parity(bundle, response)

    def test_new_observation_rule_parity_and_locations(self):
        bundle = new_rules_bundle()
        response = self.audit(bundle)
        self.assert_parity(bundle, response)
        self.assertEqual({finding["category"] for finding in response["findings"]}, {
            "missing_observation_loinc", "duplicate_observation", "implausible_observation_value",
        })
        self.assertEqual({finding["json_pointer"] for finding in response["findings"]}, {
            "/entry/0/resource/valueQuantity/value", "/entry/1/resource/code", "/entry/3/resource",
        })

    def test_malformed_json_and_invalid_encoding(self):
        for payload in (b'{"resourceType":', b'\xff\xfe\xff',
                        b'{"resourceType":"Bundle","entry":[],"invalid":NaN}',
                        b'{"resourceType":"Bundle","entry":[],"invalid":Infinity}',
                        b'{"resourceType":"Bundle","entry":[],"invalid":-Infinity}'):
            with self.subTest(payload=payload):
                status, _, result = self.request("POST", "/api/audit", payload)
                self.assertEqual(status, 400)
                self.assertIn("error", json.loads(result))

    def test_non_bundle_and_malformed_entries(self):
        for payload in (None, [], {"resourceType": "Patient"},
                        {"resourceType": "Bundle", "entry": {}},
                        {"resourceType": "Bundle", "entry": [None]},
                        {"resourceType": "Bundle", "entry": [{"resource": []}]}):
            with self.subTest(payload=payload):
                status, _, result = self.request("POST", "/api/audit", json.dumps(payload).encode())
                self.assertEqual(status, 422)
                self.assertIn("error", json.loads(result))

    def test_upload_protocol_errors_and_size_limit(self):
        cases = [
            ({"content_type": "text/plain", "body": b"{}"}, 415),
            ({"body": b""}, 400),
            ({"body": b"", "length": None}, 411),
            ({"body": b"", "length": "invalid"}, 411),
            ({"body": b"", "length": MAX_BUNDLE_BYTES + 1}, 413),
        ]
        for kwargs, expected in cases:
            with self.subTest(kwargs=kwargs):
                status, _, result = self.request("POST", "/api/audit", **kwargs)
                self.assertEqual(status, expected)
                self.assertIn("error", json.loads(result))

    def test_unknown_routes(self):
        for method, path in (("GET", "/absent"), ("POST", "/absent")):
            with self.subTest(method=method):
                status, _, _ = self.request(method, path)
                self.assertEqual(status, 404)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Save API-only test evidence to a new JSON file")
    args = parser.parse_args()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(WebAPITests)
    test_ids = [test.id() for test in suite]
    root = Path(__file__).resolve().parents[1]
    sources = [Path(__file__).resolve(), root / "auditor/web_app.py", root / "auditor/fhir_auditor.py",
               root / "auditor/fhir_json.py", root / "auditor/observation_rules.py",
               root / "auditor/data/observation-rule-policy.json", root / "auditor/data/rxnorm-source.json",
               root / "auditor/data/rxnorm-rxcuis.txt.gz",
               *sorted((root / "auditor/web").glob("*"))]
    code_hashes = {str(path.relative_to(root)): sha256(path.read_bytes()).hexdigest()
                   for path in sources if path.is_file()}
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if args.report:
        report = {
            "scope": "Real HTTP API regression on ephemeral loopback server; no browser actions in this record.",
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "python": sys.version,
            "test_ids": test_ids,
            "tests_run": result.testsRun,
            "success": result.wasSuccessful(),
            "failures": [{"test": test.id(), "traceback": trace} for test, trace in result.failures],
            "errors": [{"test": test.id(), "traceback": trace} for test, trace in result.errors],
            "source_sha256": code_hashes,
        }
        args.report.parent.mkdir(parents=True, exist_ok=True)
        with args.report.open("x", encoding="utf-8") as target:
            json.dump(report, target, ensure_ascii=False, indent=2)
            target.write("\n")
    raise SystemExit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
