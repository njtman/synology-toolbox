"""Rehearse the approval protocol using generated fixtures on a local Mac."""
import argparse
import ctypes
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


@dataclass(frozen=True)
class Move:
    source: str
    target: str
    digest: str
    keeper: str = ""


def fingerprint(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Expected a regular fixture file")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def exclusive_move(source, target):
    # Darwin sys/stdio.h. No fallback to a rename that could overwrite.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    rename_excl = 0x00000004
    if rename(os.fsencode(source), os.fsencode(target), rename_excl) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(target))


class Rehearsal:
    """All paths and bytes come from this fixed demonstration, never a scan."""

    def __init__(self):
        self.sandbox = tempfile.TemporaryDirectory(prefix="photo-rehearsal-", dir="/private/tmp")
        self.root = Path(self.sandbox.name)
        self.journal = self.root / "journal.jsonl"
        fixtures = {
            "Photos/MobileBackup/iPhone/2023/08/one (1).jpg": b"synthetic photo",
            "Photos/MobileBackup/iPhone/2023/08/two.jpg": b"synthetic duplicate",
            "Photos/Other/two (1).jpg": b"synthetic duplicate",
        }
        for name, content in fixtures.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        numbered, keeper, duplicate = fixtures
        quarantine = "Quarantine/demo/Other/two (1).jpg"
        (self.root / quarantine).parent.mkdir(parents=True)
        self.moves = (
            Move(numbered, numbered.replace(" (1)", ""), fingerprint(self.root / numbered)),
            Move(duplicate, quarantine, fingerprint(self.root / duplicate), keeper),
        )
        self.record("plan", moves=[asdict(move) for move in self.moves])

    def record(self, event, **fields):
        with self.journal.open("a", encoding="utf-8") as out:
            out.write(json.dumps(dict(event=event, **fields)) + "\n")
            out.flush()
            os.fsync(out.fileno())

    def position(self, move):
        source = self.root / move.source
        target = self.root / move.target
        for path in (source, target):
            if path.parent.resolve(strict=True) != path.parent:
                raise ValueError("Fixture directory changed")
        if os.path.lexists(source) == os.path.lexists(target):
            raise ValueError("Expected exactly one of the source and destination to exist")
        current = source if os.path.lexists(source) else target
        if fingerprint(current) != move.digest:
            raise ValueError("Fixture changed since planning")
        if move.keeper:
            keeper = self.root / move.keeper
            if (keeper.resolve(strict=True) != keeper or fingerprint(keeper) != move.digest
                    or current.samefile(keeper) or current.read_bytes() != keeper.read_bytes()):
                raise ValueError("Retained copy could not be verified")
        return current == target

    def reconcile(self):
        # An intent can survive a crash before or after the exclusive move.
        states = {move.source: False for move in self.moves}
        pending = None
        for line in self.journal.read_text().splitlines():
            row = json.loads(line)
            if row["event"] == "intent":
                pending = row
            elif row["event"] in ("verified", "reconciled"):
                states[row["source"]] = row["moved"]
                pending = None
        for move in self.moves:
            moved = self.position(move)
            if pending and pending["source"] == move.source:
                self.record("reconciled", source=move.source, moved=moved)
                states[move.source] = moved
            elif states[move.source] != moved:
                raise ValueError("Unexpected change outside the journal")
        return states

    def batch(self, rollback=False):
        states = self.reconcile()
        order = reversed(self.moves) if rollback else self.moves
        return tuple(move for move in order if states[move.source] == rollback)

    def execute(self, rollback=False, ask=input):
        batch = self.batch(rollback)
        if not batch:
            return False
        direction = "ROLLBACK" if rollback else "APPLY"
        manifest = json.dumps([asdict(m) for m in batch], sort_keys=True)
        token = direction + " " + hashlib.sha256(manifest.encode()).hexdigest()[:12]
        print(f"\n{direction} · {len(batch)} synthetic moves")
        for move in batch:
            start, end = (move.target, move.source) if rollback else (move.source, move.target)
            print(f"  {start} -> {end}")
            if move.keeper:
                print(f"    Retained copy: {move.keeper}")
        if ask(f"Type {token} to confirm, or press Enter to cancel: ") != token:
            print("Cancelled.")
            return False
        if self.batch(rollback) != batch:
            raise ValueError("Batch changed during approval")
        self.record("approved", token=token, sources=[move.source for move in batch])
        for move in batch:
            if self.position(move) != rollback:
                raise ValueError("Unexpected move state")
            start, end = (move.target, move.source) if rollback else (move.source, move.target)
            self.record("intent", source=move.source, start=start, end=end)
            exclusive_move(self.root / start, self.root / end)
            if self.position(move) == rollback:
                raise ValueError("Move verification failed")
            self.record("verified", source=move.source, moved=not rollback)
            print(f"  Verified {end}")
        return True


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    if sys.platform != "darwin":
        sys.exit("This rehearsal requires macOS renamex_np.")
    print("Temporary synthetic files only. The example and journal expire on exit.")
    demo = Rehearsal()
    with demo.sandbox:
        if demo.execute() and demo.execute(rollback=True):
            if any(demo.reconcile().values()):
                raise ValueError("Rollback incomplete")
            print("Verified both original paths, contents and the retained copy.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyboardInterrupt, EOFError) as exc:
        sys.exit(f"Rehearsal stopped: {exc}")
