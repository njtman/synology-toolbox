"""Owner-operated macOS pilot. Only independent, same-folder photo renames."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing, contextmanager, ExitStack
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import time

import photo_scan as scan


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checksum(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def exclusive(fd, source, target):
    # Darwin RENAME_EXCL, anchored to the same open directory in both directions.
    rename = ctypes.CDLL(None, use_errno=True).renameatx_np
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(fd, os.fsencode(source), fd, os.fsencode(target), 0x00000004):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


@contextmanager
def directory(root, parts, device):
    with ExitStack() as stack:
        parent = None
        for name in (root, *parts):
            parent = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
            require(os.fstat(parent).st_dev == device, "Directory changed volumes")
        yield parent


def file_info(fd, name, device):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_dev == device and info.st_nlink == 1,
                "Expected one regular, unlinked file")
        digest = hashlib.sha256()
        size = 0
        for chunk in iter(lambda: stream.read(scan.BLOCK), b""):
            size += len(chunk)
            digest.update(chunk)
        sig = scan.signature(info)
        require(size == info.st_size and sig == scan.signature(os.fstat(stream.fileno()))
                and sig == scan.signature(os.stat(name, dir_fd=fd, follow_symlinks=False)),
                "File changed while hashing")
        return list(sig), digest.hexdigest()


def rename_support(volume):
    # Darwin sys/attr.h: attrlist with ATTR_VOL_INFO | ATTR_VOL_CAPABILITIES.
    # Output is a byte count, four capability words and four validity masks.
    attrs = ctypes.create_string_buffer(struct.pack("=HH5I", 5, 0, 0, 0x80020000, 0, 0, 0))
    result = (ctypes.c_uint32 * 9)()
    getattrs = ctypes.CDLL(None, use_errno=True).getattrlist
    getattrs.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_size_t, ctypes.c_ulong]
    getattrs.restype = ctypes.c_int
    if getattrs(os.fsencode(volume), attrs, result, ctypes.sizeof(result), 0):
        code = ctypes.get_errno()
        if code in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
            return "unknown"
        raise OSError(code, os.strerror(code))
    # VOL_CAPABILITIES_INTERFACES is word 1 in both arrays.
    flag = 0x00080000  # VOL_CAP_INT_RENAME_EXCL
    if result[0] != ctypes.sizeof(result) or not result[6] & flag:
        return "unknown"
    return "supported" if result[2] & flag else "unsupported"


def diagnose_probe(folder):
    volume = folder.parent
    require(volume.parent == Path("/Volumes") and volume.is_mount()
            and volume.resolve(strict=True) == volume
            and re.fullmatch(r"SynologyPilotTest-[0-9a-f]{16}", folder.name),
            "Supply the exact disposable probe folder under the mounted volume")
    result = dict(exclusive_rename=rename_support(volume), folder_present=False)
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return result
    require(stat.S_ISDIR(info.st_mode), "Expected an unlinked test directory")
    with directory(folder, (), volume.stat().st_dev) as fd:
        names = {}
        for name in ("source", "occupied", "renamed"):
            try:
                os.stat(name, dir_fd=fd, follow_symlinks=False)
                names[name] = True
            except FileNotFoundError:
                names[name] = False
        result.update(folder_present=True, files=names)
    return result


def probe_rename(fd, source, target):
    try:
        exclusive(fd, source, target)
    except FileExistsError:
        raise
    except OSError as exc:
        raise OSError(exc.errno, f"Exclusive rename {source} -> {target} failed ({exc.strerror})") from exc


def probe(folder, device):
    # The caller creates a new disposable directory outside the indexed tree.
    with directory(folder, (), device) as fd:
        print("Creating disposable files", flush=True)
        for name in ("source", "occupied"):
            with os.fdopen(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                                   0o600, dir_fd=fd), "wb") as out:
                out.write(secrets.token_bytes(64))
        print("Checking disposable files", flush=True)
        first, second = (file_info(fd, name, device) for name in ("source", "occupied"))
        print("Testing refusal to overwrite an occupied name", flush=True)
        try:
            probe_rename(fd, "source", "occupied")
        except FileExistsError:
            pass
        else:
            raise ValueError("Server allowed replacement of disposable target")
        require(first == file_info(fd, "source", device) and second == file_info(fd, "occupied", device),
                "Disposable collision test changed a file")
        for start, end in (("source", "renamed"), ("renamed", "source")):
            print(f"Testing exclusive rename {start} -> {end}", flush=True)
            probe_rename(fd, start, end)
            sig, digest = file_info(fd, end, device)
            require(sig[:3] == first[0][:3] and digest == first[1] and start not in os.listdir(fd),
                    "Disposable rename changed file identity or contents")


def check_names(source, target):
    require(not source.is_absolute() and ".." not in source.parts
            and scan.folder_month(source.parent.parts)
            and re.fullmatch(r"IMG_[0-9]{4} \([1-9][0-9]*\)\.(?:heic|jpe?g)", source.name, re.I)
            and target == source.with_name(scan.COPY.sub("", source.stem) + source.suffix),
            "Not a supported same-folder pilot rename")


def camera(stem):
    match = re.fullmatch(r"img_[eo]?(\d{4})(?: \(\d+\))?o?", stem.casefold())
    return match[1] if match else None


def capture_clocks(item):
    """Keep all recognized clock readings so a distant tag cannot hide a close one."""
    clocks = []
    for tag, value in item["tags"].items():
        field = tag.split(":")[-1]
        if field not in {"DateTimeOriginal", "CreationDate", "CreateDate"}:
            continue
        if field == "CreateDate" and not tag.startswith(("QuickTime:", "ExifIFD:")):
            continue
        stamp = scan.capture_time({"tags": {tag: value}})
        if stamp is None or (stamp.utcoffset() is not None
                             and abs(stamp.utcoffset().total_seconds()) > 14 * 3600):
            return []
        clocks.append(stamp.replace(tzinfo=None))
    return clocks


def different_month_result(photo, clips):
    month = scan.capture_month(photo["tags"])
    months = {scan.capture_month(clip["tags"]) for clip in clips}
    if not month or None in months or month in months:
        return None
    if any(tag.split(":")[-1] in {"ContentIdentifier", "MediaGroupUUID", "StillImageTime"}
           and value not in (None, "") for tag, value in photo["tags"].items()):
        return "photo_identifier_or_live_marker"
    clocks = capture_clocks(photo)
    for clip in clips:
        other = capture_clocks(clip)
        if not clocks or not other:
            return "unusable_clock"
        # Even opposite 14-hour offsets must leave more than the scanner's
        # five-second companion window. Never infer a zone from a folder.
        if any(abs((a - b).total_seconds()) <= 28 * 3600 + 5 for a in clocks for b in other):
            return "near_month_boundary"
        if (clip.get("destination") and
                scan.key(Path(clip["destination"]).parent) == scan.key(Path(photo["path"]).parent)):
            return "video_projected_into_same_folder"
    return "eligible"


def candidates(data, roots, *, different_months=False, outcomes=None, aae_sources=None):
    files = data["files"]
    require(data["summary"]["files"] == len(files) and not data["summary"].get("offline")
            and not data["summary"]["errors"], "Expected complete original scan")
    sidecars = set()
    videos = defaultdict(list)
    local = Counter()
    targets = Counter()
    for item in files:
        path = Path(item["path"])
        require(item["root"] in (0, 1) and path.is_relative_to(roots[item["root"]])
                and ".." not in path.parts, "Unexpected inventory root")
        number = camera(scan.companion_stem(item))
        if item["ext"] in scan.SIDECARS:
            sidecars.add(number)
        if item["ext"] in scan.VIDEOS:
            videos[number].append(item)
        local[scan.key(path.parent), number] += 1
        if item.get("destination"):
            targets[scan.key(item["destination"])] += 1
    for item in files:
        if (item["root"] or item["action"] != "rename" or item["reasons"]
                or any(item.get(k) for k in ("verified", "partner", "related", "association",
                                            "retained", "still_image_time", "preserved_suffix"))):
            continue
        path = Path(item["path"])
        number = camera(path.stem)
        if not number or local[scan.key(path.parent), number] != 1:
            continue
        clips = videos.get(number, ())
        source = path.relative_to(roots[0])
        if aae_sources is not None:
            if number not in sidecars or str(source) not in aae_sources:
                continue
        elif number in sidecars or bool(clips) != different_months:
            continue
        target = Path(item["destination"]).relative_to(roots[0])
        try:
            check_names(source, target)
        except ValueError:
            continue
        if (targets[scan.key(item["destination"])] != 1 or not scan.capture_time(item, original_only=True)
                or scan.capture_month(item["tags"]) != scan.folder_month(source.parent.parts)):
            continue
        if different_months or aae_sources is not None:
            outcome = different_month_result(item, clips)
            if outcome and outcomes is not None:
                outcomes[outcome] += 1
            if outcome != "eligible":
                continue
        yield dict(source=str(source), target=str(target), sig=item["sig"], sha256=item.get("sha256"))


def position(fd, move, device, initial=False, index=None):
    source, target = Path(move["source"]), Path(move["target"])
    check_names(source, target)
    require(os.fstat(fd).st_ino == move["folder"], "Folder identity changed")
    number = camera(source.stem)
    if index is None:
        names = [name for name in os.listdir(fd)
                 if number in name and camera(scan.key(Path(name).stem)) == number]
    else:
        names = index.get(number, ())
    require(len(names) == 1 and names[0] in (source.name, target.name),
            "Missing file, unexpected companion or occupied destination")
    moved = names[0] == target.name
    absent = source.name if moved else target.name
    require_absent(fd, absent)
    sig, digest = file_info(fd, names[0], device)
    require(sig[:3] == move["sig"][:3] and (not initial or sig == move["sig"]),
            "File identity, size or timestamps changed")
    if initial and not move.get("sha256"):
        move["sha256"] = digest
    require(digest == move["sha256"], "File bytes changed")
    return moved, sig


def require_absent(fd, name):
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise FileExistsError(errno.EEXIST, "Destination already exists", name)


def single_writer_rename(fd, source, target):
    # Only for an explicitly selected single-writer plan. The check and rename
    # are separate operations, so a concurrent writer could still lose a file.
    require_absent(fd, target)
    os.rename(source, target, src_dir_fd=fd, dst_dir_fd=fd)


def identity(roots):
    device, share = scan.check_share(roots)
    return dict(share=[device, share], roots=list(map(str, roots)))


def latest(state):
    reports = [p for p in state.glob("*/private.json")
               if not p.parent.is_symlink() and not p.is_symlink() and p.is_file()]
    require(reports, "Run a fresh archive scan first")
    return max(reports, key=lambda p: p.stat().st_mtime_ns)


@contextmanager
def locked(state):
    scan.check_state(state)
    with os.fdopen(os.open(state / "scan.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = state / "pilot.sqlite"
        require(not path.is_symlink(), "Refusing linked journal")
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA fullfsync=ON")
            db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, stamp REAL, kind TEXT, payload TEXT)")
            db.commit()
            yield db


def record(db, kind, **data):
    with db:
        db.execute("INSERT INTO events(stamp,kind,payload) VALUES(?,?,?)",
                   (time.time(), kind, json.dumps(data, sort_keys=True)))


def last(db, kind):
    row = db.execute("SELECT id,payload FROM events WHERE kind=? ORDER BY id DESC LIMIT 1", (kind,)).fetchone()
    return (row[0], json.loads(row[1])) if row else (0, None)


def progress(label, done, total, started):
    elapsed = time.monotonic() - started
    eta = elapsed * (total - done) / done if done else None
    def duration(seconds):
        hours, rest = divmod(round(seconds), 3600)
        return f"{hours}:{rest//60:02}:{rest%60:02}"
    remaining = duration(eta) if eta is not None else "estimating"
    if sys.stdout.isatty():
        fill = 16 * done // total
        bar = "#" * fill + "-" * (16 - fill)
        print(f"\r\033[K{label} [{bar}] {done}/{total} {duration(elapsed)} ETA {remaining}",
              end="\n" if done == total else "", flush=True)
    elif done % 100 == 0 or done == total:
        print(f"{label} {done}/{total} · elapsed {duration(elapsed)} · remaining {remaining}", flush=True)


def completed_sources(db, ancestor, mount, inventory, aae_done=None):
    completed = set()
    while ancestor:
        earlier, done, pending, sigs = replay(db, ancestor)
        require(earlier["mount"] == mount and earlier["inventory"] == inventory
                and done == len(earlier["moves"]) and not pending, "Invalid earlier plan")
        require(all(sig[:3] == move["sig"][:3] for move, sig in zip(earlier["moves"], sigs)),
                "Completed file identity differs from the journaled plan")
        completed.update(m["source"] for m in earlier["moves"])
        if aae_done is not None and earlier.get("aae_evidence"):
            aae_done.update(m["source"] for m in earlier["moves"])
        ancestor = earlier.get("parent")
    return completed


def exclusion_counts(files, roots, eligible, *, sidecar_cases=None):
    """Explain the complement of the actual pilot filter without changing eligibility."""
    local = Counter()
    targets = Counter()
    videos = defaultdict(list)
    sidecars = defaultdict(set)
    for item in files:
        path = Path(item["path"])
        number = camera(scan.companion_stem(item))
        if number:
            local[scan.key(path.parent), number] += 1
            if item["ext"] in scan.VIDEOS:
                videos[number].append(item)
            if item["ext"] in scan.SIDECARS:
                sidecars[number].add(item["ext"])
        if item.get("destination"):
            targets[scan.key(item["destination"])] += 1

    primary, all_reasons, types = Counter(), Counter(), Counter()
    number_only = Counter()
    for item in files:
        if item["action"] != "rename":
            continue
        path = Path(item["path"])
        source = path.relative_to(roots[item["root"]])
        if not item["root"] and str(source) in eligible:
            continue
        number = camera(path.stem)
        ext = item["ext"]
        types[ext if ext in scan.PHOTOS | scan.VIDEOS | scan.SIDECARS else "other"] += 1
        reasons = []
        if item["root"]:
            reasons.append("outside_mobile")
        if item["reasons"] or item.get("preserved_suffix"):
            reasons.append("existing_hold")
        if item.get("verified") or item.get("retained"):
            reasons.append("duplicate_group")
        if any(item.get(k) for k in ("partner", "related", "association", "still_image_time")):
            reasons.append("linked_media")
        if ext not in {"jpg", "jpeg", "heic"}:
            reasons.append("other_format")
        elif not item["root"]:
            try:
                check_names(source, Path(item["destination"]).relative_to(roots[0]))
            except ValueError:
                reasons.append("name_or_folder_pattern")
        if targets[scan.key(item["destination"])] != 1:
            reasons.append("competing_destination")
        if not scan.capture_time(item, original_only=True):
            reasons.append("missing_original_time")
        elif scan.capture_month(item["tags"]) != scan.folder_month(source.parent.parts):
            reasons.append("uncertain_or_mismatched_month")
        if number and local[scan.key(path.parent), number] > 1:
            reasons.append("same_folder_camera_number")
        clips = videos.get(number, [])
        edits = sidecars.get(number, set())
        if not reasons and (clips or edits):
            if edits:
                kind = "video_and_sidecar" if clips else "sidecar_only"
                if sidecar_cases is not None:
                    sidecar_cases.append((kind, item, clips))
            else:
                month = scan.capture_month(item["tags"])
                months = {scan.capture_month(clip["tags"]) for clip in clips}
                if month in months:
                    kind = "video_same_month_possible"
                elif None in months:
                    kind = "video_unknown_month"
                else:
                    kind = "videos_all_different_months"
            number_only[kind] += 1
            primary["other_folder_camera_number_only"] += 1
        else:
            primary[reasons[0] if reasons else "unexplained"] += 1
        if clips:
            reasons.append("video_number")
        if edits:
            reasons.append("sidecar_number")
        all_reasons.update(reasons or ["unexplained"])
    return dict(primary=primary, overlapping_reasons=all_reasons, extensions=types,
                other_folder_camera_number_only=number_only)


def coordinated_summary(by_path, cases, leads, edits, references):
    """Model a clean photo name and an IMG_O####.aae sibling. Never prepare moves."""
    owners = {original: source for source, original in leads.items()}
    occupied = {scan.key(path) for path in by_path}
    reserved = {scan.key(i["destination"]) for i in by_path.values() if i.get("destination")}
    pairs = []
    targets = Counter()
    for group, photo, clips in cases:
        if photo["path"] not in owners:
            continue
        edit = by_path[owners[photo["path"]]]
        number = camera(Path(photo["path"]).stem)
        target = scan.key(Path(photo["destination"]).with_name(f"IMG_O{number}.aae"))
        targets[target] += 1
        pairs.append((group, photo, clips, edit, number, target))

    outcomes = Counter()
    groups = defaultdict(Counter)
    for group, photo, clips, edit, number, target in pairs:
        if (edit["root"] != 1 or edit["action"] != "review"
                or edit.get("reasons") != ["preserve edit sidecar"]
                or any(edit.get(k) for k in ("verified", "retained", "related", "partner",
                                             "association", "destination"))):
            reason = "sidecar_hold"
        elif any(path not in leads for path in edits[number]):
            reason = "unresolved_sidecar_for_number"
        elif scan.key(photo["path"]) in references or scan.key(photo["destination"]) in references:
            reason = "explicit_reference"
        elif scan.key(photo["destination"]) in occupied:
            reason = "photo_destination_occupied"
        elif target in occupied or target in reserved or targets[target] > 1:
            reason = "sidecar_destination_conflict"
        else:
            reason = different_month_result(photo, clips) or "video_month_unknown_or_same"
        outcomes[reason] += 1
        groups[group][reason] += 1
    return dict(assessed=len(pairs), eligible_before_live_checks=outcomes["eligible"],
                held={k: v for k, v in outcomes.items() if k != "eligible"}, by_group=groups)


