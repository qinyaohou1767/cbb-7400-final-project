"""Evidence-integrity and metric boundary tests for current repair evaluation."""

from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import evaluate_current_repair as study
from fhir_json import dumps


class RepairEvaluationMetricsTests(unittest.TestCase):
    def test_exact_diff_detects_decimal_representation_type_and_escaped_keys(self):
        before = {"a/b~c": [Decimal("1.00"), True], "unchanged": {"x": "y"}}
        after = {"unchanged": {"x": "y"}, "a/b~c": [Decimal("1.0"), 1]}
        original = deepcopy(before)
        self.assertEqual(study.diff_paths(before, after), ["/a~1b~0c/0", "/a~1b~0c/1"])
        self.assertEqual(before, original)
        self.assertEqual(study.diff_paths({"a": 1}, {"a": 1}), [])
        self.assertEqual(study.diff_paths({"a": [1]}, {"a": [1, 2]}), ["/a"])

    def test_attempts_denominator_includes_failures_and_coverage_includes_manual_cases(self):
        rows = [
            {"attempted": True, "applied": [{}], "failed": [], "exact_original_restored": True},
            {"attempted": False, "applied": [], "failed": [], "exact_original_restored": False},
            {"attempted": True, "applied": [], "failed": [{}], "exact_original_restored": False},
            {"attempted": True, "applied": [{}], "failed": [], "exact_original_restored": False},
        ]
        result = study.summarize(rows)
        self.assertEqual(result["variant_count"], 4)
        self.assertEqual(result["attempted_cases"], 3)
        self.assertEqual(result["applied_cases"], 2)
        self.assertEqual(result["failed_cases"], 1)
        self.assertEqual(result["manual_review_cases"], 1)
        self.assertEqual(result["coverage"], 0.75)
        self.assertEqual(result["exact_original_restored"], 1)
        self.assertEqual(result["exact_repair_rate"], 1 / 3)
        self.assertEqual(result["applied_without_exact_restoration"], 1)

    def test_zero_attempt_rate_is_not_reported_as_perfect(self):
        result = study.summarize([{"attempted": False, "applied": [], "failed": [],
                                   "exact_original_restored": False}])
        self.assertEqual(result["coverage"], 0)
        self.assertIsNone(result["exact_repair_rate"])
        self.assertIsNone(study.summarize([])["coverage"])

    def test_scope_gate_rejects_all_declined_expected_repairs_and_new_repair_categories(self):
        expected = {"category": "broken_patient_reference", "attempted": False,
                    "applied": [], "failed": [], "exact_original_restored": False}
        checks = study.repair_policy_checks([expected])
        self.assertFalse(checks["all_expected_repairs_restored"])
        self.assertEqual(checks["expected_repair_cases"], 1)
        repaired = {**expected, "attempted": True, "applied": [{}], "exact_original_restored": True}
        self.assertTrue(study.repair_policy_checks([repaired])["all_expected_repairs_restored"])
        other = {**repaired, "category": "implausible_observation_value"}
        self.assertFalse(study.repair_policy_checks([repaired, other])["other_categories_unattempted"])
        self.assertFalse(study.repair_policy_checks([])["all_expected_repairs_restored"])


