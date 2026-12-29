"""Read-only inventory of two sibling photo folders on a mounted Mac share."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import datetime as dt
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata

PHOTOS = set("jpg jpeg heic heif png webp gif tiff tif dng avif bmp cr2 cr3 nef arw raf".split())
VIDEOS = set("mov mp4 m4v avi mpg mpeg mts m2ts 3gp mkv wmv webm".split())
SIDECARS = {"aae", "xmp"}
SKIP = {"@eadir", "#recycle", "#snapshot", ".snapshot", "@tmp"}
COPY = re.compile(r" \(([1-9][0-9]*)\)$")
BLOCK = 1024 * 1024
TRANSIENT = {errno.EIO, errno.ETIMEDOUT, errno.ECONNRESET, errno.ENOTCONN,
             errno.ESTALE, errno.EHOSTUNREACH, errno.ENETDOWN}
TAGS = ["DateTimeOriginal", "CreationDate", "CreateDate", "ContentIdentifier",
        "MediaGroupUUID", "StillImageTime", "LivePhotoVideoIndex"]


def key(path):
    return unicodedata.normalize("NFD", str(path).casefold())


def check_share(roots):
    if roots[0] == roots[1] or roots[0].parent != roots[1].parent:
        raise ValueError("Select two distinct sibling folders")
    mount = next((p for p in roots[0].parents if p.is_mount()), None)
    if mount is None or mount.parent != Path("/Volumes"):
        raise ValueError("Expected a mounted share under /Volumes")
    mounts = subprocess.check_output(["/sbin/mount"], text=True)
    line = next((s for s in mounts.splitlines()
                 if f" on {mount} (smbfs," in s or f" on {mount} (nfs," in s), None)
    if not line:
        raise ValueError("Expected SMB or NFS")
    device = mount.stat().st_dev
    for root in roots:
        if root.resolve(strict=True) != root or not root.is_dir() or root.stat().st_dev != device:
            raise ValueError("Invalid or linked root")
    if roots[0].samefile(roots[1]):
        raise ValueError("Roots identify the same folder")
    return device, hashlib.sha256(line.encode()).hexdigest()


def retry(operation, verify):
    for attempt in range(3):
        try:
            return operation()
        except OSError as exc:
            if exc.errno not in TRANSIENT or attempt == 2:
                raise
            time.sleep(2 ** attempt)
            verify()


def signature(info):
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def stream(item):
    with open(item["path"], "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as data:
        if signature(os.fstat(data.fileno())) != item["sig"]:
            raise ValueError("changed before read")
        yield data
        if data.tell() != item["size"] or signature(os.fstat(data.fileno())) != item["sig"]:
            raise ValueError("short read or changed file")


def digest(item):
    value = hashlib.sha256()
    with stream(item) as data:
        for chunk in iter(lambda: data.read(BLOCK), b""):
            value.update(chunk)
    return value.hexdigest()


def compare(first, second):
    with stream(first) as left, stream(second) as right:
        while True:
            chunk = left.read(BLOCK)
            if chunk != right.read(BLOCK):
                raise ValueError("byte comparison mismatch")
            if not chunk:
                return


def metadata(items):
    command = ["exiftool", "-config", "", "-j", "-G1", "-n", "-api", "LargeFileSupport=1"]
    command.extend("-" + tag for tag in TAGS)
    result = subprocess.run(command + [str(i["path"]) for i in items],
                            capture_output=True, timeout=180)
    rows = json.loads(result.stdout)
    return {row.pop("SourceFile"): row for row in rows}


def folder_month(parts):
    if len(parts) == 3 and parts[0].casefold() == "iphone":
        parts = parts[1:]
    if len(parts) != 2 or not re.fullmatch(r"[0-9]{4}", parts[0]):
        return None
    for fmt in ("%m", "%B", "%b", "%m - %B", "%m %B", "%Y-%m"):
        try:
            parsed = dt.datetime.strptime(parts[1], fmt)
        except ValueError:
            continue
        if "%Y" not in fmt or parsed.strftime("%Y") == parts[0]:
            return parts[0] + parsed.strftime("/%m")
    return None


def layout_summary(items, months):
    matches = Counter()
    for item in items:
        if item["root"] != 1 or item["ext"] in SIDECARS:
            continue
        month = item["month"]
        if not month:
            matches["uncertain_date"] += 1
        else:
            count = len(months.get(month, ()))
            if count > 1:
                matches["ambiguous"] += 1
            else:
                matches["unique" if count else "missing"] += 1
    return dict(recognized_folders=sum(map(len, months.values())), other_media=matches)


def read_report(report):
    data = json.loads(report.read_text())
    if not data["summary"]["complete"] or data.get("errors"):
        raise ValueError("Select a completed scan")
    return data


def identify_pairs(items):
    groups = defaultdict(list)
    conflicting = set()
    markers = Counter()
    for item in items:
        tags = item["tags"]
        identifiers = {str(v).strip().casefold() for k, v in tags.items()
                       if k.split(":")[-1] == "ContentIdentifier" and v and str(v).strip()}
        if any(k.split(":")[-1] == "LivePhotoVideoIndex" for k in tags):
            if identifiers:
                markers["with_identifier"] += 1
            else:
                markers["without_identifier"] += 1
        if len(identifiers) > 1:
            conflicting.update(identifiers)
        for identifier in identifiers:
            groups[identifier].append(item)

    matches = []
    for identifier, group in groups.items():
        photos = [i for i in group if i["ext"] in PHOTOS]
        movies = [i for i in group if i["ext"] == "mov"]
        if identifier in conflicting:
            kind = "ambiguous"
        elif len(group) == 2 and len(photos) == len(movies) == 1:
            group = photos + movies
            kind = "split_between_roots" if photos[0]["root"] != movies[0]["root"] else "same_root"
        elif len(group) == 1 and photos:
            kind = "photo_only"
        elif len(group) == 1 and movies:
            kind = "mov_only"
        else:
            kind = "ambiguous"
        matches.append((kind, group))
    summary = dict(identifier_groups=Counter(kind for kind, group in matches),
                   video_index_files=markers)
    return matches, summary


def pair_summary(items):
    return identify_pairs(items)[1]


def check_layout(report, mobile):
    # Use lexical paths only. A previous report cannot establish current availability.
    items = read_report(report)["files"]
    return layout_summary(items, recorded_months(items, mobile))


def recorded_months(items, mobile):
    months = defaultdict(set)
    seen = set()
    for item in items:
        if item["root"] != 0:
            continue
        folder = Path(item["path"]).parent
        if not folder.is_relative_to(mobile):
            raise ValueError("Use the original --mobile path for this report")
        while folder != mobile and folder not in seen:
            seen.add(folder)
            month = folder_month(folder.relative_to(mobile).parts)
            if month:
                months[month].add(folder)
            folder = folder.parent
    return months


def assess_month(tags):
    """Return the capture month and the first reason that prevented assignment."""
    months = set()
    for name, raw in tags.items():
        if name.split(":")[-1] not in {"DateTimeOriginal", "CreationDate", "CreateDate"}:
            continue
        if name.endswith(":CreateDate") and not name.startswith(("QuickTime:", "ExifIFD:")):
            continue
        value = str(raw)
        try:
            date = dt.datetime.strptime(value[:19], "%Y:%m:%d %H:%M:%S")
        except ValueError:
            return None, "invalid_date"
        if date.year < 1900 or date.year > dt.date.today().year + 1:
            return None, "invalid_date"
        if name.startswith("QuickTime:") and not re.search(r"(Z|[+-]\d\d:?\d\d)$", value):
            # A UTC container timestamp may fall in a different local month.
            if (date - dt.timedelta(hours=12)).month != (date + dt.timedelta(hours=14)).month:
                return None, "timezone_boundary"
        months.add(date.strftime("%Y/%m"))
    if not months:
        return None, "no_usable_tags"
    if len(months) > 1:
        return None, "conflicting_months"
    return months.pop(), None


def capture_month(tags):
    return assess_month(tags)[0]


def capture_time(item, original_only=False):
    # Prefer the original local capture time over container creation timestamps.
    fields = ("DateTimeOriginal",) if original_only else ("DateTimeOriginal", "CreationDate", "CreateDate")
    for field in fields:
        for tag, value in item["tags"].items():
            if tag.split(":")[-1] != field:
                continue
            if field == "CreateDate" and not tag.startswith(("QuickTime:", "ExifIFD:")):
                continue
            try:
                stamp = dt.datetime.fromisoformat(str(value).replace(":", "-", 2).replace("Z", "+00:00"))
            except ValueError:
                continue
            if stamp.year >= 1900 and len(str(value)) >= 19:
                return stamp
    return None


def companion_stem(item):
    stem = Path(item["path"]).stem
    if item["ext"] in SIDECARS and Path(stem).suffix[1:].lower() in PHOTOS | VIDEOS:
        stem = Path(stem).stem
    return key(stem)


def check_companions(group, identified):
    if len(group) < 2:
        return
    media = [i for i in group if i["ext"] not in SIDECARS]
    for sidecar in group:
        if sidecar["ext"] not in SIDECARS:
            continue
        local = [i for i in media if i["path"].parent == sidecar["path"].parent]
        candidates = local or media
        exact = [i for i in candidates if companion_stem(i) == companion_stem(sidecar)]
        candidates = exact or local
        # An edit in another directory cannot identify which reused name it belongs to.
        if not local and len(candidates) > 1:
            if len(candidates) != 2 or candidates[0].get("partner") != candidates[1]["path"]:
                continue
        if candidates:
            hold([sidecar, *candidates], "possible edit companion")

    # Identifier matches and unresolved identifiers have already been handled.
    # A reused camera number cannot override either decision.
    remaining = [i for i in media if i["path"] not in identified]
    if not any(i["ext"] == "mov" for i in remaining):
        return
    movies = [(i, capture_time(i)) for i in remaining if i["ext"] == "mov"]
    photos = [(i, capture_time(i)) for i in remaining if i["ext"] in PHOTOS]
    for photo, still_time in photos:
        for movie, clip_time in movies:
            if still_time is None or clip_time is None:
                continue
            if still_time.tzinfo and clip_time.tzinfo:
                delta = still_time - clip_time
            else:
                delta = still_time.replace(tzinfo=None) - clip_time.replace(tzinfo=None)
            if abs(delta.total_seconds()) <= 5:
                hold([photo, movie], "matching name and capture time")


def resolve_numbered_copies(group, targets, occupied):
    """Break a keeper tie only when the entire group owns one free target."""
    destination = group[0].get("destination")
    if not destination or key(destination) in occupied:
        return False
    contenders = targets[key(destination)]
    if len(contenders) != len(group):
        return False
    folder = group[0]["path"].parent
    numbered = {}
    for item in group:
        suffix = COPY.search(item["path"].stem)
        if (item["reasons"] or item["path"].parent != folder or not suffix
                or item.get("destination") != destination or COPY.search(destination.stem)):
            return False
        number = int(suffix[1])
        if number in numbered:
            return False
        numbered[number] = item
    keeper = numbered[min(numbered)]
    contenders[:] = [keeper]
    for item in group:
        if item is not keeper:
            item.pop("destination")
            item.update(action="quarantine", retained=keeper["path"])
    return True


def preserve_conflicting_names(items, targets, occupied):
    """Keep numbered names when the clean target has distinct contents."""
    existing = defaultdict(list)
    for item in items:
        name = key(item["path"])
        if name in targets:
            existing[name].append(item)

    revised = defaultdict(list)
    for name, group in targets.items():
        members = existing.get(name, []) + group
        for item in group:
            path = item["path"]
            if (len(members) > 1 and not item["reasons"]
                    and item["action"] in {"rename", "move"}
                    and item["clean"] != path.name
                    and all(content_status([item, other]) == "different"
                            for other in members if other is not item)):
                item["preserved_suffix"] = True
                if item["action"] == "rename":
                    item["action"] = "keep"
                    item.pop("destination")
                    continue
                item["destination"] = item["destination"].with_name(path.name)
            revised[key(item["destination"])].append(item)

    # A fallback name can collide with an existing file or a different proposal.
    for name, group in revised.items():
        if name in occupied or len(group) > 1:
            for item in group:
                item.pop("preserved_suffix", None)
                item["reasons"].append("destination conflict")


class Classification:
    def __init__(self):
        self.items = []
        self.occupied = set()
        self.errors = []
        self.skipped = Counter()
        self.months = defaultdict(set)
        self.associations = None

    def propose(self):
        names = defaultdict(list)
        duplicates = defaultdict(list)
        for item in self.items:
            path = item["path"]
            item["action"] = "keep"
            item["month"] = capture_month(item["tags"])
            item["clean"] = COPY.sub("", path.stem) + path.suffix
            names[COPY.sub("", companion_stem(item))].append(item)
            if item.get("verified"):
                duplicates[item["sha256"]].append(item)
            for tag, value in item["tags"].items():
                field = tag.split(":")[-1]
                if field == "MediaGroupUUID" and value:
                    item["reasons"].append("media group identifier")
                if field == "StillImageTime":
                    item["still_image_time"] = True
            if item["ext"] in SIDECARS:
                item["reasons"].append("preserve edit sidecar")
        matches, self.pairs = identify_pairs(self.items)
        identified = {i["path"] for _, group in matches for i in group}
        pairs = []
        for kind, group in matches:
            if kind in {"same_root", "split_between_roots"}:
                photo, movie = group
                photo["partner"] = movie["path"]
                movie["partner"] = photo["path"]
                pairs.append(group)
            else:
                hold(group, "identifier " + kind)
        for group in names.values():
            check_companions(group, identified)
        tied_groups = []
        for group in duplicates.values():
            def rank(item):
                path = item["path"]
                return (path.parent in self.months.get(item["month"], set()),
                        path.name == item["clean"])

            ordered = sorted(group, key=rank, reverse=True)
            keeper = ordered[0]
            if len(group) < 2 or any(i["reasons"] or "partner" in i or i.get("still_image_time")
                                     for i in group):
                hold(group, "review duplicate group")
                continue
            if rank(keeper) == rank(ordered[1]):
                tied_groups.append(group)
                continue
            for item in ordered[1:]:
                item.update(action="quarantine", retained=keeper["path"])

        targets = defaultdict(list)
        for photo, movie in pairs:
            self.propose_pair(photo, movie, targets)
        for item in self.items:
            if "partner" in item or item["action"] == "quarantine":
                continue
            if item.get("still_image_time"):
                item["reasons"].append("unpaired still image time")
            path = item["path"]
            folder = path.parent
            if item["root"] and item["ext"] not in SIDECARS:
                choices = self.months.get(item["month"], set())
                if not item["month"]:
                    item["reasons"].append("missing or uncertain capture month")
                elif not choices:
                    item["reasons"].append("missing year/month folder")
                elif len(choices) > 1:
                    item["reasons"].append("ambiguous year/month folder")
                else:
                    folder = next(iter(choices))
            target = folder / item["clean"]
            if target != path:
                item["destination"] = target
                targets[key(target)].append(item)
                item["action"] = "rename" if folder == path.parent else "move"
        self.resolved_numbered_groups = 0
        for group in tied_groups:
            if resolve_numbered_copies(group, targets, self.occupied):
                self.resolved_numbered_groups += 1
            else:
                hold(group, "review duplicate group")
        preserve_conflicting_names(self.items, targets, self.occupied)
        for photo, movie in pairs:
            if movie["reasons"] and not photo["reasons"]:
                photo["reasons"].append("partner requires review")
        for item in self.items:
            if item["reasons"]:
                item["action"] = "review"

    def propose_pair(self, photo, movie, targets):
        still = photo["path"]
        clip = movie["path"]
        if photo["reasons"] or movie["reasons"]:
            hold([photo, movie], "protected companion group")
            return
        if photo["month"] and movie["month"] and photo["month"] != movie["month"]:
            hold([photo, movie], "conflicting pair dates")
            return
        if still.parent == clip.parent and still.stem == clip.stem and photo["root"] == 0:
            return
        month = photo["month"] or movie["month"]
        if (photo["root"] != 0 or movie["root"] != 1 or
                self.months.get(month) != {still.parent} or
                key(COPY.sub("", still.stem)) != key(COPY.sub("", clip.stem))):
            hold([photo, movie], "check pair location or basename")
            return
        target = still.with_suffix(clip.suffix)
        movie.update(action="reunite", destination=target)
        targets[key(target)].append(movie)

    def report(self, output, offline=False):
        counts = Counter()
        sizes = Counter()
        for item in self.items:
            counts[item["action"]] += 1
            sizes[item["action"]] += item["size"]
        reasons = {"mobile": Counter(), "other": Counter()}
        for item in self.items:
            if item["action"] == "review":
                root = "other" if item["root"] else "mobile"
                reasons[root].update(set(item["reasons"]) if not self.errors else ["incomplete scan"])
        summary = dict(complete=not self.errors, errors=len(self.errors), files=len(self.items),
                       resolved_numbered_groups=self.resolved_numbered_groups,
                       preserved_suffixes=Counter(i["action"] for i in self.items if i.get("preserved_suffix")),
                       offline=offline, review_reasons=reasons, pairs=self.pairs,
                       layout=layout_summary(self.items, self.months),
                       counts=counts, bytes_by_action=sizes, skipped=self.skipped,
                       verified_duplicate_groups=len({i["sha256"] for i in self.items
                                                      if i.get("verified")}))
        if self.associations is not None:
            summary["aae_associations"] = self.associations
        report = dict(summary=summary, errors=self.errors, files=self.items)
        if not offline and hasattr(self, "share"):
            report["mount"] = dict(share=self.share, roots=self.roots)
        write_json(output / "private.json", report)
        write_json(output / "summary.json", summary)
        return summary



@contextmanager
def inventory_progress(scan, interval=5):
    started = time.monotonic()
    stopped = threading.Event()

    def report(status):
        elapsed = int(time.monotonic() - started)
        print(f"Inventory {status} · {elapsed}s · {scan.directories:,} folders checked"
              f" · {len(scan.items):,} files found · {len(scan.errors):,} errors",
              file=sys.stderr, flush=True)

    def heartbeat():
        previous = (0, 0)
        while not stopped.wait(interval):
            current = (scan.directories, len(scan.items))
            report("waiting for folder listing" if current == previous else "in progress")
            previous = current

    report("starting")
    worker = threading.Thread(target=heartbeat, daemon=True)
    worker.start()
    try:
        yield
    finally:
        stopped.set()
        worker.join()
    report("incomplete" if scan.errors else "complete")


class Scan(Classification):
    def __init__(self, roots, db):
        super().__init__()
        self.roots = roots
        self.share = check_share(roots)
        self.directories = 0
        self.db = db
        db.execute("CREATE TABLE IF NOT EXISTS cache (path TEXT PRIMARY KEY, sig TEXT, data TEXT)")

    def verify(self):
        if check_share(self.roots) != self.share:
            raise RuntimeError("Share changed. Remount and restart the scan.")

    def inventory(self):
        for index, root in enumerate(self.roots):
            pending = [root]
            while pending:
                folder = pending.pop()
                try:
                    entries = retry(lambda: self.entries(folder), self.verify)
                except OSError as exc:
                    self.errors.append([str(folder), str(exc)])
                    continue
                self.directories += 1
                for path, info in entries:
                    self.occupied.add(key(path))
                    if info is None:
                        self.skipped["hidden_or_system"] += 1
                    elif info.st_dev != self.share[0] or stat.S_ISLNK(info.st_mode):
                        self.skipped["link_or_other_volume"] += 1
                    elif stat.S_ISDIR(info.st_mode):
                        pending.append(path)
                        if index == 0:
                            self.record_month(path)
                    elif stat.S_ISREG(info.st_mode):
                        ext = path.suffix[1:].lower()
                        if ext not in PHOTOS | VIDEOS | SIDECARS:
                            self.skipped["other_extension"] += 1
                            continue
                        self.items.append(dict(path=path, root=index, size=info.st_size,
                                               sig=signature(info), ext=ext, tags={}, reasons=[]))
                    else:
                        self.skipped["special_file"] += 1

    def entries(self, folder):
        if folder.resolve(strict=True) != folder or folder.stat().st_dev != self.share[0]:
            raise OSError("Directory changed")
        with os.scandir(folder) as listing:
            return [(Path(e.path), None if e.name.startswith(".") or key(e.name) in SKIP
                     else e.stat(follow_symlinks=False)) for e in listing]

    def record_month(self, folder):
        month = folder_month(folder.relative_to(self.roots[0]).parts)
        if month:
            self.months[month].add(folder)

    def validate(self, item):
        path = item["path"]
        info = path.lstat()
        if (path.resolve(strict=True) != path or info.st_dev != self.share[0]
                or signature(info) != item["sig"] or not stat.S_ISREG(info.st_mode)):
            raise ValueError("file changed during scan")

    def fail(self, item, reason):
        item["reasons"].append(str(reason))
        self.errors.append([str(item["path"]), str(reason)])
        self.db.execute("DELETE FROM cache WHERE path=?", (str(item["path"]),))

    def save(self, item):
        data = {k: item[k] for k in ("tags", "sha256") if k in item}
        self.db.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?)",
                        (str(item["path"]), item["stamp"], json.dumps(data)))

    def inspect(self):
        sizes = Counter(i["size"] for i in self.items)
        missing = []
        for item in self.items:
            if not item["size"]:
                self.fail(item, "empty file")
                continue
            item["stamp"] = json.dumps([self.share, item["sig"]])
            row = self.db.execute("SELECT data FROM cache WHERE path=? AND sig=?",
                                  (str(item["path"]), item["stamp"])).fetchone()
            if row:
                item.update(json.loads(row[0]))
            elif item["ext"] not in SIDECARS:
                missing.append(item)
        for pos in range(0, len(missing), 32):
            batch = []
            for item in missing[pos:pos + 32]:
                try:
                    retry(lambda: self.validate(item), self.verify)
                    batch.append(item)
                except (OSError, ValueError) as exc:
                    self.fail(item, exc)
            if not batch:
                continue
            try:
                rows = retry(lambda: metadata(batch), self.verify)
            except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                for item in batch:
                    self.fail(item, exc)
            else:
                for item in batch:
                    tags = rows.get(str(item["path"]))
                    if tags is None or any(k.endswith(":Error") for k in tags):
                        self.fail(item, "metadata read failed")
                        continue
                    try:
                        self.validate(item)
                    except (OSError, ValueError) as exc:
                        self.fail(item, exc)
                        continue
                    item["tags"] = tags
                    self.save(item)
            self.db.commit()
            if pos % 320 == 0:
                print(f"Metadata {min(pos+32, len(missing))}/{len(missing)}", file=sys.stderr)
        groups = defaultdict(list)
        for item in self.items:
            if item["reasons"] or sizes[item["size"]] < 2:
                continue
            try:
                if "sha256" not in item:
                    item["sha256"] = retry(lambda: digest(item), self.verify)
                    self.save(item)
                    self.db.commit()
                groups[item["sha256"]].append(item)
            except (OSError, ValueError) as exc:
                self.fail(item, exc)
        for group in groups.values():
            if len(group) < 2:
                continue
            try:
                for item in group[1:]:
                    retry(lambda: compare(group[0], item), self.verify)
            except (OSError, ValueError) as exc:
                for item in group:
                    self.fail(item, exc)
            else:
                for item in group:
                    item["verified"] = True
        self.verify()
        for item in self.items:
            try:
                retry(lambda: self.validate(item), self.verify)
            except (OSError, ValueError) as exc:
                self.fail(item, exc)
        self.db.commit()
        self.verify()


def hold(group, reason):
    for item in group:
        item["reasons"].append(reason)
        item.setdefault("related", []).extend(str(i["path"]) for i in group if i is not item)


def write_json(path, content):
    with path.open("x", encoding="utf-8") as out:
        json.dump(content, out, default=str, indent=2)
        out.write("\n")


def check_state(state):
    if state.resolve() != state or state.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Expected a local, unlinked state folder outside the project")
    existing = next(p for p in (state, *state.parents) if p.exists())
    if existing.stat().st_dev != Path("/Users").stat().st_dev:
        raise ValueError("Reports must be on the local Mac data volume")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        raise ValueError("Expected a private state directory accessible only by its owner")


def infer_mobile(items):
    # Reports store file paths under two sibling roots, even when disconnected.
    examples = {i["root"]: Path(i["path"]) for i in items}
    if len(examples) != 2:
        return None
    parent = Path(os.path.commonpath(list(examples.values())))
    return parent / examples[0].relative_to(parent).parts[0]


def audit_folders(items, mobile=None):
    mobile = mobile or infer_mobile(items)
    if mobile is None:
        raise ValueError("Supply the original --mobile path for this report")
    months = recorded_months(items, mobile)
    folders = {folder: month for month, paths in months.items() for folder in paths}
    counts = Counter()
    actions = Counter()
    destinations = Counter()
    mismatches = {}
    conflicts = 0
    for index, item in enumerate(items):
        if item["root"] != 0 or item["ext"] not in PHOTOS | VIDEOS:
            continue
        folder = Path(item["path"]).parent
        current = next((folders[p] for p in (folder, *folder.parents) if p in folders), None)
        month = item.get("month")
        if current is None:
            counts["unrecognized_folder"] += 1
        elif not month:
            counts["uncertain_date"] += 1
        elif current == month:
            counts["matches"] += 1
        else:
            counts["mismatches"] += 1
            actions[item["action"]] += 1
            conflicts += "destination conflict" in item.get("reasons", [])
            options = months.get(month, set())
            status = "ambiguous" if len(options) > 1 else "unique" if options else "missing"
            destinations[status] += 1
            mismatches[index] = dict(current=current, destination=status)
    summary = dict(mobile_media=sum(counts.values()), placement=counts,
                   mismatches_by_action=actions, mismatches_with_conflicts=conflicts,
                   matching_month_folders=destinations)
    return summary, mismatches


def reclassify(report, mobile=None, associate=False):
    data = read_report(report)
    result = Classification()
    result.skipped.update(data["summary"]["skipped"])
    # Import inventory evidence only. Discard every earlier decision and relationship.
    for record in data["files"]:
        item = {k: record[k] for k in ("root", "ext", "size", "tags", "sig")}
        path = Path(record["path"])
        if not path.is_absolute() or ".." in path.parts or item["root"] not in (0, 1):
            raise ValueError("Invalid inventory path or root")
        item.update(path=path, reasons=[])
        if record.get("sha256"):
            item["sha256"] = record["sha256"]
            if record.get("verified"):
                item["verified"] = True
        result.items.append(item)
        result.occupied.add(key(path))
    if len(result.items) != data["summary"]["files"]:
        raise ValueError("Inventory count mismatch")
    mobile = mobile or infer_mobile(result.items)
    if mobile is None:
        raise ValueError("Supply the original --mobile path for this report")
    result.months = recorded_months(result.items, mobile)
    result.propose()
    if associate:
        from photo_aae import propose_associations, saved_details
        try:
            result.associations = propose_associations(result, saved_details(report))
        except (TypeError, KeyError, AttributeError) as exc:
            raise ValueError("Incomplete or incompatible AAE diagnostic") from exc
    output = Path(tempfile.mkdtemp(prefix="offline-", dir=report.parent))
    summary = result.report(output, offline=True)
    print(json.dumps(summary, indent=2))
    print(f"Offline estimates from saved inventory. Local reports in {output}", file=sys.stderr)
    return 0


def uncertain_dates(files):
    causes = defaultdict(Counter)
    extensions = Counter()
    hints = Counter()
    for item in files:
        if "missing or uncertain capture month" not in item["reasons"]:
            continue
        ext = item["ext"]
        extensions[ext if ext in PHOTOS | VIDEOS else "other"] += 1
        media = "photos" if ext in PHOTOS else "videos"
        _, reason = assess_month(item["tags"])
        causes[media][reason or "now_resolvable"] += 1
        name = Path(item["path"]).stem
        if re.search(r"whatsapp|(?:^|[-_ ])wa\d{4,}\b", name, re.I):
            hints["whatsapp_pattern"] += 1
        date = re.search(r"(?<!\d)((?:19|20)\d\d)[._-]?(\d\d)[._-]?(\d\d)(?!\d)", name)
        if date:
            try:
                dt.date(*map(int, date.groups()))
            except ValueError:
                continue
            hints["calendar_date_pattern"] += 1
    return dict(files=sum(extensions.values()), extensions=extensions,
                causes_by_media=causes, filename_hints=hints)


def content_status(members):
    if len(members) < 2:
        return "unknown"
    hashes = {i["sha256"] for i in members if i.get("sha256")}
    sizes = {i["size"] for i in members if "size" in i}
    if len(sizes) > 1 or len(hashes) > 1:
        return "different"
    if all(i.get("verified") and i.get("sha256") for i in members):
        return "verified_identical"
    return "unknown"


def capture_month_projection(files):
    """Model one folder per recorded month, independent of current paths."""
    groups = defaultdict(list)
    undated = 0
    for item in files:
        if item["ext"] not in PHOTOS or item["action"] == "quarantine":
            continue
        month = item.get("month")
        if not month:
            undated += 1
            continue
        path = Path(item["path"])
        clean = COPY.sub("", path.stem) + path.suffix
        groups[month, key(clean)].append(item)

    content = Counter()
    timing = Counter()
    for group in groups.values():
        if len(group) < 2:
            continue
        status = content_status(group)
        content[status] += 1
        if status != "different":
            continue
        # Use only original capture tags, never filesystem or encoding times.
        times = []
        for item in group:
            stamp = capture_time(item, original_only=True)
            if stamp:
                times.append(stamp.replace(tzinfo=None, microsecond=0))
        if len(set(times)) > 1:
            timing["different_clock_times"] += 1
        elif len(times) == len(group):
            timing["same_clock_time"] += 1
        else:
            timing["incomplete_original_times"] += 1
    return dict(undated_photos_excluded=undated, colliding_targets=sum(content.values()),
                content_by_target=content, original_times_for_different_content=timing)


def destination_conflicts(files):
    occupied = defaultdict(list)
    proposals = defaultdict(list)
    blocked = set()
    operations = Counter()
    for item in files:
        occupied[key(item["path"])].append(item)
        if item.get("destination"):
            target = key(item["destination"])
            proposals[target].append(item)
            if "destination conflict" in item["reasons"]:
                blocked.add(target)
                same_folder = Path(item["path"]).parent == Path(item["destination"]).parent
                operations["rename" if same_folder else "relocation"] += 1

    causes = Counter()
    content = Counter()
    placement = Counter()
    for target in blocked:
        existing = occupied.get(target, [])
        incoming = proposals[target]
        if existing:
            causes["occupied_and_competing" if len(incoming) > 1 else "occupied"] += 1
        else:
            causes["competing" if len(incoming) > 1 else "unseen_occupant"] += 1
        members = existing + incoming
        status = content_status(members)
        content[status] += 1
        if status != "different":
            continue
        if any(i["ext"] not in PHOTOS for i in members):
            placement["other_media"] += 1
        elif any(not i.get("month") for i in members):
            placement["uncertain_month"] += 1
        elif len({i["month"] for i in members}) == 1:
            placement["same_month"] += 1
        else:
            placement["multiple_months"] += 1
    return dict(files=sum(operations.values()), by_operation=operations, targets=len(blocked),
                causes_by_target=causes, content_by_target=content,
                different_content_by_month=placement,
                photo_projection=capture_month_projection(files))


def aae_camera_hint(path):
    """Parse the camera number separately from the optional copy suffix."""
    path = Path(path)
    if path.suffix.casefold() != ".aae":
        return None
    stem = path.stem
    if stem.startswith("IMG_O"):
        stem = stem.replace("IMG_O", "IMG_", 1)
        pattern = "prefix_O"
    elif stem.endswith("O"):
        stem = stem[:-1]
        pattern = "copy_before_O" if COPY.search(stem) else "suffix_O"
    else:
        return None
    base = COPY.sub("", stem)
    if not re.fullmatch(r"IMG_[0-9]{4}", base):
        return None
    return pattern, key(base), key(stem)


def masked_aae_pattern(path):
    stem = Path(path).stem
    prefix = "IMG_" if stem.startswith("IMG_") else ""
    masked = "".join("#" if c.isdigit() else c if c in "Oo-_. ()" else "?"
                     for c in stem[len(prefix):])
    return prefix + masked[:48]


def sidecar_candidates(files):
    # A name is a lead for review. Never use it here to assign an edit.
    media = defaultdict(list)
    sidecars = []
    for item in files:
        if item["ext"] == "aae":
            sidecars.append(item)
        elif item["ext"] in PHOTOS | VIDEOS:
            stem = COPY.sub("", companion_stem(item))
            media[stem].append(item)

    evidence = Counter()
    multiplicity = Counter()
    patterns = Counter()
    unmatched_patterns = Counter()
    copy_matches = Counter()
    outcomes = Counter()
    single_asset_claims = Counter()
    affected = {}
    sidecars_with_changes = 0
    for sidecar in sidecars:
        stem = companion_stem(sidecar)
        hint = aae_camera_hint(sidecar["path"])
        if hint:
            pattern, base, stem = hint
            patterns[pattern] += 1
        else:
            base = COPY.sub("", stem)
        candidates = list(media.get(base, []))
        camera = re.fullmatch(r"img_e?(\d+)", base)
        if camera and not hint:
            prefix = "img_" if base.startswith("img_e") else "img_e"
            candidates.extend(media.get(prefix + camera[1], []))
        exact = [i for i in candidates if companion_stem(i) == stem]
        if hint and stem != base:
            if len(exact) > 1:
                copy_matches["multiple_files"] += 1
            elif exact:
                copy_matches["one_file"] += 1
            else:
                copy_matches["none"] += 1
        if hint and candidates:
            evidence[pattern] += 1
        elif exact:
            evidence["exact_stem"] += 1
        elif base in media:
            evidence["copy_suffix_only"] += 1
        elif candidates:
            evidence["edited_name_only"] += 1
        else:
            evidence["no_match"] += 1
        if candidates:
            multiplicity["one" if len(candidates) == 1 else "multiple"] += 1
        if not candidates:
            outcomes["no_match"] += 1
            unmatched_patterns[masked_aae_pattern(sidecar["path"])] += 1
        elif len(candidates) == 1:
            outcomes["one_file"] += 1
            single_asset_claims[(candidates[0]["path"],)] += 1
        elif (len(candidates) == 2 and candidates[0].get("partner") == candidates[1]["path"]
              and candidates[1].get("partner") == candidates[0]["path"]):
            outcomes["one_live_photo_pair"] += 1
            single_asset_claims[tuple(i["path"] for i in candidates)] += 1
        else:
            outcomes["multiple_possible_originals"] += 1
        changed = [i for i in candidates if i["action"] in {"rename", "move", "quarantine", "reunite"}]
        if changed:
            sidecars_with_changes += 1
            for item in changed:
                affected[item["path"]] = item["action"]
    return dict(files=len(sidecars), capital_O_patterns=patterns, candidate_outcomes=outcomes,
                same_copy_number=copy_matches, unmatched_patterns=dict(unmatched_patterns.most_common(10)),
                single_candidates_with_multiple_sidecars=sum(n > 1 for n in single_asset_claims.values()),
                strongest_hint=evidence, candidate_counts=multiplicity,
                sidecars_with_proposed_changes_to_candidates=sidecars_with_changes,
                distinct_candidate_actions=Counter(affected.values()))


def investigate(data):
    files = data["files"]
    if len(files) != data["summary"]["files"]:
        raise ValueError("Inventory count mismatch")
    return dict(files=len(files), offline_snapshot=data["summary"].get("offline", False),
                review_files=sum(i["action"] == "review" for i in files),
                uncertain_dates=uncertain_dates(files),
                destination_conflicts=destination_conflicts(files),
                aae=sidecar_candidates(files))


def run(roots, state):
    check_share(roots)
    check_state(state)
    with (state / "scan.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(state / "cache.sqlite")) as db:
            scan = Scan(roots, db)
            with inventory_progress(scan):
                scan.inventory()
            print("Checking metadata and duplicates.", file=sys.stderr, flush=True)
            scan.inspect()
            scan.propose()
            output = Path(tempfile.mkdtemp(prefix=dt.datetime.now().strftime("%Y%m%d-%H%M%S-"),
                                           dir=state))
            summary = scan.report(output)
            print(json.dumps(summary, indent=2))
            print(f"Local reports in {output}", file=sys.stderr)
            return 0 if summary["complete"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mobile", type=Path, help="Mobile Backup folder")
    parser.add_argument("--associate", action="store_true",
                        help="Include saved AAE timing leads with --reclassify")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--other", type=Path, help="Sibling Other folder")
    mode.add_argument("--check-layout", action="store_true",
                      help="Check folder matches using only the latest local private report")
    mode.add_argument("--check-pairs", action="store_true",
                      help="Count possible Live Photo pairs in the latest local private report")
    mode.add_argument("--reclassify", action="store_true",
                      help="Recompute proposals from the latest completed local inventory")
    mode.add_argument("--dashboard", action="store_true",
                      help="Build and open a private HTML review of the latest local snapshot")
    mode.add_argument("--build-dashboard", action="store_true",
                      help="Build the private dashboard locally and print only aggregate counts")
    mode.add_argument("--investigate", action="store_true",
                      help="Summarize date, destination and AAE exceptions from the latest local snapshot")
    mode.add_argument("--audit-folders", action="store_true",
                      help="Compare existing mobile folders with saved capture months offline")
    args = parser.parse_args()
    if args.associate and not args.reclassify:
        parser.error("--associate requires --reclassify")
    if (args.other or args.check_layout) and not args.mobile:
        parser.error("--mobile is required for scans and layout checks")
    os.umask(0o077)
    state = Path.home() / "Library/Application Support/SynologyPhotoScan"
    try:
        if not args.other:
            check_state(state)
            reports = (p for p in state.glob("*/private.json")
                       if not p.parent.is_symlink() and not p.is_symlink())
            report = max(reports, key=lambda p: p.stat().st_mtime, default=None)
            if report is None:
                raise ValueError("No local private report found")
            if args.dashboard or args.build_dashboard or args.investigate or args.audit_folders:
                from photo_dashboard import dashboard_snapshot, latest_snapshot, render_dashboard
                if args.dashboard or args.build_dashboard:
                    snapshot, data = dashboard_snapshot(state, report)
                else:
                    snapshot = latest_snapshot(report)
                    data = read_report(snapshot)
                if args.investigate:
                    print(json.dumps(investigate(data), indent=2))
                    return 0
                mobile = args.mobile or infer_mobile(data["files"])
                if args.audit_folders:
                    summary, _ = audit_folders(data["files"], mobile)
                    print(json.dumps(summary, indent=2))
                    return 0
                mismatches = audit_folders(data["files"], mobile)[1] if mobile else None
                output = render_dashboard(snapshot, data, mismatches)
                if args.build_dashboard:
                    print(json.dumps(dict(files=len(data["files"]), journal="progress" in data,
                                          **data.get("progress", {})), indent=2))
                    return 0
                print(f"Private dashboard: {output}")
                subprocess.run(["/usr/bin/open", str(output)], check=True)
                return 0
            if args.check_pairs:
                print(json.dumps(pair_summary(read_report(report)["files"]), indent=2))
                return 0
            if args.reclassify:
                return reclassify(report, args.mobile, args.associate)
        mobile = Path(os.path.abspath(args.mobile.expanduser()))
        if args.check_layout:
            print(json.dumps(check_layout(report, mobile), indent=2))
            return 0
        roots = (mobile, Path(os.path.abspath(args.other.expanduser())))
        return run(roots, state)
    except KeyboardInterrupt:
        print("Interrupted. Run again to reuse checkpoints.", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"Scan stopped: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
