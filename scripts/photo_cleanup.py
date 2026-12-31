"""Local, approval-based photo cleanup on macOS."""
import argparse
from collections import Counter
from contextlib import closing, ExitStack
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import cleanup_plan as planner
from photo_files import checksum, directory, exclusive, file_info, require, require_absent, signature

STATE = Path.home() / "Library/Application Support/SynologyToolbox/Cleanup"


def identity(root):
    info = root.lstat()
    require(root.resolve(strict=True) == root and root.is_dir(), "Select a real folder")
    return [info.st_dev, info.st_ino]


def create(root, only):
    root = root.expanduser().absolute()
    stamp = identity(root)
    require(root != STATE and root not in STATE.parents and STATE not in root.parents,
            "Choose a photo folder separate from the journal")
    items, entries = planner.inventory(root)
    rows = planner.plan(root, items, entries, only)
    require(identity(root) == stamp, "Folder changed during scan")
    return dict(root=str(root), stamp=stamp, media=len(items), only=only, rows=rows)


def record(db, index, state, hashes):
    with db:
        db.execute("INSERT OR REPLACE INTO journal VALUES (?,?,?)",
                   (index, state, json.dumps(hashes)))


def history(db):
    return {i: (state, json.loads(h)) for i, state, h in db.execute("SELECT * FROM journal")}


def process(db, root, device, index, row, previous, reverse, single, listings):
    # A durable intent precedes the first rename. After a disconnect, infer each
    # member's position from both names and its saved digest, never from name alone.
    hashes = previous[1] if previous else []
    observed, moves = [], []
    with ExitStack() as stack:
        folders = {}

        def folder(path):
            if path.parent not in folders:
                fd = stack.enter_context(directory(root, path.parent.parts, device))
                folders[path.parent] = fd
            return folders[path.parent]

        for n, member in enumerate(row["files"]):
            src, dst = Path(member["src"]), Path(member["dst"])
            require(all(not p.is_absolute() and ".." not in p.parts for p in (src, dst)),
                    "Invalid relative path")
            a, b = folder(src), folder(dst)
            if src != dst and previous:
                try:
                    os.stat(src.name, dir_fd=a, follow_symlinks=False)
                except FileNotFoundError:
                    src, dst, a, b = dst, src, b, a
            if src != dst:
                require_absent(b, dst.name)
            sig, digest = file_info(a, src.name, device)
            require(digest == hashes[n] if previous else sig == member["sig"],
                    f"Changed since scan or previous operation: {src!r}")
            observed.append(digest)
            goal = member["src" if reverse else "dst"]
            if str(src) != goal:
                moves.append((a, src, b, dst, sig, digest))

        # Index each affected folder once per execution. Paused writers are
        # required. Exact destinations are still checked before every rename.
        allowed = {Path(f[k]) for f in row["files"] for k in ("src", "dst")}
        for p in allowed:
            if p.parent not in listings:
                listings[p.parent] = planner.index(p.parent / n for n in os.listdir(folder(p)))
            extra = listings[p.parent].get(planner.family(p), set()) - allowed
            require(not planner.conflict(p, extra), f"Unexpected companion: {p!r}")

        record(db, index, "rolling back" if reverse else "applying", observed)
        for a, src, b, dst, sig, digest in (reversed(moves) if reverse else moves):
            info = os.stat(src.name, dir_fd=a, follow_symlinks=False)
            require(list(signature(info)) == sig, "Source changed")
            require_absent(b, dst.name)
            if single:
                os.rename(src.name, dst.name, src_dir_fd=a, dst_dir_fd=b)
            else:
                exclusive(a, src.name, dst.name, target_fd=b)
            require_absent(a, src.name)
            require(file_info(b, dst.name, device)[1] == digest, "Verification failed")
        record(db, index, "restored" if reverse else "verified", observed)


