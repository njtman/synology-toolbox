"""Synthetic inventories only. The archived paths below never need to exist."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import photo_aae as aae
import photo_dashboard as dashboard
import photo_scan as scan


def record(name, root=0, **extra):
    folder = "/example/Other/" if root else "/example/MobileBackup/iPhone/2020/01/"
    return dict(path=folder + name, root=root, ext=name.split(".")[-1].lower(),
                size=50, sig=[1, 2, 3], tags={}, **extra)


def evidence(sidecar, *files):
    rows = [dict(path=f["path"], basis="assumed_eastern", raw_seconds=18002,
                 same_copy=scan.companion_stem(f) == scan.aae_camera_hint(sidecar["path"])[2]
                 and bool(scan.COPY.search(scan.companion_stem(f)))) for f in files]
    return dict(path=sidecar["path"], status="parsed", camera_candidates=rows,
                evidence="no_readable_reference", edit_time_status="usable", candidates=[])


def fixture(base):
    source = base / "private.json"
    photo = record("IMG_0001 (2).HEIC")
    edit = record("IMG_0001 (2)O.aae", 1)
    other = record("IMG_O0002.AAE", 1)
    data = dict(summary=dict(complete=True, files=3, skipped={}), files=[photo, edit, other])
    source.write_text(json.dumps(data))
    folder = base / "offline-first/aae-example"
    folder.mkdir(parents=True)
    (folder / "aae-private.json").write_text(json.dumps([evidence(edit, photo),
        dict(evidence(other), edit_time_status="absent")]))
    return source


class AssociationTests(unittest.TestCase):
    def test_offline_cli_and_dashboard_repeat_without_mounted_share(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            base = home / "Library/Application Support/SynologyPhotoScan/scan"
            base.mkdir(parents=True)
            source = fixture(base)
            before = source.read_bytes()
            with patch.object(Path, "home", return_value=home), patch.object(scan, "check_state"), \
                    patch.object(scan, "check_share", side_effect=AssertionError), \
                    patch.object(scan, "metadata", side_effect=AssertionError), \
                    patch.object(scan.os, "umask"), contextlib.redirect_stderr(io.StringIO()):
                for flag in ([], ["--associate"], ["--associate"]):
                    with patch.object(scan.sys, "argv", ["photo_scan.py", "--reclassify"] + flag), \
                            contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(scan.main(), 0)
                    summary = json.loads(out.getvalue())
                    self.assertEqual(summary["counts"]["review"], 1 if flag else 2)
                    self.assertNotIn("IMG_", out.getvalue())
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(summary["aae_associations"], dict(unopposed=1, proposed=1, blocked={}, unresolved=1))
            data = dashboard.dashboard_data(scan.read_report(dashboard.latest_snapshot(source)))
            photo, edit, other = data["files"]
            self.assertEqual(photo["action"], "rename")
            self.assertEqual(edit["action"], "associate")
            self.assertEqual(edit["destination"], photo["destination"].replace(".HEIC", ".aae"))
            self.assertEqual(edit["association"], [edit["path"], photo["path"]])
            self.assertEqual(photo["association"], edit["association"])
            self.assertNotIn("association", other)

    def propose(self, items, details):
        plan = scan.Classification()
        for row in items:
            item = dict(row, path=Path(row["path"]))
            if item["ext"] == "aae":
                item.update(action="review", reasons=["preserve edit sidecar"])
            plan.items.append(item)
            plan.occupied.add(scan.key(item["path"]))
        return aae.propose_associations(plan, details), plan.items

    def test_no_fallback_to_another_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            (base / "first").mkdir()
            fixture(base / "first")
            (base / "second").mkdir()
            with self.assertRaises(ValueError):
                aae.saved_details(base / "second/private.json")

    def test_move_uses_final_folder_and_retained_number(self):
        edit = record("IMG_0001 (2)O.AAE", 1)
        target = Path(record("IMG_0001 (2).jpg")["path"])
        photo = record(target.name, 1, action="move", destination=target)
        lead = evidence(edit, photo)
        summary, items = self.propose([edit, photo], [lead])
        self.assertEqual(items[0]["destination"], target.with_suffix(".AAE"))
        self.assertEqual(summary["proposed"], 1)
        lead["camera_candidates"][0]["basis"] = "missing_capture"
        summary, items = self.propose([edit, photo], [lead])
        self.assertEqual(summary["unresolved"], 1)
        self.assertEqual(items[0]["action"], "review")

    def test_holds_and_case_insensitive_conflicts(self):
        edit = record("IMG_O0001.AAE", 1)
        photo = record("IMG_0001.jpg", action="keep")
        for action in ("quarantine", "review"):
            summary, items = self.propose([edit, dict(photo, action=action)], [evidence(edit, photo)])
            self.assertEqual(summary["blocked"], {"original_" + action: 1})
            self.assertEqual(items[0]["action"], "review")
        existing = record("img_0001.aae")
        plain = dict(path=existing["path"], status="parsed")
        summary, items = self.propose([edit, photo, existing], [evidence(edit, photo), plain])
        self.assertEqual(summary["blocked"], {"destination_conflict": 1})
        self.assertNotIn("association", items[1])

    def test_competing_sidecars_block_both(self):
        a, b = record("IMG_O0001.AAE", 1), record("IMG_0001O.aae", 1)
        photo, video = record("IMG_0001.jpg", action="keep"), record("IMG_0001.mov", action="keep")
        first, second = evidence(a, photo, video), evidence(b, photo, video)
        first["camera_candidates"][1]["raw_seconds"] = 90000
        second["camera_candidates"][0]["raw_seconds"] = 90000
        summary, items = self.propose([a, b, photo, video], [first, second])
        self.assertEqual(summary["blocked"], {"destination_conflict": 2})
        self.assertTrue(all("association" not in i for i in items))

    def test_live_photo_links_and_missing_competitors(self):
        edit = record("IMG_O0001.AAE", 1)
        photo = record("IMG_0001.jpg", action="keep")
        video = record("IMG_0001.mov", 1, action="reunite", partner=Path(photo["path"]),
                       destination=Path(photo["path"]).with_suffix(".mov"))
        photo["partner"] = Path(video["path"])
        files = [edit, photo, video]
        for details in ([], [evidence(edit, video)], [dict(evidence(edit), status="invalid_plist")]):
            with self.assertRaises(ValueError):
                self.propose(files, details)
        lead = evidence(edit, video, photo)
        lead["camera_candidates"][1]["raw_seconds"] = 90000
        summary, items = self.propose(files, [lead])
        self.assertEqual(summary["proposed"], 1)
        self.assertEqual(items[0]["destination"], video["destination"].with_suffix(".AAE"))
        self.assertTrue(all(i["association"] == items[0]["association"] for i in items))
