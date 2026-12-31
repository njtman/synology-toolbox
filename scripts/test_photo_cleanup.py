"""Disposable filesystem tests. No mounted share or personal journal."""
import base64
from contextlib import redirect_stdout
import io
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import photo_cleanup as cli
import cleanup_plan as planner


class Cleanup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.root = self.folder / "Library"
        self.root.mkdir()
        self.state = self.folder / "runs"
        self.tags = {}
        for mock in (patch.object(cli, "STATE", self.state),
                     patch.object(planner.scan, "metadata", self.metadata)):
            mock.start()
            self.addCleanup(mock.stop)

    def metadata(self, batch, *, tags):
        return {str(i["path"]): {"File:FileType": sorted(planner.FORMATS.get(i["ext"], {"MP4"}))[0], **self.tags.get(i["path"], {})} for i in batch}

    def file(self, name, identifier=None):
        p = self.root / name
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_bytes(name.encode())
        if identifier:
            self.tags[p] = {"Apple:ContentIdentifier": identifier}
        return p

    def pair(self):
        return (self.file("Trips/Beach (2).HEIC", "a"),
                self.file("Clips/Beach (1).mov", "a"))

    def command(self, *args, approve=True):
        phrase = " ".join((args[0].upper(), args[1]))
        if "--single-writer" in args:
            phrase += " SINGLE WRITER"
        with patch.object(sys, "argv", ["test", *args]), redirect_stdout(io.StringIO()), \
                patch("builtins.input", return_value=phrase if approve else ""):
            cli.main()

    def scan(self):
        self.command("scan", str(self.root), "--no-open")
        self.run_dir, = self.state.glob("*/plan.json")
        self.run_dir = self.run_dir.parent
        return self.run_dir.name

    def test_conflicts_and_companions(self):
        for name in ("Tree (1).jpg", "Tree (2).jpg", "Lake (12).jpg", "LAKE.JPG",
                     "B (1).HEIC", "B.aae", "C (2).jpg", "Elsewhere/C (2).MOV",
                     "D (1) (2).png", "E (1).jpg", "E.xmp"):
            self.file(name)
        rows = cli.create(self.root, "both")["rows"]
        self.assertEqual(len(rows), 7)
        self.assertTrue(all(r["reason"] for r in rows))

    def test_sidecar_variants_and_warning(self):
        for name in ("IMG_1456 (1).heic", "Other/IMG_1456 (1)O.aae",
                     "Edited (2).jpg", "Edited.jpg.xmp"):
            self.file(name)
        self.tags[self.file("Bad (3).png")] = {"ExifTool:Warning": "Truncated"}
        rows = cli.create(self.root, "both")["rows"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["reason"] for r in rows))

    def test_unrelated_mov_and_ambiguous_identifiers(self):
        self.pair()
        self.file("Extra/Beach.MOV", "a")
        self.file("Single (1).HEIC", "b")
        self.file("Video (1).mp4")
        rows = cli.create(self.root, "both")["rows"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["reason"] for r in rows))

    def test_scopes_and_no_follow(self):
        self.pair()
        self.file("Flower (1).jpg")
        self.file("#recycle/A (1).jpg")
        (self.root / "link").symlink_to(self.root)
        for scope, kind in [("live-photos", "Live Photo"), ("renames", "Rename")]:
            result = cli.create(self.root, scope)
            self.assertEqual(result["media"], 3)
            self.assertEqual([r["kind"] for r in result["rows"]], [kind])

    def test_approval_resume_reverse(self):
        still, movie = self.pair()
        run = self.scan()
        self.command("apply", run, approve=False)
        self.assertTrue(still.exists())
        with patch.object(cli, "exclusive", side_effect=[OSError(45, "unsupported")]):
            with self.assertRaises(OSError):
                self.command("apply", run)
        self.assertTrue(still.exists())
        original = cli.os.rename

        def interrupt(a, b, **kwargs):
            original(a, b, **kwargs)
            raise KeyboardInterrupt

        with patch.object(cli.os, "rename", interrupt), self.assertRaises(KeyboardInterrupt):
            self.command("apply", run, "--single-writer")
        self.assertFalse(still.exists())
        self.assertTrue(movie.exists())
        self.command("apply", run, "--single-writer")
        moved = still.with_name("Beach.mov")
        self.assertTrue(moved.exists())
        self.assertFalse(movie.exists())
        with sqlite3.connect(self.run_dir / "state.sqlite") as db:
            self.assertEqual(cli.history(db)[0][0], "verified")
        self.command("rollback", run, "--single-writer")
        self.assertTrue(movie.exists() and still.exists())
        self.assertFalse(moved.exists())

    def test_stale_and_occupied(self):
        source = self.file("Trip (2).jpg")
        run = self.scan()
        occupied = self.file("Trip.jpg")
        with self.assertRaises(FileExistsError):
            self.command("apply", run, "--single-writer")
        self.assertEqual(occupied.read_bytes(), b"Trip.jpg")
        occupied.unlink()
        source.write_bytes(b"new content")
        with self.assertRaises(ValueError):
            self.command("apply", run, "--single-writer")
        self.assertTrue(source.exists())

    def test_offline_and_escaped(self):
        self.file("<script> (3).jpg")
        run = self.scan()
        self.root.rename(self.folder / "offline")
        self.command("review", run, "--no-open")
        page = (self.run_dir / "review.html").read_text()
        self.assertNotIn("<script> (3)", page)
        self.assertIn(run, page)

    @unittest.skipUnless(sys.platform == "darwin", "Darwin exclusive rename")
    def test_stationary_still_and_exclusive_move(self):
        still = self.file("Beach.HEIC", "a")
        movie = self.file("More/Beach.MOV", "a")
        run = self.scan()
        self.command("apply", run)
        self.assertTrue(still.exists() and not movie.exists())
        still.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.command("rollback", run)
        self.assertFalse(movie.exists())


@unittest.skipUnless(shutil.which("exiftool"), "ExifTool required")
class ExifTool(unittest.TestCase):
    def test_real_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "Dot (7).png").write_bytes(base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
            row, = cli.create(root, "both")["rows"]
            self.assertEqual(row["files"][0]["dst"], "Dot.png")
