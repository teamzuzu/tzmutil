import hashlib
from pathlib import Path
import unittest


class HomebrewTests(unittest.TestCase):
    def test_formula_matches_script(self):
        root = Path(__file__).resolve().parents[1]
        digest = hashlib.sha256((root / 'tzmutil.py').read_bytes()).hexdigest()
        formula = (root / 'Formula/tzmutil.rb').read_text()
        self.assertIn(f'sha256 "{digest}"', formula,
                      'Update the formula version and SHA-256 for the changed script.')
