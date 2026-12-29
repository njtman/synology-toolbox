"""Local synthetic integrity checks. No private reports or mounts."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import photo_integrity as audit
import photo_scan as scan


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.path = self.root / "example.HEIC"
        self.raw = b"synthetic"
        self.path.write_bytes(self.raw)
        self.decoder = Mock()
        self.decoder.check.return_value = "decoded"
        self.item = dict(path=str(self.path), ext="heic", sig=list(scan.signature(self.path.stat())))

    def inspect(self):
        return audit.inspect(self.item, self.root, self.root.stat().st_dev, self.decoder)

    def test_hash_and_decode_independent(self):
        self.assertEqual(self.inspect(), ("decoded", "no_hash"))
        self.item["sha256"] = hashlib.sha256(self.raw).hexdigest()
        self.decoder.check.return_value = "incomplete"
        self.assertEqual(self.inspect(), ("incomplete", "matched"))
        self.path.write_bytes(b"different")
        self.decoder.check.return_value = "decoded"
        self.assertEqual(self.inspect(), ("decoded", "hash_mismatch"))

    def test_missing_or_linked(self):
        self.path.unlink()
        self.assertEqual(self.inspect(), ("read_error", "unchecked"))
        self.path.symlink_to(self.root)
        self.assertEqual(self.inspect(), ("read_error", "unchecked"))
        self.decoder.check.assert_not_called()

    def test_empty_and_changed(self):
        self.path.write_bytes(b"")
        self.assertEqual(self.inspect(), ("empty", "unchecked"))
        self.path.write_bytes(b"more bytes here")
        self.assertEqual(self.inspect(), ("decoded", "metadata_changed"))

    def test_escape_rejected(self):
        self.item["path"] = str(self.root / ".." / "example.HEIC")
        with self.assertRaises(ValueError):
            self.inspect()
        self.decoder.check.assert_not_called()
