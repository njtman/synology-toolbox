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
    paired_photos = {}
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
                paired_photos[dst] = str(Path(mount["roots"][0]) / plan["moves"][i-1]["target"])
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
    updated = dict(data, files=rows, original_files=files, paired_photos=paired_photos, progress=dict(operations=counts, totals=totals))
    return updated


def reconcile_purge(data, log):
    """Apply only verified, paired receipts for this inventory to the dashboard."""
    if log.is_symlink():
        raise ValueError("Linked purge log")
    if not log.exists():
        return data
    files = data["files"]
    lookup = {item["path"]: item for item in files}
    removed = set()
    pending = None
    with log.open() as stream:
        for line in stream:
            entry = json.loads(line)
            source, keeper = entry["source"], entry["keeper"]
            pair = (source, keeper, entry["sha256"], entry["size"])
            if entry["event"] == "intent" and pending is None:
                pending = pair
                continue
            if entry["event"] != "verified" or pending != pair or source in removed:
                raise ValueError("Inconsistent purge log")
            a, b = lookup.get(source), lookup.get(keeper)
            if not (a and b and a["action"] == "quarantine" and a.get("retained") == keeper
                    and b["action"] != "quarantine" and a.get("verified") and b.get("verified")
                    and a["sha256"] == b["sha256"] == entry["sha256"]
                    and a["size"] == b["size"] == entry["size"]):
                raise ValueError("Purge log does not match inventory")
            removed.add(source)
            pending = None
    if pending or not removed:
        raise ValueError("Incomplete purge log")
    active = [dict(item, inventory_index=i) for i, item in enumerate(files)
              if item["path"] not in removed]
    hashes = Counter(item["sha256"] for item in active if item.get("verified"))
    for item in active:
        if item.get("verified") and hashes[item["sha256"]] == 1:
            item["verified"] = False
    purge = dict(removed=len(removed), bytes=sum(lookup[path]["size"] for path in removed),
                 groups=sum(n > 1 for n in hashes.values()))
    return dict(data, files=active, progress=dict(data["progress"], purge=purge,
                totals=Counter(item["action"] for item in active)))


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
                    projected = journal_projection(db, report.parent.name, data)
                    return report, reconcile_purge(projected, state / "purge-147.jsonl")
    snapshot = latest_snapshot(report)
    return snapshot, scan.read_report(snapshot)


def dashboard_data(data):
    summary = data["summary"]
    files = data["files"]
    if len(files) + data.get("progress", {}).get("purge", {}).get("removed", 0) != summary["files"]:
        raise ValueError("Inventory count mismatch")
    groups = {}
    rows = []
    for item in files:
        row = {name: item[name] for name in (
            "path", "root", "size", "ext", "month", "action", "destination",
            "inventory_index", "original_path", "operation", "reasons", "related", "retained", "partner", "preserved_suffix", "association"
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
