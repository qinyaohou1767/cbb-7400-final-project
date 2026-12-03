"""Numeric correctness shared by CLI, web, injection and repair paths."""

from decimal import Decimal
import json
import unittest

from fhir_json import dumps, loads


class FHIRJSONTests(unittest.TestCase):
    def test_round_trip_preserves_decimal_representation(self):
        before = loads('{"money":136.80,"precise":0.123456789012345678901234567890,'
                       '"exponent":1.2300e-8,"signed_zero":-0.00,"count":3}')
        after = loads(dumps(before))
        for field in ("money", "precise", "exponent", "signed_zero"):
            self.assertEqual(before[field].as_tuple(), after[field].as_tuple())
        self.assertIsInstance(after["count"], int)

    def test_nonfinite_constants_are_rejected_when_reading(self):
        for value in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(value=value), self.assertRaises(json.JSONDecodeError):
                loads('{"value":' + value + '}')

    def test_nonfinite_values_are_rejected_when_writing(self):
        for value in (float("nan"), float("inf"), Decimal("NaN"), Decimal("Infinity")):
            with self.subTest(value=str(value)), self.assertRaises(ValueError):
                dumps({"value": value})


if __name__ == "__main__":
    unittest.main()
