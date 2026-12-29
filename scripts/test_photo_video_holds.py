import unittest
from unittest.mock import patch

from photo_video_holds import diagnose


class VideoHolds(unittest.TestCase):
    def report(self, *companions, duplicate=False):
        clip = dict(path="/other/IMG_0001.mov", root=1, action="move", ext="mov",
                    tags={"QuickTime:CreateDate": "2022:08:03 12:00:00"}, size=10,
                    destination="/mobile/iPhone/2022/08/IMG_0001.mov", verified=duplicate)
        rows = [dict(clip, verified=False), *companions]
        originals = [clip] + [dict(i, path=i.get("original_path", i["path"])) for i in companions]
        with patch("photo_scan.check_share", side_effect=AssertionError):
            return diagnose(dict(mount=dict(roots=["/mobile", "/other"]),
                                 original_files=originals, files=rows))

    def test_purged_companion_does_not_release_keeper(self):
        result = self.report(duplicate=True)
        self.assertEqual(result["outcomes"]["duplicate_group"]["only_copy_after_purge"], 1)
        self.assertEqual(result["passed_offline"], 0)

    def test_unknown_clock_and_sidecar_overlap(self):
        photo = dict(path="/other/IMG_0001.jpg", root=1, ext="jpg", tags={})
        edit = dict(path="/other/IMG_O0001.aae", root=1, ext="aae", tags={})
        result = self.report(photo, edit)
        self.assertEqual(result["outcomes"]["possible_source_companion"], {"unresolved_sidecar": 1})
        self.assertEqual(result["missing_clock_names"], {"exact_stem": 1})
        self.assertEqual(result["missing_clock_formats"], {"jpg": 1})

    def test_journaled_sidecar(self):
        edit = dict(path="/mobile/iPhone/2020/01/IMG_O0001.aae", root=0, ext="aae", tags={},
                    original_path="/other/IMG_0001 (2)O.aae", operation="sidecars")
        self.assertEqual(self.report(edit)["outcomes"]["sidecar_number"], {"journaled_sidecar": 1})

    def test_close_and_distant(self):
        photo = dict(path="/mobile/iPhone/2022/08/IMG_0001.jpg", root=0, ext="jpg",
                     tags={"ExifIFD:DateTimeOriginal": "2022:08:04 12:00:00"})
        for day, expected in [(4, "close_clocks"), (9, "separated_same_month")]:
            photo["tags"]["ExifIFD:DateTimeOriginal"] = f"2022:08:{day:02} 12:00:00"
            self.assertEqual(self.report(photo)["outcomes"]["possible_destination_companion"], {expected: 1})

    def test_all_relocated_edits_require_a_journal_pair_and_distant_clocks(self):
        from photo_video_holds import sidecar_check
        edit = dict(path="/mobile/2020/01/IMG_O0001.aae", original_path="/other/IMG_0001 (2)O.aae")
        owner = dict(path="/mobile/2020/01/IMG_0001.jpg", operation="renames", ext="jpg",
                     tags={"ExifIFD:DateTimeOriginal": "2020:01:03 10:00:00"})
        video = dict(path="/other/IMG_0001.mov", tags={"QuickTime:CreateDate": "2022:08:03 12:00:00"})
        links = {edit["path"]: owner["path"]}
        active = {owner["path"]: owner}
        self.assertEqual(sidecar_check(video, [edit], [owner], links, active), "all_separated")
        self.assertEqual(sidecar_check(video, [edit], [owner], {}, active), "missing_pair")
        unknown = dict(owner, path="/other/IMG_0001.jpg", tags={})
        self.assertEqual(sidecar_check(video, [edit], [owner, unknown], links, active),
                         "other_photo_uncertain_month")
        owner["tags"] = {"ExifIFD:DateTimeOriginal": "2022:08:03 12:00:00"}
        self.assertEqual(sidecar_check(video, [edit], [owner], links, active), "paired_photo_uncertain")

    def test_missing_clock_profiles_count_videos_once(self):
        a = dict(path="/other/IMG_0001 (2).jpg", root=1, ext="jpg", tags={})
        b = dict(a, path="/other/IMG_0001 (3).jpg")
        details = self.report(a, b)["missing_companion_details"]
        self.assertEqual(details["status"], {"suffix_difference_only": 1})
        self.assertEqual(details["image_count"], {"2": 1})
        self.assertEqual(details["suffix_after_move"], {"still_different": 1})
        self.assertEqual(details["suffix_source_videos"], {"1": 1})
        self.assertEqual(details["date_evidence"], {"no_usable_tags": 1})
        exact = dict(a, path="/other/img_0001.jpg")
        self.assertEqual(self.report(exact, b)["missing_companion_details"]["status"], {"exact_stem": 1})
        linked = dict(b, partner="protected")
        self.assertEqual(self.report(exact, linked)["missing_companion_details"]["status"],
                         {"additional_relationship": 1})
