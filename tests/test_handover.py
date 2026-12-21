"""Unit tests for bot_handover. Run: python3 -m unittest discover -s tests -v"""

import datetime
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from bot_handover import (  # noqa: E402
    FlipRejected,
    FlipStateMachine,
    Ledger,
    SeqConflict,
    build_ack,
    build_package,
    diff_posts,
    has_drift,
    stale_status,
    verify_ack,
    verify_package,
)

POSTS = [{"name": "patrol", "schedule": "every 3h", "body_hash": "x", "enabled": True}]
RULES = [
    {"id": "R-001", "text": "Resting officer runs nothing."},
    {"id": "R-002", "text": "Ledger first, execute second."},
]
RESTATEMENTS = {"R-001": "zero jobs while resting", "R-002": "write it down first"}


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "ledger.jsonl")
        self.ledger = Ledger(self.path)
        self.ledger.append("instruction", "owner", "task one", expected_seq=0)
        self.ledger.append("instruction", "owner", "task two", expected_seq=1)
        self.ledger.append("receipt", "Officer A", "task one done",
                           status="done", closes=[1], expected_seq=2)

    def tearDown(self):
        self.tmp.cleanup()

    def make_package(self):
        return build_package(
            self.ledger, from_officer="Officer A", to_officer="Officer B",
            epoch=1, checkpoint="cp-1", posts=POSTS, rules=RULES,
        )


class TestLedger(LedgerCase):
    def test_expected_seq_conflict_rejected(self):
        with self.assertRaises(SeqConflict):
            self.ledger.append("receipt", "Officer B", "stale", expected_seq=1)
        self.assertEqual(self.ledger.tail()[0], 3)  # nothing was written

    def test_hash_chain_tamper_detected(self):
        rows = self.ledger.read_all()
        rows[1]["item"] = "quietly rewritten"
        with open(self.path, "w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        ok, bad = self.ledger.verify_chain()
        self.assertFalse(ok)
        self.assertEqual(bad, 2)

    def test_open_items_exclude_closed(self):
        open_seqs = [r["seq"] for r in self.ledger.open_items()]
        self.assertEqual(open_seqs, [2])


class TestPackageAndAck(LedgerCase):
    def test_clean_package_verifies(self):
        self.assertEqual(verify_package(self.make_package(), self.ledger), [])

    def test_injected_open_count_detected(self):
        pkg = self.make_package()
        pkg["open_count"] += 1
        mismatches = verify_package(pkg, self.ledger)
        self.assertTrue(any("open_count" in m for m in mismatches))

    def test_ack_bound_to_wrong_package_rejected(self):
        pkg = self.make_package()
        ack = build_ack(pkg, confirmer="Officer B", restatements=RESTATEMENTS)
        other = self.make_package()
        other["checkpoint"] = "cp-other"
        from bot_handover.package import package_hash
        other["package_hash"] = package_hash(other)
        errors = verify_ack(ack, other)
        self.assertTrue(any("different package" in e for e in errors))

    def test_missing_restatement_invalidates_ack(self):
        pkg = self.make_package()
        ack = build_ack(pkg, confirmer="Officer B",
                        restatements={"R-001": "zero jobs while resting"})
        errors = verify_ack(ack, pkg)
        self.assertTrue(any("R-002" in e for e in errors))


class TestStateMachine(LedgerCase):
    def _to_diff(self, trigger="manual", clock=None):
        flip = FlipStateMachine(trigger=trigger, ack_timeout_s=900,
                                clock=clock or (lambda: 0.0))
        flip.declare()
        pkg = self.make_package()
        flip.attach_package(pkg)
        flip.record_diff(verify_package(pkg, self.ledger))
        return flip, pkg

    def test_no_ack_no_flip_manual(self):
        flip, _ = self._to_diff()
        with self.assertRaises(FlipRejected):
            flip.flip()

    def test_full_manual_flip(self):
        flip, pkg = self._to_diff()
        flip.record_ack(build_ack(pkg, confirmer="Officer B",
                                  restatements=RESTATEMENTS))
        self.assertFalse(flip.flip()["force_cut"])
        flip.close()
        self.assertEqual(flip.history,
                         ["declared", "package", "diff", "ack", "flipped", "closed"])

    def test_quota_force_cut_after_timeout_then_late_ack(self):
        now = [0.0]
        flip, pkg = self._to_diff(trigger="quota", clock=lambda: now[0])
        with self.assertRaises(FlipRejected):
            flip.flip()  # ack wait not yet exhausted
        now[0] = 901.0
        result = flip.flip()
        self.assertTrue(result["force_cut"])
        self.assertTrue(result["pending_reconciliation"])
        with self.assertRaises(FlipRejected):
            flip.close()  # cannot close before reconciliation
        flip.record_ack(build_ack(pkg, confirmer="Officer B",
                                  restatements=RESTATEMENTS))
        flip.close()
        self.assertEqual(flip.state, "closed")


class TestHealth(unittest.TestCase):
    def setUp(self):
        self.now = datetime.datetime(2026, 1, 1, 12, 0,
                                     tzinfo=datetime.timezone.utc)

    def hours_ago(self, h):
        return self.now - datetime.timedelta(hours=h)

    def test_fresh_archive_not_stale(self):
        s = stale_status(self.hours_ago(1), self.hours_ago(0.5), self.now)
        self.assertFalse(s["stale"])

    def test_stale_while_ledger_moving(self):
        s = stale_status(self.hours_ago(7), self.hours_ago(1), self.now)
        self.assertTrue(s["stale"])

    def test_quiet_world_not_stale_at_7h(self):
        # Archive and ledger both quiet: nobody is talking, nothing is lost.
        s = stale_status(self.hours_ago(7), self.hours_ago(8), self.now)
        self.assertFalse(s["stale"])

    def test_unconditional_stale_after_24h(self):
        s = stale_status(self.hours_ago(25), self.hours_ago(30), self.now)
        self.assertTrue(s["stale"])


class TestReconcile(unittest.TestCase):
    def test_diff_classes(self):
        registry = [
            {"name": "a", "schedule": "06:00", "body_hash": "1", "enabled": True},
            {"name": "b", "schedule": "07:00", "body_hash": "2", "enabled": True},
            {"name": "c", "schedule": "08:00", "body_hash": "3", "enabled": True},
        ]
        actual = [
            {"name": "a", "schedule": "06:30", "body_hash": "1", "enabled": True},
            {"name": "b", "schedule": "07:00", "body_hash": "9", "enabled": False},
            {"name": "d", "schedule": "09:00", "body_hash": "4", "enabled": True},
        ]
        diff = diff_posts(registry, actual)
        self.assertEqual(diff["missing"], ["c"])
        self.assertEqual(diff["extra"], ["d"])
        self.assertEqual(diff["schedule_drift"], ["a"])
        self.assertEqual(diff["hash_drift"], ["b"])
        self.assertEqual(diff["enabled_drift"], ["b"])
        self.assertTrue(has_drift(diff))

    def test_identical_no_drift(self):
        self.assertFalse(has_drift(diff_posts(POSTS, list(POSTS))))


if __name__ == "__main__":
    unittest.main()
