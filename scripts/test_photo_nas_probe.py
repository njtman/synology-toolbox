"""Run the exact embedded probe against generated local files and a test backend."""
import contextlib
import ctypes
import errno
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import photo_pilot


class NativeProbeTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.home = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        source = Path(__file__).with_name("photo_nas_probe.sh").read_text()
        body = source.split("<<'PY'\n", 1)[1].split("\nsys.exit(main())")[0]
        self.ns = {}
        exec(compile(body, "photo_nas_probe.sh", "exec"), self.ns)
        self.ns["sys"] = SimpleNamespace(platform="linux")
        self.ns["pwd"] = SimpleNamespace(getpwuid=lambda uid: SimpleNamespace(pw_dir=str(self.home)))
        self.stack.enter_context(patch.object(os, "geteuid", return_value=1234))
        self.calls = []

    def result(self):
        return json.loads(next(self.home.glob("SynologyNativeTest-*/result.json")).read_text())

    def test_root_refused(self):
        with patch.object(os, "geteuid", return_value=0), self.assertRaises(RuntimeError):
            self.ns["main"]()
        self.assertEqual(list(self.home.iterdir()), [])

    def test_unsupported(self):
        def fail(*args):
            self.calls.append(args)
            ctypes.set_errno(errno.ENOTSUP)
            return -1
        self.ns["backend"] = lambda: ("unsupported", fail)
        self.assertEqual(self.ns["main"](), 1)
        self.assertFalse(self.result()["passed"])
        self.assertEqual(len(self.calls), 1)

    @unittest.skipUnless(photo_pilot.sys.platform == "darwin", "local Darwin test adapter")
    def test_collision_and_both_directions(self):
        def local(fd, a, dest_fd, b, flags):
            self.assertEqual(fd, dest_fd)
            self.assertEqual(flags, 1)
            self.calls.append((a, b))
            try:
                photo_pilot.exclusive(fd, a, b)
            except OSError as exc:
                ctypes.set_errno(exc.errno)
                return -1
            return 0
        self.ns["backend"] = lambda: ("local_test", local)
        self.assertEqual(self.ns["main"](), 0)
        self.assertEqual(self.result(), {"backend": "local_test", "passed": True})
        self.assertEqual(self.calls, [(b"source", b"occupied"), (b"source", b"renamed"),
                                      (b"renamed", b"source")])
        folder, = self.home.iterdir()
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["occupied", "result.json", "source"])

    def test_false_success_for_collision_never_passes(self):
        self.ns["backend"] = lambda: ("broken", lambda *args: 0)
        self.assertEqual(self.ns["main"](), 1)
        self.assertFalse(self.result()["passed"])