def sidecar_breakdown(files, cases, details, supporting=None):
    """Report likely owners and competing evidence, without proposing any moves."""
    import photo_aae as aae

    by_path = {item["path"]: item for item in files}
    leads = aae.validated_leads(by_path, details)
    owners = set(leads.values())
    references = {scan.key(ref["path"]) for entry in details for ref in entry.get("candidates", [])}
    edits = defaultdict(list)
    for item in files:
        if item["ext"] in scan.SIDECARS:
            edits[camera(scan.companion_stem(item))].append(item["path"])
    totals = Counter()
    groups = defaultdict(Counter)
    for group, photo, clips in cases:
        path = photo["path"]
        related = edits[camera(Path(path).stem)]
        if path in owners:
            reason = "likely_original"
        elif scan.key(path) in references or scan.key(photo["destination"]) in references:
            reason = "explicit_reference"
        elif any(by_path[p]["ext"] != "aae" or not scan.aae_camera_hint(p) for p in related):
            reason = "unsupported_sidecar"
        elif any(p not in leads for p in related):
            reason = "unresolved_sidecar_for_number"
        elif different_month_result(photo, clips) != "eligible":
            reason = "video_still_requires_review" if clips else "photo_marker"
        else:
            reason = "timing_leads_point_elsewhere"
            if supporting is not None and related:
                supporting[path] = (set(related) | {leads[p] for p in related}
                                    | {clip["path"] for clip in clips})
        totals[reason] += 1
        groups[group][reason] += 1
    result = dict(rename_proposals=len(cases), timing_leads=len(leads),
                leads_outside_these_renames=len(owners - {p["path"] for _, p, _ in cases}),
                outcomes=totals, by_group=groups)
    if supporting is None:
        result["coordinated"] = coordinated_summary(by_path, cases, leads, edits, references)
    return result


