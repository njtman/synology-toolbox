"""Render a private scan snapshot as a single self-contained HTML file."""
import datetime as dt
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
            "reasons", "related", "retained", "partner", "preserved_suffix", "association"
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
    # Paths may contain HTML, including a literal closing script tag.
    encoded = json.dumps(payload, separators=(",", ":")).replace("<", r"\u003c")
    fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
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
