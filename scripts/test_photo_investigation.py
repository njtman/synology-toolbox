import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import photo_scan as scanner


def item(name, action="review", **extra):
    return {"path": "/secret/" + name, "ext": name.split(".")[-1].lower(),
            "size": 1, "action": action, "tags": {}, "reasons": [], **extra}


class InvestigationTests(unittest.TestCase):
    def test_existing_folder_audit(self):
        files = [
            item("mobile/iPhone/2021/03/photo (1).jpg", root=0, month="2021/03"),
            item("mobile/iPhone/2021/03/photo (2).jpg", root=0, month="2024/05",
                 reasons=["destination conflict"]),
            item("mobile/iPhone/2024/05/clip.mov", "rename", root=0, month="2024/08"),
            item("mobile/iPhone/2024/05/unknown.jpg", root=0, month=None),
            item("mobile/2022/06/edits/file.jpg", root=0, month="2022/06"),
            item("mobile/unfiled.jpg", root=0, month="2022/06"),
            item("mobile/iPhone/2021/03/photo.aae", root=0, month=None),
            item("other/photo.jpg", root=1, month="2021/03"),
        ]
        before = json.dumps(files)
        summary, mismatches = scanner.audit_folders(files)
        self.assertEqual(json.dumps(files), before)
        self.assertEqual(summary["mobile_media"], 6)
        self.assertEqual(summary["placement"], dict(matches=2, mismatches=2,
                                                    uncertain_date=1, unrecognized_folder=1))
        self.assertEqual(summary["mismatches_with_conflicts"], 1)
        self.assertEqual(summary["mismatches_by_action"], {"review": 1, "rename": 1})
        self.assertEqual(mismatches, {1: dict(current="2021/03", destination="unique"),
                                      2: dict(current="2024/05", destination="missing")})
        self.assertNotIn("2021", json.dumps(summary))

    def test_conflict_targets(self):
        def blocked(name, target, **kwargs):
            return item(name, destination="/secret/" + target,
                        reasons=["destination conflict"], **kwargs)

        same = dict(verified=True, sha256="digest")
        files = [
            item("a.jpg", "keep", **same),
            blocked("a (1).jpg", "A.jpg", **same),
            blocked("b (1).jpg", "b.jpg"),
            blocked("other/b (2).jpg", "b.jpg", size=2),
            item("c.jpg", "keep"),
            blocked("c (1).jpg", "c.jpg"),
            blocked("c (2).jpg", "c.jpg"),
        ]
        result = scanner.destination_conflicts(files)
        self.assertEqual(result["files"], 5)
        self.assertEqual(result["by_operation"], {"rename": 4, "relocation": 1})
        self.assertEqual(result["targets"], 3)
        self.assertEqual(result["causes_by_target"],
                         {"occupied": 1, "competing": 1, "occupied_and_competing": 1})
        self.assertEqual(result["content_by_target"],
                         {"verified_identical": 1, "different": 1, "unknown": 1})

    def test_month_projection(self):
        def photo(path, month, size, date):
            return item(path, month=month, size=size, tags={"ExifIFD:DateTimeOriginal": date})

        files = [
            photo("folder/a (1).jpg", "2021/06", 1, "2021:06:02 12:00:00"),
            photo("folder/a (2).jpg", "2021/07", 2, "2021:07:02 12:00:00"),
            photo("elsewhere/A.JPG", "2021/06", 3, "2021:06:02 13:00:00"),
            photo("b.jpg", "2021/06", 1, "2021:06:02 12:00:00"),
            photo("b (1).jpg", "2021/06", 2, "2021:06:02 12:00:00"),
            item("a (3).jpg"), item("a (4).jpg", "quarantine", month="2021/06"),
            item("a.mov", month="2021/06"), item("a (1).mov", month="2021/06"),
        ]
        for entry in files[:2]:
            entry.update(destination="/secret/folder/a.jpg", reasons=["destination conflict"])
        result = scanner.destination_conflicts(files)
        self.assertEqual(result["different_content_by_month"], {"multiple_months": 1})
        projection = result["photo_projection"]
        self.assertEqual(projection["undated_photos_excluded"], 1)
        self.assertEqual(projection["content_by_target"], {"different": 2})
        self.assertEqual(projection["original_times_for_different_content"],
                         {"different_clock_times": 1, "same_clock_time": 1})

    def test_aae_candidate_counts(self):
        files = [item("1/IMG_0001.jpg", "rename"), item("2/IMG_0001.jpg", "keep"),
                 item("IMG_0001.aae"), item("IMG_0001 (2).AAE"), item("IMG_E0001.aae"),
                 item("unknown.aae"), item("standalone.jpg.aae"), item("standalone.jpg", "move")]
        result = scanner.sidecar_candidates(files)
        self.assertEqual(result["strongest_hint"],
                         {"exact_stem": 2, "copy_suffix_only": 1, "edited_name_only": 1, "no_match": 1})
        self.assertEqual(result["candidate_counts"], {"multiple": 3, "one": 1})
        self.assertEqual(result["sidecars_with_proposed_changes_to_candidates"], 4)
        self.assertEqual(result["distinct_candidate_actions"], {"rename": 1, "move": 1})

    def test_capital_o_is_removed_only_from_camera_sidecars(self):
        files = [item("IMG_O0851.aae"), item("IMG_0851O.AAE"), item("IMG_0851 (2).HEIC", "rename"),
                 item("IMG_851.jpg"), item("IMG_08510.jpg"), item("IMG_O0851.jpg")]
        original = json.dumps(files)
        result = scanner.sidecar_candidates(files)
        self.assertEqual(result["capital_O_patterns"], {"prefix_O": 1, "suffix_O": 1})
        self.assertEqual(result["candidate_outcomes"], {"one_file": 2})
        self.assertEqual(result["single_candidates_with_multiple_sidecars"], 1)
        self.assertEqual(result["distinct_candidate_actions"], {"rename": 1})
        self.assertEqual(json.dumps(files), original)
        for name in ("IMG_o0851.aae", "IMG_00851.aae", "IMG_08510.aae", "IMG_08O51.aae",
                     "IMG_O0851O.aae", "IMG_0851O.jpg", "OTHER_0851O.aae"):
            self.assertIsNone(scanner.aae_camera_hint(name))

    def test_copy_number_with_prefix_or_final_capital_o(self):
        files = [item("IMG_0123 (2)O.aae"),
                 item("IMG_O0123 (3).AAE"), item("IMG_0123 (10)O.aae"),
                 item("one/IMG_0123 (2).HEIC"), item("two/IMG_0123 (2).jpg"),
                 item("IMG_0123 (3).mov"), item("IMG_0123.jpg"),
                 item("personal-4567.aae")]
        result = scanner.sidecar_candidates(files)
        self.assertEqual(result["capital_O_patterns"],
                         {"copy_before_O": 2, "prefix_O": 1})
        self.assertEqual(result["same_copy_number"], {"multiple_files": 1, "one_file": 1, "none": 1})
        self.assertEqual(result["candidate_outcomes"], {"multiple_possible_originals": 3, "no_match": 1})
        self.assertEqual(result["unmatched_patterns"], {"????o???-####": 1})
        self.assertNotIn("personal", json.dumps(result))

    def test_o_between_camera_and_copy_numbers_is_not_a_marker(self):
        name = "IMG_8800O (2).aae"
        self.assertIsNone(scanner.aae_camera_hint(name))
        result = scanner.sidecar_candidates([item(name), item("IMG_8800 (2).HEIC")])
        self.assertEqual(result["candidate_outcomes"], {"no_match": 1})
        self.assertEqual(result["capital_O_patterns"], {})

    def test_capital_o_reused_names_and_pairs(self):
        files = [item("IMG_O0123.aae"), item("year1/IMG_0123.jpg"), item("year2/IMG_0123 (1).jpg"),
                 item("IMG_0456 (2)O.AAE"), item("IMG_0456.heic", partner="/secret/IMG_0456.mov"),
                 item("IMG_0456.mov", partner="/secret/IMG_0456.heic"), item("IMG_0001O.aae")]
        result = scanner.sidecar_candidates(files)
        self.assertEqual(result["candidate_outcomes"], {
            "multiple_possible_originals": 1, "one_live_photo_pair": 1, "no_match": 1})

    def test_offline_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            state = home / "Library/Application Support/SynologyPhotoScan"
            state.mkdir(mode=0o700, parents=True)
            report = state / "scan/offline-test/private.json"
            report.parent.mkdir(parents=True)
            scan = report.parents[1] / "private.json"
            scan.write_text("{}")
            os.utime(scan, (1, 1))
            files = [
                item("IMG-20230102-WA0001.jpg", tags={"Apple:ContentIdentifier": "private-id"}),
                item("file.mov", tags={"QuickTime:CreateDate": "2023:03:01 00:00:00"}),
                item("invalid.jpg", tags={"ExifIFD:CreateDate": "0000:00:00 00:00:00"}),
                item("other.jpg", tags={"ExifIFD:CreateDate": "2023:03:12 09:00:00",
                                        "ExifIFD:DateTimeOriginal": "2023:04:17 09:00:00"}),
            ]
            for file in files:
                file["reasons"] = ["missing or uncertain capture month"]
            original = json.dumps(dict(files=files, summary=dict(complete=True, offline=True, files=4)))
            report.write_text(original)
            with patch.object(Path, "home", return_value=home), \
                    patch.object(scanner.sys, "argv", ["photo_scan.py", "--investigate"]), \
                    patch.object(scanner.os, "umask"), \
                    patch.object(scanner, "check_share", side_effect=AssertionError), \
                    patch.object(scanner.subprocess, "run", side_effect=AssertionError), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(scanner.main(), 0)
            self.assertEqual(report.read_text(), original)
            for private in ("secret", "IMG-", "2023", "private-id", "other.jpg"):
                self.assertNotIn(private, output.getvalue())
            result = json.loads(output.getvalue())["uncertain_dates"]
            self.assertEqual(result["causes_by_media"]["photos"],
                             {"no_usable_tags": 1, "invalid_date": 1, "conflicting_months": 1})
            self.assertEqual(result["causes_by_media"]["videos"], {"timezone_boundary": 1})
            self.assertEqual(result["filename_hints"], {"calendar_date_pattern": 1, "whatsapp_pattern": 1})
