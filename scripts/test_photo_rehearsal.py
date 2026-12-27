import contextlib
import io
import json
import sys
import unittest
from unittest.mock import patch

import photo_rehearsal as rehearsal


def confirm(prompt):
    return prompt.split("Type ")[1].split(" to confirm")[0]


@unittest.skipUnless(sys.platform == "darwin", "Uses macOS exclusive moves")
class RehearsalTests(unittest.TestCase):
    def setUp(self):
        self.demo = rehearsal.Rehearsal()
        self.addCleanup(self.demo.sandbox.cleanup)
        self.root = self.demo.root
        self.rename, self.duplicate = self.demo.moves
        redirect = contextlib.redirect_stdout(io.StringIO())
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def test_approval_and_reverse_order(self):
        self.assertFalse(self.demo.execute(ask=lambda prompt: "yes"))
        self.assertEqual(self.demo.batch(), self.demo.moves)
        self.assertTrue(self.demo.execute(ask=confirm))
        self.assertFalse(self.demo.execute(rollback=True, ask=lambda p: confirm(p).replace("ROLLBACK", "APPLY")))
        self.assertEqual(self.demo.batch(rollback=True), tuple(reversed(self.demo.moves)))
        self.assertTrue(self.demo.execute(rollback=True, ask=confirm))
        self.assertEqual(self.demo.batch(), self.demo.moves)
        events = [json.loads(line) for line in self.demo.journal.read_text().splitlines()]
        self.assertEqual([e["source"] for e in events if e["event"] == "verified"],
                         [self.rename.source, self.duplicate.source, self.duplicate.source, self.rename.source])

    def test_changed_keeper_blocks_entire_batch(self):
        def change(prompt):
            (self.root / self.duplicate.keeper).write_bytes(b"changed")
            return confirm(prompt)
        with self.assertRaises(ValueError):
            self.demo.execute(ask=change)
        self.assertTrue((self.root / self.rename.source).exists())

    def test_stale_file(self):
        (self.root / self.rename.source).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.demo.execute(ask=confirm)

    def test_collision_at_move(self):
        original = rehearsal.exclusive_move
        def race(source, target):
            target.write_bytes(b"unrelated")
            original(source, target)
        with patch.object(rehearsal, "exclusive_move", race), self.assertRaises(FileExistsError):
            self.demo.execute(ask=confirm)
        self.assertEqual((self.root / self.rename.target).read_bytes(), b"unrelated")
        self.assertTrue((self.root / self.rename.source).exists())
        with self.assertRaises(ValueError):
            self.demo.reconcile()

    def test_after_interrupted_move(self):
        original = rehearsal.exclusive_move
        def interrupt(source, target):
            original(source, target)
            raise OSError("simulated disconnect")
        with patch.object(rehearsal, "exclusive_move", interrupt), self.assertRaises(OSError):
            self.demo.execute(ask=confirm)
        self.assertEqual(self.demo.batch(rollback=True), (self.rename,))
        self.assertTrue(self.demo.execute(rollback=True, ask=confirm))
        self.assertEqual(self.demo.batch(), self.demo.moves)

    def test_rollback_collision_blocks_entire_batch(self):
        self.demo.execute(ask=confirm)
        (self.root / self.rename.source).write_bytes(b"new file")
        with self.assertRaises(ValueError):
            self.demo.execute(rollback=True, ask=confirm)
        self.assertTrue((self.root / self.duplicate.target).exists())
