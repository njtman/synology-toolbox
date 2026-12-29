"""Read only inventoried photo files on the mounted Mac share. Print counts only."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time

import photo_dashboard as dashboard
import photo_pilot as pilot
import photo_scan as scan


class Decoder:
    def __init__(self, binary):
        self.binary = binary
        self.process = None

    def close(self):
        if self.process:
            self.process.kill()
            self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()
            self.process = None

    def check(self, raw):
        if not self.process:
            self.process = subprocess.Popen([self.binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL)
        proc = self.process
        try:
            proc.stdin.write(f"{len(raw)}\n".encode())
            proc.stdin.write(raw)
            proc.stdin.flush()
            if select.select([proc.stdout], [], [], 60)[0]:
                result = proc.stdout.readline().strip().decode()
                if result in ("decoded", "incomplete", "unrecognized", "decode_failed"):
                    return result
        except BrokenPipeError:
            pass
        self.close()
        return "decoder_error"


def inspect(item, root, device, decoder):
    rel = Path(item["path"]).relative_to(root)
    if ".." in rel.parts or rel.suffix.lower()[1:] != item["ext"]:
        raise ValueError("Unexpected path")
    try:
        with pilot.directory(root, rel.parent.parts, device) as folder:
            fd = os.open(rel.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_dev != device:
                    return "unexpected_file", "unchecked"
                if info.st_size == 0:
                    return "empty", "unchecked"
                if info.st_size > 256 * 1024**2:
                    return "size_limit", "unchecked"
                raw = stream.read(info.st_size)
                if (len(raw) != info.st_size or scan.signature(info) != scan.signature(os.fstat(fd))
                        or scan.signature(info) != scan.signature(os.stat(rel.name, dir_fd=folder, follow_symlinks=False))):
                    return "unstable_read", "unchecked"
    except OSError:
        return "read_error", "unchecked"
    expected = item.get("sha256")
    if expected:
        integrity = "matched" if hashlib.sha256(raw).hexdigest() == expected else "hash_mismatch"
    else:
        integrity = "no_hash" if scan.signature(info)[:3] == tuple(item["sig"][:3]) else "metadata_changed"
    return decoder.check(raw), integrity


def run(state, workers, status=False):
    scan.check_state(state)
    report = pilot.latest(state)
    folder = report.parent
    cache = folder / "integrity.sqlite"
    if cache.is_symlink():
        raise ValueError("Linked cache")
    if status:
        print((folder / "integrity-summary.json").read_text())
        return
    with ExitStack() as stack:
        lock = stack.enter_context(os.fdopen(os.open(state / "scan.lock", os.O_RDONLY | os.O_NOFOLLOW), "rb"))
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        journal = state / "pilot.sqlite"
        pilot.require(not journal.is_symlink(), "Linked journal")
        with closing(sqlite3.connect(journal.as_uri()+"?mode=ro", uri=True)) as db:
            data = dashboard.journal_projection(db, folder.name, scan.read_report(report))
        roots = tuple(map(Path, data["mount"]["roots"]))
        def verify():
            pilot.require(pilot.identity(roots) == data["mount"], "Mount changed")
        verify()
        items = [f for f in data["files"] if f["ext"] in scan.PHOTOS]
        print(f"Checking {len(items)} inventoried photos", file=sys.stderr, flush=True)
        db = stack.enter_context(closing(sqlite3.connect(cache)))
        db.execute("CREATE TABLE IF NOT EXISTS checks(path TEXT PRIMARY KEY, sig TEXT, result TEXT, integrity TEXT)")
        cached = {p: (s, r, h) for p,s,r,h in db.execute("SELECT * FROM checks")}
        counts, hashes, issues, pending = Counter(), Counter(), [], []
        def collect(item, result, integrity):
            counts[result] += 1
            hashes[integrity] += 1
            if result != "decoded" or integrity not in ("matched", "no_hash"):
                issues.append(dict(path=item["path"], result=result, integrity=integrity))
        for item in items:
            saved = cached.get(item["path"])
            if saved and saved[0] == json.dumps(item["sig"]) and saved[1] == "decoded" and saved[2] in ("matched","no_hash"):
                collect(item, *saved[1:])
            else:
                pending.append(item)
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        binary = tmp / "decode"
        subprocess.run(["swiftc","-O",str(Path(__file__).with_name("photo_decode.swift")),"-o",str(binary)],check=True)
        local = threading.local()
        pool = []
        def check(item):
            if not hasattr(local, "decoder"):
                local.decoder = Decoder(binary)
                pool.append(local.decoder)
            return inspect(item, roots[item["root"]], data["mount"]["share"][0], local.decoder)
        stack.callback(lambda: [d.close() for d in pool])
        executor = stack.enter_context(ThreadPoolExecutor(max_workers=workers))
        start = time.monotonic()
        def save():
            summary = dict(total=len(items),checked=sum(counts.values()),issues=len(issues),
                           decode=counts,baseline=hashes)
            for name, value in (("integrity-issues.json", issues), ("integrity-summary.json",summary)):
                with tempfile.NamedTemporaryFile(mode="w",dir=folder,delete=False) as out:
                    json.dump(value,out,indent=2)
                os.replace(out.name,folder/name)
            return summary
        save()
        for i in range(0,len(pending),64):
            verify()
            batch = pending[i:i+64]
            with db:
                for item, (result, integrity) in zip(batch,executor.map(check,batch)):
                    collect(item,result,integrity)
                    db.execute("INSERT OR REPLACE INTO checks VALUES(?,?,?,?)",
                               (item["path"],json.dumps(item["sig"]),result,integrity))
            save()
            elapsed = time.monotonic()-start
            done = i+len(batch)
            print(f"{sum(counts.values())}/{len(items)} checked · {len(issues)} flagged · ETA {elapsed*(len(pending)-done)/done:.0f}s",
                  file=sys.stderr,flush=True)
            if done >= 64 and counts["decoded"] == 0:
                raise ValueError("No successful decodes. Check decoder access.")
        verify()
        print(json.dumps(save(),indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status",action="store_true")
    parser.add_argument("--workers",type=int,choices=range(1,7),default=4)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        run(Path.home()/"Library/Application Support/SynologyPhotoScan",args.workers,args.status)
    except KeyboardInterrupt:
        sys.exit("Interrupted. Run again to resume.")
    except Exception as exc:
        sys.exit(f"Audit stopped ({type(exc).__name__}). Check the mount, journal and local decoder.")
