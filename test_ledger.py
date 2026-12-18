import json
from pathlib import Path
import random
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from ledger import instant, load, lookup


def stamp(minute):
    return f"2026-01-01T08:{minute:02}:00Z"


def revision(event, available, value):
    return dict(entity="x", feature="rate", event_at=stamp(event),
                available_at=stamp(available), value=value)


class LedgerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "history"
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def ingest(self, rows):
        self.path.write_text("".join(json.dumps(r)+"\n" for r in rows))
        load(self.db, self.path)

    def at(self, minute, ttl=None):
        return lookup(self.db, "x", "rate", instant(stamp(minute)), ttl)

    def test_revision_visibility(self):
        self.ingest([revision(2, 8, 5), revision(2, 3, 0)])
        self.assertEqual(self.at(7)[0], 0)
        self.assertTrue(self.at(7)[1]["late_revision"])
        self.assertEqual(self.at(8)[0], 5)
        self.assertFalse(self.at(8)[1]["late_revision"])

    def test_late_older_event_does_not_override(self):
        self.ingest([revision(4, 4, 2), revision(1, 9, 1)])
        self.assertEqual(self.at(10)[0], 2)

    def test_missing_and_unavailable(self):
        self.ingest([revision(2, 9, 7), dict(revision(1, 1, 4), entity="other")])
        self.assertEqual(self.at(1)[1]["status"], "missing")
        self.assertEqual(self.at(2), (None, {"status":"unavailable", "late_revision": True}))

    def test_clear_never_resurrects_prior_value(self):
        self.ingest([revision(1, 2, 7), revision(3, 4, None)])
        self.assertEqual(self.at(4)[1]["status"], "cleared")
        self.assertIsNone(self.at(4)[0])

    def test_age_uses_event_time(self):
        self.ingest([revision(1, 3, False)])
        self.assertIs(self.at(3, 120)[0], False)
        self.assertEqual(self.at(3, 119)[1]["status"], "expired")

    def test_offsets_and_naive_time(self):
        self.assertEqual(instant(stamp(3)), instant("2026-01-01T00:03:00-08:00"))
        with self.assertRaises(ValueError):
            instant("2026-01-01T08:03")

    def test_reject_submicrosecond_arrival(self):
        with self.assertRaises(ValueError):
            instant("2026-01-01T08:03:00.0000001Z")

    def test_duplicate(self):
        with self.assertRaisesRegex(ValueError, "history:2: ambiguous"):
            self.ingest([revision(2, 2, 1), revision(2, 2, 2)])

    def test_bad_clock(self):
        with self.assertRaisesRegex(ValueError, "precedes"):
            self.ingest([revision(3, 1, 0)])

    def test_random_order_against_reference(self):
        rng = random.Random(33)
        pairs = [(e, a) for e in range(60) for a in range(e,60)]
        sample = rng.sample(pairs, 400)
        self.ingest([revision(e, a, [e, a]) for e, a in sample])
        for minute in range(60):
            visible = [p for p in sample if p[1] <= minute]
            expected = list(max(visible)) if visible else None
            self.assertEqual(self.at(minute)[0], expected)

    def run_cli(self, *extra):
        return subprocess.run([sys.executable, "ledger.py", "examples/history.jsonl",
                               "examples/predictions.jsonl", "--feature", "orders",
                               "--feature", "promo", *extra], text=True, capture_output=True)

    def test_example_and_gate(self):
        for extra, code in [([], 0), (["--fail-on-late"], 1)]:
            result = self.run_cli(*extra)
            self.assertEqual(result.returncode, code)
            self.assertEqual(json.loads(result.stderr)["late_revisions"], 2)
            rows = list(map(json.loads, result.stdout.splitlines()))
            self.assertEqual([r["features"]["orders"] for r in rows], [10, 12, 15])

    def test_invalid_option(self):
        self.assertEqual(self.run_cli("--ttl", "-1").returncode, 2)