class RepairEvidenceTests(unittest.TestCase):
    def _write_fixture(self, root, category="invalid_observation_status"):
        data = root / "experiment-prep"
        output = root / "study"
        (data / "experiment-7").mkdir(parents=True)
        output.mkdir()
        raw = dumps({"resourceType": "Bundle", "entry": [
            {"fullUrl": "Patient/p", "resource": {"resourceType": "Patient", "id": "p"}},
            {"fullUrl": "Observation/o", "resource": {"resourceType": "Observation", "id": "o",
              "status": "final", "subject": {"reference": "Patient/p"},
              "valueQuantity": {"value": Decimal("100.00")}}},
        ]}).encode()
        digest = sha256(raw).hexdigest()
        archive = data / "source.zip"
        with ZipFile(archive, "w") as destination:
            destination.writestr("p.json", raw)
        manifest = {"dataset": {"local_snapshot": "source.zip"}, "patients": [
            {"patient_id": "p", "split": "development", "archive_member": "p.json", "bundle_sha256": digest}]}
        manifest_raw = json.dumps(manifest).encode()
        (data / "patient_split.json").write_bytes(manifest_raw)
        case = {
            "case_id": "dev-case", "split": "development", "patient_id": "p",
            "source_bundle": "p.json", "source_bundle_sha256": digest,
            "target_resource": {"entry_index": 1, "resource_type": "Observation",
                                "resource_id": "o", "full_url": "Observation/o"},
            "changes": [{"op": "replace", "path": "/entry/1/resource/status", "before": "final", "value": "completed"}],
            "expected_issue": {"category": category, "severity": "error"},
        }
        if category == "broken_patient_reference":
            case["changes"] = [{"op": "replace", "path": "/entry/1/resource/subject/reference",
                                "before": "Patient/p", "value": "Patient/missing"}]
        detection = {
            "source_hashes": {}, "acceptance_passed": True,
            "manifest_sha256": sha256(manifest_raw).hexdigest(),
            "archive_sha256": sha256(archive.read_bytes()).hexdigest(),
            "case_results": [{"case_id": case["case_id"], "changes": deepcopy(case["changes"]),
                              "expected_issue": deepcopy(case["expected_issue"])}],
        }
        (output / "development-results.json").write_text(dumps(detection))
        (data / "experiment-7" / "development-cases.jsonl").write_text("")
        (output / "development-cases.jsonl").write_text("")
        return data, output, case

    def _patches(self, root, data):
        return (patch.object(study, "ROOT", root), patch.object(study, "DATA_DIR", data),
                patch.object(study, "hashes", return_value={}),
                patch.object(study, "source_hashes", return_value={}))

    def test_tampered_edits_and_expected_labels_rejected_before_repair_is_called(self):
        for field in ("changes", "expected_issue"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                data, output, case = self._write_fixture(root)
                if field == "changes":
                    case["changes"][0]["value"] = "another-status"
                else:
                    case["expected_issue"]["severity"] = "warning"
                (data / "development_cases.jsonl").write_text(dumps(case) + "\n")
                with patch.object(study, "ROOT", root), patch.object(study, "DATA_DIR", data), \
                        patch.object(study, "hashes", return_value={}), \
                        patch.object(study, "source_hashes", return_value={}), \
                        patch.object(study, "repair_bundle") as repair:
                    with self.assertRaisesRegex(ValueError, "differ from detection evidence"):
                        study.evaluate("development", output)
                    repair.assert_not_called()

    def test_all_declined_repairs_fail_acceptance_even_when_no_bad_change_occurs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data, output, case = self._write_fixture(root, category="broken_patient_reference")
            (data / "development_cases.jsonl").write_text(dumps(case) + "\n")
            def decline(bundle):
                return SimpleNamespace(bundle=deepcopy(bundle), applied=[], failed=[], declined=[])
            p1, p2, p3, p4 = self._patches(root, data)
            with p1, p2, p3, p4, patch.object(study, "repair_bundle", side_effect=decline):
                result = study.evaluate("development", output)
            self.assertEqual(result["overall"]["coverage"], 0)
            self.assertFalse(result["acceptance_passed"])

    def test_changed_evidence_during_repair_cannot_receive_a_final_provenance_hash(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data, output, case = self._write_fixture(root)
            labels = data / "development_cases.jsonl"
            labels.write_text(dumps(case) + "\n")
            def change_evidence(bundle):
                labels.write_text(labels.read_text() + "\n")
                return SimpleNamespace(bundle=deepcopy(bundle), applied=[], failed=[], declined=[])
            p1, p2, p3, p4 = self._patches(root, data)
            with p1, p2, p3, p4, patch.object(study, "repair_bundle", side_effect=change_evidence):
                with self.assertRaisesRegex(ValueError, "changed during repair evaluation"):
                    study.evaluate("development", output)

    def test_unreported_decimal_precision_change_is_not_accepted_as_unchanged(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data, output, case = self._write_fixture(root)
            (data / "development_cases.jsonl").write_text(dumps(case) + "\n")
            def unreported_change(bundle):
                result = deepcopy(bundle)
                if result["entry"][1]["resource"]["status"] == "completed":
                    result["entry"][1]["resource"]["valueQuantity"]["value"] = Decimal("100.0")
                return SimpleNamespace(bundle=result, applied=[], failed=[], declined=[])
            p1, p2, p3, p4 = self._patches(root, data)
            with p1, p2, p3, p4, patch.object(study, "repair_bundle", side_effect=unreported_change):
                with self.assertRaisesRegex(ValueError, "outside its applied trace"):
                    study.evaluate("development", output)

    def test_unsuccessful_or_different_detection_source_is_rejected(self):
        for change in ({"acceptance_passed": False}, {"source_hashes": {"other": "source"}}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                data, output, _ = self._write_fixture(root)
                path = output / "development-results.json"
                evidence = json.loads(path.read_text())
                evidence.update(change)
                path.write_text(json.dumps(evidence))
                with patch.object(study, "ROOT", root), patch.object(study, "DATA_DIR", data), \
                        patch.object(study, "hashes", return_value={}), \
                        patch.object(study, "source_hashes", return_value={}), \
                        patch.object(study, "repair_bundle") as repair:
                    with self.assertRaisesRegex(ValueError, "successful current-version detection"):
                        study.evaluate("development", output)
                    repair.assert_not_called()


if __name__ == "__main__":
    unittest.main()
