"""Run offline with CPython 3.12 and the locked packaging dependency."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from python_probe import dependency_issues


class DependencyChecks(unittest.TestCase):
    def test_version_conflict_even_when_pins_match(self):
        pins = {"httpcore": "1.0.9", "h11": "0.14.0"}
        issues = dependency_issues(pins, lambda p: ["h11>=0.16"] if p == "httpcore" else [])
        self.assertEqual(len(issues), 1)
        self.assertIn("h11>=0.16", issues[0])
        self.assertIn("0.14.0", issues[0])

    def test_missing_transitive_and_extras(self):
        requirements = {
            "app": ["dep[fast]", 'optional; extra == "docs"', 'legacy; python_version < "3"'],
            "dep": ['speed>=3; extra == "fast"', "shared_lib==2"],
            "shared-lib": [],
        }
        pins = {"app": "1", "dep": "2", "shared-lib": "2"}
        issues = dependency_issues(pins, requirements.get)
        self.assertEqual(len(issues), 1)
        self.assertIn("speed>=3", issues[0])
        pins["speed"] = "3.1"
        requirements["speed"] = ["dep[fast]"]
        self.assertEqual(dependency_issues(pins, requirements.get), [])

    def test_unreadable_metadata_must_not_pass(self):
        self.assertTrue(dependency_issues({"app": "1"}, lambda p: ["invalid !!!"]))


if __name__ == "__main__":
    unittest.main()
