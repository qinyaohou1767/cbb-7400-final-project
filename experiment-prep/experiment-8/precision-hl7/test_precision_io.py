"""Regression check for FHIR decimal precision at the repair CLI entry point."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

AUDITOR = Path('/Users/phoebep/Documents/CBB7400/final project/auditor')
sys.path.insert(0, str(AUDITOR))
from fhir_json import loads, dumps


class PrecisionTests(unittest.TestCase):
    def test_cli_preserves_significance_and_arbitrary_precision(self):
        source = '{"resourceType":"Bundle","entry":[],"a":136.80,"b":0.123456789012345678901234567890,"c":1.2300e-8,"d":-0.00}'
        expected = loads(source)
        with TemporaryDirectory() as directory:
            before, after = (Path(directory)/name for name in ('before.json','after.json'))
            before.write_text(source)
            subprocess.run([sys.executable, '-B', str(AUDITOR/'fhir_repair.py'),
                            str(before), '--output', str(after)], check=True, capture_output=True)
            result = loads(after.read_bytes())
        for key in ('a','b','c','d'):
            self.assertEqual(expected[key].as_tuple(), result[key].as_tuple())
        self.assertIn('"a":136.80', dumps(result))


if __name__ == '__main__':
    unittest.main()