def offline_summary(state, *, exclusions=False, different_months=False, sidecars=False):
    require(state.is_dir(), "No local scan state")
    scan.check_state(state)
    journal = state / "pilot.sqlite"
    require(not journal.is_symlink() and journal.is_file(), "Missing local journal")
    with os.fdopen(os.open(state / "scan.lock", os.O_RDONLY | os.O_NOFOLLOW), "r") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        with closing(sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True)) as db:
            plan, done, pending, _ = replay(db)
            require(pending is None, "Interrupted operation. Run status first")
            aae_done = {m["source"] for m in plan["moves"][:done]} if plan.get("aae_evidence") else set()
            completed = completed_sources(db, plan.get("parent"), plan["mount"], plan["inventory"], aae_done)
            completed.update(m["source"] for m in plan["moves"][:done])
        report = latest(state)
        require(report.parent.name == plan["inventory"], "Newer scan. Do not mix plan histories")
        data = scan.read_report(report)
        require(data.get("mount") == plan["mount"], "Inventory differs from journal")
        roots = tuple(map(Path, plan["mount"]["roots"]))
        eligible = {m["source"] for m in candidates(data, roots)}
        outcomes = Counter()
        extra = set()
        if different_months or completed - eligible:
            extra = {m["source"] for m in candidates(data, roots, different_months=True, outcomes=outcomes)}
            eligible.update(extra if different_months else extra & completed)
        # Replay approved AAE batches independently of later diagnostic reports.
        if aae_done:
            eligible.update(m["source"] for m in candidates(data, roots, aae_sources=aae_done))
        require(completed <= eligible, "Journal disagrees with saved candidates")
        total = sum(item["action"] == "rename" for item in data["files"])
        result = dict(offline=True, original_rename_proposals=total, previously_applied=len(completed),
                      eligible_before_live_checks=len(eligible - completed),
                      outside_standalone_filter=total - len(eligible))
        if different_months:
            result["different_months"] = dict(assessed=sum(outcomes.values()),
                previously_applied=len(extra & completed), remaining=len(extra - completed),
                held={reason: n for reason, n in outcomes.items() if reason != "eligible"})
        if exclusions or sidecars:
            cases = [] if sidecars else None
            details = exclusion_counts(data["files"], roots, eligible, sidecar_cases=cases)
            require(sum(details["primary"].values()) == result["outside_standalone_filter"],
                    "Exclusion counts disagree with inventory")
            if exclusions:
                result["exclusions"] = details
            if sidecars:
                import photo_aae as aae
                result["sidecars"] = sidecar_breakdown(data["files"], cases, aae.saved_details(report))
        return result


