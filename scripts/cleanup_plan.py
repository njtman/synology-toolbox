"""Plan suffix cleanup and Apple Live Photo reunions within one tree."""
from collections import defaultdict
from pathlib import Path
import os
import stat
import sys

import photo_metadata as scan
from photo_files import signature

STILLS = {"heic", "heif", "jpg", "jpeg", "png"}
MEDIA = scan.PHOTOS | scan.VIDEOS
TAGS = ("ContentIdentifier", "FileType", "Error", "Warning")
FORMATS = {"jpg": {"JPEG"}, "jpeg": {"JPEG"}, "png": {"PNG"},
           "heic": {"HEIC", "HEIF"}, "heif": {"HEIC", "HEIF"}, "mov": {"MOV"}}


def base(path):
    return scan.COPY.sub("", path.stem)


def family(path):
    return scan.key(path.parent), scan.normalized_stem(path)


def inventory(root):
    device = root.stat().st_dev
    items, entries = [], []
    pending = [root]
    print("Reading folders…", file=sys.stderr, flush=True)
    while pending:
        folder = pending.pop()
        with os.scandir(folder) as listing:
            for entry in listing:
                if entry.name.startswith(".") or scan.key(entry.name) in scan.SKIP:
                    continue
                path = Path(entry.path)
                entries.append(path.relative_to(root))
                info = entry.stat(follow_symlinks=False)
                if info.st_dev != device:
                    raise ValueError("Nested volume detected. Select a smaller folder.")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                    continue
                ext = path.suffix[1:].lower()
                if not stat.S_ISREG(info.st_mode) or ext not in MEDIA:
                    continue
                items.append(dict(path=path, ext=ext, tags={},
                                  sig=list(signature(info)), linked=info.st_nlink != 1))
                if len(items) % 500 == 0:
                    print(f"Found {len(items):,} media files", file=sys.stderr, flush=True)
    items.sort(key=lambda i: i["path"])
    for start in range(0, len(items), 64):
        batch = items[start:start + 64]
        print(f"Metadata {start + 1:,}–{start + len(batch):,} / {len(items):,}",
              file=sys.stderr, flush=True)
        rows = scan.metadata(batch, tags=TAGS)
        for item in batch:
            tags = rows.get(str(item["path"]))
            if tags is None:
                raise ValueError(f"Cannot read metadata for {item['path']!r}")
            item["tags"] = tags
            fields = {k.split(":")[-1]: v for k, v in tags.items()}
            item["uncertain"] = ("Error" in fields or "Warning" in fields or
                                 fields.get("FileType") not in FORMATS.get(item["ext"], set()))
            if item["sig"] != list(signature(item["path"].lstat())):
                raise ValueError("File changed during inventory. Scan again.")
    return items, entries


def index(entries):
    families = defaultdict(set)
    for path in entries:
        families[family(path)].add(path)
    return families


def conflict(path, extra):
    return any(scan.key(p.stem) == scan.key(path.stem) or
               p.suffix[1:].lower() in scan.SIDECARS | scan.VIDEOS for p in extra)


def plan(root, items, entries, only="both"):
    families = index(entries)
    sidecars = {scan.normalized_stem(p) for p in entries if p.suffix[1:].lower() in scan.SIDECARS}
    movies = {scan.key(p.stem) for p in entries if p.suffix.lower() == ".mov"}
    rows = []
    identified = set()
    claims = defaultdict(list)

    def relative(item):
        return item["path"].relative_to(root)

    def propose(kind, group, targets, reason=""):
        paths = [relative(i) for i in group]
        if not reason and any(p != t and scan.key(p) == scan.key(t)
                              for p, t in zip(paths, targets)):
            reason = "Case or Unicode-only rename"
        if not reason and any(i["uncertain"] for i in group):
            reason = "Check file type or metadata warning"
        if not reason and any(i["linked"] for i in group):
            reason = "Multiple hard links"
        if not reason and any(not base(p).strip() or base(p).startswith(".")
                              or scan.COPY.search(base(p)) for p in paths):
            reason = "Unusual or repeated suffix"
        if not reason:
            for path in paths + targets:
                extra = families[family(path)].difference(paths)
                if (conflict(path, extra) or scan.key(base(path)) in sidecars or
                        (kind == "Rename" and scan.key(path.stem) in movies)):
                    reason = "Occupied name or possible companion"
                    break
        row = dict(kind=kind, reason=reason, files=[
            dict(src=str(p), dst=str(t), sig=i["sig"])
            for p, t, i in zip(paths, targets, group)])
        rows.append(row)
        if not reason:
            for target in set(family(t) for t in targets):
                claims[target].append(row)

    for paired, group in scan.identify_pairs(items):
        paths = [relative(i) for i in group]
        if identified.intersection(paths):
            group = [i for i in group if relative(i) not in identified]
            paths = [relative(i) for i in group]
        identified.update(paths)
        if not paths:
            continue
        if not paired:
            if only != "renames" or any(scan.COPY.search(p.stem) for p in paths):
                propose("Live Photo", group, paths, "Missing or ambiguous identifier match")
            continue
        if only == "renames":
            continue
        still, movie = paths
        if scan.key(base(still)) != scan.key(base(movie)) or group[0]["ext"] not in STILLS:
            propose("Live Photo", group, paths, "Check paired names or format")
            continue
        stem = base(still)
        targets = [still.with_name(stem + p.suffix) for p in paths]
        if paths != targets:
            propose("Live Photo", group, targets)

    if only != "live-photos":
        for item in items:
            path = relative(item)
            if path in identified or item["ext"] not in STILLS or not scan.COPY.search(path.stem):
                continue
            propose("Rename", [item], [path.with_name(base(path) + path.suffix)])
    for group in claims.values():
        if len(group) > 1:
            for row in group:
                row["reason"] = "Multiple proposals for one name"
    return rows
