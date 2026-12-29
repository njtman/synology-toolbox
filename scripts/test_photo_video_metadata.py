import unittest
from unittest.mock import patch
from pathlib import Path
import photo_video_metadata as metadata


class VideoMetadataTests(unittest.TestCase):
    def test_aggregate_only_and_shared_images(self):
        pairs = [({"path": path}, [{"path": "private_image"}]) for path in ("first", "second")]
        tags = {"private_image": {"Exif:ContentIdentifier": "private_id", "Software": "WhatsApp",
                                  "ImageWidth": 320, "ImageHeight": 240},
                "first": {"Keys:ContentIdentifier": "private_id", "Track1:CompressorID": "hvc1",
                          "ImageHeight": 320, "ImageWidth": 240, "QuickTime:Duration": 25},
                "second": {"Track:StillImageTime": 0, "Duration": 3}}
        result = metadata.summarize(pairs, tags)
        self.assertEqual(result["images"], 1)
        self.assertEqual(result["outcomes"], {"shared_identifier": 1, "identifier_or_marker": 1})
        self.assertEqual(result["image_software"], {"messaging_hint": 1})
        self.assertEqual(result["dimension_comparison"]["same_dimensions"], 1)
        self.assertNotIn("private", str(result))

    def test_short_video_is_not_proof(self):
        result = metadata.summarize([({"path": "v"}, [{"path": "p"}])],
                                    {"v": {"Duration": 3}, "p": {"LivePhotoVideoIndex": 0}})
        self.assertEqual(result["outcomes"], {"no_strong_marker_up_to_5s": 1})
        self.assertEqual(metadata.duration({"Duration": -1}), "unknown")

    def test_wrong_root_refused_before_read(self):
        with patch.object(metadata.subprocess, "run", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                metadata.inspect({"path": "/wrong/a.mov"}, Path("/other"), 1)
