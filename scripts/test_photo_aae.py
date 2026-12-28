import contextlib
import datetime as dt
import gzip
import io
import json
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
import zlib
from unittest.mock import patch

import photo_aae as aae


class AAETests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.roots = self.base / "mobile", self.base / "other"
        for root in self.roots:
            root.mkdir()
        self.device = self.base.stat().st_dev
        self.items = [
            dict(root=0, path=str(self.roots[0] / "private.jpg"), ext="jpg",
                 tags={"Apple:ContentIdentifier": "secret-id"}, action="move"),
            dict(root=0, path=str(self.roots[0] / "second.jpg"), ext="jpg",
                 tags={}, action="keep"),
        ]

    def add_sidecar(self, name, raw):
        path = self.roots[1] / name
        path.write_bytes(raw)
        self.items.append(dict(root=1, path=str(path), ext="aae",
                               sig=aae.scan.signature(path.stat())))
        return path

    def diagnose(self):
        return aae.diagnose(self.items, self.roots, self.device, lambda: None)

    def test_demo_stays_local(self):
        with patch.object(aae.scan, "check_share", side_effect=AssertionError), \
                patch.object(Path, "home", side_effect=AssertionError):
            result = aae.demo()
        self.assertEqual(result["status"], {"parsed": 4, "invalid_plist": 1})
        self.assertEqual(result["distinct_candidate_actions"], {"rename": 1})

    def test_ambiguous_and_conflicting_references(self):
        self.items.append(dict(root=1, path=str(self.roots[1] / "private.mov"), ext="mov",
                               tags={"Keys:ContentIdentifier": "secret-id"}, action="reunite"))
        self.add_sidecar("pair.aae", plistlib.dumps({"contentIdentifier": "SECRET-ID"}))
        self.add_sidecar("different.aae", plistlib.dumps({
            "adjustmentData": json.dumps({"originalFilename": "second.jpg",
                                          "assetUUID": "secret-id"}).encode()}))
        summary, details = self.diagnose()
        self.assertEqual(summary["evidence"], {"multiple_candidates": 1, "conflicting_references": 1})
        self.assertEqual(summary["distinct_candidate_actions"], {"move": 1, "reunite": 1})
        self.assertEqual(len(details[1]["candidates"]), 3)

    def test_edit_metadata_never_identifies_capture(self):
        self.add_sidecar("edit.aae", plistlib.dumps({
            "adjustmentFormatIdentifier": "secret-id",
            "adjustmentTimestamp": "2021-01-02T03:04:05Z",
            "adjustmentData": plistlib.dumps({"slowMotion": {"regions": []}})}))
        self.add_sidecar("bad.aae", plistlib.dumps({"adjustmentData": b"bplist00invalid"}))
        self.add_sidecar("list.aae", plistlib.dumps([]))
        summary, details = self.diagnose()
        self.assertEqual(summary["evidence"], {"no_readable_reference": 2})
        self.assertEqual(summary["payload"], {"plist": 1, "malformed": 1})
        self.assertEqual(summary["status"]["unexpected_structure"], 1)
        self.assertNotIn("secret-id", json.dumps(details))
        self.assertNotIn("2021", json.dumps(summary))

    def test_bounded_streams(self):
        data = b'{"originalFilename":"private.jpg"}'
        for name, payload in [("zip", gzip.compress(data)),
                              ("stream", zlib.compress(plistlib.dumps({"assetUUID": "secret-id"}))),
                              ("short", gzip.compress(data)[:-1]),
                              ("tail", zlib.compress(data) + b"x"),
                              ("huge", zlib.compress(b"x" * 8192)),
                              ("unknown", b"bvx2example")]:
            self.add_sidecar(name + ".aae", plistlib.dumps({"adjustmentData": payload}))
        with patch.object(aae, "MAX_BYTES", 4096):
            summary, _ = self.diagnose()
        self.assertEqual(summary["encoding"], {"gzip": 1, "zlib": 1, "gzip_invalid": 1,
                         "zlib_invalid": 1, "zlib_over_limit": 1, "lzfse_signature": 1})
        self.assertEqual(summary["payload"], {"json": 1, "plist": 1, "undecoded": 3, "opaque": 1})
        self.assertEqual(summary["evidence"]["no_readable_reference"], 4)
        self.assertEqual(summary["distinct_candidate_actions"], {"move": 1})

    def test_camera_times_are_separate_from_explicit_matches(self):
        for n, date in enumerate(["2022:05:01 09:00:00", "2024:03:01 09:00:00"], 1):
            self.items.append(dict(path=f"IMG_0001 ({n}).jpg", ext="jpg", action="rename",
                                   tags={"ExifIFD:DateTimeOriginal": date}))
        for name, edit in [("IMG_0001 (1)O", dt.datetime(2023, 2, 3)),
                           ("IMG_O0001 (2)", "2023-02-03T00:00:00Z"),
                           ("IMG_0001O", "unknown"), ("IMG_O0001", 123)]:
            self.add_sidecar(name + ".aae", plistlib.dumps({"adjustmentTimestamp": edit}))
        summary, details = self.diagnose()
        timing = summary["timing"]
        self.assertEqual(timing["camera_outcomes"], {"one_by_edit": 2, "unknown_edit": 2})
        self.assertEqual(timing["unique_copy_times"], {"by_edit": 1, "after_edit": 1})
        self.assertEqual(timing["one_copy_by_edit"], {"sole_remaining": 1})
        self.assertEqual(len(details[0]["camera_candidates"]), 2)
        self.assertEqual(summary["distinct_candidate_actions"], {})
        self.assertNotIn("IMG_", json.dumps(summary))
        self.assertNotIn("2023", json.dumps(summary))

    def test_offsets_and_missing_times(self):
        edit = aae.edit_time(dt.datetime(2023, 1, 1))
        self.assertEqual(aae.chronology(edit, None), "unknown_capture")
        self.assertEqual(aae.chronology(edit, dt.datetime(2023, 1, 1, 1)), "timezone_uncertain")
        self.assertEqual(aae.chronology(edit, aae.edit_time("2023-01-01T01:00:00+02:00")), "by_edit")
        self.assertEqual(aae.chronology(edit, aae.edit_time("2022-12-31T23:00:00-02:00")), "after_edit")

    def test_stale_link_and_size_limit(self):
        path = self.add_sidecar("stale.AAE", b"original")
        path.write_bytes(b"changed contents")
        link = self.add_sidecar("link.AAE", b"synthetic")
        link.unlink()
        link.symlink_to(path)
        self.add_sidecar("oversize.AAE", b"too large")
        with patch.object(aae, "MAX_BYTES", 3):
            summary, _ = self.diagnose()
        self.assertEqual(summary["status"], {"unreadable_or_changed": 2, "over_size_limit": 1})

    def test_outside_or_wrong_extension_stops_before_reads(self):
        for path in (self.base / "outside.aae", self.roots[1] / "../outside.aae",
                     self.roots[1] / "photo.heic"):
            with self.subTest(path=path), patch.object(aae, "read_sidecar") as read:
                self.items.append(dict(root=1, ext="aae", path=str(path)))
                with self.assertRaises(ValueError):
                    self.diagnose()
                read.assert_not_called()
                self.items.pop()

    def test_377_files_through_cli(self):
        # The media paths are deliberately absent. Only the inventoried sidecars exist.
        for i in range(377):
            self.add_sidecar(f"fixture-{i}.AAE", plistlib.dumps({
                "adjustmentData": plistlib.dumps({"assetFilename": "PRIVATE.JPG"},
                                                fmt=plistlib.FMT_BINARY)}))
        state = self.base / "Library/Application Support/SynologyPhotoScan"
        state.mkdir(parents=True, mode=0o700)
        report = state / "scan/private.json"
        report.parent.mkdir()
        report.write_text("{}")
        os.utime(report, (1, 1))
        oscan = state / "scan/offline-test/private.json"
        oscan.parent.mkdir()
        oscan.write_text(json.dumps(dict(summary=dict(complete=True, files=len(self.items)),
                                         files=self.items)))
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.roots[1].iterdir()}
        args = ["photo_aae.py", "--mobile", str(self.roots[0]), "--other", str(self.roots[1])]
        with patch.object(Path, "home", return_value=self.base), \
                patch.object(aae.sys, "argv", args), \
                patch.object(aae.scan, "check_share", return_value=(self.device, "synthetic")), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(aae.main(), 0)
        summary = json.loads(out.getvalue())
        self.assertEqual(summary["evidence"], {"one_filename_candidate": 377})
        self.assertEqual(summary["distinct_candidate_actions"], {"move": 1})
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                  for p in self.roots[1].iterdir()})
        private = next(oscan.parent.glob("aae-*/aae-private.json"))
        self.assertEqual(len(json.loads(private.read_text())), 377)
        for secret in ["fixture-", "private.jpg", "secret-id", str(self.base)]:
            self.assertNotIn(secret, out.getvalue())