def verify_video_evidence(files, selected, roots, device):
    """Check the identity of each supporting video once, without streaming its contents."""
    numbers = {camera(Path(move["source"]).stem) for move in selected}
    clips = [item for item in files if item["ext"] in scan.VIDEOS
             and camera(scan.companion_stem(item)) in numbers]
    verify_support(clips, roots, device, "video")


def verify_support(items, roots, device, kind="AAE support"):
    started = time.monotonic()
    label = f"Checking {kind} metadata"
    progress(label, 0, len(items), started)
    for n, item in enumerate(items, 1):
        root = roots[item["root"]]
        path = Path(item["path"]).relative_to(root)
        require(".." not in path.parts, "Unexpected supporting path")
        with directory(root, path.parent.parts, device) as fd:
            info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            require(stat.S_ISREG(info.st_mode) and info.st_dev == device
                    and scan.signature(info) == tuple(item["sig"]),
                    f"Supporting file for a same-number {kind} changed since the scan. Stopping before renames")
        progress(label, n, len(items), started)


def prepare(db, state, roots, limit, single_writer=False, advance=False, different_months=False,
            aae_elsewhere=False):
    require(not aae_elsewhere or (advance and not different_months), "Choose one follow-up mode")
    require(not different_months or advance, "Different-month renames require a follow-up plan")
    mount = identity(roots)
    if not single_writer:
        require(last(db, "probe")[1] == mount, "Exclusive mode requires a successful probe on this mount")
    previous, _ = last(db, "plan")
    parent = None
    completed = set()
    reuse_completed = False
    if advance:
        require(previous, "Complete a pilot first")
    if previous:
        old, count, pending, _ = replay(db)
        require(pending is None, "Interrupted operation. Run status first")
        if advance:
            require(count == len(old["moves"]) or (not count and old.get("parent")),
                    "Finish the current plan before advancing")
            parent = previous if count else old["parent"]
            require(mount == old["mount"] and single_writer == (old.get("mode") == "single-writer"),
                    "Mount or rename mode changed")
        else:
            require(not count and not old.get("parent"), "Existing plan active. Use next or check status")
    report = latest(state)
    if advance:
        require(report.parent.name == old["inventory"], "New inventory. Do not mix plan histories")
        completed = completed_sources(db, parent, mount, old["inventory"])
        # A rollback still needs live signatures before reusing restored files.
        reuse_completed = single_writer and count == len(old["moves"])
        if reuse_completed:
            print(f"Using journal for {count} completed renames. Skipping previous file reads.", flush=True)
    data = scan.read_report(report)
    require(data.get("mount") == mount, "Run a fresh scan with these exact roots and the updated scanner")
    maximum = 1000 if advance else 10
    require((advance and limit is None) or (limit is not None and 1 <= limit <= maximum),
            f"Choose between one and {maximum} renames")
    print("Selecting independent renames from the local inventory.", flush=True)
    aae_sources = None
    if aae_elsewhere:
        import photo_aae as aae
        cases, supporting = [], {}
        exclusion_counts(data["files"], roots, completed, sidecar_cases=cases)
        sidecar_breakdown(data["files"], cases, aae.saved_details(report), supporting)
        aae_sources = {str(Path(path).relative_to(roots[0])) for path in supporting}
    eligible = [m for m in candidates(data, roots, different_months=different_months, aae_sources=aae_sources)
                if m["source"] not in completed]
    print(f"{len(completed)} previously applied · {len(eligible)} eligible before live checks")
    selected = eligible[:limit]
    require(selected, "No further independent renames in this inventory")
    if different_months:
        verify_video_evidence(data["files"], selected, roots, mount["share"][0])
    if aae_elsewhere:
        paths = set().union(*(supporting[str(roots[0] / m["source"])] for m in selected))
        evidence = [{k: item[k] for k in ("root", "path", "sig")}
                    for item in data["files"] if item["path"] in paths]
        require(paths and len(evidence) == len(paths), "Incomplete supporting inventory")
        verify_support(evidence, roots, mount["share"][0])
    restored = {}
    if previous and not reuse_completed and report.parent.name == old["inventory"]:
        require(old["mount"] == mount, "Previous pilot used a different mount")
        print("Checking the previous batch against the journal.", flush=True)
        _, checked, sigs = reconcile(db)
        require(checked == count, "Previous plan changed")
        if not checked:
            restored = {move["source"]: (move, sig) for move, sig in zip(old["moves"], sigs)}
    moves = []
    for field in ("source", "target"):
        require(len({scan.key(m[field]) for m in selected}) == len(selected),
                "Duplicate source or destination in selected plan")
    started = time.monotonic()
    progress("Checking", 0, len(selected), started)
    mode = "single-writer" if single_writer else "exclusive"
    with batch_access(dict(mount=mount, mode=mode)) as access:
        for move in selected:
            fd, index = access(move)
            move["folder"] = os.fstat(fd).st_ino
            if move["source"] in restored:
                # A rename can update ctime. Only accept the exact signature recorded
                # by the verified rollback, never the current timestamp on its own.
                prior, sig = restored[move["source"]]
                require(prior["target"] == move["target"] and prior["folder"] == move["folder"]
                        and sig[:3] == move["sig"][:3]
                        and move["sha256"] in (None, prior["sha256"]),
                        "Prior batch disagrees with inventory. Rescan before preparing")
                move.update(sig=sig, sha256=prior["sha256"])
            moved, _ = position(fd, move, mount["share"][0], initial=True, index=index)
            require(not moved, "Source already moved")
            moves.append(move)
            progress("Checking", len(moves), len(selected), started)
    require(moves, "No eligible files")
    plan = dict(mount=mount, inventory=report.parent.name, moves=moves, nonce=secrets.token_hex(12),
                mode=mode)
    if parent:
        plan["parent"] = parent
    if different_months:
        plan["different_months"] = True
    if aae_elsewhere:
        plan["aae_evidence"] = evidence
    if limit is None:
        plan["all_eligible"] = True
    record(db, "plan", plan=plan, digest=checksum(plan))
    print("Prepared only. No archive changes.")
    display(plan, range(len(moves)), False, state)


