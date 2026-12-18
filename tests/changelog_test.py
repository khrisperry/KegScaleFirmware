#!/usr/bin/env python3
"""docs/changelog.json validation and the promotion date stamp."""
import copy
from datetime import date
import json
from pathlib import Path
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / 'tools'))
import changelog

GOOD = {
    'schema': 1,
    'devices': {'scale': 'Scale', 'display': 'e-Ink display', 'touchscreen': 'Touchscreen'},
    'entries': [
        {'device': 'scale', 'version': 'V2.2.8', 'dev': '2026-12-17', 'production': None,
         'summary': 'Steadier memory.', 'fixed': ['A fix.'], 'changed': [], 'added': []},
    ],
}


class ChangelogTest(unittest.TestCase):
    def test_repository_file_is_valid(self):
        self.assertEqual(changelog.validate(changelog.load()), [])

    def test_good_example(self):
        self.assertEqual(changelog.validate(GOOD), [])

    def test_rejects_bad_entries(self):
        cases = {
            'version': ('version', '2.2.8'),
            'device': ('device', 'toaster'),
            'dev date': ('dev', 'Dec 17'),
            'summary': ('summary', ''),
            'production date': ('production', '2026-12-01'),
        }
        for label, (field, value) in cases.items():
            data = copy.deepcopy(GOOD)
            data['entries'][0][field] = value
            self.assertTrue(changelog.validate(data), label)
        data = copy.deepcopy(GOOD)
        data['entries'][0]['fixed'] = []
        self.assertTrue(changelog.validate(data), 'no items')
        data = copy.deepcopy(GOOD)
        data['entries'].append(copy.deepcopy(data['entries'][0]))
        self.assertTrue(changelog.validate(data), 'duplicate')

    def test_c3_uses_scale_notes(self):
        self.assertIsNotNone(changelog.find(GOOD, 'scale-c3', 'V2.2.8'))

    def test_mark_production(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'changelog.json'
            path.write_text(json.dumps(GOOD))
            changelog.mark_production('scale', 'V2.2.8', date(2026, 12, 21), path)
            self.assertEqual(changelog.load(path)['entries'][0]['production'], '2026-12-21')
            # A second promotion (e.g. C3 later) keeps the first date.
            changelog.mark_production('scale-c3', 'V2.2.8', date(2026, 12, 22), path)
            self.assertEqual(changelog.load(path)['entries'][0]['production'], '2026-12-21')
            with self.assertRaises(SystemExit):
                changelog.mark_production('display', 'V1.4.99', None, path)


if __name__ == '__main__':
    unittest.main()
