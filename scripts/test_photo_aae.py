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

    def test_formats_only(self):
        fields = dict(adjustmentFormatIdentifier="com.apple.example",
                      adjustmentFormatVersion="1.2", adjustmentData=b"private payload")
        self.add_sidecar("IMG_O0851.aae", plistlib.dumps(fields))
        fields["adjustmentFormatVersion"] = "1.10"
        self.add_sidecar("IMG_0852 (2)O.aae", plistlib.dumps(fields, fmt=plistlib.FMT_BINARY))
        self.add_sidecar("private.aae", plistlib.dumps(dict(
            adjustmentFormatIdentifier="private.jpg", adjustmentFormatVersion="private")))
        self.add_sidecar("missing.aae", plistlib.dumps({}))
        self.add_sidecar("bad.aae", b"bad")
        self.add_sidecar("changed.aae", b"old").write_bytes(b"changed")
        with patch.object(aae, "decode_payload", side_effect=AssertionError):
            result = aae.format_summary(self.items, self.roots, self.device, lambda: None)
        self.assertEqual(result["sidecars"], 6)
        self.assertEqual(result["status"], {"parsed": 4, "invalid_plist": 1, "unreadable_or_changed": 1})
        self.assertEqual(result["formats"], {"com.apple.example": 2, "missing": 1, "other_or_unrecognized": 1})
        for pattern in ("prefix_O", "copy_before_O"):
            self.assertEqual(result["by_filename_pattern"][pattern], {"com.apple.example": 1})
        self.assertEqual(result["versions_by_format"]["com.apple.example"], {"1.2": 1, "1.10": 1})
        cross = result["versions_by_filename_pattern"]
        self.assertEqual(cross["prefix_O"]["com.apple.example"], {"1.2": 1})
        self.assertEqual(cross["copy_before_O"]["com.apple.example"], {"1.10": 1})
        self.assertNotIn("private", json.dumps(result))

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

    def test_clock_gaps_and_dst(self):
        for month, utc_hour in [(1, 17), (7, 16)]:
            edit = aae.edit_time(dt.datetime(2023, month, 1, utc_hour, 3))
            local = dt.datetime(2023, month, 1, 12)
            gaps = aae.clock_gaps(edit, local)
            self.assertEqual(gaps["basis"], "assumed_eastern")
            self.assertEqual(gaps["adjusted_seconds"], 180)
            self.assertEqual(gaps["raw_seconds"], (utc_hour - 12) * 3600 + 180)
        for local in (dt.datetime(2023, 3, 12, 2, 30), dt.datetime(2023, 11, 5, 1, 30)):
            self.assertEqual(aae.clock_gaps(edit, local)["basis"], "dst_overlap_or_gap")
        explicit = aae.edit_time("2023-07-01T18:04:00+02:00")
        self.assertEqual(aae.clock_gaps(edit, explicit)["adjusted_seconds"], -60)
        self.assertEqual(aae.clock_gaps(local, explicit)["basis"], "unknown_edit_zone")
        self.assertEqual(aae.clock_gaps(None, explicit)["basis"], "missing_edit")
        self.assertEqual(aae.clock_gaps(edit, None)["basis"], "missing_capture")

    def test_gap_boundaries(self):
        self.assertEqual([aae.gap_bucket(s) for s in (0, 60, 300, 3600, 14399, 14400,
                                                      18000, 86400, 86401)],
                         ["up_to_1m", "up_to_1m", "1_to_5m", "5m_to_1h", "1_to_under_4h",
                          "4_to_5h", "4_to_5h", "5_to_24h", "over_24h"])

    def test_gaps_count_competitors_and_missing_metadata(self):
        for folder, copy, time in [("a", 1, "12:00:00"), ("b", 2, "12:05:00"),
                                   ("c", 2, "12:05:01"), ("d", 3, None)]:
            tags = {"ExifIFD:DateTimeOriginal": "2023:01:01 " + time} if time else {}
            self.items.append(dict(path=f"{folder}/IMG_1234 ({copy}).jpg", ext="jpg",
                                   action="rename", tags=tags))
        for name in ("IMG_1234 (1)O", "IMG_O1234 (2)", "IMG_1234O"):
            self.add_sidecar(name + ".aae", plistlib.dumps({
                "adjustmentTimestamp": dt.datetime(2023, 1, 1, 17, 5)}))
        summary, details = self.diagnose()
        gaps = summary["timing"]["gaps"]
        self.assertEqual(gaps["unique_copy"]["adjusted"], {"1_to_5m": 1})
        for group in ("multiple_copies", "unnumbered"):
            self.assertEqual(gaps[group]["adjusted"],
                             {"1_to_5m": 1, "up_to_1m": 1, "before_capture": 1})
        for report in gaps.values():
            self.assertEqual(report["within_5m"], {"multiple_incomplete": 1})
            self.assertEqual(report["sidecars"], 1)
        self.assertNotIn("1234", json.dumps(summary))
        self.assertNotIn("raw_seconds", json.dumps(summary))
        self.assertEqual(details[0]["camera_candidates"][0]["adjusted_seconds"], 300)

    def test_offline_offsets(self):
        state = self.base / "Library/Application Support/SynologyPhotoScan"
        folder = state / "scan/aae-example"
        folder.mkdir(parents=True)
        (folder.parent / "private.json").write_text("{}")
        rows = [dict(same_copy=True, basis="assumed_eastern", raw_seconds=14422,
                     adjusted_seconds=-3578), dict(same_copy=False, basis="missing_capture")]
        entries = [dict(status="parsed", path="IMG_1111 (2)O.aae", camera_candidates=rows),
                   dict(status="parsed", path="IMG_O1111.aae", camera_candidates=[rows[1]])]
        (folder / "aae-private.json").write_text(json.dumps(entries))
        with patch.object(Path, "home", return_value=self.base), \
                patch.object(aae.sys, "argv", ["photo_aae.py", "--offsets"]), \
                patch.object(aae.scan, "check_state"), \
                patch.object(aae.scan, "check_share", side_effect=AssertionError), \
                patch.object(aae, "read_sidecar", side_effect=AssertionError), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(aae.main(), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["unique_copy"]["adjusted_negative"], {"-01:00": 1})
        self.assertEqual(report["unique_copy"]["raw"], {"+04:00": 1})
        self.assertEqual(report["other_sidecars"]["unavailable"], 1)
        self.assertNotIn("1111", out.getvalue())
        self.assertNotIn("14422", out.getvalue())

    def test_timing_match_boundaries(self):
        for delta, expected in [(-50460, "match"), (-50461, "outside"), (43260, "match"),
                                (43261, "outside"), (1800, "fractional"), (14461, "outside")]:
            self.assertEqual(aae.timing_match(dict(basis="assumed_eastern", raw_seconds=delta)), expected)
        self.assertEqual(aae.timing_match(dict(basis="explicit_offsets", adjusted_seconds=3600)), "outside")
        self.assertEqual(aae.timing_match(dict(basis="explicit_offsets", adjusted_seconds=-60)), "match")

    def test_uniqueness_offline(self):
        state = self.base / "Library/Application Support/SynologyPhotoScan"
        folder = state / "scan/aae-example"
        folder.mkdir(parents=True)
        (folder.parent / "private.json").write_text("{}")
        for n in range(1, 4):
            self.items.append(dict(path=f"IMG_2468 ({n}).jpg", ext="jpg", action="rename",
                                   tags={"ExifIFD:DateTimeOriginal": f"2023:01:0{n} 12:00:00"}))
        for n in (1, 2, 3):
            self.add_sidecar(f"IMG_2468 ({n})O.aae", plistlib.dumps({
                "adjustmentTimestamp": dt.datetime(2023, 1, n, 16, 0, 10)}))
        _, details = self.diagnose()
        private = folder / "aae-private.json"
        private.write_text(json.dumps(details))
        with patch.object(Path, "home", return_value=self.base), \
                patch.object(aae.sys, "argv", ["photo_aae.py", "--uniqueness"]), \
                patch.object(aae.scan, "check_state"), \
                patch.object(aae.scan, "check_share", side_effect=AssertionError), \
                patch.object(aae, "read_sidecar", side_effect=AssertionError), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(aae.main(), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["unopposed_timing_leads"], 3)
        self.assertEqual(report["by_group"]["unique_copy"], {"one": 3})
        self.assertNotIn("2468", out.getvalue())
        self.assertEqual(json.loads(private.read_text()), details)

        details[0]["camera_candidates"][1]["raw_seconds"] = 3600
        details[2]["camera_candidates"][0]["basis"] = "missing_capture"
        report = aae.uniqueness_summary(details)
        self.assertEqual(report["outcomes"], {"multiple": 1, "one": 2})
        self.assertEqual(report["shared_targets"], 1)
        self.assertEqual(report["one_match_holds"], {"shared_timing_match": 1, "incomplete_timing": 1})
        self.assertEqual(report["unopposed_timing_leads"], 0)

    def test_missing_edit_and_conflicting_leads(self):
        hit = dict(path="IMG_1234.jpg", basis="assumed_eastern", raw_seconds=-7200, same_copy=False)
        item = dict(path="IMG_O1234 (2).aae", status="parsed", edit_time_status="usable",
                    evidence="one_filename_candidate", candidates=[dict(path="different.jpg")],
                    camera_candidates=[hit, dict(hit, path="other.jpg", raw_seconds=1800)])
        unknown = dict(item, path="IMG_1234O.aae", edit_time_status="absent",
                       candidates=[], camera_candidates=[dict(hit, basis="missing_edit")])
        result = aae.uniqueness_summary([item, unknown])
        self.assertEqual(result["outcomes"], {"one": 1, "missing_edit": 1})
        self.assertEqual(result["held_one_match"], 1)
        self.assertEqual(result["one_match_holds"], {"copy_mismatch": 1,
            "fractional_hour_competitor": 1, "reference_conflict_or_unresolved": 1,
            "other_sidecar_unresolved": 1})

    def test_signed_bins(self):
        self.assertEqual([aae.signed_bin(s) for s in (-86401, -1800, -60, 61, 900, 86401)],
                         ["below_-24h", "-00:30", "+00:00", "off_grid", "+00:15", "above_24h"])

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
        with patch.object(Path, "home", return_value=self.base), \
                patch.object(aae.sys, "argv", args + ["--formats"]), \
                patch.object(aae.scan, "check_share", return_value=(self.device, "synthetic")), \
                patch.object(aae.tempfile, "mkdtemp", side_effect=AssertionError), \
                patch.object(aae.scan, "write_json", side_effect=AssertionError), \
                contextlib.redirect_stdout(io.StringIO()) as formats, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(aae.main(), 0)
        self.assertEqual(json.loads(formats.getvalue())["formats"], {"missing": 377})
        private = next(oscan.parent.glob("aae-*/aae-private.json"))
        self.assertEqual(len(json.loads(private.read_text())), 377)
        for secret in ["fixture-", "private.jpg", "secret-id", str(self.base)]:
            self.assertNotIn(secret, out.getvalue())