def replay(db, start=None):
    if start is None:
        start, row = last(db, "plan")
    else:
        entry = db.execute("SELECT payload FROM events WHERE kind='plan' AND id=?", (start,)).fetchone()
        require(entry, "Missing earlier plan")
        row = json.loads(entry[0])
    require(row and checksum(row["plan"]) == row["digest"], "Missing or damaged pilot plan")
    plan = row["plan"]
    require(plan.get("mode", "exclusive") in ("single-writer", "exclusive"), "Unknown rename mode")
    require(0 <= plan.get("parent", 0) < start, "Invalid plan history")
    maximum = 1000 if plan.get("parent") else 10
    require(plan["moves"] and (len(plan["moves"]) <= maximum or
            (plan.get("parent") and plan.get("all_eligible") is True)), "Invalid plan size")
    sigs = [move["sig"] for move in plan["moves"]]
    count, pending = 0, None
    for kind, raw in db.execute("SELECT kind,payload FROM events WHERE id>? ORDER BY id", (start,)):
        if kind == "plan":
            break
        event = json.loads(raw)
        if kind == "restored_plan":
            require(count == 0 and not pending and len(event["sigs"]) == len(sigs),
                    "Invalid previous plan checkpoint")
            sigs = event["sigs"]
            count = len(sigs)
        elif kind == "intent":
            i = event["index"]
            require(pending is None and 0 <= i < len(sigs) and i == count - int(event["reverse"]),
                    "Invalid move order")
            pending = event
        elif kind in ("verified", "reconciled"):
            require(pending and event["index"] == pending["index"], "Incomplete journal history")
            i = pending["index"]
            sigs[i] = event["sig"]
            count = i + int(event["moved"])
            pending = None
    return plan, count, pending, sigs


