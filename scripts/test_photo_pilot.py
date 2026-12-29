"""Disposable local files only. No access to the owner's scan state or network."""
import contextlib
import errno
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import photo_pilot as pilot


def confirm(prompt):
    return prompt.split("Type ")[1].split(" to confirm")[0]


@unittest.skipUnless(sys.platform == "darwin", "macOS exclusive renames")
class PilotTests(unittest.TestCase):
    def setUp(self):
        stack = self.stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        base = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.state = base / "state"
        self.state.mkdir(mode=0o700)
        self.roots = base / "Photos/MobileBackup", base / "Photos/Other"
        self.month = self.roots[0] / "iPhone/2022/08"
        self.month.mkdir(parents=True)
        self.roots[1].mkdir()
        self.device = base.stat().st_dev
        stack.enter_context(patch.object(pilot.scan, "check_state"))
        self.mount = stack.enter_context(patch.object(pilot.scan, "check_share",
                                                     return_value=(self.device, "demo")))
        self.data = dict(mount=pilot.identity(self.roots), files=[],
                         summary=dict(files=12, complete=True, errors=0, offline=False))
        for n in range(12):
            path = self.month / f"IMG_{n:04} (1).HEIC"
            path.write_bytes(f"example {n}".encode())
            self.data["files"].append(dict(path=str(path), root=0, ext="heic", action="rename",
                destination=str(path.with_name(f"IMG_{n:04}.HEIC")), reasons=[],
                sig=pilot.scan.signature(path.stat()), tags={"ExifIFD:DateTimeOriginal": "2022:08:12 12:00:00"}))
        self.report = self.state / "original/private.json"
        self.report.parent.mkdir()
        self.report.write_text(json.dumps(self.data))
        self.source = Path(self.data["files"][0]["path"])
        self.target = Path(self.data["files"][0]["destination"])

    def start(self, db, limit=2):
        pilot.record(db, "probe", **self.data["mount"])
        pilot.prepare(db, self.state, self.roots, limit)

    def add_video(self, number, date="2021:02:10 12:00:00", suffix=""):
        path = self.roots[1] / f"IMG_{number:04}{suffix}.MOV"
        path.write_bytes(b"synthetic clip")
        item = dict(path=str(path), root=1, ext="mov", action="review",
                    sig=pilot.scan.signature(path.stat()),
                    tags={"Keys:CreationDate": date} if date else {})
        self.data["files"].append(item)
        self.data["summary"]["files"] += 1
        return item

    def test_different_months_requires_every_clip_to_be_separate(self):
        rows = self.data["files"]
        for i in range(11):
            self.add_video(i)
        self.add_video(1, None, " (2)")
        self.add_video(2, "2022:08:30 00:00:00", " (2)")
        rows[3]["tags"]["Apple:ContentIdentifier"] = "same-id"
        rows[15]["tags"]["Keys:ContentIdentifier"] = "same-id"
        rows[4]["verified"] = True
        rows[5]["partner"] = "pair"
        rows[6]["tags"]["Apple:LivePhotoVideoIndex"] = 12
        rows[19]["destination"] = str(self.month / "IMG_0007.MOV")
        rows[20]["tags"]["QuickTime:CreateDate"] = "2022:01:01 12:00:00"
        rows.append(dict(path=str(self.roots[1] / "IMG_0009 (2)O.aae"), ext="aae",
                         root=1, action="review"))
        rows.append(dict(path=str(self.month / "IMG_0010.xmp"), ext="xmp", root=0, action="review"))
        self.data["summary"]["files"] = len(rows)
        normal = list(pilot.candidates(self.data, self.roots))
        extra = list(pilot.candidates(self.data, self.roots, different_months=True))
        self.assertEqual([Path(m["source"]).name for m in normal], ["IMG_0011 (1).HEIC"])
        self.assertEqual([Path(m["source"]).name for m in extra],
                         ["IMG_0000 (1).HEIC", "IMG_0006 (1).HEIC"])

    def test_separated_clocks_scope_and_holds(self):
        rows = self.data["files"]
        for i in range(10):
            clip = self.add_video(i)
            clip["tags"] = {"QuickTime:CreateDate": "2022:08:01 00:00:00"}
        self.add_video(1, "2022:08:30 12:00:00", " (2)")
        self.add_video(2, None, " (2)")
        rows[3]["tags"]["Apple:ContentIdentifier"] = "hold"
        rows[4]["verified"] = True
        rows[5]["tags"]["ExifIFD:DateTimeOriginal"] = "2022:08:02 04:00:05"
        rows[18]["destination"] = str(self.month / "IMG_0006.mov")
        rows[19]["tags"]["Keys:CreationDate"] = "2999:01:10 12:00:00"
        rows[21]["tags"] = {"Keys:CreationDate": "2019:03:14 12:00:00",
                            "QuickTime:CreateDate": "2019:04:02 12:00:00"}
        self.add_video(10)
        rows.append(dict(path=str(self.roots[1] / "IMG_O0008.aae"), ext="aae", root=1, action="review"))
        self.data["summary"]["files"] = len(rows)
        def selected():
            return [Path(m["source"]).name for m in pilot.candidates(
                self.data, self.roots, separated_clocks=True)]
        self.assertEqual(selected(), ["IMG_0000 (1).HEIC", "IMG_0009 (1).HEIC"])
        rows[5]["tags"]["ExifIFD:DateTimeOriginal"] = "2022:08:02 04:00:06"
        self.assertIn("IMG_0005 (1).HEIC", selected())
        self.assertEqual(len(list(pilot.candidates(self.data, self.roots))), 1)
        self.assertEqual(len(list(pilot.candidates(self.data, self.roots, different_months=True))), 1)

    def test_separated_clocks_journal_and_video_recheck(self):
        clip = self.add_video(10)
        clip["tags"] = {"QuickTime:CreateDate": "2021:09:01 00:01:00"}
        known = self.add_video(10, suffix=" (2)")
        self.add_video(11, None)
        self.report.write_text(json.dumps(self.data))
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 10, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
        with patch.object(pilot.scan, "check_share", side_effect=AssertionError):
            preview = pilot.offline_summary(self.state, separated_clocks=True)
        self.assertEqual(preview["separated_clocks"], dict(assessed=2, previously_applied=0,
                         remaining=1, held={"unusable_clock": 1}))
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, None, True, True, separated_clocks=True)
            self.assertEqual(len(pilot.replay(db)[0]["videos"]), 2)
            self.assertTrue(pilot.execute(db, self.state, False, confirm, per_file=True))
            self.assertEqual(pilot.reconcile(db)[1], 1)
        self.assertEqual(pilot.offline_summary(self.state)["previously_applied"], 11)
        self.assertEqual(pilot.offline_summary(self.state, separated_clocks=True)["separated_clocks"]["remaining"], 0)
        with pilot.locked(self.state) as db:
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertTrue(self.target.exists())
            self.assertEqual(Path(clip["path"]).read_bytes(), b"synthetic clip")
            pilot.prepare(db, self.state, self.roots, None, True, True, separated_clocks=True)
            def change_video(prompt):
                Path(known["path"]).write_bytes(b"changed")
                return confirm(prompt)
            with self.assertRaisesRegex(ValueError, "video changed"):
                pilot.execute(db, self.state, False, change_video, per_file=True)
            self.assertEqual(pilot.replay(db)[1], 0)
            self.assertTrue((self.month / "IMG_0010 (1).HEIC").exists())
            before = pilot.last(db, "plan")
            with self.assertRaisesRegex(ValueError, "video changed"):
                pilot.prepare(db, self.state, self.roots, None, True, True, separated_clocks=True)
            self.assertEqual(pilot.last(db, "plan"), before)

    def test_different_months_clock_boundaries(self):
        photo = self.data["files"][0]
        photo["tags"] = {"ExifIFD:DateTimeOriginal": "2022:08:01 14:00:00+14:00"}
        clip = self.add_video(0, "2022:07:31 09:59:55-14:00")
        self.assertEqual(pilot.different_month_result(photo, [clip]), "near_month_boundary")
        clip["tags"]["Keys:CreationDate"] = "2022:07:31 09:59:54-14:00"
        self.assertEqual(pilot.different_month_result(photo, [clip]), "eligible")
        clip["tags"]["QuickTime:CreateDate"] = "2022:07:31 20:00:00Z"
        self.assertEqual(pilot.different_month_result(photo, [clip]), "near_month_boundary")
        clip["tags"]["QuickTime:CreateDate"] = "2022:07:31 20:00:00"
        self.assertIsNone(pilot.different_month_result(photo, [clip]))

    def test_different_months_summary_prepare_apply_and_rollback(self):
        clip = self.add_video(10)
        self.add_video(11, "2022:07:31 23:59:00")
        self.data["files"][11]["tags"] = {"ExifIFD:DateTimeOriginal": "2022:08:01 00:01:00"}
        self.report.write_text(json.dumps(self.data))
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 10, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
        with patch.object(pilot.scan, "check_share", side_effect=AssertionError), \
                patch.object(pilot, "directory", side_effect=AssertionError):
            self.assertEqual(pilot.offline_summary(self.state)["eligible_before_live_checks"], 0)
            result = pilot.offline_summary(self.state, different_months=True)
            self.assertEqual(result["different_months"], dict(assessed=2, previously_applied=0,
                             remaining=1, held={"near_month_boundary": 1}))
        with pilot.locked(self.state) as db:
            with patch.object(pilot, "reconcile", side_effect=AssertionError), \
                    patch.object(pilot, "file_info", wraps=pilot.file_info) as reads:
                pilot.prepare(db, self.state, self.roots, None, True, True, different_months=True)
                self.assertEqual([call.args[1] for call in reads.call_args_list], ["IMG_0010 (1).HEIC"])
            plan = pilot.replay(db)[0]
            self.assertTrue(plan["different_months"])
            self.assertEqual(len(plan["moves"]), 1)
            self.assertTrue(pilot.execute(db, self.state, False, confirm, per_file=True))
        self.assertEqual(pilot.offline_summary(self.state)["previously_applied"], 11)
        self.assertEqual(pilot.offline_summary(self.state, different_months=True)["different_months"]["remaining"], 0)
        with pilot.locked(self.state) as db:
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertTrue(self.target.exists())
            self.assertEqual(Path(clip["path"]).read_bytes(), b"synthetic clip")
            Path(clip["path"]).write_bytes(b"changed")
            before = pilot.last(db, "plan")
            with self.assertRaisesRegex(ValueError, "same-number video changed"):
                pilot.prepare(db, self.state, self.roots, None, True, True, different_months=True)
            self.assertEqual(pilot.last(db, "plan"), before)

    def test_cancelled_followup_can_retry_without_rechecking_completed_files(self):
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 10, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
            prior = pilot.last(db, "plan")
            with patch.object(pilot, "file_info", side_effect=KeyboardInterrupt), \
                    self.assertRaises(KeyboardInterrupt):
                pilot.prepare(db, self.state, self.roots, None, True, True)
            self.assertEqual(pilot.last(db, "plan"), prior)
        with pilot.locked(self.state) as db:
            with patch.object(pilot, "file_info", wraps=pilot.file_info) as reads:
                pilot.prepare(db, self.state, self.roots, None, True, True)
                self.assertEqual(reads.call_count, 2)
            self.assertEqual(pilot.replay(db)[0]["parent"], prior[0])
            self.assertEqual(pilot.replay(db)[1], 0)

    def test_completed_journal_requires_matching_file_identity(self):
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
            index, event = pilot.last(db, "verified")
            event["sig"][0] += 1
            db.execute("UPDATE events SET payload=? WHERE id=?", (json.dumps(event), index))
            with self.assertRaisesRegex(ValueError, "Completed file identity"):
                pilot.prepare(db, self.state, self.roots, None, True, True)

    def prepare_all(self, db):
        pilot.prepare(db, self.state, self.roots, 10, single_writer=True)
        pilot.execute(db, self.state, False, confirm)
        pilot.prepare(db, self.state, self.roots, None, single_writer=True, advance=True)

    def test_single_writer_reuses_only_within_batch(self):
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 2, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
            pilot.prepare(db, self.state, self.roots, None, single_writer=True, advance=True)
            self.mount.reset_mock()
            with patch.object(pilot, "BATCH_SIZE", 4), \
                    patch.object(pilot, "directory", wraps=pilot.directory) as folders, \
                    patch.object(pilot.os, "listdir", wraps=pilot.os.listdir) as listings, \
                    patch.object(pilot, "file_info", wraps=pilot.file_info) as reads:
                pilot.execute(db, self.state, False, confirm, per_file=True)
                self.assertEqual((folders.call_count, listings.call_count), (3, 3))
                self.assertEqual(reads.call_count, 20)
                self.assertEqual(self.mount.call_count, 6)  # approvals, three batches, final
            self.assertEqual(pilot.reconcile(db)[1], 10)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertEqual(pilot.reconcile(db)[1], 0)

    def test_cached_listing_never_authorizes_overwrite(self):
        with pilot.locked(self.state) as db:
            self.prepare_all(db)
            last = self.data["files"][-1]
            original = pilot.single_writer_rename
            def collide(fd, a, b):
                original(fd, a, b)
                Path(last["destination"]).write_bytes(b"late arrival")
            with patch.object(pilot, "single_writer_rename", collide), self.assertRaises(FileExistsError):
                pilot.execute(db, self.state, False, confirm, per_file=True)
            self.assertEqual(pilot.replay(db)[1], 1)
            self.assertEqual(Path(last["destination"]).read_bytes(), b"late arrival")
            self.assertTrue(Path(last["path"]).exists())

    def test_batch_stops_on_replaced_directory_and_releases_handle(self):
        with pilot.locked(self.state) as db:
            self.prepare_all(db)
            plan = pilot.replay(db)[0]
            with self.assertRaisesRegex(ValueError, "Folder path changed"):
                with pilot.batch_access(plan) as access:
                    fd, _ = access(plan["moves"][0])
                    self.month.rename(self.month.with_name("old"))
                    self.month.mkdir()
                    access(plan["moves"][1])
            with self.assertRaises(OSError):
                pilot.os.fstat(fd)

    def test_mount_change_at_batch_boundary_stops_before_next_file(self):
        with pilot.locked(self.state) as db:
            self.prepare_all(db)
            original = pilot.single_writer_rename
            def change(fd, a, b):
                original(fd, a, b)
                self.mount.return_value = (self.device, "other")
            with patch.object(pilot, "BATCH_SIZE", 1), \
                    patch.object(pilot, "single_writer_rename", change), self.assertRaisesRegex(ValueError, "Share changed"):
                pilot.execute(db, self.state, False, confirm, per_file=True)
            self.assertEqual(pilot.replay(db)[1], 1)
            self.assertTrue(Path(self.data["files"][-1]["path"]).exists())

    def test_interrupt_after_approval_then_check_per_file(self):
        with pilot.locked(self.state) as db:
            self.prepare_all(db)
            real = pilot.reconcile
            with patch.object(pilot, "reconcile", side_effect=[real(db), KeyboardInterrupt]), \
                    self.assertRaises(KeyboardInterrupt):
                pilot.execute(db, self.state, False, confirm)
            self.assertEqual(pilot.replay(db)[1], 0)
        with pilot.locked(self.state) as db, patch.object(pilot, "file_info", wraps=pilot.file_info) as reads:
            self.assertFalse(pilot.execute(db, self.state, False, lambda p: "", per_file=True))
            reads.assert_not_called()
            self.assertTrue(pilot.execute(db, self.state, False, confirm, per_file=True))
            self.assertEqual(reads.call_count, 4)
            self.assertEqual(pilot.replay(db)[1], 2)
            with self.assertRaisesRegex(ValueError, "already started"):
                pilot.execute(db, self.state, False, confirm, per_file=True)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertTrue(self.target.exists())

    def test_per_file_late_conflict_stops_and_preserves_completed_prefix(self):
        with pilot.locked(self.state) as db:
            self.prepare_all(db)
            last = self.data["files"][-1]
            Path(last["destination"]).write_bytes(b"other file")
            with self.assertRaises(ValueError):
                pilot.execute(db, self.state, False, confirm, per_file=True)
            self.assertEqual(pilot.replay(db)[1], 1)
            self.assertTrue(Path(last["path"]).exists())
            self.assertEqual(Path(last["destination"]).read_bytes(), b"other file")
            with self.assertRaisesRegex(ValueError, "already started"):
                pilot.execute(db, self.state, False, confirm, per_file=True)

    def test_per_file_blocks_mount_change_during_approval(self):
        with pilot.locked(self.state) as db:
            self.prepare_all(db)
            def change(prompt):
                self.mount.return_value = (self.device, "different")
                return confirm(prompt)
            with self.assertRaisesRegex(ValueError, "Share changed"):
                pilot.execute(db, self.state, False, change, per_file=True)
            self.assertEqual(pilot.replay(db)[1], 0)

    def test_all_above_limit_is_prepare_only_and_cancelable(self):
        for n in range(12, 1012):
            parent = self.month.parent / f"{n//100+1:02}"
            parent.mkdir(exist_ok=True)
            path = parent / f"IMG_{n:04} (1).HEIC"
            path.write_bytes(f"example {n}".encode())
            tags = {"ExifIFD:DateTimeOriginal": f"2022:{parent.name}:12 12:00:00"}
            self.data["files"].append(dict(self.data["files"][0], path=str(path), tags=tags,
                destination=str(parent / f"IMG_{n:04}.HEIC"), sig=pilot.scan.signature(path.stat())))
        self.data["summary"]["files"] = len(self.data["files"])
        self.data["files"][-1]["verified"] = True
        self.report.write_text(json.dumps(self.data))
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 10, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
        with patch.object(Path, "home", return_value=self.state), \
                patch.object(pilot, "locked", return_value=pilot.locked(self.state)), \
                patch.object(pilot, "latest", return_value=self.report), \
                patch.object(sys, "argv", ["photo_pilot.py", "next", "--all"]), \
                patch.object(pilot.os, "umask"), patch.object(pilot.os, "rename", side_effect=AssertionError):
            # CLI resolves its private report directory relative to Path.home().
            (self.state / "Library/Application Support/SynologyPhotoScan").mkdir(parents=True)
            pilot.main()
        review, = self.state.rglob("rename-review-*.txt")
        self.assertEqual(review.stat().st_mode & 0o777, 0o600)
        self.assertEqual(review.read_text().count(" -> "), 1001)
        self.assertNotIn("IMG_0000", review.read_text())
        self.assertNotIn("IMG_1011", review.read_text())
        with pilot.locked(self.state) as db:
            plan, done, _, _ = pilot.replay(db)
            self.assertTrue(plan["all_eligible"])
            self.assertEqual(len(plan["moves"]), 1001)
            self.assertEqual(done, 0)
            self.assertFalse(pilot.execute(db, self.state, False, lambda prompt: ""))
            self.assertEqual(pilot.replay(db)[1], 0)
            self.assertTrue(self.target.exists())
            self.assertTrue(all(Path(i["path"]).exists() for i in self.data["files"][10:]))

    def test_summary_offline_across_plans_and_rollback(self):
        self.data["files"][-1]["verified"] = True
        self.report.write_text(json.dumps(self.data))
        with pilot.locked(self.state) as db:
            self.start(db, 2)
            pilot.execute(db, self.state, False, confirm)
            pilot.prepare(db, self.state, self.roots, 3, advance=True)
            pilot.execute(db, self.state, False, confirm)
        journal = self.state / "pilot.sqlite"
        before = journal.read_bytes()
        with patch.object(pilot.scan, "check_share", side_effect=AssertionError), \
                patch.object(pilot, "file_info", side_effect=AssertionError):
            self.assertEqual(pilot.offline_summary(self.state), dict(offline=True,
                original_rename_proposals=12, previously_applied=5,
                eligible_before_live_checks=6, outside_standalone_filter=1))
        self.assertEqual(journal.read_bytes(), before)
        with pilot.locked(self.state) as db:
            pilot.execute(db, self.state, True, confirm)
        self.assertEqual(pilot.offline_summary(self.state)["eligible_before_live_checks"], 9)
        with pilot.locked(self.state) as db:
            pilot.record(db, "intent", index=0, reverse=False)
        with self.assertRaisesRegex(ValueError, "Interrupted"):
            pilot.offline_summary(self.state)

    def test_next_batch_checkpoint_resume_and_prior_rollback(self):
        for n in range(12, 111):
            path = self.month / f"IMG_{n:04} (1).HEIC"
            path.write_bytes(f"example {n}".encode())
            self.data["files"].append(dict(self.data["files"][0], path=str(path),
                destination=str(path.with_name(f"IMG_{n:04}.HEIC")), sig=pilot.scan.signature(path.stat())))
        self.data["summary"]["files"] = len(self.data["files"])
        self.report.write_text(json.dumps(self.data))
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 10, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
        with patch.object(Path, "home", return_value=self.state), \
                patch.object(pilot, "locked", return_value=pilot.locked(self.state)), patch.object(pilot, "latest", return_value=self.report), \
                patch.object(sys, "argv", ["photo_pilot.py", "next", "--limit", "101"]), \
                patch.object(pilot.os, "umask"), patch.object(pilot.scan, "run", side_effect=AssertionError):
            pilot.main()
        with pilot.locked(self.state) as db:
            plan, count, _, _ = pilot.replay(db)
            self.assertEqual((len(plan["moves"]), count, plan["mode"]), (101, 0, "single-writer"))
            self.assertTrue(plan["moves"][0]["source"].endswith("IMG_0010 (1).HEIC"))
            self.assertTrue(self.target.exists())
            original = pilot.single_writer_rename
            def stop(fd, a, b):
                if a == "IMG_0110 (1).HEIC":
                    raise OSError("disconnect")
                original(fd, a, b)
            with patch.object(pilot, "single_writer_rename", stop), self.assertRaises(OSError):
                pilot.execute(db, self.state, False, confirm)
            self.assertEqual(pilot.last(db, "checkpoint")[1]["verified"], 100)
            with self.assertRaises(ValueError):
                pilot.prepare(db, self.state, self.roots, 100, True, True)
        with pilot.locked(self.state) as db:
            self.assertEqual(pilot.reconcile(db)[1], 100)
            with self.assertRaises(ValueError):
                pilot.previous_plan(db)
            self.assertFalse(pilot.execute(db, self.state, False, lambda _: ""))
            self.assertTrue(pilot.execute(db, self.state, False, confirm))
            self.assertEqual(pilot.replay(db)[1], 101)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertEqual(pilot.replay(db)[1], 0)
            self.assertTrue(self.target.exists())
            pilot.previous_plan(db)
            self.assertEqual(pilot.reconcile(db)[1], 10)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertTrue(all(Path(row["path"]).exists() for row in self.data["files"]))

    def test_next_excludes_all_ancestors_and_stops_when_exhausted(self):
        with pilot.locked(self.state) as db:
            self.start(db, 10)
            pilot.execute(db, self.state, False, confirm)
            for n in (10, 11):
                pilot.prepare(db, self.state, self.roots, 1, advance=True)
                self.assertTrue(pilot.replay(db)[0]["moves"][0]["source"].endswith(f"IMG_{n:04} (1).HEIC"))
                pilot.execute(db, self.state, False, confirm)
            with self.assertRaisesRegex(ValueError, "No further"):
                pilot.prepare(db, self.state, self.roots, 1, advance=True)
            for count in (1, 10):
                pilot.execute(db, self.state, True, confirm)
                pilot.previous_plan(db)
                self.assertEqual(pilot.reconcile(db)[1], count)

    def test_next_refuses_damaged_prior_file_or_changed_report(self):
        with pilot.locked(self.state) as db:
            self.start(db)
            pilot.execute(db, self.state, False, confirm)
            self.target.write_bytes(b"altered")
            with self.assertRaises(ValueError):
                pilot.prepare(db, self.state, self.roots, 100, advance=True)
            with patch.object(pilot, "latest", return_value=self.state / "new/private.json"), \
                    self.assertRaisesRegex(ValueError, "New inventory"):
                pilot.prepare(db, self.state, self.roots, 100, advance=True)
            self.assertEqual(pilot.replay(db)[1], 2)

    def test_probe_and_real_exclusive_collision(self):
        folder = self.state / "scratch"
        folder.mkdir()
        pilot.probe(folder, self.device)
        self.assertEqual(set(p.name for p in folder.iterdir()), {"source", "occupied"})
        self.assertNotEqual((folder / "source").read_bytes(), (folder / "occupied").read_bytes())

    def test_single_writer_persists_and_rolls_back_without_probe(self):
        def accept(prompt):
            self.assertIn("SINGLE WRITER", prompt)
            return confirm(prompt)

        with pilot.locked(self.state) as db, patch.object(pilot, "exclusive", side_effect=AssertionError):
            pilot.record(db, "probe", passed=False)
            pilot.prepare(db, self.state, self.roots, 2, single_writer=True)
            self.assertFalse(pilot.execute(db, self.state, False, lambda p: "yes"))
            self.assertTrue(pilot.execute(db, self.state, False, accept))
            self.assertEqual(self.target.read_bytes(), b"example 0")
        with pilot.locked(self.state) as db, patch.object(pilot, "exclusive", side_effect=AssertionError):
            self.assertTrue(pilot.execute(db, self.state, True, accept))
            self.assertEqual(pilot.reconcile(db)[1], 0)
            self.assertEqual(self.source.read_bytes(), b"example 0")

    def test_reuse_inventory_after_verified_single_writer_rollback(self):
        before = self.report.read_bytes()
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
            self.assertTrue(pilot.execute(db, self.state, False, confirm))
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            prior, _, _, sigs = pilot.replay(db)
        with pilot.locked(self.state) as db, patch.object(pilot.scan, "run", side_effect=AssertionError):
            for limit in (2, 10):
                pilot.prepare(db, self.state, self.roots, limit, single_writer=True)
                plan, count, _, _ = pilot.replay(db)
                self.assertEqual(len(plan["moves"]), limit)
                self.assertEqual(count, 0)
                self.assertEqual(plan["moves"][0]["sig"], sigs[0])
                self.assertEqual(plan["moves"][0]["sha256"], prior["moves"][0]["sha256"])
            self.assertTrue(pilot.execute(db, self.state, False, confirm))
            self.assertEqual(pilot.reconcile(db)[1], 10)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
        self.assertEqual(self.report.read_bytes(), before)

    def test_changed_restored_file_blocks_inventory_reuse(self):
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
            pilot.execute(db, self.state, True, confirm)
            previous = pilot.last(db, "plan")
            self.source.write_bytes(b"changed 0")
            with self.assertRaises(ValueError):
                pilot.prepare(db, self.state, self.roots, 10, single_writer=True)
            self.assertEqual(pilot.last(db, "plan"), previous)

    def test_single_writer_last_check_after_intent_in_both_directions(self):
        original = pilot.record
        def collide(db, kind, **fields):
            original(db, kind, **fields)
            if kind == "intent":
                dest = self.source if fields["reverse"] else self.target
                dest.write_bytes(b"late arrival")
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
            for reverse in (False, True):
                with patch.object(pilot, "record", collide), self.assertRaises(FileExistsError):
                    pilot.execute(db, self.state, reverse, confirm)
                occupied, start = (self.source, self.target) if reverse else (self.target, self.source)
                self.assertEqual(occupied.read_bytes(), b"late arrival")
                self.assertEqual(start.read_bytes(), b"example 0")
                occupied.rename(self.month / f"unrelated-{reverse}")
                self.assertTrue(pilot.execute(db, self.state, reverse, confirm))

    def test_single_writer_refuses_dangling_link_and_unknown_target_state(self):
        self.target.symlink_to(self.month / "missing")
        with pilot.directory(self.month, (), self.device) as fd:
            with self.assertRaises(FileExistsError):
                pilot.single_writer_rename(fd, self.source.name, self.target.name)
            with patch.object(pilot.os, "stat", side_effect=PermissionError), self.assertRaises(PermissionError):
                pilot.single_writer_rename(fd, self.source.name, self.target.name)
        self.assertTrue(self.target.is_symlink())
        self.assertTrue(self.source.exists())

    def test_unsupported_exclusive_rename_reports_stage_without_fallback(self):
        folder = self.state / "scratch"
        folder.mkdir()
        with patch.object(pilot, "exclusive", side_effect=OSError(errno.ENOTSUP, "Unsupported")) as call:
            with self.assertRaisesRegex(OSError, "source -> occupied"):
                pilot.probe(folder, self.device)
        call.assert_called_once()
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["occupied", "source"])

    def test_capability_masks(self):
        self.assertIn(pilot.rename_support(self.state), ("supported", "unsupported", "unknown"))
        for valid, value, expected in [(0, 0x80000, "unknown"), (0x80000, 0, "unsupported"),
                                       (0x80000, 0x80000, "supported")]:
            def fake(path, attrs, result, size, opts):
                result[0], result[2], result[6] = size, value, valid
                return 0
            with patch.object(pilot.ctypes, "CDLL") as lib:
                lib.return_value.getattrlist.side_effect = fake
                self.assertEqual(pilot.rename_support(self.state), expected)

    def test_diagnose_only_reads_named_entries(self):
        folder = self.state / "SynologyPilotTest-0123456789abcdef"
        folder.mkdir()
        (folder / "source").write_bytes(b"unchanged")
        (folder / "private").touch()
        with patch.object(pilot, "Path", side_effect=lambda s: self.state.parent if s == "/Volumes" else Path(s)), \
                patch.object(Path, "is_mount", return_value=True), \
                patch.object(pilot, "exclusive", side_effect=AssertionError):
            result = pilot.diagnose_probe(folder)
            with self.assertRaises(ValueError):
                pilot.diagnose_probe(self.state / "Photos")
        self.assertEqual(result["files"], dict(source=True, occupied=False, renamed=False))
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual((folder / "source").read_bytes(), b"unchanged")

    def test_approval_lock_and_rollback_after_reopen(self):
        with pilot.locked(self.state) as db:
            with self.assertRaises(BlockingIOError), pilot.locked(self.state):
                pass
            self.start(db)
            self.assertFalse(pilot.execute(db, self.state, False, lambda p: "yes"))
            self.assertTrue(self.source.exists())
            self.assertTrue(pilot.execute(db, self.state, False, confirm))
            self.assertFalse(self.source.exists())
            self.assertEqual(self.target.read_bytes(), b"example 0")
        with pilot.locked(self.state) as db:
            self.assertFalse(pilot.execute(db, self.state, True, lambda p: confirm(p).replace("ROLLBACK", "APPLY")))
            self.assertEqual(pilot.reconcile(db)[1], 2)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertEqual(pilot.reconcile(db)[1], 0)
            indices = [json.loads(r[0])["index"] for r in db.execute(
                "SELECT payload FROM events WHERE kind='verified' ORDER BY id")]
            self.assertEqual(indices, [0, 1, 1, 0])
        self.assertEqual(self.source.read_bytes(), b"example 0")

    def test_missing_receipt_and_stale_scan(self):
        with pilot.locked(self.state) as db:
            with self.assertRaises(ValueError):
                pilot.prepare(db, self.state, self.roots, 2)
            self.data.pop("mount")
            self.report.write_text(json.dumps(self.data))
            pilot.record(db, "probe", **pilot.identity(self.roots))
            with self.assertRaises(ValueError):
                pilot.prepare(db, self.state, self.roots, 2)

    def test_source_changes_during_approval(self):
        def change(prompt):
            Path(self.data["files"][1]["path"]).write_bytes(b"altered")
            return confirm(prompt)
        with pilot.locked(self.state) as db:
            self.start(db)
            with self.assertRaises(ValueError):
                pilot.execute(db, self.state, False, change)
            self.assertTrue(self.source.exists())

    def test_collision_in_race_never_overwrites(self):
        original = pilot.exclusive
        def race(fd, a, b):
            self.target.write_bytes(b"other")
            original(fd, a, b)
        with pilot.locked(self.state) as db:
            self.start(db)
            with patch.object(pilot, "exclusive", race), self.assertRaises(FileExistsError):
                pilot.execute(db, self.state, False, confirm)
            self.assertEqual(self.target.read_bytes(), b"other")
            self.assertTrue(self.source.exists())
            with self.assertRaises(ValueError):
                pilot.reconcile(db)

    def test_disconnect_after_rename_reconcile_and_rollback(self):
        original = pilot.exclusive
        def stop(*args):
            original(*args)
            raise OSError("connection lost")
        with pilot.locked(self.state) as db:
            self.start(db)
            with patch.object(pilot, "exclusive", stop), self.assertRaises(OSError):
                pilot.execute(db, self.state, False, confirm)
        with pilot.locked(self.state) as db:
            self.assertEqual(pilot.reconcile(db)[1], 1)
            with self.assertRaises(ValueError):
                self.start(db)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertEqual(self.source.read_bytes(), b"example 0")

    def test_disconnect_before_rename_and_resume(self):
        with pilot.locked(self.state) as db:
            self.start(db)
            with patch.object(pilot, "exclusive", side_effect=OSError), self.assertRaises(OSError):
                pilot.execute(db, self.state, False, confirm)
        with pilot.locked(self.state) as db:
            self.assertEqual(pilot.reconcile(db)[1], 0)
            self.assertTrue(pilot.execute(db, self.state, False, confirm))
            self.source.write_bytes(b"occupied")
            with self.assertRaises(ValueError):
                pilot.execute(db, self.state, True, confirm)
            self.assertTrue(Path(self.data["files"][1]["destination"]).exists())

    def test_crash_in_another_process_after_first_rename(self):
        with pilot.locked(self.state) as db:
            self.start(db)
        child = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from test_photo_pilot import pilot, confirm
