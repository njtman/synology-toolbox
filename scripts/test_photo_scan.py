import base64
import contextlib
import errno
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import photo_scan as scanner


class ScannerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.mobile = self.base / "Mobile Backup"
        self.month = self.mobile / "2023/08"
        self.month.mkdir(parents=True)
        self.other = self.base / "Other"
        self.other.mkdir()
        self.roots = self.mobile, self.other
        self.state = self.base / "reports"
        self.share = self.base.stat().st_dev, "synthetic"

    def scan(self):
        with patch.object(scanner, "check_share", return_value=self.share), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return scanner.run(self.roots, self.state)

    def test_missing_mount(self):
        with self.assertRaises(ValueError):
            scanner.check_share(self.roots)

    def test_inventory_heartbeat_and_cancellation(self):
        started = threading.Event()
        waiting = threading.Event()

        class ProgressLog(io.StringIO):
            def write(self, line):
                if "in progress" in line:
                    started.set()
                if "waiting" in line and started.is_set():
                    waiting.set()
                return super().write(line)

        (self.month / "sensitive.jpg").write_bytes(b"synthetic")
        with patch.object(scanner, "check_share", return_value=self.share), \
                contextlib.closing(sqlite3.connect(":memory:")) as db, \
                contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(ProgressLog()) as log:
            scan = scanner.Scan(self.roots, db)
            with scanner.inventory_progress(scan, interval=0.01):
                self.assertIn("starting", log.getvalue())
                scan.inventory()
                self.assertTrue(waiting.wait(2))
            self.assertEqual(out.getvalue(), "")
            self.assertNotIn("sensitive", log.getvalue())
            self.assertIn("complete", log.getvalue())
            self.assertEqual(len(scan.items), 1)
            log.truncate(0)
            with self.assertRaises(KeyboardInterrupt):
                with scanner.inventory_progress(scan):
                    raise KeyboardInterrupt
            self.assertNotIn("complete", log.getvalue())

    def test_real_metadata_and_resume(self):
        gif = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==")
        original = self.month / "private.gif"
        copy = self.other / "private (1).gif"
        original.write_bytes(gif)
        copy.write_bytes(gif)
        (self.other / "link.gif").symlink_to(original)
        (self.other / "@eaDir").mkdir()
        (self.other / "@eaDir/ignored.jpg").write_bytes(b"ignored")
        def snapshot():
            return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                    for root in self.roots for p in root.rglob("*") if p.is_file()}
        before = snapshot()
        self.assertEqual(self.scan(), 0)
        summary = next(self.state.glob("*/summary.json")).read_text()
        self.assertNotIn("private", summary)
        self.assertEqual(json.loads(summary)["counts"], {"keep": 1, "quarantine": 1})
        with patch.object(scanner, "digest", side_effect=AssertionError), \
                patch.object(scanner, "metadata", side_effect=AssertionError):
            self.assertEqual(self.scan(), 0)
        self.assertEqual(before, snapshot())
        copy.write_bytes(gif + b"x")
        self.assertEqual(self.scan(), 0)
        self.assertIn(0, [json.loads(p.read_text())["verified_duplicate_groups"]
                          for p in self.state.glob("*/summary.json")])

    def test_verified_numbered_copies_choose_one_keeper_online_and_offline(self):
        for n in (10, 2, 3):
            (self.month / f"photo ({n}).jpg").write_bytes(b"identical")
        with patch.object(scanner, "metadata", lambda batch: {str(i["path"]): {} for i in batch}):
            self.assertEqual(self.scan(), 0)
        report = next(self.state.glob("*/private.json"))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            scanner.reclassify(report, self.mobile)
        for path in (report, next(report.parent.glob("offline-*/private.json"))):
            data = json.loads(path.read_text())
            self.assertEqual(data["summary"]["resolved_numbered_groups"], 1)
            self.assertEqual(data["summary"]["counts"], {"rename": 1, "quarantine": 2})
            keeper = str(self.month / "photo (2).jpg")
            for item in data["files"]:
                self.assertTrue(item["verified"])
                if item["path"] == keeper:
                    self.assertEqual(item["destination"], str(self.month / "photo.jpg"))
                else:
                    self.assertEqual(item["retained"], keeper)
                    self.assertNotIn("destination", item)

    def test_numbered_tie_blockers(self):
        for blocker in ("occupied", "other proposal", "sidecar", "different folders"):
            with self.subTest(blocker=blocker):
                plan = scanner.Classification()
                for n in (1, 2):
                    folder = self.month
                    if blocker == "different folders" and n == 2:
                        folder = self.mobile / "2024/01"
                    plan.items.append(dict(path=folder / f"photo ({n}).jpg", root=0,
                                           ext="jpg", tags={}, reasons=[], verified=True, sha256="match"))
                if blocker == "occupied":
                    plan.occupied.add(scanner.key(self.month / "PHOTO.jpg"))
                elif blocker == "other proposal":
                    plan.items.append(dict(path=self.month / "photo (3).jpg", root=0,
                                           ext="jpg", tags={}, reasons=[]))
                elif blocker == "sidecar":
                    plan.items.append(dict(path=self.month / "photo (1).aae", root=0,
                                           ext="aae", tags={}, reasons=[]))
                plan.propose()
                self.assertEqual(plan.resolved_numbered_groups, 0)
                self.assertTrue(all(i["action"] == "review" for i in plan.items))

    def test_decisions(self):
        files = [self.month / "A.jpg", self.month / "a (1).jpg", self.month / "solo (2).jpg",
                 self.month / "pair.jpg", self.other / "movie.mov", self.other / "chat.jpg",
                 self.other / "standalone.mp4", self.month / "edit.AAE", self.month / "edit (2).jpg",
                 self.other / "A.jpg", self.month / "x (1).jpg", self.month / "x (2).jpg"]
        for index, path in enumerate(files):
            path.write_bytes(bytes([index]))
        def tags(batch):
            rows = {str(i["path"]): {"ExifIFD:DateTimeOriginal": "2023:08:15 15:00:00"} for i in batch}
            for file in files[3:5]:
                rows[str(file)]["Apple:ContentIdentifier"] = "test"
            rows[str(files[5])] = {}
            return rows
        with patch.object(scanner, "metadata", tags):
            self.assertEqual(self.scan(), 0)
        report = json.loads(next(self.state.glob("*/private.json")).read_text())
        items = {i["path"]: i for i in report["files"]}
        self.assertEqual([items[str(p)]["action"] for p in files],
                         ["keep", "keep", "rename", "review", "review", "review",
                          "move", "review", "review", "review", "keep", "keep"])
        self.assertEqual(items[str(files[6])]["destination"], str(self.month / "standalone.mp4"))
        self.assertEqual(report["summary"]["preserved_suffixes"], {"keep": 3})
        for index in (1, 10, 11):
            self.assertNotIn("destination", items[str(files[index])])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            source = next(self.state.glob("*/private.json"))
            scanner.reclassify(source)
        offline = json.loads(next(source.parent.glob("offline-*/summary.json")).read_text())
        self.assertEqual(offline["preserved_suffixes"], {"keep": 3})
        self.assertEqual(offline["verified_duplicate_groups"], 0)

    def test_preserved_relocation_checks_fallback(self):
        for conflict in ("free", "occupied", "competing", "unknown"):
            with self.subTest(conflict=conflict):
                plan = scanner.Classification()
                plan.months["2023/08"].add(self.month)
                def add(folder, name, size):
                    path = folder / name
                    plan.occupied.add(scanner.key(path))
                    plan.items.append(dict(path=path, root=int(folder == self.other), ext="jpg",
                                           size=size, reasons=[],
                                           tags={"ExifIFD:DateTimeOriginal": "2023:08:14 12:00:00"}))
                add(self.month, "photo.jpg", 10)
                add(self.other, "photo (1).jpg", 10 if conflict == "unknown" else 12)
                if conflict == "occupied":
                    add(self.month, "PHOTO (1).JPG", 15)
                if conflict == "competing":
                    add(self.other, "photo (1) (2).jpg", 15)
                plan.propose()
                incoming = plan.items[1]
                if conflict == "free":
                    self.assertEqual(incoming["action"], "move")
                    self.assertEqual(incoming["destination"], self.month / "photo (1).jpg")
                    self.assertTrue(incoming["preserved_suffix"])
                else:
                    self.assertEqual(incoming["action"], "review")
                    self.assertIn("destination conflict", incoming["reasons"])
                    self.assertNotIn("preserved_suffix", incoming)

    def test_dates(self):
        self.assertIsNone(scanner.capture_month({"ExifIFD:DateTimeOriginal": "2024:02:03 00:00:00",
                                                 "QuickTime:CreateDate": "2024:03:05 00:00:00"}))
        self.assertIsNone(scanner.capture_month({"QuickTime:CreateDate": "2024:03:01 01:00:00"}))

    def test_pair_summary(self):
        def media(ext, root, identifier):
            tags = {"Apple:ContentIdentifier": identifier}
            if ext == "heic":
                tags["Apple:LivePhotoVideoIndex"] = 0
            return dict(ext=ext, root=root, tags=tags)

        items = [media("heic", 0, "private"), media("mov", 1, "PRIVATE"),
                 media("heic", 0, ""), media("jpg", 0, "duplicate"),
                 media("mov", 1, "duplicate"), media("mov", 0, "duplicate"),
                 media("jpg", 1, "only"), media("mov", 1, "alone")]
        self.assertEqual(scanner.pair_summary(items), {
            "identifier_groups": {"split_between_roots": 1, "ambiguous": 1,
                                  "photo_only": 1, "mov_only": 1},
            "video_index_files": {"with_identifier": 1, "without_identifier": 1}})

    def test_offline_reclassification_from_legacy_report(self):
        local = self.base / "Library/Application Support/SynologyPhotoScan"
        report = local / "scan/private.json"
        report.parent.mkdir(parents=True, mode=0o700)
        local.chmod(0o700)

        def record(path, identifier=None, year=2023):
            tags = {"ExifIFD:DateTimeOriginal": f"{year}:08:12 10:00:00",
                    "Apple:LivePhotoVideoIndex": 0}
            if identifier:
                tags["Apple:ContentIdentifier"] = identifier
            return dict(path=str(path), root=int(path.parent == self.other), size=5,
                        ext=path.suffix[1:], sig=[1, 5, 1, 1], tags=tags,
                        reasons=["Live Photo marker"], action="review", destination="stale")

        files = [record(self.month / "pair.jpg", "private"),
                 record(self.other / "pair.mov", "PRIVATE"),
                 record(self.month / "old (1).jpg", year=2019),
                 record(self.other / "old.mov"),
                 record(self.month / "together.jpg", "same"),
                 record(self.month / "together.mov", "same"),
                 record(self.month / "copy.jpg"), record(self.other / "copy (1).jpg")]
        for item in files[-2:]:
            item.update(verified=True, sha256="synthetic")
        original = json.dumps(dict(summary=dict(complete=True, files=len(files), skipped={}),
                                   files=files, errors=[]))
        report.write_text(original)
        self.mobile.rename(self.base / "disconnected")
        self.other.rename(self.base / "away")
        with patch.object(scanner, "check_share", side_effect=AssertionError), \
                patch.object(scanner, "metadata", side_effect=AssertionError), \
                patch.object(scanner.sys, "argv", ["photo_scan.py", "--reclassify"]), \
                patch.object(scanner.os, "umask"), patch.object(Path, "home", return_value=self.base), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(scanner.main(), 0)
        self.assertEqual(report.read_text(), original)
        self.assertNotIn("private", out.getvalue())
        self.assertTrue(json.loads(out.getvalue())["offline"])
        result = json.loads(next(report.parent.glob("offline-*/private.json")).read_text())
        self.assertEqual([i["action"] for i in result["files"]],
                         ["keep", "reunite", "rename", "move", "keep", "keep", "keep", "quarantine"])
        self.assertEqual(result["files"][1]["destination"], str(self.month / "pair.mov"))
        self.assertNotIn("stale", str(result))

    def test_reused_names_do_not_override_identifier_pair(self):
        plan = scanner.Classification()
        plan.months["2023/08"].add(self.month)
        def add(folder, name, tags):
            item = dict(path=folder / name, root=int(folder == self.other),
                        tags=tags, reasons=[], ext=Path(name).suffix[1:].lower())
            plan.items.append(item)
            return item

        still = add(self.month, "IMG_1000 (2).HEIC", {
            "Apple:ContentIdentifier": "pair",
            "ExifIFD:DateTimeOriginal": "2023:08:01 07:15:00"})
        movie = add(self.other, "IMG_1000 (2).mov", {
            "Keys:ContentIdentifier": "pair",
            "Keys:CreationDate": "2023:08:01 07:15:00-04:00",
            "QuickTime:CreateDate": "2023:08:01 11:15:00"})
        old = add(self.mobile / "2018/05", "IMG_1000 (1).jpg", {})
        other = add(self.mobile / "2023/09", "IMG_1000.HEIC",
                    {"ExifIFD:DateTimeOriginal": "2023:09:05 07:15:00"})
        plan.propose()
        self.assertIsNone(movie["month"])
        self.assertEqual(movie["action"], "reunite")
        self.assertEqual(movie["destination"], still["path"].with_suffix(".mov"))
        self.assertEqual(old["action"], "rename")
        self.assertEqual(other["action"], "keep")
        self.assertNotIn("related", movie)

    def test_filename_requires_independent_timing_evidence(self):
        for timestamp, held in [(None, False), ("2023:08:10 10:03:00", False),
                                ("2023:08:10 10:00:05", True),
                                ("2023:08:10 14:00:01+00:00", True)]:
            with self.subTest(timestamp=timestamp):
                plan = scanner.Classification()
                photo = dict(path=self.month / "photo.jpg", root=0, ext="jpg", reasons=[],
                             tags={"ExifIFD:DateTimeOriginal": "2023:08:10 10:00:00-04:00"})
                movie = dict(path=self.month / "photo.mov", root=0, ext="mov", reasons=[],
                             tags={"Keys:CreationDate": timestamp} if timestamp else {})
                plan.items = [photo, movie]
                plan.propose()
                self.assertEqual(photo["action"], "review" if held else "keep")
                self.assertEqual(movie["action"], photo["action"])

    def test_copied_movie_keeps_group_protected(self):
        plan = scanner.Classification()
        for root, path in [(0, self.month / "a.heic"), (1, self.other / "a.mov"),
                           (0, self.month / "a.mov")]:
            item = dict(path=path, root=root, ext=path.suffix[1:], reasons=[],
                        tags={"Keys:ContentIdentifier": "same"})
            if item["ext"] == "mov":
                item.update(verified=True, sha256="matching")
            plan.items.append(item)
        plan.propose()
        self.assertTrue(all(i["action"] == "review" for i in plan.items))
        self.assertTrue(all("identifier ambiguous" in i["reasons"] for i in plan.items))

    def test_sidecar_does_not_link_unrelated_years(self):
        plan = scanner.Classification()
        for folder, ext in [(self.month, "aae"), (self.month, "jpg"),
                            (self.mobile / "2019/02", "jpg")]:
            plan.items.append(dict(path=folder / ("photo." + ext), root=0,
                                   ext=ext, tags={}, reasons=[]))
        plan.propose()
        self.assertEqual([i["action"] for i in plan.items], ["review", "review", "keep"])

    def test_pair_holds(self):
        for risk in ("duplicate", "sidecar", "conflicting date", "occupied", "ambiguous"):
            with self.subTest(risk=risk):
                plan = scanner.Classification()
                plan.months["2023/08"].add(self.month)
                def add(path, identifier="same", year=2023):
                    tags = {"Apple:ContentIdentifier": identifier,
                            "ExifIFD:DateTimeOriginal": f"{year}:08:10 10:00:00"}
                    plan.items.append(dict(path=path, root=int(path.parent == self.other),
                                           tags=tags, reasons=[], ext=path.suffix[1:]))
                add(self.month / "pair.jpg")
                add(self.other / "pair.mov", year=2022 if risk == "conflicting date" else 2023)
                if risk == "duplicate":
                    add(self.other / "extra.mov", None)
                    for item in plan.items[1:]:
                        item.update(verified=True, sha256="test")
                elif risk == "sidecar":
                    add(self.other / "pair.aae", None)
                elif risk == "occupied":
                    plan.occupied.add(scanner.key(self.month / "pair.MOV"))
                elif risk == "ambiguous":
                    add(self.other / "extra.mov")
                plan.propose()
                self.assertTrue(all(i["action"] == "review" for i in plan.items))

    def test_iphone_layout_and_offline_report(self):
        folder = self.mobile / "iPhone/2026/10"
        folder.mkdir(parents=True)
        (folder / "existing.jpg").write_bytes(b"photo")
        (self.other / "clip.mov").write_bytes(b"clip")
        (self.mobile / "unrelated/2026/10").mkdir(parents=True)

        def tags(batch):
            return {str(i["path"]): {"QuickTime:CreateDate": "2026:10:05 01:00:00"} for i in batch}

        with patch.object(scanner, "metadata", tags):
            self.assertEqual(self.scan(), 0)
        report = next(self.state.glob("*/private.json"))
        data = json.loads(report.read_text())
        clip = next(i for i in data["files"] if i["root"])
        self.assertEqual(clip["action"], "move")
        self.assertEqual(clip["destination"], str(folder / "clip.mov"))
        self.mobile.rename(self.base / "offline")
        self.assertEqual(scanner.check_layout(report, self.mobile),
                         {"recognized_folders": 1, "other_media": {"unique": 1}})

    def test_ambiguous_layout(self):
        (self.mobile / "iPhone/2023/08").mkdir(parents=True)
        (self.other / "clip.mov").write_bytes(b"clip")
        tags = {str(self.other / "clip.mov"): {"QuickTime:CreateDate": "2023:08:15 12:00:00"}}
        with patch.object(scanner, "metadata", return_value=tags):
            self.assertEqual(self.scan(), 0)
        data = json.loads(next(self.state.glob("*/private.json")).read_text())
        self.assertEqual(data["summary"]["layout"]["other_media"], {"ambiguous": 1})
        self.assertEqual(data["files"][0]["action"], "review")
        self.assertNotIn("destination", data["files"][0])

    def test_changed_during_metadata(self):
        path = self.month / "changed (1).jpg"
        path.write_bytes(b"before")

        def change(batch):
            path.write_bytes(b"after")
            return {str(path): {}}

        with patch.object(scanner, "metadata", change):
            self.assertEqual(self.scan(), 1)
        report = json.loads(next(self.state.glob("*/private.json")).read_text())
        self.assertFalse(report["summary"]["complete"])
        self.assertEqual(report["files"][0]["action"], "review")

    def test_equal_hash_requires_byte_comparison(self):
        (self.month / "original.jpg").write_bytes(b"abc")
        (self.month / "original (1).jpg").write_bytes(b"def")
        with patch.object(scanner, "digest", return_value="same"), \
                patch.object(scanner, "metadata", lambda batch: {str(i["path"]): {} for i in batch}):
            self.assertEqual(self.scan(), 1)
        summary = json.loads(next(self.state.glob("*/summary.json")).read_text())
        self.assertEqual(summary["verified_duplicate_groups"], 0)

    def test_interruption(self):
        for name in ("first.jpg", "second.jpg"):
            (self.month / name).write_bytes(b"abc")
        def tags(batch):
            return {str(i["path"]): {} for i in batch}
        with patch.object(scanner, "metadata", tags), patch.object(scanner.time, "sleep"), \
                patch.object(scanner, "digest", side_effect=OSError(errno.EIO, "disconnect")) as read:
            self.assertEqual(self.scan(), 1)
            self.assertEqual(read.call_count, 6)
        with patch.object(scanner, "metadata", tags):
            self.assertEqual(self.scan(), 0)
        with patch.object(scanner, "check_share", side_effect=[self.share, (99, "changed")]), \
                contextlib.closing(sqlite3.connect(":memory:")) as db:
            with self.assertRaises(RuntimeError):
                scanner.Scan(self.roots, db).verify()