def verify_mount(plan):
    roots = tuple(map(Path, plan["mount"]["roots"]))
    require(identity(roots) == plan["mount"], "Share changed. Stop and investigate the mount")
    return roots


BATCH_SIZE = 100


@contextmanager
def batch_access(plan):
    """Pin each month folder once per single-writer batch, releasing it even on Ctrl+C."""
    device = plan["mount"]["share"][0]
    single = plan.get("mode") == "single-writer"
    root = verify_mount(plan)[0]
    folders = {}
    used = 0
    with ExitStack() as handles:
        def access(move):
            nonlocal used
            if used == (BATCH_SIZE if single else 1):
                handles.close()
                folders.clear()
                verify_mount(plan)
                used = 0
            used += 1
            source = Path(move["source"])
            check_names(source, Path(move["target"]))
            parent = source.parent
            if parent not in folders:
                # Retain only the final directory descriptor, not its ancestors.
                with directory(root, parent.parts, device) as opened:
                    fd = os.dup(opened)
                    handles.callback(os.close, fd)
                index = None
                if single:
                    index = defaultdict(list)
                    for name in os.listdir(fd):
                        number = camera(scan.key(Path(name).stem))
                        if number:
                            index[number].append(name)
                folders[parent] = fd, index
            fd, index = folders[parent]
            # A cached handle may still point to a directory moved out of the tree.
            info = (root / parent).lstat()
            require(stat.S_ISDIR(info.st_mode) and info.st_dev == device
                    and info.st_ino == os.fstat(fd).st_ino, "Folder path changed")
            return fd, index

        try:
            yield access
        finally:
            verify_mount(plan)


def reconcile(db, start=None):
    plan, count, pending, sigs = replay(db, start)
    require(start is None or not pending, "Earlier plan was interrupted")
    device = plan["mount"]["share"][0]
    resolution = None
    started = time.monotonic()
    progress("Verifying", 0, len(sigs), started)
    with batch_access(plan) as access:
        for i, move in enumerate(plan["moves"]):
            fd, index = access(move)
            moved, sig = position(fd, move, device, index=index)
            interrupted = pending and i == pending["index"]
            if not interrupted or moved == (i < count):
                require(moved == (i < count) and sig == sigs[i], "Unexpected change outside journal")
            if interrupted:
                resolution = dict(index=i, moved=moved, sig=sig)
            progress("Verifying", i+1, len(sigs), started)
    if resolution:
        record(db, "reconciled", **resolution)
        print("Interrupted intent reconciled. No archive writes during reconciliation.")
        plan, count, _, sigs = replay(db)
    return plan, count, sigs