state = Path(sys.argv[1])
original = pilot.exclusive
def crash(*args):
    original(*args)
    os._exit(77)
with patch.object(pilot.scan, 'check_state'), patch.object(pilot.scan, 'check_share',
        return_value=(state.stat().st_dev, 'demo')), pilot.locked(state) as db:
    with patch.object(pilot, 'exclusive', crash):
        pilot.execute(db, state, False, confirm)
"""
        result = subprocess.run([sys.executable, "-B", "-c", child, str(self.state)],
                                cwd=Path(__file__).parent, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 77, result.stderr)
        with pilot.locked(self.state) as db:
            self.assertIsNotNone(pilot.replay(db)[2])
            self.assertEqual(pilot.reconcile(db)[1], 1)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            with self.assertRaises(ValueError):
                pilot.execute(db, self.state, False, confirm)
            self.assertEqual(self.source.read_bytes(), b"example 0")

    def test_replaced_parent_and_corrupt_manifest(self):
        with pilot.locked(self.state) as db:
            self.start(db)
            saved = self.month.with_name("saved")
            self.month.rename(saved)
            self.month.symlink_to(saved, target_is_directory=True)
            with self.assertRaises(OSError):
                pilot.execute(db, self.state, False, confirm)
            db.execute("UPDATE events SET payload='{}' WHERE kind='plan'")
            with self.assertRaises((KeyError, ValueError)):
                pilot.replay(db)

    def test_scan_binds_only_private_report(self):
        tags = {"ExifIFD:DateTimeOriginal": "2022:08:12 12:00:00"}
        with patch.object(pilot.scan, "metadata", lambda batch: {str(i["path"]): tags for i in batch}), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pilot.scan.run(self.roots, self.state), 0)
        source = pilot.latest(self.state)
        data = pilot.scan.read_report(source)
        self.assertEqual(data["mount"], self.data["mount"])
        self.assertNotIn("mount", data["summary"])
        with pilot.locked(self.state) as db:
            self.start(db)
            self.assertEqual(pilot.replay(db)[0]["inventory"], source.parent.name)

    def test_bad_paths_mount_change_and_limits(self):
        with pilot.locked(self.state) as db:
            with self.assertRaises(ValueError):
                self.start(db, 11)
            self.start(db, 10)
            self.assertEqual(len(pilot.replay(db)[0]["moves"]), 10)
            self.mount.return_value = (self.device, "other")
            with self.assertRaises(ValueError):
                pilot.execute(db, self.state, False, confirm)
        for path in ("/2022/08/IMG_0001 (1).jpg", "../IMG_0001 (1).jpg", "2022/08/IMG_0001 (1).mov"):
            with self.assertRaises(ValueError):
                pilot.check_names(Path(path), Path(path.replace(" (1)", "")))

    def sidecar_fixture(self):
        from test_photo_associations import evidence
        rows = self.data["files"]
        details = []
        for n in range(1, 6):
            photo = rows[n]
            edit = dict(path=str(self.roots[1] / f"IMG_{n:04} (1)O.aae"),
                        root=1, ext="aae", action="review", reasons=["preserve edit sidecar"], tags={})
            owner = dict(photo, path=photo["path"].replace("2022/08", "2015/04"),
                         action="keep", destination=None)
            for item in (edit, owner):
                path = Path(item["path"])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"support")
                item["sig"] = pilot.scan.signature(path.stat())
            rows.extend([edit, owner])
            media = [photo, owner]
            if n in (3, 4):
                media.append(self.add_video(n, None if n == 3 else "2019:02:12 12:00:00"))
            entry = evidence(edit, *media)
            for i, row in enumerate(entry["camera_candidates"]):
                row["raw_seconds"] = 18000 if i == (0 if n == 1 else 1) else 999999
                if n == 5:
                    row["basis"] = "missing_edit"
                    entry["edit_time_status"] = "absent"
            details.append(entry)
        self.data["summary"]["files"] = len(rows)
        self.report.write_text(json.dumps(self.data))
        folder = self.report.parent / "aae-test"
        folder.mkdir()
        report = folder / "aae-private.json"
        report.write_text(json.dumps(details))
        return report, details

    def prepare_aae_pairs(self, db, limit=1):
        report, details = self.sidecar_fixture()
        # Include an eligible pair with an unrelated video and a prefix-O edit.
        entry = details[3]
        rows = entry["camera_candidates"]
        rows[0]["raw_seconds"], rows[1]["raw_seconds"] = 18000, 999999
        old = Path(entry["path"])
        new = old.with_name("IMG_O0004.aae")
        old.rename(new)
        edit = next(i for i in self.data["files"] if i["path"] == str(old))
        edit.update(path=str(new), sig=pilot.scan.signature(new.stat()))
        entry["path"] = str(new)
        for row in rows:
            row["same_copy"] = False
        report.write_text(json.dumps(details))
        self.report.write_text(json.dumps(self.data))
        pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
        pilot.execute(db, self.state, False, confirm)
        pilot.prepare(db, self.state, self.roots, limit, True, True, paired=True)
        return Path(details[0]["path"]), self.month / "IMG_O0001.aae"

    def test_aae_pair_pilot_then_bulk(self):
        with pilot.locked(self.state) as db:
            side, target = self.prepare_aae_pairs(db)
            self.assertTrue(side.exists())
            self.assertFalse(target.exists())
            self.assertFalse(pilot.execute(db, self.state, False, lambda _: ""))
            self.assertTrue(pilot.execute(db, self.state, False, confirm))
            self.assertEqual(pilot.reconcile(db)[1], 2)
            self.assertEqual(target.read_bytes(), b"support")
            self.assertFalse(side.exists())
            self.assertEqual((self.month / "IMG_0001.HEIC").read_bytes(), b"example 1")
        summary = pilot.offline_summary(self.state, sidecars=True)
        self.assertEqual(summary["previously_applied"], 2)
        self.assertEqual(summary["sidecars"]["coordinated"]["eligible_before_live_checks"], 1)
        with pilot.locked(self.state) as db:
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertEqual(side.read_bytes(), b"support")
            self.assertFalse(target.exists())
            pilot.prepare(db, self.state, self.roots, None, True, True, paired=True)
            self.assertTrue(pilot.execute(db, self.state, False, confirm, per_file=True))
            self.assertEqual(pilot.reconcile(db)[1], 4)
            self.assertTrue((self.month / "IMG_O0004.aae").is_file())
            self.assertFalse((self.roots[1] / "IMG_O0004.aae").exists())
            pilot.prepare(db, self.state, self.roots, 1, True, True)
        self.assertEqual(pilot.offline_summary(self.state)["previously_applied"], 3)
        with pilot.locked(self.state) as db:
            pilot.previous_plan(db)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertTrue((self.roots[1] / "IMG_O0004.aae").is_file())
            self.assertTrue(self.target.exists())

    def test_aae_pair_interrupted_both_directions(self):
        rename = pilot.os.rename
        def interrupt(*args, **kwargs):
            rename(*args, **kwargs)
            raise KeyboardInterrupt
        with pilot.locked(self.state) as db:
            side, target = self.prepare_aae_pairs(db)
            with patch.object(pilot.os, "rename", interrupt), self.assertRaises(KeyboardInterrupt):
                pilot.execute(db, self.state, False, confirm)
        with pilot.locked(self.state) as db:
            self.assertEqual(pilot.reconcile(db)[1], 1)
            self.assertTrue(side.exists())
            with self.assertRaises(ValueError):
                pilot.prepare(db, self.state, self.roots, 1, True, True, paired=True)
        with self.assertRaisesRegex(ValueError, "Partially"):
            pilot.offline_summary(self.state)
        with pilot.locked(self.state) as db:
            with patch.object(pilot.os, "rename", interrupt), self.assertRaises(KeyboardInterrupt):
                pilot.execute(db, self.state, False, confirm)
            self.assertEqual(pilot.reconcile(db)[1], 2)
            self.assertTrue(target.exists())
            with patch.object(pilot.os, "rename", interrupt), self.assertRaises(KeyboardInterrupt):
                pilot.execute(db, self.state, True, confirm)
            self.assertEqual(pilot.reconcile(db)[1], 1)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertEqual(pilot.reconcile(db)[1], 0)
            self.assertTrue(side.exists())

    def test_aae_pair_refuses_changed_evidence_and_occupied_destination(self):
        with pilot.locked(self.state) as db:
            side, target = self.prepare_aae_pairs(db, None)
            target.write_bytes(b"occupied")
            with self.assertRaises((OSError, ValueError)):
                pilot.execute(db, self.state, False, confirm, per_file=True)
            self.assertEqual(target.read_bytes(), b"occupied")
            target.rename(self.roots[1] / "unrelated")
            side.write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                pilot.execute(db, self.state, False, confirm, per_file=True)
            (self.roots[1] / "IMG_0004.MOV").write_bytes(b"changed clip")
            with self.assertRaisesRegex(ValueError, "video changed"):
                pilot.execute(db, self.state, False, confirm, per_file=True)
            self.assertEqual(pilot.replay(db)[1], 0)
            self.assertTrue((self.month / "IMG_0001 (1).HEIC").exists())

    def test_coordinated_offline(self):
        report, details = self.sidecar_fixture()
        for entry in details[2:4]:
            rows = entry["camera_candidates"]
            rows[0]["raw_seconds"], rows[1]["raw_seconds"] = 18000, 999999
        report.write_text(json.dumps(details))
        with pilot.locked(self.state) as db:
            self.start(db, 1)
        with patch.object(pilot, "directory", side_effect=AssertionError), \
                patch.object(pilot.scan, "check_share", side_effect=AssertionError):
            result = pilot.offline_summary(self.state, sidecars=True)
        counts = result["sidecars"]["coordinated"]
        self.assertEqual(counts["assessed"], 3)
        self.assertEqual(counts["eligible_before_live_checks"], 2)
        self.assertEqual(counts["held"], {"video_month_unknown_or_same": 1})
        self.assertEqual(counts["by_group"]["video_and_sidecar"]["eligible"], 1)
        self.assertNotIn("IMG_", json.dumps(counts))

    def test_coordinated_holds(self):
        _, details = self.sidecar_fixture()
        items = {i["path"]: i for i in self.data["files"]}
        photo = self.data["files"][1]
        source = details[0]["path"]
        cases = [("sidecar_only", photo, [])]
        edits = {"0001": [source]}
        def assess():
            return pilot.coordinated_summary(items, cases, {source: photo["path"]}, edits, set())
        self.assertEqual(assess()["eligible_before_live_checks"], 1)
        edits["0001"].append("unresolved")
        self.assertEqual(assess()["held"], {"unresolved_sidecar_for_number": 1})
        edits["0001"].pop()
        conflict = str(self.month / "img_o0001.AAE")
        items["another"] = {"destination": conflict}
        self.assertEqual(assess()["held"], {"sidecar_destination_conflict": 1})
        items[conflict] = {}
        del items["another"]
        self.assertEqual(assess()["held"], {"sidecar_destination_conflict": 1})
        items[source]["verified"] = True
        self.assertEqual(assess()["held"], {"sidecar_hold": 1})

    def test_aae_elsewhere_apply_and_rollback(self):
        report, details = self.sidecar_fixture()
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
            pilot.prepare(db, self.state, self.roots, None, True, True, aae_elsewhere=True)
            plan = pilot.replay(db)[0]
            self.assertEqual(len(plan["aae_evidence"]), 5)
            self.assertEqual([Path(m["source"]).name for m in plan["moves"]],
                             ["IMG_0002 (1).HEIC", "IMG_0004 (1).HEIC"])
            self.assertTrue(pilot.execute(db, self.state, False, confirm, per_file=True))
        result = pilot.offline_summary(self.state, sidecars=True)
        self.assertEqual(result["previously_applied"], 3)
        self.assertEqual(result["sidecars"]["rename_proposals"], 3)
        report.write_text("[]")
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 1, True, True)
        self.assertEqual(pilot.offline_summary(self.state)["previously_applied"], 3)
        with pilot.locked(self.state) as db:
            pilot.previous_plan(db)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            for item in plan["aae_evidence"]:
                self.assertEqual(list(pilot.scan.signature(Path(item["path"]).stat())), item["sig"])
        self.assertEqual(pilot.offline_summary(self.state)["previously_applied"], 1)

    def test_aae_elsewhere_changed_support(self):
        _, details = self.sidecar_fixture()
        owner = Path(details[1]["camera_candidates"][1]["path"])
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
            pilot.prepare(db, self.state, self.roots, None, True, True, aae_elsewhere=True)
            before = pilot.last(db, "plan")
            def change_owner(prompt):
                owner.write_bytes(b"changed owner")
                return confirm(prompt)
            with self.assertRaisesRegex(ValueError, "AAE support"):
                pilot.execute(db, self.state, False, change_owner, per_file=True)
            self.assertEqual(pilot.replay(db)[1], 0)
            self.assertTrue((self.month / "IMG_0002 (1).HEIC").exists())
            Path(details[1]["path"]).write_bytes(b"changed edit")
            with self.assertRaisesRegex(ValueError, "AAE support"):
                pilot.prepare(db, self.state, self.roots, None, True, True, aae_elsewhere=True)
            self.assertEqual(pilot.last(db, "plan"), before)

    def test_offline_sidecar_breakdown(self):
        report, details = self.sidecar_fixture()
        with pilot.locked(self.state) as db:
            self.start(db, 1)
        with patch.object(pilot.scan, "check_share", side_effect=AssertionError), \
                patch.object(pilot, "directory", side_effect=AssertionError):
            before = pilot.offline_summary(self.state)
            result = pilot.offline_summary(self.state, sidecars=True)
            counts = result.pop("sidecars")
            self.assertEqual(result, before)
            self.assertEqual(counts["rename_proposals"], 5)
            self.assertEqual(counts["leads_outside_these_renames"], 3)
            self.assertEqual(counts["outcomes"], {"likely_original": 1, "timing_leads_point_elsewhere": 2,
                "video_still_requires_review": 1, "unresolved_sidecar_for_number": 1})
            self.assertNotIn("IMG_", json.dumps(counts))
            self.assertEqual(report.read_text(), json.dumps(details))
            report.write_text(json.dumps(details[:-1]))
            with self.assertRaisesRegex(ValueError, "complete AAE"):
                pilot.offline_summary(self.state, sidecars=True)

    def test_pilot_exclusions(self):
        rows = self.data["files"]
        rows[0]["verified"] = True
        rows[1]["partner"] = "example"
        rows[2]["tags"] = {}
        rows[3]["action"] = "quarantine"
        rows[4]["destination"] = str(self.month / "wrong.jpg")
        rows[5]["reasons"] = ["hold"]
        rows[6]["tags"] = {"ExifIFD:DateTimeOriginal": "2023:08:12 12:00:00"}
        for index, name in enumerate(["IMG_0007 (1)O.aae", "IMG_O0008.aae", "IMG_0009.mov"], 7):
            rows.append(dict(path=str(self.roots[1] / name), root=1, ext=name.split(".")[-1]))
        self.data["summary"]["files"] = len(rows)
        self.assertEqual(len(list(pilot.candidates(self.data, self.roots))), 2)

    def start_videos(self, db, limit=1):
        for i in range(4):
            clip = self.add_video(20+i, "2022:08:13 00:00:00", " (2)" if i else "")
            src = Path(clip["path"])
            target = self.month / (src.name if i in (0, 2) else f"IMG_{20+i:04}.MOV")
            clip.update(action="move", size=src.stat().st_size, destination=str(target),
                        preserved_suffix=i == 2, verified=i == 3, reasons=[])
        self.report.write_text(json.dumps(self.data))
        pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
        pilot.execute(db, self.state, False, confirm)
        with patch.object(pilot, "file_info", side_effect=AssertionError):
            pilot.prepare(db, self.state, self.roots, limit, True, True, video_moves=True)
        return self.roots[1] / "IMG_0020.MOV", self.month / "IMG_0020.MOV"

    def test_medium_video_duration_bounds(self):
        clip = self.add_video(20, "2022:08:13 00:00:00")
        src = Path(clip["path"])
        dst = self.month / src.name
        clip.update(action="move", size=src.stat().st_size, destination=str(dst))
        image = src.with_suffix(".jpg")
        image.write_bytes(b"image")
        self.data["files"].append(dict(path=str(image), root=1, ext="jpg", action="review",
            sig=pilot.scan.signature(image.stat()), tags={}))
        self.data["summary"]["files"] += 1
        self.report.write_text(json.dumps(self.data))
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
            for tags in ({"Duration":5}, {"Duration":10.1}, {"Duration":8, "StillImageTime":0}):
                with patch("photo_video_metadata.inspect", return_value=tags):
                    with self.assertRaisesRegex(ValueError, "No more eligible"):
                        pilot.prepare(db, self.state, self.roots, 1, True, True, medium_videos=True)
            with patch("photo_video_metadata.inspect", side_effect=[{"Duration":10}, {}]):
                pilot.prepare(db, self.state, self.roots, 1, True, True, medium_videos=True)
            pilot.execute(db, self.state, False, confirm)
            self.assertTrue(dst.exists())
            pilot.execute(db, self.state, True, confirm)
            self.assertTrue(src.exists())
            self.assertEqual(image.read_bytes(), b"image")

    def test_clock_video_protects_destination(self):
        clip = self.add_video(20, "2022:08:13 00:00:00")
        src = Path(clip["path"])
        dst = self.month / src.name
        clip.update(action="move", size=src.stat().st_size, destination=str(dst))
        image = self.month / "IMG_0020 (2).jpg"
        image.write_bytes(b"image")
        self.data["files"].append(dict(path=str(image), root=0, ext="jpg", action="keep",
            sig=pilot.scan.signature(image.stat()), tags={"ExifIFD:DateTimeOriginal":"2022:08:22 00:00:00"}))
        self.data["summary"]["files"] += 1
        self.report.write_text(json.dumps(self.data))
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
            pilot.prepare(db, self.state, self.roots, None, True, True, clock_videos=True)
            extra = dst.with_suffix(".heic")
            extra.touch()
            with self.assertRaisesRegex(ValueError, "Unexpected source companion"):
                pilot.execute(db, self.state, False, confirm)
            extra.unlink()
            pilot.execute(db, self.state, False, confirm)
            self.assertTrue(dst.exists())
            pilot.execute(db, self.state, True, confirm)
            self.assertTrue(src.exists())
            self.assertEqual(image.read_bytes(), b"image")

    def test_long_video_only_with_unchanged_source_photo(self):
        clip = self.add_video(20, "2022:08:13 00:00:00")
        src = Path(clip["path"])
        dst = self.month / src.name
        clip.update(action="move", size=src.stat().st_size, destination=str(dst))
        image = src.with_suffix(".jpg")
        image.write_bytes(b"private image")
        self.data["files"].append(dict(path=str(image), root=1, ext="jpg", action="review",
            sig=pilot.scan.signature(image.stat()), tags={}))
        self.data["summary"]["files"] += 1
        self.report.write_text(json.dumps(self.data))
        with pilot.locked(self.state) as db:
            pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
            pilot.execute(db, self.state, False, confirm)
            for tags in ({"Duration":10}, {"Duration":11, "StillImageTime":0}, {},
                         {"Duration":15, "Track:Duration":3}):
                with patch("photo_video_metadata.inspect", return_value=tags):
                    with self.assertRaisesRegex(ValueError, "No more eligible"):
                        pilot.prepare(db, self.state, self.roots, 1, True, True, long_videos=True)
            with patch("photo_video_metadata.inspect", side_effect=[{"Duration":11}, {}]):
                pilot.prepare(db, self.state, self.roots, 1, True, True, long_videos=True)
            extra = src.with_suffix(".png")
            extra.touch()
            with self.assertRaisesRegex(ValueError, "Unexpected source companion"):
                pilot.execute(db, self.state, False, confirm)
            extra.unlink()
            pilot.execute(db, self.state, False, confirm)
            self.assertEqual(dst.read_bytes(), b"synthetic clip")
            pilot.execute(db, self.state, True, confirm)
            self.assertEqual(src.read_bytes(), b"synthetic clip")
            with patch("photo_video_metadata.inspect", side_effect=[{"Duration":11}, {}]):
                pilot.prepare(db, self.state, self.roots, 1, True, True, long_videos=True)
            image.write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "Source image changed"):
                pilot.execute(db, self.state, False, confirm)

    def test_relocated_sidecar_video(self):
        with pilot.locked(self.state) as db:
            self.prepare_aae_pairs(db, None)
            pilot.execute(db, self.state, False, confirm)
            clip = next(i for i in self.data["files"] if i["path"].endswith("IMG_0004.MOV"))
            src = Path(clip["path"])
            dst = self.month.parent.parent / "2019/02" / src.name
            dst.parent.mkdir(parents=True)
            sidecar = self.month / "IMG_O0004.aae"
            clip.update(action="move", size=src.stat().st_size, destination=str(dst))
            self.report.write_text(json.dumps(self.data))
            pilot.prepare(db, self.state, self.roots, None, True, True, relocated_sidecars=True)
            plan = pilot.replay(db)[0]
            self.assertTrue(plan["relocated_sidecars"])
            self.assertEqual(len(plan["moves"]), 1)
            new_edit = src.with_name("IMG_O0004.aae")
            new_edit.touch()
            with self.assertRaisesRegex(ValueError, "Possible live video companion"):
                pilot.execute(db, self.state, False, confirm)
            new_edit.unlink()
            with patch.object(pilot, "file_info", wraps=pilot.file_info) as reads:
                pilot.execute(db, self.state, False, confirm)
                self.assertEqual(reads.call_count, 2)
            self.assertEqual(dst.read_bytes(), b"synthetic clip")
            self.assertTrue(sidecar.exists())
            pilot.execute(db, self.state, True, confirm)
            self.assertEqual(src.read_bytes(), b"synthetic clip")
            self.assertTrue(sidecar.exists())

    def test_video_pilot_bulk_history_and_reads(self):
        with pilot.locked(self.state) as db:
            src, dst = self.start_videos(db)
            self.assertFalse(pilot.execute(db, self.state, False, lambda _: ""))
            self.assertTrue(src.exists())
            with patch.object(pilot, "file_info", wraps=pilot.file_info) as reads, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertTrue(pilot.execute(db, self.state, False, confirm))
            self.assertEqual(reads.call_count, 2)
            self.assertIn("28/28 bytes", output.getvalue())
            self.assertEqual(dst.read_bytes(), b"synthetic clip")
            self.assertFalse(src.exists())
            self.assertEqual(pilot.reconcile(db)[1], 1)
            pilot.execute(db, self.state, True, confirm)
            self.assertTrue(src.exists())
            self.assertFalse(dst.exists())
            pilot.prepare(db, self.state, self.roots, 2, True, True, video_moves=True)
            pilot.execute(db, self.state, False, confirm)
            pilot.prepare(db, self.state, self.roots, None, True, True, video_moves=True)
            self.assertEqual(len(pilot.replay(db)[0]["moves"]), 1)
            pilot.execute(db, self.state, False, confirm)
            self.assertTrue((self.month / "IMG_0021.MOV").exists())
            self.assertTrue((self.month / "IMG_0022 (2).MOV").exists())
            self.assertTrue((self.roots[1] / "IMG_0023 (2).MOV").exists())
        summary = pilot.offline_summary(self.state, video_moves=True)
        self.assertEqual(summary["previously_applied"], 1)
        self.assertEqual(summary["video_moves"]["previously_applied"], 3)
        self.assertEqual(summary["video_moves"]["passed_offline"], 0)
        with pilot.locked(self.state) as db:
            pilot.execute(db, self.state, True, confirm)
            pilot.previous_plan(db)
            self.assertEqual(pilot.reconcile(db)[1], 2)
            pilot.execute(db, self.state, True, confirm)
            self.assertTrue(self.target.exists())
            self.assertTrue(src.exists())

    def test_video_disconnect_forward_and_reverse(self):
        rename = pilot.os.rename
        def disconnect(*args, **kwargs):
            rename(*args, **kwargs)
            raise KeyboardInterrupt
        with pilot.locked(self.state) as db:
            self.start_videos(db, None)
        for reverse, expected in ((False, 1), (True, 2)):
            with pilot.locked(self.state) as db:
                with patch.object(pilot.os, "rename", disconnect), self.assertRaises(KeyboardInterrupt):
                    pilot.execute(db, self.state, reverse, confirm)
            with pilot.locked(self.state) as db:
                with self.assertRaisesRegex(ValueError, "status"):
                    pilot.execute(db, self.state, reverse, confirm)
                self.assertEqual(pilot.reconcile(db)[1], expected)
                self.assertTrue(pilot.execute(db, self.state, reverse, confirm))
                self.assertEqual(pilot.reconcile(db)[1], 0 if reverse else 3)

    def test_video_no_copy_fallback_and_resume(self):
        with pilot.locked(self.state) as db:
            src, dst = self.start_videos(db, None)
            with patch.object(pilot.os, "rename", side_effect=OSError(errno.EXDEV, "device")), \
                    self.assertRaises(OSError):
                pilot.execute(db, self.state, False, confirm, per_file=True)
            self.assertTrue(src.exists())
            self.assertFalse(dst.exists())
            self.assertEqual(pilot.reconcile(db)[1], 0)
            with self.assertRaisesRegex(ValueError, "already started"):
                pilot.execute(db, self.state, False, confirm, per_file=True)
            self.assertTrue(pilot.execute(db, self.state, False, confirm))
            self.assertTrue(dst.exists())

    def test_video_conflict_and_folder_change(self):
        with pilot.locked(self.state) as db:
            src, dst = self.start_videos(db)
            dst.write_bytes(b"occupied")
            with self.assertRaises(FileExistsError):
                pilot.execute(db, self.state, False, confirm)
            self.assertEqual(dst.read_bytes(), b"occupied")
            dst.rename(dst.with_name("different.mov"))
            linked = self.month / "IMG_0020.HEIC"
            linked.write_bytes(b"possible companion")
            with self.assertRaisesRegex(ValueError, "companion"):
                pilot.execute(db, self.state, False, confirm)
            self.month.rename(self.month.with_name("saved"))
            self.month.mkdir()
            with self.assertRaisesRegex(ValueError, "folder identity"):
                pilot.execute(db, self.state, False, confirm)
            self.assertTrue(src.exists())

    def test_video_rollback_conflict_and_post_move_corruption(self):
        with pilot.locked(self.state) as db:
            src, dst = self.start_videos(db)
            pilot.execute(db, self.state, False, confirm)
            src.write_bytes(b"occupied")
            with self.assertRaises(FileExistsError):
                pilot.execute(db, self.state, True, confirm)
            self.assertEqual(src.read_bytes(), b"occupied")
            src.rename(src.with_name("different.mov"))
            dst.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                pilot.execute(db, self.state, True, confirm)
            self.assertFalse(src.exists())

    def test_video_corrupt_digest_after_rename(self):
        with pilot.locked(self.state) as db:
            src, dst = self.start_videos(db)
            original = pilot.file_info
            def mismatch(*args, **kwargs):
                sig, digest = original(*args, **kwargs)
                return sig, "0"*64 if dst.exists() else digest
            with patch.object(pilot, "file_info", mismatch), self.assertRaisesRegex(ValueError, "bytes changed"):
                pilot.execute(db, self.state, False, confirm)
            self.assertIsNotNone(pilot.replay(db)[2])
            self.assertEqual(pilot.reconcile(db)[1], 1)
            self.assertFalse(src.exists())

    def live_setup(self, db):
        files = self.data["files"]
        for n in (2, 3, 4):
            still = files[n]
            path = Path(still["path"])
            if n == 4:
                path = path.rename(Path(still["destination"]))
                still.update(path=str(path), sig=pilot.scan.signature(path.stat()))
            clip = self.add_video(n, None, "" if n == 4 else " (1)")
            still.update(action="keep", partner=clip["path"])
            del still["destination"]
            still["tags"]["Apple:ContentIdentifier"] = f"id-{n}"
            clip.update(action="reunite", partner=str(path), size=clip["sig"][1],
                        destination=str(path.with_suffix(".MOV")))
            clip["tags"]["Keys:ContentIdentifier"] = f"ID-{n}"
        conflict = self.month / "IMG_0003.MOV"
        conflict.write_bytes(b"occupied")
        files.append(dict(path=str(conflict), ext="mov", root=0, action="keep", tags={}))
        self.data["summary"]["files"] = len(files)
        self.report.write_text(json.dumps(self.data))
        self.start_single(db)
        self.stack.enter_context(patch.object(pilot.scan, "metadata",
            side_effect=lambda items: {i["path"]: i["tags"] for i in items}))

    def start_single(self, db):
        pilot.prepare(db, self.state, self.roots, 1, single_writer=True)
        pilot.execute(db, self.state, False, confirm)

    def test_live_competing_names_across_batches(self):
        files = []
        for n in (1, 2):
            still = self.month / f"IMG_7777 ({n}).HEIC"
            clip = self.roots[1] / f"IMG_7777 ({n}).MOV"
            tags = {"Apple:ContentIdentifier": str(n), "ExifIFD:DateTimeOriginal": "2022:08:12 12:00:00"}
            files.append(dict(path=str(still), root=0, ext="heic", action="keep", tags=tags, partner=str(clip)))
            files.append(dict(path=str(clip), root=1, ext="mov", action="reunite", tags=tags,
                              size=100, partner=str(still), destination=str(still.with_suffix(".MOV"))))
        result = pilot.live_photo_preview(files, self.roots, {})
        self.assertEqual(result["cleanup"], {"preserve_suffix": 2})
        result = pilot.live_photo_preview(files, self.roots, {files[1]["path"]: files[1]["destination"]})
        self.assertEqual(result["previously_applied"], 1)
        self.assertEqual(result["cleanup"], {"preserve_suffix": 1})

    def test_live_movie_change_stops_before_still_rename(self):
        with pilot.locked(self.state) as db:
            self.live_setup(db)
            pilot.prepare(db, self.state, self.roots, None, True, True, live_photos=True)
            (self.roots[1] / "IMG_0002 (1).MOV").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                pilot.execute(db, self.state, False, confirm, per_file=True)
            self.assertEqual(pilot.replay(db)[1], 0)
            self.assertTrue((self.month / "IMG_0002 (1).HEIC").exists())

    def test_journal_dashboard_offline(self):
        from photo_dashboard import dashboard_snapshot, render_dashboard
        with pilot.locked(self.state) as db:
            self.live_setup(db)
            pilot.prepare(db, self.state, self.roots, 1, True, True, live_photos=True)
            pilot.execute(db, self.state, False, confirm)
        data = json.loads(self.report.read_text())
        data["summary"]["skipped"] = {}
        for item in data["files"]:
            item.setdefault("size", item.get("sig", [0, 8])[1])
        data["files"][7].update(action="quarantine", retained=data["files"][0]["path"])
        self.report.write_text(json.dumps(data))
        original = render_dashboard(self.report, data).read_text().split("photo-review:")[1][:64]
        with patch.object(pilot.scan, "check_share", side_effect=AssertionError), \
                patch.object(pilot, "directory", side_effect=AssertionError):
            report, projected = dashboard_snapshot(self.state, self.report)
            output = render_dashboard(report, projected).read_text()
        self.assertEqual(output.split("photo-review:")[1][:64], original)
        payload = json.loads(output.split('id="data">')[1].split("</script>")[0])
        self.assertEqual(payload["progress"]["operations"], {"renames": 1, "live_pairs": 1, "live_stills": 1})
        self.assertEqual(payload["progress"]["totals"]["completed"], 3)
        rows = payload["files"]
        self.assertEqual(rows[7]["retained"], str(self.target))
        self.assertEqual(rows[7]["action"], "quarantine")
        self.assertEqual(rows[2]["partner"], rows[12]["path"])
        self.assertEqual(rows[12]["root"], 0)
        self.assertNotIn("destination", rows[12])
        self.assertEqual(rows[12]["original_path"], data["files"][12]["path"])
        self.assertEqual(rows[1]["action"], "review")
        self.assertNotIn("sig", rows[0])
        with pilot.locked(self.state) as db:
            pilot.execute(db, self.state, True, confirm)
        _, projected = dashboard_snapshot(self.state, self.report)
        self.assertEqual(projected["progress"]["operations"], {"renames": 1})
        self.assertEqual(projected["files"][12]["action"], "review")
        self.assertEqual(projected["files"][12]["root"], 1)
        with pilot.locked(self.state) as db:
            pilot.record(db, "intent", index=0, reverse=False)
        with self.assertRaisesRegex(ValueError, "Unresolved"):
            dashboard_snapshot(self.state, self.report)

    def test_live_roundtrip_mixed_and_history(self):
        with pilot.locked(self.state) as db:
            self.live_setup(db)
            pilot.prepare(db, self.state, self.roots, 1, True, True, live_photos=True)
            self.assertEqual(len(pilot.replay(db)[0]["moves"]), 2)
            self.assertFalse(pilot.execute(db, self.state, False, lambda _: ""))
            self.assertTrue(pilot.execute(db, self.state, False, confirm))
            self.assertEqual(pilot.reconcile(db)[1], 2)
            self.assertTrue((self.month / "IMG_0002.HEIC").exists())
            self.assertTrue((self.month / "IMG_0002.MOV").exists())
        result = pilot.offline_summary(self.state, live_photos=True)
        self.assertEqual(result["previously_applied"], 1)
        self.assertEqual(result["live_photos"]["previously_applied"], 1)
        with pilot.locked(self.state) as db:
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertTrue((self.month / "IMG_0002 (1).HEIC").exists())
            self.assertTrue((self.roots[1] / "IMG_0002 (1).MOV").exists())
            pilot.prepare(db, self.state, self.roots, None, True, True, live_photos=True)
            self.assertEqual(len(pilot.replay(db)[0]["moves"]), 4)
            self.assertTrue(pilot.execute(db, self.state, False, confirm, per_file=True))
            self.assertEqual(pilot.reconcile(db)[1], 4)
            self.assertEqual((self.month / "IMG_0003.MOV").read_bytes(), b"occupied")
            self.assertTrue((self.month / "IMG_0003 (1).MOV").exists())
            self.assertTrue((self.month / "IMG_0004.MOV").exists())
            pilot.prepare(db, self.state, self.roots, 1, True, True)
        summary = pilot.offline_summary(self.state, live_photos=True)
        self.assertEqual(summary["live_photos"]["previously_applied"], 3)
        self.assertEqual(summary["live_photos"]["passed_offline"], 0)
        with pilot.locked(self.state) as db:
            pilot.previous_plan(db)
            self.assertTrue(pilot.execute(db, self.state, True, confirm))
            self.assertEqual(pilot.reconcile(db)[1], 0)
            self.assertTrue((self.roots[1] / "IMG_0004.MOV").exists())

    def test_live_interrupt_resume_and_reverse(self):
        rename = pilot.os.rename
        def interrupted(*args, **kwargs):
            rename(*args, **kwargs)
            raise KeyboardInterrupt
        with pilot.locked(self.state) as db:
            self.live_setup(db)
            pilot.prepare(db, self.state, self.roots, 1, True, True, live_photos=True)
        for reverse in (False, True):
            with pilot.locked(self.state) as db:
                with patch.object(pilot.os, "rename", interrupted), self.assertRaises(KeyboardInterrupt):
                    pilot.execute(db, self.state, reverse, confirm)
            with pilot.locked(self.state) as db:
                self.assertEqual(pilot.reconcile(db)[1], 1)
            with self.assertRaisesRegex(ValueError, "Partial Live Photo"):
                pilot.offline_summary(self.state, live_photos=True)
            with pilot.locked(self.state) as db:
                self.assertTrue(pilot.execute(db, self.state, reverse, confirm))
                self.assertEqual(pilot.reconcile(db)[1], 0 if reverse else 2)

    def test_live_identifier_conflict_and_late_companion(self):
        with pilot.locked(self.state) as db:
            self.live_setup(db)
            before = pilot.last(db, "plan")
            with patch.object(pilot.scan, "metadata", side_effect=lambda items: {
                    i["path"]: {"Apple:ContentIdentifier": "changed"} for i in items}):
                with self.assertRaisesRegex(ValueError, "identifier differs"):
                    pilot.prepare(db, self.state, self.roots, 1, True, True, live_photos=True)
            self.assertEqual(pilot.last(db, "plan"), before)
            occupied = self.month / "IMG_0002.HEIC"
            occupied.write_bytes(b"live conflict")
            pilot.prepare(db, self.state, self.roots, 1, True, True, live_photos=True)
            self.assertEqual(len(pilot.replay(db)[0]["moves"]), 1)
            (self.roots[1] / "IMG_0002 (1).jpg").write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "companion in source"):
                pilot.execute(db, self.state, False, confirm)
            self.assertEqual(occupied.read_bytes(), b"live conflict")
            self.assertTrue((self.roots[1] / "IMG_0002 (1).MOV").exists())

    def test_live_target_occupied_after_approval(self):
        with pilot.locked(self.state) as db:
            self.live_setup(db)
            pilot.prepare(db, self.state, self.roots, None, True, True, live_photos=True)
            def occupy(prompt):
                (self.month / "IMG_0002.MOV").write_bytes(b"unrelated")
                return confirm(prompt)
            with self.assertRaises(ValueError):
                pilot.execute(db, self.state, False, occupy, per_file=True)
            self.assertEqual(pilot.replay(db)[1], 0)
            self.assertTrue((self.month / "IMG_0002 (1).HEIC").exists())

    def test_live_photo_preview_offline(self):
        for i in (2, 3, 4, 5, 6):
            still = self.data["files"][i]
            clip = self.add_video(i, None, " (1)" if i == 3 else "")
            still.update(action="keep", partner=clip["path"])
            del still["destination"]
            still["tags"]["Apple:ContentIdentifier"] = f"private-{i}"
            clip.update(action="reunite", partner=still["path"], size=100,
                        destination=str(Path(still["path"]).with_suffix(".MOV")))
            clip["tags"]["Keys:ContentIdentifier"] = f"PRIVATE-{i}"
            if i == 4:
                clip["tags"]["Keys:ContentIdentifier"] = "different"
            if i == 5:
                clip["tags"]["Keys:CreationDate"] = "2020:04:01 12:00:00"
            if i == 6:
                clip["partner"] = "wrong"
        self.report.write_text(json.dumps(self.data))
        with pilot.locked(self.state) as db:
            self.start(db, 1)
            pilot.execute(db, self.state, False, confirm)
        with patch.object(pilot.scan, "check_share", side_effect=AssertionError), \
                patch.object(pilot, "directory", side_effect=AssertionError):
            result = pilot.offline_summary(self.state, live_photos=True)
        preview = result["live_photos"]
        self.assertEqual(preview["assessed"], 5)
        self.assertEqual(preview["held"], {"identifier_or_partner_mismatch": 2, "capture_month_mismatch": 1})
        self.assertEqual(preview["passed_movie_names"], {"unchanged": 1, "match_still_name": 1})
        self.assertEqual(preview["numbered_stills_preserved"], 0)
        self.assertEqual(preview["cleanup"], {"remove_suffix": 2})
        self.assertEqual(preview["passed_movie_bytes"], 200)
        self.assertNotIn("IMG_", json.dumps(preview))
        self.assertNotIn("private-", json.dumps(preview))
        files = list(self.data["files"])
        occupied = self.add_video(77)
        files.append(occupied)
        locations = {occupied["path"]: str(self.month / "img_0002 (1).mov")}
        preview = pilot.live_photo_preview(files, self.roots, locations)
        self.assertEqual(preview["held"]["destination_conflict"], 1)
        self.assertEqual(preview["passed_offline"], 1)

    def test_video_move_preview_offline(self):
        for n in range(20, 27):
            clip = self.add_video(n, "2022:08:04 10:00:00", " (2)")
            clip.update(size=123, action="move", destination=str(self.month / f"IMG_{n:04}.MOV"))
            if n == 21:
                clip["verified"] = True
            if n == 22:
                clip["tags"]["Keys:ContentIdentifier"] = "private"
            if n == 23:
                clip["tags"] = {}
            if n == 24:
                clip["action"] = "reunite"
            if n == 25:
                clip.update(preserved_suffix=True, destination=str(self.month / Path(clip["path"]).name))
        self.data["files"].append(dict(path=str(self.month / "img_0026.mov"), ext="mov",
                                       root=0, action="keep", tags={}))
        self.data["summary"]["files"] += 1
        self.report.write_text(json.dumps(self.data))
        with pilot.locked(self.state) as db:
            self.start(db, 1)
            pilot.execute(db, self.state, False, confirm)
        with patch.object(pilot.scan, "check_share", side_effect=AssertionError), \
                patch.object(pilot, "directory", side_effect=AssertionError):
            preview = pilot.offline_summary(self.state, video_moves=True)["video_moves"]
        self.assertEqual(preview["assessed"], 6)
        self.assertEqual(preview["passed_offline"], 2)
        self.assertEqual(preview["passed_bytes"], 246)
        self.assertEqual(preview["passed_names"], {"preserve_suffix": 1, "remove_suffix": 1})
        self.assertEqual(preview["held"], {"duplicate_group": 1, "linked_or_held": 1,
                                         "uncertain_or_mismatched_month": 1, "destination_conflict": 1})
        self.assertNotIn("IMG_", json.dumps(preview))

    def test_video_preview_tracks_pair_locations(self):
        with pilot.locked(self.state) as db:
            side, target = self.prepare_aae_pairs(db)
            pilot.execute(db, self.state, False, confirm)
            plan, count, _, _ = pilot.replay(db)
            locations = {}
            pilot.record_locations(plan, count, locations)
            self.assertEqual(locations[str(side)], str(target))
            self.assertEqual(len(locations), 2)
        clip = self.add_video(1, "2022:08:04 10:00:00")
        clip.update(size=99, action="move", destination=str(self.month / "IMG_0001.MOV"))
        rows = [clip, dict(path=str(side), ext="aae", root=1, action="review")]
        preview = pilot.video_move_preview(rows, self.roots, locations)
        self.assertEqual(preview["held"], {"possible_destination_companion": 1})

    def test_video_exclusions_distinguish_shared_clips_and_photo_counts(self):
        boundary = self.add_video(1)
        boundary["tags"] = {"QuickTime:CreateDate": "2022:09:01 01:00:00"}
        first = self.data["files"][1]
        second = dict(first, tags={"ExifIFD:DateTimeOriginal": "2022:09:01 01:00:01"})
        missing = self.add_video(1, None, " (2)")
        other = self.add_video(2)
        other["action"] = "move"
        result = pilot.video_exclusions(self.data["files"], [
            (first, [boundary]), (second, [boundary]), (first, [missing, boundary])])
        self.assertEqual(result["photo_proposals"], 3)
        self.assertEqual(result["distinct_unknown_videos"], 2)
        self.assertEqual(result["causes_by_video"], {"timezone_boundary": 1, "no_usable_tags": 1})
        self.assertEqual(result["causes_by_photo"], {"timezone_boundary": 2, "mixed_causes": 1})
        self.assertEqual(result["clock_checks_by_photo"], {
            "all_clocks_separated": 1, "near_month_boundary": 1, "unusable_clock": 1})
        self.assertEqual(result["other_video_actions"], {"review": 2, "move": 1})
        self.assertEqual(result["linked_unknown_videos_in_other"], {"review": 2})
        self.assertIsNone(pilot.different_month_result(first, [boundary]))

    def test_exclusion_counts_are_private_and_read_only(self):
        rows = self.data["files"]
        rows[1]["verified"] = True
        rows[2]["tags"] = {}
        for n, ext, date in [(1, "mov", None), (3, "mov", "2020:08:10"),
                             (4, "mov", "2022:08:01"), (5, "mov", None),
                             (6, "aae", None), (7, "aae", None), (7, "mp4", None)]:
            name = f"IMG_{n:04} (1)O.aae" if ext == "aae" else f"IMG_{n:04}.{ext}"
            rows.append(dict(path=str(self.roots[1] / name), root=1, ext=ext, action="review",
                             tags={"ExifIFD:DateTimeOriginal": date + " 12:00:00"} if date else {}))
        rows.append(dict(rows[0], path=str(self.month / "IMG_0008 (2).jpg"), action="keep",
                         destination=None))
        self.data["summary"]["files"] = len(rows)
        self.report.write_text(json.dumps(self.data))
        with pilot.locked(self.state) as db:
            self.start(db, 1)
            pilot.execute(db, self.state, False, confirm)
        journal = self.state / "pilot.sqlite"
        before = (self.report.read_bytes(), journal.read_bytes())
        with patch.object(pilot.scan, "check_share", side_effect=AssertionError), \
                patch.object(pilot, "file_info", side_effect=AssertionError):
            result = pilot.offline_summary(self.state, exclusions=True)
        self.assertEqual(result["outside_standalone_filter"], 8)
        self.assertEqual(result["exclusions"]["primary"], {"duplicate_group": 1,
                         "missing_original_time": 1, "other_folder_camera_number_only": 5,
                         "same_folder_camera_number": 1})
        self.assertEqual(result["exclusions"]["other_folder_camera_number_only"],
                         {"video_and_sidecar": 1, "sidecar_only": 1, "video_unknown_month": 1,
                          "video_same_month_possible": 1, "videos_all_different_months": 1})
        self.assertEqual(result["exclusions"]["overlapping_reasons"]["video_number"], 5)
        videos = result["exclusions"]["video_diagnostic"]
        self.assertEqual(videos["photo_proposals"], 1)
        self.assertEqual(videos["causes_by_photo"], {"no_usable_tags": 1})
        self.assertEqual(videos["unknown_videos_per_photo"], {"one": 1})
        self.assertNotIn("IMG_", json.dumps(result))
        self.assertEqual(before, (self.report.read_bytes(), journal.read_bytes()))
