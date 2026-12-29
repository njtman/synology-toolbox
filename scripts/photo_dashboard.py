"""Render a private scan snapshot as a single self-contained HTML file."""
from collections import Counter
from contextlib import closing
import datetime as dt
import fcntl
import sqlite3
import hashlib
import json
import os
from pathlib import Path
import tempfile


def latest_snapshot(scan):
    # Compare only reclassifications belonging to this particular inventory.
    candidates = [scan]
    for folder in scan.parent.glob("offline-*"):
        if folder.is_symlink() or not folder.is_dir():
            continue
        report = folder / "private.json"
        if report.is_file() and not report.is_symlink():
            candidates.append(report)
    return max(candidates, key=lambda p: p.stat().st_mtime_ns)


def journal_projection(db, inventory, data):
    """Replay the active lineage only. Never inspect archive paths on disk."""
    import photo_pilot as pilot
    from photo_scan import key

    plan, done, pending, sigs = pilot.replay(db)
    mount = data.get("mount")
    pilot.require(mount and mount == plan["mount"] and plan["inventory"] == inventory,
                  "Latest inventory does not match the pilot journal")
    files = data["files"]
    originals = {f["path"]: f for f in files}
    pilot.require(len(originals) == len(files), "Duplicate inventory paths")
    locations, operations, signatures = {}, {}, {}
    counts = Counter()
    while True:
        pilot.require(plan["mount"] == mount and plan["inventory"] == inventory and not pending,
                      "Unresolved or mismatched journal. Check pilot status first")
        pilot.photo_sources(plan, done)  # Reject a half-completed pair.
        paths = {}
        pilot.record_locations(plan, done, paths)
        pilot.require(len(paths) == done, "Duplicate journal sources")
        for i, ((src, dst), move) in enumerate(zip(paths.items(), plan["moves"])):
            item = originals.get(src)
            pilot.require(item and src not in locations and item["sig"][:3] == move["sig"][:3] == sigs[i][:3]
                          and Path(dst).is_relative_to(mount["roots"][0]) and ".." not in Path(dst).parts,
                          "Journal file identity differs from inventory")
            if plan.get("live_photos"):
                operation = "live_stills" if move["member"] == "still" else "live_pairs"
            elif plan.get("video_moves"):
                operation = "videos"
            elif plan.get("paired") and i % 2:
                operation = "sidecars"
            else:
                operation = "renames"
            locations[src] = dst
            signatures[src] = (sigs[i], move.get("sha256") or item.get("sha256"))
            operations[src] = operation
            counts[operation] += 1
        if not plan.get("parent"):
            break
        plan, done, pending, sigs = pilot.replay(db, plan["parent"])
        pilot.require(done == len(plan["moves"]), "Incomplete earlier pilot plan")

    reasons = {"rename": "Outstanding rename", "reunite": "Live Photo on hold",
               "move": "Outstanding relocation", "associate": "Unresolved AAE association"}
    current = set()
    totals = Counter()
    rows = []
    for original in files:
        item = original.copy()
        src = item["path"]
        if src in locations:
            item["sig"], item["sha256"] = signatures[src]
            item.update(original_path=src, path=locations[src], root=0, action="completed",
                        operation=operations[src], reasons=[])
            item.pop("destination", None)
        elif item["action"] in reasons:
            reason = reasons[item["action"]]
            if item["action"] == "move" and item["ext"] in pilot.scan.VIDEOS:
                reason = "Outstanding video relocation"
            item.update(action="review", reasons=[reason, *item.get("reasons", [])])
        for field in ("retained", "partner"):
            if item.get(field):
                item[field] = locations.get(item[field], item[field])
        for field in ("related", "association"):
            if item.get(field):
                item[field] = [locations.get(path, path) for path in item[field]]
        name = key(item["path"])
        pilot.require(name not in current, "Overlapping journal destinations")
        current.add(name)
        totals[item["action"]] += 1
        rows.append(item)
    updated = dict(data, files=rows, original_files=files, progress=dict(operations=counts, totals=totals))
    return updated


def dashboard_snapshot(state, report):
    """Use the journal's original inventory when a local pilot exists."""
    import photo_scan as scan
    journal = state / "pilot.sqlite"
    if journal.is_symlink():
        raise ValueError("Refusing linked journal")
    if journal.exists():
        with os.fdopen(os.open(state / "scan.lock", os.O_RDONLY | os.O_NOFOLLOW), "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with closing(sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True)) as db:
                if db.execute("SELECT 1 FROM events WHERE kind='plan' LIMIT 1").fetchone():
                    data = scan.read_report(report)
                    return report, journal_projection(db, report.parent.name, data)
    snapshot = latest_snapshot(report)
    return snapshot, scan.read_report(snapshot)


def dashboard_data(data):
    summary = data["summary"]
    files = data["files"]
    if len(files) != summary["files"]:
        raise ValueError("Inventory count mismatch")
    groups = {}
    rows = []
    for item in files:
        row = {name: item[name] for name in (
            "path", "root", "size", "ext", "month", "action", "destination",
            "original_path", "operation", "reasons", "related", "retained", "partner", "preserved_suffix", "association"
        ) if item.get(name) is not None}
        if item.get("verified"):
            row["group"] = groups.setdefault(item["sha256"], len(groups) + 1)
        dates = {tag: value for tag, value in item["tags"].items()
                 if tag.split(":")[-1] in {"DateTimeOriginal", "CreateDate", "CreationDate"}}
        if dates:
            row["dates"] = dates
        rows.append(row)
    return dict(files=rows, offline=summary.get("offline", False),
                skipped=sum(summary["skipped"].values()))


def render_dashboard(report, data, mismatches=None):
    payload = dashboard_data(data)
    payload["timestamp"] = dt.datetime.fromtimestamp(report.stat().st_mtime).isoformat()
    if data.get("progress"):
        payload["progress"] = data["progress"]
    # Paths may contain HTML, including a literal closing script tag.
    encoded = json.dumps(payload, separators=(",", ":")).replace("<", r"\u003c")
    fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
    if data.get("progress"):
        # Journal progress changes on each batch. Keep row-based decisions stable.
        base = dashboard_data(dict(summary=data["summary"], files=data["original_files"]))
        base["timestamp"] = payload["timestamp"]
        fingerprint = hashlib.sha256(json.dumps(base, separators=(",", ":")).replace("<", r"\u003c").encode()).hexdigest()
    assets = Path(__file__).with_name("dashboard")
    html = (assets / "index.html").read_text(encoding="utf-8")
    html = html.replace("/*STYLES*/", (assets / "style.css").read_text(encoding="utf-8"))
    html = html.replace("/*SCRIPT*/", (assets / "review.js").read_text(encoding="utf-8"))
    # Keep existing browser deferrals tied to the original inventory fingerprint.
    audit = json.dumps(mismatches).replace("<", r"\u003c")
    html = html.replace("<!--AUDIT-->", audit).replace("<!--SNAPSHOT-->", fingerprint)
    html = html.replace("<!--DATA-->", encoded)
    output = report.with_name("review.html")
    with tempfile.TemporaryDirectory(dir=report.parent) as directory:
        temp = Path(directory) / output.name
        temp.write_text(html, encoding="utf-8")
        temp.chmod(0o600)
        os.replace(temp, output)
    return output