def previous_plan(db):
    current, count, pending, _ = replay(db)
    require(current.get("parent") and not count and not pending,
            "Previous requires a fully reversed or unapplied follow-up plan")
    plan, done, sigs = reconcile(db, current["parent"])
    require(done == len(plan["moves"]), "Earlier plan is incomplete")
    # Atomically restore the active cursor while keeping the original history.
    with db:
        db.executemany("INSERT INTO events(stamp,kind,payload) VALUES(?,?,?)", [
            (time.time(), "plan", json.dumps(dict(plan=plan, digest=checksum(plan)))),
            (time.time(), "restored_plan", json.dumps(dict(sigs=sigs)))])
    print(f"Earlier plan selected, {done} applied. No archive changes.")


def display(plan, order, reverse, state):
    if plan.get("aae_evidence"):
        print("Photo renames only. AAE timing suggests other owners. Sidecars and likely owners stay in place.")
    if plan.get("different_months"):
        print("Photo renames only. Same-number videos have separate capture months in the saved scan.")
    if plan.get("mode") == "single-writer":
        print("Single-writer mode. A file created between the final check and rename could be overwritten.")
    else:
        print("Exclusive rename mode.")
    print("Mobile root", repr(plan["mount"]["roots"][0]))
    def line(i):
        move = plan["moves"][i]
        a, b = move["source"], move["target"]
        if reverse:
            a, b = b, a
        return f"  {a!r} -> {b!r}"
    if plan.get("all_eligible") and len(order) > 10:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=state,
                                         prefix="rename-review-", suffix=".txt", delete=False) as out:
            print("Rollback" if reverse else "Forward", len(order), "files", file=out)
            print("Mobile root", repr(plan["mount"]["roots"][0]), file=out)
            for i in order:
                print(line(i), file=out)
        print(f"Full private list of {len(order)} paths: {out.name}")
        print("Preview of first and last three:")
        for i in [*order[:3], *order[-3:]]:
            print(line(i))
    else:
        for i in order:
            print(line(i))


def approve(prompt):
    require(sys.stdin.isatty(), "Use an interactive terminal")
    return input(prompt)


def unstarted_plan(db, state):
    plan, count, pending, sigs = replay(db)
    require(plan.get("mode") == "single-writer" and plan.get("all_eligible"),
            "Per-file verification requires a prepared single-writer --all plan")
    require(not count and pending is None and last(db, "intent")[0] < last(db, "plan")[0],
            "Plan already started. Check status and use ordinary apply for recovery")
    require(latest(state).parent.name == plan["inventory"], "Newer inventory. Review it first")
    verify_mount(plan)
    return plan, count, sigs


def execute(db, state, reverse, ask=approve, *, per_file=False):
    require(not (per_file and reverse), "Rollback requires full reconciliation")
    def validate():
        return unstarted_plan(db, state) if per_file else reconcile(db)

    plan, count, sigs = validate()
    single_writer = plan.get("mode") == "single-writer"
    order = list(range(count-1, -1, -1) if reverse else range(count, len(sigs)))
    if not order:
        print("No pending operations in this direction.")
        return False
    if not reverse:
        event_id, intent = last(db, "intent")
        require(event_id <= last(db, "plan")[0] or not intent["reverse"],
                "Finish rollback and prepare a new pilot")
        require(latest(state).parent.name == plan["inventory"], "Newer inventory. Review it first")
        if not single_writer:
            require(last(db, "probe")[1] == plan["mount"], "Missing matching share probe")
    direction = "ROLLBACK" if reverse else "APPLY"
    if per_file:
        print("Journal shows 0 moves started in this plan. Each file will be checked before and after rename.")
        print("A later conflict stops the plan and leaves earlier verified renames in place.")
    print(direction, len(order), "photo renames. Review every path.")
    display(plan, order, reverse, state)
    safety = "WRITERS PAUSED" if reverse else "BACKUP AND RESTORE VERIFIED WRITERS PAUSED"
    if single_writer:
        safety += " SINGLE WRITER"
    if per_file:
        safety += " PER FILE"
    token = direction + " " + checksum([plan, order, sigs, direction, per_file])[:12] + " " + safety
    if ask(f"Type {token} to confirm, or press Enter to cancel: ") != token:
        print("Cancelled.")
        return False
    require(validate() == (plan, count, sigs), "Batch changed during approval")
    if not reverse and plan.get("aae_evidence"):
        verify_support(plan["aae_evidence"], verify_mount(plan), plan["mount"]["share"][0])
    record(db, "approval", token=token, order=order, per_file=per_file)
    device = plan["mount"]["share"][0]
    started = time.monotonic()
    with batch_access(plan) as access:
        for n, i in enumerate(order, 1):
            if (n - 1) % BATCH_SIZE == 0:
                print(f"{direction} batch {(n-1)//BATCH_SIZE+1}/{(len(order)+BATCH_SIZE-1)//BATCH_SIZE}",
                      end="\r" if sys.stdout.isatty() else "\n", flush=True)
            move = plan["moves"][i]
            fd, index = access(move)
            require(position(fd, move, device, index=index) == (reverse, sigs[i]), "Unexpected pre-move state")
            a, b = Path(move["source"]).name, Path(move["target"]).name
            if reverse:
                a, b = b, a
            record(db, "intent", index=i, reverse=reverse)
            require(scan.signature(os.stat(a, dir_fd=fd, follow_symlinks=False)) == tuple(sigs[i]),
                    "Source changed before rename")
            if single_writer:
                single_writer_rename(fd, a, b)
            else:
                exclusive(fd, a, b)
            if index is not None:
                # Update only after the rename returns. The old path must be absent
                # and the new file is opened and hashed below, never trusted from cache.
                index[camera(Path(a).stem)] = [b]
            moved, sig = position(fd, move, device, index=index)
            require(moved != reverse, "Rename did not reach expected path")
            record(db, "verified", index=i, moved=moved, sig=sig)
            progress("Verified", n, len(order), started)
            if n % BATCH_SIZE == 0 or n == len(order):
                record(db, "checkpoint", reverse=reverse, index=i, verified=n)
    return True


