import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import photo_scan
from photo_dashboard import latest_snapshot


class DashboardTests(unittest.TestCase):
    def test_dashboard_uses_latest_reclassification_without_archive_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            state = home / "Library/Application Support/SynologyPhotoScan"
            state.mkdir(parents=True, mode=0o700)
            folder = state / "scan/offline-example"
            folder.mkdir(parents=True)
            source = folder.parent / "private.json"
            source.write_text("{}")
            report = folder / "private.json"
            records = [dict(path="/archive/</script><script>test.jpg", tags={"Private": "sensitive"},
                            root=0, ext="jpg", size=10, action="keep", sha256="secret", verified=True),
                       dict(path="/other/copy.jpg", tags={}, root=1, ext="jpg", size=10,
                            action="quarantine", sha256="secret", verified=True)]
            records[1]["retained"] = records[0]["path"]
            original = json.dumps(dict(summary=dict(complete=True, offline=True, files=2, skipped={}),
                                       files=records))
            report.write_text(original)
            # Set a known order even on filesystems with coarse timestamps.
            os.utime(source, (1, 1))
            with patch.object(Path, "home", return_value=home), \
                    patch.object(photo_scan.sys, "argv", ["photo_scan.py", "--dashboard"]), \
                    patch.object(photo_scan.os, "umask"), \
                    patch.object(photo_scan, "check_share", side_effect=AssertionError), \
                    patch.object(photo_scan.subprocess, "run") as launch, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(photo_scan.main(), 0)
            output = folder / "review.html"
            launch.assert_called_once_with(["/usr/bin/open", str(output)], check=True)
            self.assertEqual(report.read_text(), original)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            html = output.read_text()
            self.assertNotIn("</script><script>test", html)
            self.assertNotIn("sensitive", html)
            self.assertNotIn("secret", html)
            self.assertIn("default-src 'none'", html)
            payload = html.split('id="data">')[1].split("</script>")[0]
            files = json.loads(payload)["files"]
            self.assertEqual(files[0]["group"], files[1]["group"])
            self.assertEqual(files[1]["retained"], records[0]["path"])

    def test_no_offline_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "private.json"
            report.touch()
            self.assertEqual(latest_snapshot(report), report)

    def test_purge_requires_matching_receipts_and_preserves_indexes(self):
        from photo_dashboard import reconcile_purge
        common = dict(verified=True, sha256="abc", size=10)
        data = dict(progress={}, files=[
            dict(common, path="copy", action="quarantine", retained="original"),
            dict(common, path="original", action="keep")])
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log"
            def event(kind, digest="abc"):
                return json.dumps(dict(event=kind, source="copy", keeper="original",
                                       sha256=digest, size=10)) + "\n"
            valid = event("intent") + event("verified")
            for invalid in [event("intent"), event("verified"), valid * 2,
                            event("intent", "bad") + event("verified", "bad")]:
                log.write_text(invalid)
                with self.assertRaises(ValueError):
                    reconcile_purge(data, log)
            log.write_text(valid)
            result = reconcile_purge(data, log)
            self.assertEqual(result["progress"]["purge"], dict(removed=1, bytes=10, groups=0))
            self.assertEqual(result["files"][0]["inventory_index"], 1)
            self.assertFalse(result["files"][0]["verified"])
            self.assertEqual(len(data["files"]), 2)