def execute(db, plan, run, reverse, single):
    past = history(db)
    rows = plan["rows"]
    order = [i for i, row in enumerate(rows) if not row["reason"] and
             past.get(i, ("pending",))[0] not in
             (("pending", "restored") if reverse else ("verified",))]
    if not order:
        print("No changes pending in this direction.")
        return
    root = Path(plan["root"])
    verb = "ROLLBACK" if reverse else "APPLY"
    counts = Counter(rows[i]["kind"] for i in order)
    print(f"{verb} {len(order):,} groups in {root!r}. Review the dashboard first.")
    print(f"Standalone photos {counts['Rename']:,} · Live Photos {counts['Live Photo']:,}")
    print("Confirm your backup is recoverable and all other writers are paused.")
    phrase = f"{verb} {run}"
    if single:
        print("A concurrent writer could cause an overwrite between check and rename.")
        phrase += " SINGLE WRITER"
    if input(f"Type {phrase} to proceed: ") != phrase:
        print("Cancelled.")
        return
    require(identity(root) == plan["stamp"], "Folder identity changed. Check mount.")
    listings = {}
    started = last = time.monotonic()
    for count, i in enumerate(reversed(order) if reverse else order, 1):
        now = time.monotonic()
        if count == 1 or now - last >= 2:
            eta = "estimating" if count == 1 else f"{(now-started)*(len(order)-count+1)/(count-1):.0f}s"
            print(f"Checking group {count:,}/{len(order):,} · ETA {eta}", flush=True)
            last = now
        process(db, root, plan["stamp"][0], i, rows[i], past.get(i), reverse, single, listings)
    print(f"Verified {len(order):,} groups in {time.monotonic()-started:.1f}s.")


def report(db, plan, run, folder, show):
    past = history(db)
    rows = [dict(row, state="held" if row["reason"] else past.get(i, ("pending",))[0])
            for i, row in enumerate(plan["rows"])]
    print(f"Run {run} · {plan['media']:,} media files · groups", dict(Counter(r["state"] for r in rows)))
    template = Path(__file__).with_name("dashboard").joinpath("cleanup.html").read_text()
    data = json.dumps(dict(plan, rows=rows, run=run)).replace("<", r"\u003c")
    page = folder / "review.html"
    page.write_text(template.replace("/*DATA*/", data))
    print(f"Private dashboard: {page}")
    print(f"python3 scripts/photo_cleanup.py review {run}")
    if show and sys.platform == "darwin":
        subprocess.run(["open", str(page)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    actions = {
        "scan": "Read a folder tree and create a private dashboard",
        "review": "Rebuild the dashboard from the local journal offline",
        "apply": "Approve or resume all eligible groups in a run",
        "rollback": "Reverse started groups after confirmation",
    }
    for name, description in actions.items():
        sub = commands.add_parser(name, help=description, description=description)
        if name == "scan":
            sub.add_argument("folder", type=Path, help="Parent folder containing stills and movies")
            sub.add_argument("--only", choices=("both", "renames", "live-photos"), default="both")
        else:
            sub.add_argument("run", help="12-character run ID printed by scan")
        if name in ("apply", "rollback"):
            sub.add_argument("--single-writer", action="store_true",
                             help="Allow non-exclusive rename on SMB with all other writers paused")
        else:
            sub.add_argument("--no-open", action="store_true", help="Skip launching the browser")
    args = parser.parse_args()
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not STATE.is_symlink() and not STATE.stat().st_mode & 0o077, "Use private state permissions")
    with (STATE / "lock").open("a") as lock, ExitStack() as stack:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.command == "scan":
            plan = create(args.folder, args.only)
            run = checksum(plan)[:12]
            folder = STATE / run
            if not folder.exists():
                folder.mkdir()
                (folder / "plan.json").write_text(json.dumps(plan))
                with closing(sqlite3.connect(folder / "state.sqlite")) as db:
                    db.execute("CREATE TABLE journal (id INTEGER PRIMARY KEY, state TEXT, hashes TEXT)")
        else:
            run = args.run
            require(len(run) == 12 and all(c in "0123456789abcdef" for c in run), "Invalid run ID")
            folder = STATE / run
        plan = json.loads((folder / "plan.json").read_text())
        require(checksum(plan)[:12] == run, "Plan changed")
        uri = (folder / "state.sqlite").as_uri() + "?mode=rw"
        db = stack.enter_context(closing(sqlite3.connect(uri, uri=True)))
        if args.command in ("apply", "rollback"):
            try:
                execute(db, plan, run, args.command == "rollback", args.single_writer)
            finally:
                report(db, plan, run, folder, False)
        else:
            report(db, plan, run, folder, not args.no_open)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError, KeyboardInterrupt, EOFError) as exc:
        print(f"Stopped: {exc!r}. Keep the journal. Review before retrying.", file=sys.stderr)
        sys.exit(1)