def run_probe(db, roots, ask=approve):
    mount = identity(roots)
    base = roots[0].parent.parent
    require(base.parent == Path("/Volumes"), "Expected both roots directly inside the photo tree on the share")
    folder = base / ("SynologyPilotTest-" + secrets.token_hex(8))
    print("Create a new folder and leave two disposable test files in", repr(str(folder)))
    if ask("Type PROBE to confirm, or press Enter to cancel: ") != "PROBE":
        print("Cancelled.")
        return
    require(identity(roots) == mount, "Mount changed")
    record(db, "probe", passed=False)
    require(rename_support(base) != "unsupported",
            "This mount reports no exclusive rename support. Exclusive mode blocked")
    print("Creating disposable directory", flush=True)
    folder.mkdir(mode=0o700)
    probe(folder, mount["share"][0])
    require(identity(roots) == mount, "Mount changed")
    record(db, "probe", **mount)
    print("Disposable probe passed. Test files left in place.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    diagnostic = sub.add_parser("diagnose", help="Read mount capabilities and disposable names only")
    diagnostic.add_argument("folder", type=Path)
    for mode in ("probe", "prepare"):
        p = sub.add_parser(mode)
        p.add_argument("--mobile", required=True, type=Path)
        p.add_argument("--other", required=True, type=Path)
        if mode == "prepare":
            p.add_argument("--limit", default=10, type=int, choices=range(1, 11))
            p.add_argument("--single-writer", action="store_true",
                           help="Use a non-atomic destination check and ordinary rename in both directions")
    follow = sub.add_parser("next", help="Verify the previous plan and prepare more independent renames")
    size = follow.add_mutually_exclusive_group()
    size.add_argument("--limit", default=100, type=int, help="Maximum files in this plan (1–1000)")
    size.add_argument("--all", action="store_true", help="Prepare all remaining eligible standalone renames")
    sub.add_parser("previous", help="Select the preceding plan after reversing the current one")
    summary = sub.add_parser("summary", help="Show remaining rename counts offline without checking the share")
    summary.add_argument("--exclusions", action="store_true", help="Explain skipped rename proposals by cause")
    summary.add_argument("--sidecars", action="store_true",
                         help="Cross-check blocked camera numbers with saved AAE timing leads offline")
    for command in (follow, summary):
        group = command.add_mutually_exclusive_group()
        if command is follow:
            group.add_argument("--aae-elsewhere", action="store_true",
                               help="Only photos whose same-number AAE timing leads all point elsewhere")
        group.add_argument("--different-months", action="store_true",
                             help="Check photos excluded only by same-number videos in different months")
    apply = sub.add_parser("apply")
    apply.add_argument("--per-file", action="store_true",
                       help="For an unstarted single-writer --all plan, verify each file at rename time")
    for mode in ("status", "rollback"):
        sub.add_parser(mode)
    args = parser.parse_args()
    require(sys.platform == "darwin", "Requires macOS")
    if args.command == "diagnose":
        print(json.dumps(diagnose_probe(args.folder), indent=2))
        return
    os.umask(0o077)
    state = Path.home() / "Library/Application Support/SynologyPhotoScan"
    if args.command == "summary":
        print(json.dumps(offline_summary(state, exclusions=args.exclusions, sidecars=args.sidecars,
                                         different_months=args.different_months), indent=2))
        return
    with locked(state) as db:
        if args.command in ("probe", "prepare"):
            roots = (args.mobile, args.other)
            if args.command == "probe":
                run_probe(db, roots)
            else:
                prepare(db, state, roots, args.limit, single_writer=args.single_writer)
        elif args.command == "next":
            plan = replay(db)[0]
            prepare(db, state, verify_mount(plan), None if args.all else args.limit,
                    single_writer=plan.get("mode") == "single-writer", advance=True,
                    different_months=args.different_months, aae_elsewhere=args.aae_elsewhere)
        elif args.command == "previous":
            previous_plan(db)
        elif args.command == "status":
            plan, count, _ = reconcile(db)
            print(f"Verified {count}/{len(plan['moves'])} at proposed names.")
            display(plan, range(len(plan["moves"])), False, state)
        else:
            execute(db, state, args.command == "rollback", per_file=getattr(args, "per_file", False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, sqlite3.Error, KeyError, TypeError,
            AttributeError, EOFError, KeyboardInterrupt, subprocess.SubprocessError) as exc:
        if len(sys.argv) > 1 and sys.argv[1] in ("probe", "diagnose"):
            sys.exit(f"Stopped: {exc}. No archive renames. Exclusive mode requires a successful probe.")
        sys.exit(f"Stopped: {exc}. Keep pilot.sqlite. If interrupted, check status before retrying.")
