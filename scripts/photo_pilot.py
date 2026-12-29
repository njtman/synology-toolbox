"""Owner-operated macOS pilot for photo renames, AAE pairs, video moves and Live Photos."""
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


def file_info(fd, name, device, *, tick=None):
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
            if tick:
                tick(len(chunk))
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


def video_clock_checks(photo, clips):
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


def different_month_result(photo, clips):
    month = scan.capture_month(photo["tags"])
    months = {scan.capture_month(clip["tags"]) for clip in clips}
    if not month or None in months or month in months:
        return None
    return video_clock_checks(photo, clips)


def separated_clock_result(photo, clips):
    """Only the unknown-month bucket, never a known same-month companion."""
    month = scan.capture_month(photo["tags"])
    months = {scan.capture_month(clip["tags"]) for clip in clips}
    if not month or None not in months or month in months:
        return None
    # assess_month stops at the first uncertainty. A boundary can mask a later
    # invalid date, including a syntactically valid but implausible future year.
    for clip in clips:
        for tag, value in clip["tags"].items():
            if scan.assess_month({tag: value})[1] == "invalid_date":
                return "unusable_clock"
    return video_clock_checks(photo, clips)


def candidates(data, roots, *, different_months=False, outcomes=None, aae_sources=None,
               separated_clocks=False):
    require(not separated_clocks or (not different_months and aae_sources is None),
            "Choose one video or sidecar mode")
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
        elif number in sidecars or bool(clips) != (different_months or separated_clocks):
            continue
        target = Path(item["destination"]).relative_to(roots[0])
        try:
            check_names(source, target)
        except ValueError:
            continue
        if (targets[scan.key(item["destination"])] != 1 or not scan.capture_time(item, original_only=True)
                or scan.capture_month(item["tags"]) != scan.folder_month(source.parent.parts)):
            continue
        if different_months or separated_clocks or aae_sources is not None:
            check = separated_clock_result if separated_clocks else different_month_result
            outcome = check(item, clips)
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


def photo_sources(plan, count):
    if plan.get("live_photos"):
        require(not count or plan["moves"][count-1]["member"] == "movie",
                "Partial Live Photo. Check status and finish apply or rollback")
        return set()
    if plan.get("video_moves"):
        return set()
    step = 2 if plan.get("paired") else 1
    require(count % step == 0, "Partially moved pair. Check status and finish apply or rollback")
    return {m["source"] for m in plan["moves"][:count:step]}


def record_locations(plan, done, locations):
    """Project the completed journal prefix into the original inventory."""
    mobile, other = map(Path, plan["mount"]["roots"])
    for i, move in enumerate(plan["moves"][:done]):
        from_other = (plan.get("video_moves") or (plan.get("paired") and i % 2)
                      or move.get("member") == "movie")
        root = other if from_other else mobile
        locations[str(root / move["source"])] = str(mobile / move["target"])


def completed_sources(db, ancestor, mount, inventory, aae_done=None, locations=None):
    completed = set()
    while ancestor:
        earlier, done, pending, sigs = replay(db, ancestor)
        require(earlier["mount"] == mount and earlier["inventory"] == inventory
                and done == len(earlier["moves"]) and not pending, "Invalid earlier plan")
        require(all(sig[:3] == move["sig"][:3] for move, sig in zip(earlier["moves"], sigs)),
                "Completed file identity differs from the journaled plan")
        photos = photo_sources(earlier, done)
        if locations is not None:
            record_locations(earlier, done, locations)
        completed.update(photos)
        if aae_done is not None and (earlier.get("aae_evidence") or earlier.get("paired")):
            aae_done.update(photos)
        ancestor = earlier.get("parent")
    return completed


def video_exclusions(files, cases):
    """Count photo proposals separately from distinct clips, without assigning a month."""
    unknown = {}
    causes, clock_results, multiplicity = Counter(), Counter(), Counter()
    for photo, clips in cases:
        reasons = set()
        count = 0
        for clip in clips:
            _, reason = scan.assess_month(clip["tags"])
            if reason:
                unknown[clip["path"]] = reason
                reasons.add(reason)
                count += 1
        causes[next(iter(reasons)) if len(reasons) == 1 else "mixed_causes"] += 1
        multiplicity["one" if count == 1 else "multiple"] += 1
        result = separated_clock_result(photo, clips)
        clock_results["all_clocks_separated" if result == "eligible" else result] += 1
    other = [item for item in files if item["root"] == 1 and item["ext"] in scan.VIDEOS]
    return dict(photo_proposals=len(cases), distinct_unknown_videos=len(unknown),
                causes_by_video=Counter(unknown.values()), causes_by_photo=causes,
                unknown_videos_per_photo=multiplicity, clock_checks_by_photo=clock_results,
                other_video_actions=Counter(item["action"] for item in other),
                linked_unknown_videos_in_other=Counter(item["action"] for item in other
                                                       if item["path"] in unknown))


def exclusion_counts(files, roots, eligible, *, sidecar_cases=None, video_cases=None):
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
                    if video_cases is not None:
                        video_cases.append((item, clips))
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


def coordinated_summary(by_path, cases, leads, edits, references, eligible_pairs=None):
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
        if reason == "eligible" and eligible_pairs is not None:
            eligible_pairs[photo["path"]] = (edit, clips)
        outcomes[reason] += 1
        groups[group][reason] += 1
    return dict(assessed=len(pairs), eligible_before_live_checks=outcomes["eligible"],
                held={k: v for k, v in outcomes.items() if k != "eligible"}, by_group=groups)


def sidecar_breakdown(files, cases, details, supporting=None, eligible_pairs=None):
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
        result["coordinated"] = coordinated_summary(by_path, cases, leads, edits, references, eligible_pairs)
    return result


def video_move_preview(files, roots, locations, choices=None, *, held_paths=None):
    """Estimate standalone moves using journaled paths and the saved inventory only."""
    mobile, other = roots
    occupied, companions, edits, source_stems = set(), set(), set(), set()
    reserved = Counter()
    for item in files:
        path = Path(locations.get(item["path"], item["path"]))
        occupied.add(scan.key(path))
        if item.get("destination"):
            reserved[scan.key(item["destination"])] += 1
        if item["ext"] in scan.PHOTOS | scan.SIDECARS:
            number = camera(scan.companion_stem(item))
            if item["ext"] in scan.SIDECARS and number:
                edits.add(number)
            if path.is_relative_to(other):
                source_stems.add((scan.key(path.parent), scan.COPY.sub("", scan.key(path.stem))))
            companions.add((scan.key(path.parent), number or scan.key(path.stem)))

    holds, formats, names = Counter(), Counter(), Counter()
    passed = size = largest = applied = 0
    for item in files:
        if item["root"] != 1 or item["ext"] not in scan.VIDEOS or item["action"] != "move":
            continue
        if item["path"] in locations:
            require(locations[item["path"]] == item["destination"], "Journal video target mismatch")
            applied += 1
            continue
        formats[item["ext"]] += 1
        src, dst = Path(item["path"]), Path(item.get("destination") or "")
        number = camera(src.stem)
        month = scan.capture_month(item["tags"])
        clean = scan.COPY.sub("", src.stem) + src.suffix
        if (not src.is_relative_to(other) or not dst.is_relative_to(mobile)
                or ".." in src.parts + dst.parts or src.suffix.lower()[1:] != item["ext"]
                or dst.name != (src.name if item.get("preserved_suffix") else clean)):
            reason = "unexpected_path"
        elif not month or month != scan.folder_month(dst.parent.relative_to(mobile).parts):
            reason = "uncertain_or_mismatched_month"
        elif item.get("verified") or item.get("retained"):
            reason = "duplicate_group"
        elif (item.get("reasons") or any(item.get(k) for k in
                ("partner", "related", "association", "still_image_time"))
                or any(k.split(":")[-1] in {"ContentIdentifier", "MediaGroupUUID", "StillImageTime"}
                       and v not in (None, "") for k, v in item["tags"].items())):
            reason = "linked_or_held"
        elif scan.key(dst) in occupied or reserved[scan.key(dst)] != 1:
            reason = "destination_conflict"
        elif (scan.key(dst.parent), number or scan.key(dst.stem)) in companions:
            reason = "possible_destination_companion"
        elif (scan.key(src.parent), scan.key(Path(clean).stem)) in source_stems:
            reason = "possible_source_companion"
        elif number in edits:
            reason = "sidecar_number"
        else:
            if choices is not None:
                choices.append(item)
            passed += 1
            size += item["size"]
            largest = max(largest, item["size"])
            names["preserve_suffix" if item.get("preserved_suffix") else
                  "unchanged" if src.name == dst.name else "remove_suffix"] += 1
            continue
        holds[reason] += 1
        if held_paths is not None:
            held_paths[item["path"]] = reason
    return dict(previously_applied=applied, assessed=sum(formats.values()), by_extension=formats, held=holds,
                passed_offline=passed, passed_names=names, passed_bytes=size, largest_passed_bytes=largest)


def live_photo_preview(files, roots, locations, choices=None):
    """Clean both names together or keep the still's existing stem."""
    mobile, other = roots
    matches, _ = scan.identify_pairs(files)
    stills = {group[1]["path"]: group[0] for kind, group in matches if kind == "split_between_roots"}
    occupied, reserved, neighbors = Counter(), Counter(), Counter()
    for item in files:
        path = Path(locations.get(item["path"], item["path"]))
        occupied[scan.key(path)] += 1
        if item.get("destination"):
            reserved[scan.key(item["destination"])] += 1
        if item["ext"] in scan.PHOTOS | scan.VIDEOS | scan.SIDECARS:
            stem = scan.companion_stem(dict(path=path, ext=item["ext"]))
            neighbors[scan.key(path.parent), stem] += 1

    holds, names, extensions = Counter(), Counter(), Counter()
    proposals = []
    claims, cleanup = Counter(), Counter()
    size = numbered = applied = 0
    for movie in files:
        if movie["action"] != "reunite":
            continue
        photo = stills.get(movie["path"])
        if (not photo or movie.get("partner") != photo["path"]
                or photo.get("partner") != movie["path"]):
            holds["identifier_or_partner_mismatch"] += 1
            continue
        still, clip = Path(photo["path"]), Path(movie["path"])
        target = still.with_suffix(clip.suffix)
        clean = still.with_name(scan.COPY.sub("", still.stem) + still.suffix)
        # Keep the result independent of batch size, even after one competing
        # pair has already been reunited under its numbered name.
        claims[scan.key(clean.parent), scan.key(clean.stem)] += 1
        months = {scan.capture_month(i["tags"]) for i in (photo, movie)} - {None}
        if (photo["root"] != 0 or movie["root"] != 1 or not still.is_relative_to(mobile)
                or not clip.is_relative_to(other) or ".." in still.parts + clip.parts
                or clip.suffix.lower() != ".mov" or still.suffix.lower()[1:] != photo["ext"]
                or str(target) != movie.get("destination")
                or scan.key(scan.COPY.sub("", still.stem)) != scan.key(scan.COPY.sub("", clip.stem))):
            holds["unexpected_path"] += 1
        elif photo["action"] != "keep" or any(i.get(k) for i in (photo, movie)
                for k in ("reasons", "verified", "retained", "related", "association")):
            holds["linked_or_held"] += 1
        elif (movie["path"] in locations and
              locations[movie["path"]] == str(Path(locations.get(photo["path"], still)).with_suffix(clip.suffix))):
            applied += 1
        elif photo["path"] in locations or movie["path"] in locations:
            holds["already_relocated"] += 1
        elif not months or months != {scan.folder_month(still.parent.relative_to(mobile).parts)}:
            holds["capture_month_mismatch"] += 1
        elif occupied[scan.key(target)] or reserved[scan.key(target)] != 1:
            holds["destination_conflict"] += 1
        elif any(neighbors[scan.key(p.parent), scan.key(p.stem)] != 1 for p in (still, clip)):
            holds["additional_same_stem_file"] += 1
        else:
            proposals.append((photo, movie, still, clip, clean))
    projected = {(scan.key(Path(i["destination"]).parent), scan.key(Path(i["destination"]).stem))
                 for i in files if i.get("destination")}
    for photo, movie, still, clip, clean in proposals:
        stem = scan.key(clean.parent), scan.key(clean.stem)
        if clean == still:
            cleanup["already_clean"] += 1
        elif (neighbors[stem] or claims[stem] > 1 or stem in projected
              or any(occupied[scan.key(path)] or reserved[scan.key(path)]
                     for path in (clean, clean.with_suffix(clip.suffix)))):
            cleanup["preserve_suffix"] += 1
            clean = still
            numbered += 1
        else:
            cleanup["remove_suffix"] += 1
        target = clean.with_suffix(clip.suffix)
        if choices is not None:
            choices.append((photo, movie, clean, target))
        names["unchanged" if clip.name == target.name else "match_still_name"] += 1
        extensions[photo["ext"]] += 1
        size += movie["size"]
    passed = sum(names.values())
    return dict(previously_applied=applied, assessed=passed + sum(holds.values()),
                passed_offline=passed, held=holds, cleanup=cleanup,
                passed_movie_names=names, numbered_stills_preserved=numbered,
                passed_still_formats=extensions, passed_movie_bytes=size)


def offline_summary(state, *, exclusions=False, different_months=False, sidecars=False,
                    separated_clocks=False, video_moves=False, live_photos=False):
    require(state.is_dir(), "No local scan state")
    scan.check_state(state)
    journal = state / "pilot.sqlite"
    require(not journal.is_symlink() and journal.is_file(), "Missing local journal")
    with os.fdopen(os.open(state / "scan.lock", os.O_RDONLY | os.O_NOFOLLOW), "r") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        with closing(sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True)) as db:
            plan, done, pending, _ = replay(db)
            require(pending is None, "Interrupted operation. Run status first")
            photos = photo_sources(plan, done)
            aae_done = photos.copy() if plan.get("aae_evidence") or plan.get("paired") else set()
            locations = {} if video_moves or live_photos else None
            completed = completed_sources(db, plan.get("parent"), plan["mount"], plan["inventory"],
                                          aae_done, locations)
            if locations is not None:
                record_locations(plan, done, locations)
            completed.update(photos)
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
        if separated_clocks or completed - eligible:
            clock_counts = Counter()
            clock_sources = {m["source"] for m in candidates(
                data, roots, separated_clocks=True, outcomes=clock_counts)}
            eligible.update(clock_sources if separated_clocks else clock_sources & completed)
        require(completed <= eligible, "Journal disagrees with saved candidates")
        total = sum(item["action"] == "rename" for item in data["files"])
        result = dict(offline=True, original_rename_proposals=total, previously_applied=len(completed),
                      eligible_before_live_checks=len(eligible - completed),
                      outside_standalone_filter=total - len(eligible))
        if video_moves:
            result["video_moves"] = video_move_preview(data["files"], roots, locations)
        if live_photos:
            result["live_photos"] = live_photo_preview(data["files"], roots, locations)
        if different_months:
            result["different_months"] = dict(assessed=sum(outcomes.values()),
                previously_applied=len(extra & completed), remaining=len(extra - completed),
                held={reason: n for reason, n in outcomes.items() if reason != "eligible"})
        if separated_clocks:
            result["separated_clocks"] = dict(assessed=sum(clock_counts.values()),
                previously_applied=len(clock_sources & completed), remaining=len(clock_sources - completed),
                held={reason: n for reason, n in clock_counts.items() if reason != "eligible"})
        if exclusions or sidecars:
            cases = [] if sidecars else None
            video_cases = [] if exclusions else None
            details = exclusion_counts(data["files"], roots, eligible, sidecar_cases=cases,
                                       video_cases=video_cases)
            require(sum(details["primary"].values()) == result["outside_standalone_filter"],
                    "Exclusion counts disagree with inventory")
            if exclusions:
                details["video_diagnostic"] = video_exclusions(data["files"], video_cases)
                result["exclusions"] = details
            if sidecars:
                import photo_aae as aae
                result["sidecars"] = sidecar_breakdown(data["files"], cases, aae.saved_details(report))
        return result


def verify_video_evidence(files, selected, roots, device):
    """Check the identity of each supporting video once, without streaming its contents."""
    numbers = {camera(Path(move["source"]).stem) for move in selected}
    clips = [{k: item[k] for k in ("root", "path", "sig")} for item in files if item["ext"] in scan.VIDEOS
             and camera(scan.companion_stem(item)) in numbers]
    require(clips, "Missing supporting videos")
    verify_support(clips, roots, device, "video")
    return clips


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


def live_bases(plan):
    base = 0
    while base < len(plan["moves"]):
        yield base
        base += 1 if plan["moves"][base].get("anchor") else 2


def live_members(plan, base):
    moves = plan["moves"]
    first = moves[base]
    if first.get("anchor"):
        still, movie = first["anchor"], first
    else:
        require(base+1 < len(moves), "Missing Live Photo movie")
        still, movie = first, moves[base+1]
    src, dst = Path(still["source"]), Path(still["target"])
    clip, target = Path(movie["source"]), Path(movie["target"])
    require(still["member"] == "still" and movie["member"] == "movie"
            and not src.is_absolute() and not clip.is_absolute()
            and ".." not in src.parts + clip.parts and scan.folder_month(src.parent.parts)
            and src.suffix.lower()[1:] in scan.PHOTOS and clip.suffix.lower() == ".mov"
            and scan.key(scan.COPY.sub("", src.stem)) == scan.key(scan.COPY.sub("", clip.stem))
            and dst == (src if first.get("anchor") else src.with_name(scan.COPY.sub("", src.stem) + src.suffix))
            and (src == dst) == bool(first.get("anchor")) and target == dst.with_suffix(clip.suffix),
            "Invalid Live Photo paths")
    return still, movie


def live_positions(plan, base, mobile, other, initial):
    still, movie = live_members(plan, base)
    src, dst = Path(still["source"]), Path(still["target"])
    clip, target = Path(movie["source"]), Path(movie["target"])
    device = plan["mount"]["share"][0]
    names = set(os.listdir(mobile))
    stems = {scan.key(src.stem), scan.key(dst.stem)}
    for name in names - {src.name, dst.name, target.name}:
        ext = Path(name).suffix.lower()[1:]
        if ext in scan.PHOTOS | scan.VIDEOS | scan.SIDECARS:
            require(scan.companion_stem(dict(path=name, ext=ext)) not in stems,
                    "Additional Live Photo companion in destination")
    renamed = dst.name in names
    if src != dst:
        require_absent(mobile, src.name if renamed else dst.name)
    moved = target.name in names
    require(not moved or renamed, "MOV moved before still rename")
    require_absent(other if moved else mobile, clip.name if moved else target.name)
    states = []
    for member, flag, fd, name in ((still, renamed, mobile, dst.name if renamed else src.name),
                                    (movie, moved, mobile if moved else other, target.name if moved else clip.name)):
        sig, digest = file_info(fd, name, device)
        require(sig[:3] == member["sig"][:3] and (not initial or sig == member["sig"]),
                "Live Photo identity, size or timestamp changed")
        if initial and not member.get("sha256"):
            member["sha256"] = digest
        require(digest == member["sha256"], "Live Photo bytes changed")
        if member is still and src == dst:
            require(sig == member["sig"], "Stationary still changed")
        states.append((flag, sig))
    return states


def live_identifier(tags):
    values = {str(v).strip().casefold() for k, v in tags.items()
              if k.split(":")[-1] == "ContentIdentifier" and v and str(v).strip()}
    require(len(values) == 1, "Missing or ambiguous Live Photo identifier")
    return values.pop()


def check_live_sources(plan):
    # List each source folder once. A second member with the same stem blocks the pair.
    device = plan["mount"]["share"][0]
    other = verify_mount(plan)[1]
    listings = {}
    for base in live_bases(plan):
        _, movie = live_members(plan, base)
        clip = Path(movie["source"])
        if clip.parent not in listings:
            with directory(other, clip.parent.parts, device) as fd:
                entries = defaultdict(set)
                for name in os.listdir(fd):
                    ext = Path(name).suffix.lower()[1:]
                    if ext in scan.PHOTOS | scan.VIDEOS | scan.SIDECARS:
                        entries[scan.companion_stem(dict(path=name, ext=ext))].add(name)
                listings[clip.parent] = entries
        require(not (listings[clip.parent][scan.key(clip.stem)] - {clip.name}),
                "Additional Live Photo companion in source")


def prepare_live(db, state, mount, parent, report, data, locations, limit, restored):
    mobile, other = map(Path, mount["roots"])
    require(data["summary"]["complete"] and not data["summary"].get("offline")
            and not data["summary"]["errors"] and len(data["files"]) == data["summary"]["files"],
            "Expected complete original inventory")
    choices = []
    live_photo_preview(data["files"], (mobile, other), locations, choices)
    require(choices, "No eligible Live Photos")
    choices.sort(key=lambda row: (str(row[2]) == row[0]["path"], row[1]["size"], row[1]["path"]))
    print(f"{len(choices)} eligible Live Photos before live checks", flush=True)
    selected = choices[:limit]
    moves = []
    plan = dict(live_photos=True, mount=mount, inventory=report.parent.name, parent=parent,
                mode="single-writer", moves=moves, nonce=secrets.token_hex(12), all_eligible=limit is None)
    started = time.monotonic()
    progress("Checking Live Photos", 0, len(selected), started)
    for n, (photo, movie, dst, target) in enumerate(selected, 1):
        src, clip = Path(photo["path"]), Path(movie["path"])
        if src != dst:
            with directory(mobile, src.parent.relative_to(mobile).parts, mount["share"][0]) as fd:
                if any(scan.key(Path(name).stem) == scan.key(dst.stem) for name in os.listdir(fd)):
                    dst, target = src, src.with_suffix(clip.suffix)
        still = dict(member="still", source=str(src.relative_to(mobile)), target=str(dst.relative_to(mobile)),
                     sig=photo["sig"], sha256=photo.get("sha256"))
        mov = dict(member="movie", source=str(clip.relative_to(other)), target=str(target.relative_to(mobile)),
                   sig=movie["sig"], sha256=movie.get("sha256"))
        base = len(moves)
        if src == dst:
            mov["anchor"] = still
        else:
            moves.append(still)
        moves.append(mov)
        with pair_access(plan, base, restored) as (m, o, states):
            require(states[0][0] == (src == dst) and not states[1][0], "Pair already moved")
            metadata = scan.metadata([photo, movie])
            expected = live_identifier(photo["tags"])
            for path, fd, (_, sig) in zip((src, clip), (m, o), states):
                require(live_identifier(metadata[str(path)]) == expected,
                        "Live Photo identifier differs from inventory")
                require(scan.signature(os.stat(path.name, dir_fd=fd, follow_symlinks=False)) == tuple(sig),
                        "Live Photo changed during metadata read")
        progress("Checking Live Photos", n, len(selected), started)
    for field in ("source", "target"):
        require(len({scan.key(m[field]) for m in moves}) == len(moves), "Duplicate Live Photo path")
    check_live_sources(plan)
    record(db, "plan", plan=plan, digest=checksum(plan))
    print(f"Prepared {len(selected)} Live Photos. No archive changes.")
    display(plan, range(len(moves)), False, state)


def pair_target(photo):
    target = Path(photo["target"])
    return target.with_name(f"IMG_O{camera(target.stem)}.aae")


def pair_positions(plan, base, mobile, other, initial=False):
    if plan.get("live_photos"):
        return live_positions(plan, base, mobile, other, initial)
    photo, edit = plan["moves"][base:base + 2]
    device = plan["mount"]["share"][0]
    source, target = Path(edit["source"]).name, Path(edit["target"]).name
    number = camera(Path(photo["source"]).stem)
    names = os.listdir(mobile)
    moved = target in names
    if moved:
        require_absent(other, source)
    else:
        require_absent(mobile, target)
    # Only the exact planned AAE may coexist with the photo in this folder.
    index = {number: [name for name in names if name != target and number in name
                      and camera(scan.key(Path(name).stem)) == number]}
    photo_state = position(mobile, photo, device, initial, index)
    require(not moved or photo_state[0], "Sidecar moved without photo")
    sig, digest = file_info(mobile if moved else other, target if moved else source, device)
    require(sig[:3] == edit["sig"][:3] and (not initial or sig == edit["sig"]),
            "AAE identity, size or timestamps changed")
    if initial and not edit.get("sha256"):
        edit["sha256"] = digest
    require(digest == edit["sha256"], "AAE bytes changed")
    return photo_state, (moved, sig)


@contextmanager
def pair_access(plan, base, restored=None):
    if plan.get("live_photos"):
        photo, edit = live_members(plan, base)
        source, side = Path(photo["source"]), Path(edit["source"])
    else:
        photo, edit = plan["moves"][base:base + 2]
        source, target = Path(photo["source"]), Path(photo["target"])
        check_names(source, target)
        side = Path(edit["source"])
        hint = scan.aae_camera_hint(side)
        require(not side.is_absolute() and ".." not in side.parts and hint
                and hint[1] == scan.key(target.stem) and hint[2] in (hint[1], scan.key(source.stem))
                and Path(edit["target"]) == pair_target(photo), "Invalid sidecar path or number")
    mobile, other = verify_mount(plan)
    device = plan["mount"]["share"][0]
    with directory(mobile, source.parent.parts, device) as m, directory(other, side.parent.parts, device) as o:
        require(os.fstat(m).st_ino != os.fstat(o).st_ino, "Expected separate folders")
        for move, fd in ((photo, m), (edit, o)):
            folder = os.fstat(fd).st_ino
            if restored is not None:
                move["folder"] = folder
                if move["source"] in restored:
                    prior, sig = restored[move["source"]]
                    require(prior["target"] == move["target"] and prior["folder"] == folder
                            and sig[:3] == move["sig"][:3] and move["sha256"] in (None, prior["sha256"]),
                            "Restored file differs from inventory")
                    move.update(sig=sig, sha256=prior["sha256"])
            require(folder == move["folder"], "Pair folder identity changed")
        states = pair_positions(plan, base, m, o, initial=restored is not None)
        yield m, o, states


def prepare_pairs(db, state, mount, parent, report, selected, supporting, restored, limit):
    mobile, other = map(Path, mount["roots"])
    moves, videos = [], {}
    for photo in selected:
        edit, clips = supporting[str(mobile / photo["source"])]
        moves.extend([photo, dict(source=str(Path(edit["path"]).relative_to(other)),
                                  target=str(pair_target(photo)), sig=edit["sig"], sha256=edit.get("sha256"))])
        for clip in clips:
            videos[clip["path"]] = {k: clip[k] for k in ("root", "path", "sig")}
    for key in ("source", "target"):
        require(len({scan.key(m[key]) for m in moves}) == len(moves), "Duplicate pair path")
    plan = dict(mount=mount, inventory=report.parent.name, parent=parent, mode="single-writer",
                paired=True, moves=moves, videos=list(videos.values()), nonce=secrets.token_hex(12),
                all_eligible=limit is None)
    if videos:
        verify_support(plan["videos"], (mobile, other), mount["share"][0], "video")
    started = time.monotonic()
    progress("Checking pairs", 0, len(selected), started)
    for i in range(len(selected)):
        with pair_access(plan, 2*i, restored) as (_, _, states):
            require(not any(moved for moved, _ in states), "Pair already moved")
        progress("Checking pairs", i+1, len(selected), started)
    verify_mount(plan)
    record(db, "plan", plan=plan, digest=checksum(plan))
    print(f"Prepared {len(selected)} pairs only. No archive changes.")
    display(plan, range(len(moves)), False, state)


def move_pair_member(db, plan, i, reverse, sigs):
    move = plan["moves"][i]
    live = plan.get("live_photos")
    member = int(move["member"] == "movie") if live else i % 2
    base = i if move.get("anchor") else i - member
    with pair_access(plan, base) as (m, o, states):
        for j, state in enumerate(states[1:] if move.get("anchor") else states, base):
            require(state == (j < i + int(reverse), sigs[j]), "Unexpected pair state")
        a, b = Path(move["source"]).name, Path(move["target"]).name
        src, dst = (o if member else m), m
        if reverse:
            a, b, src, dst = b, a, dst, src
        record(db, "intent", index=i, reverse=reverse)
        require(scan.signature(os.stat(a, dir_fd=src, follow_symlinks=False)) == tuple(sigs[i]),
                "Source changed before paired rename")
        require_absent(dst, b)
        os.rename(a, b, src_dir_fd=src, dst_dir_fd=dst)
        after = pair_positions(plan, base, m, o)
        moved, sig = after[member]
        companion = 1 - member
        require(moved != reverse and after[companion] == states[companion], "Unexpected pair after rename")
        record(db, "verified", index=i, moved=moved, sig=sig)
        sigs[i] = sig


def video_paths(move):
    src, dst = Path(move["source"]), Path(move["target"])
    clean = scan.COPY.sub("", src.stem) + src.suffix
    require(not src.is_absolute() and not dst.is_absolute() and ".." not in src.parts + dst.parts
            and src.suffix.lower()[1:] in scan.VIDEOS and dst.name in (src.name, clean)
            and move["month"] and scan.folder_month(dst.parent.parts) == move["month"],
            "Invalid video relocation")
    return src, dst


def check_companion_images(fd, src, expected):
    """Allow only the exact stills recorded for this folder."""
    stem = scan.COPY.sub("", scan.key(src.stem))
    number = camera(src.stem)
    found = set()
    for name in os.listdir(fd):
        ext = Path(name).suffix[1:].lower()
        if ext not in scan.PHOTOS | scan.SIDECARS:
            continue
        other = scan.companion_stem(dict(path=name, ext=ext))
        if scan.COPY.sub("", other) != stem and not (number and camera(other) == number):
            continue
        require(name in expected and ext in scan.PHOTOS, "Unexpected source companion")
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        require(stat.S_ISREG(info.st_mode) and list(scan.signature(info)) == expected[name],
                "Source image changed")
        found.add(name)
    require(found == set(expected), "Missing source image")


@contextmanager
def video_dirs(plan, move, initial=False, companions=None):
    src, dst = video_paths(move)
    mobile, other = verify_mount(plan)
    device = plan["mount"]["share"][0]
    with directory(other, src.parent.parts, device) as a, directory(mobile, dst.parent.parts, device) as b:
        folders = [os.fstat(fd).st_ino for fd in (a, b)]
        require(folders[0] != folders[1], "Video folders must be distinct")
        if initial:
            move["folders"] = folders
        require(move["folders"] == folders, "Video folder identity changed")
        if companions is not None:
            # Only media companions are cached. Check both actual video names live.
            for fd, folder, path in zip((a, b), folders, (src, dst)):
                if plan.get("clock_videos"):
                    check_companion_images(fd, path, move["source_images" if fd == a else "destination_images"])
                    continue
                if fd == a and (plan.get("long_videos") or plan.get("medium_videos")):
                    require(move.get("source_images"), "Missing source evidence")
                    check_companion_images(a, src, move["source_images"])
                    continue
                if folder not in companions:
                    stems = set()
                    for name in os.listdir(fd):
                        ext = Path(name).suffix[1:].lower()
                        if ext in scan.PHOTOS | scan.SIDECARS:
                            stems.add(scan.companion_stem(dict(path=name, ext=ext)))
                    companions[folder] = ({scan.COPY.sub("", stem) for stem in stems},
                                          {camera(stem) for stem in stems})
                stems, numbers = companions[folder]
                number = camera(path.stem)
                require(scan.COPY.sub("", scan.key(path.stem)) not in stems
                        and not ((fd == b or plan.get("relocated_sidecars")) and number and number in numbers),
                        "Possible live video companion")
        yield a, b


def video_state(plan, move, a, b, *, read=False, tick=None):
    src, dst = video_paths(move)
    try:
        info = os.stat(src.name, dir_fd=a, follow_symlinks=False)
    except FileNotFoundError:
        moved, fd, name = True, b, dst.name
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    else:
        moved, fd, name = False, a, src.name
        require_absent(b, dst.name)
    device = plan["mount"]["share"][0]
    sig = list(scan.signature(info))
    require(stat.S_ISREG(info.st_mode) and info.st_dev == device and info.st_nlink == 1
            and sig[:3] == move["sig"][:3], "Video identity, size or timestamp changed")
    if read:
        checked, digest = file_info(fd, name, device, tick=tick)
        require(checked == sig and move["sha256"] in (None, digest), "Video bytes changed")
        move["sha256"] = digest
    return moved, sig


def prepare_videos(db, state, mount, parent, report, data, locations, limit, restored, relocated_sidecars=False, long_videos=False,
            medium_videos=False, clock_videos=False):
    mobile, other = map(Path, mount["roots"])
    require(data["summary"]["complete"] and not data["summary"].get("offline")
            and not data["summary"]["errors"] and len(data["files"]) == data["summary"]["files"],
            "Expected complete original video inventory")
    choices = []
    if relocated_sidecars or long_videos or medium_videos or clock_videos:
        import photo_dashboard as dashboard
        import photo_video_holds as holds
        projected = dashboard.journal_projection(db, report.parent.name, data)
        current = dashboard.reconcile_purge(projected, state / "purge-147.jsonl")
        if clock_videos:
            holds.diagnose(current, clock_videos=choices)
        elif long_videos or medium_videos:
            import photo_video_metadata as metadata
            choices = metadata.long_candidates(current, limit, medium=medium_videos)
        else:
            holds.diagnose(current, separated_videos=choices)
    else:
        video_move_preview(data["files"], (mobile, other), locations, choices)
    choices.sort(key=lambda x: (Path(x["path"]).name != Path(x["destination"]).name,
                                x["size"], x["path"]))
    require(choices, "No more eligible videos")
    print(f"{len(choices)} eligible videos before live checks")
    moves = []
    plan = dict(video_moves=True, mount=mount, inventory=report.parent.name, parent=parent,
                mode="single-writer", moves=moves, nonce=secrets.token_hex(12), all_eligible=limit is None)
    if long_videos:
        plan["long_videos"] = True
    if medium_videos:
        plan["medium_videos"] = True
    if clock_videos:
        plan["clock_videos"] = True
    if relocated_sidecars:
        plan["relocated_sidecars"] = True
    selected = choices[:limit]
    started = time.monotonic()
    companions = {}
    progress("Checking video paths", 0, len(selected), started)
    for item in selected:
        src = str(Path(item["path"]).relative_to(other))
        dst = str(Path(item["destination"]).relative_to(mobile))
        move = dict(source=src, target=dst, month=scan.capture_month(item["tags"]),
                    sig=item["sig"], sha256=item.get("sha256"))
        if clock_videos:
            move["destination_images"] = item["destination_images"]
            require(item["source_images"] or item["destination_images"], "Missing clock evidence")
        if long_videos or medium_videos or clock_videos:
            move["source_images"] = item["source_images"]
        require(item["size"] == move["sig"][1] > 0, "Invalid inventoried video size")
        with video_dirs(plan, move, initial=True, companions=companions) as (a, b):
            if src in restored:
                prior, sig = restored[src]
                require(prior["target"] == dst and prior["folders"] == move["folders"]
                        and sig[:3] == move["sig"][:3] and move["sha256"] in (None, prior["sha256"]),
                        "Restored video differs from inventory")
                move.update(sig=sig, sha256=prior["sha256"])
            require(video_state(plan, move, a, b) == (False, move["sig"]), "Video changed since scan")
        moves.append(move)
        progress("Checking video paths", len(moves), len(selected), started)
    for field in ("source", "target"):
        require(len({scan.key(m[field]) for m in moves}) == len(moves), "Duplicate video path")
    verify_mount(plan)
    record(db, "plan", plan=plan, digest=checksum(plan))
    print("Prepared only. No archive changes.")
    display(plan, range(len(moves)), False, state)


def video_progress(moves, order, passes):
    total = passes * sum(moves[i]["sig"][1] for i in order)
    started = time.monotonic()
    done, last_update = 0, 0
    def tick(size, verified=False):
        nonlocal done, last_update
        done += size
        now = time.monotonic()
        if verified or now - last_update >= 2:
            elapsed = now - started
            eta = f"{elapsed*(total-done)/done:.0f}s" if done else "estimating"
            print(f"SHA-256 {done:,}/{total:,} bytes · elapsed {elapsed:.0f}s · ETA {eta}",
                  end="\r" if sys.stdout.isatty() and not verified else "\n", flush=True)
            last_update = now
    return tick


def execute_videos(db, plan, order, reverse, sigs):
    tick = video_progress(plan["moves"], order, 2)
    companions = {}
    for n, i in enumerate(order, 1):
        move = plan["moves"][i]
        print(f"Checking video {n}/{len(order)}", flush=True)
        if n % BATCH_SIZE == 1:
            companions.clear()
        with video_dirs(plan, move, companions=None if reverse else companions) as (a, b):
            require(video_state(plan, move, a, b, read=True, tick=tick) == (reverse, sigs[i]),
                    "Unexpected pre-move video state")
            src, dst = video_paths(move)
            if reverse:
                a, b, src, dst = b, a, dst, src
            # Reopen and validate both folders after potentially lengthy hashing.
            with video_dirs(plan, move) as (fresh_a, fresh_b):
                record(db, "intent", index=i, reverse=reverse, sha256=move["sha256"])
                require(scan.signature(os.stat(src.name, dir_fd=a, follow_symlinks=False)) == tuple(sigs[i]),
                        "Source changed before video move")
                require_absent(b, dst.name)
                os.rename(src.name, dst.name, src_dir_fd=a, dst_dir_fd=b)
                moved, sig = video_state(plan, move, fresh_a, fresh_b, read=True, tick=tick)
                require(moved != reverse, "Video did not reach expected path")
                record(db, "verified", index=i, moved=moved, sig=sig)
        tick(0, verified=True)
        print(f"Verified {n}/{len(order)} videos", flush=True)
    return True


def prepare(db, state, roots, limit, single_writer=False, advance=False, different_months=False,
            aae_elsewhere=False, paired=False, separated_clocks=False, video_moves=False, live_photos=False,
            relocated_sidecars=False, long_videos=False,
            medium_videos=False, clock_videos=False):
    modes = (video_moves, relocated_sidecars, long_videos, medium_videos, clock_videos)
    require(sum(modes) <= 1, "Choose one video mode")
    video_moves = any(modes)
    require(not live_photos or (advance and single_writer and not
            (video_moves or paired or separated_clocks or different_months or aae_elsewhere)),
            "Live Photos require a separate single-writer follow-up plan")
    require(not video_moves or (advance and single_writer and not
            (paired or separated_clocks or different_months or aae_elsewhere)),
            "Video moves require a separate single-writer follow-up plan")
    require(not separated_clocks or (advance and not (different_months or paired or aae_elsewhere)),
            "Separated clocks require a separate follow-up plan")
    require(not paired or (advance and single_writer and not different_months and not aae_elsewhere),
            "AAE pairs require a separate single-writer follow-up plan")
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
        locations = {} if video_moves or live_photos else None
        completed = completed_sources(db, parent, mount, old["inventory"], locations=locations)
        # A rollback still needs live signatures before reusing restored files.
        reuse_completed = single_writer and count == len(old["moves"])
        if reuse_completed:
            print(f"Using journal for {count} completed renames. Skipping previous file reads.", flush=True)
    data = scan.read_report(report)
    require(data.get("mount") == mount, "Run a fresh scan with these exact roots and the updated scanner")
    maximum = 1000 if advance else 10
    require((advance and limit is None) or (limit is not None and 1 <= limit <= maximum),
            f"Choose between one and {maximum} renames")
    print("Selecting candidates from the local inventory.", flush=True)
    if live_photos:
        restored = {}
        if old.get("live_photos") and not count:
            restored = {m["source"]: (m, sig) for m, sig in zip(old["moves"], replay(db)[3])}
        return prepare_live(db, state, mount, parent, report, data, locations, limit, restored)
    if video_moves:
        restored = {}
        if old.get("video_moves") and not count:
            restored = {m["source"]: (m, sig) for m, sig in zip(old["moves"], replay(db)[3])}
        return prepare_videos(db, state, mount, parent, report, data, locations, limit, restored, relocated_sidecars, long_videos,
                              medium_videos, clock_videos)
    aae_sources = None
    if aae_elsewhere or paired:
        import photo_aae as aae
        cases, supporting = [], {}
        exclusion_counts(data["files"], roots, completed, sidecar_cases=cases)
        sidecar_breakdown(data["files"], cases, aae.saved_details(report),
                          None if paired else supporting, supporting if paired else None)
        aae_sources = {str(Path(path).relative_to(roots[0])) for path in supporting}
    eligible = [m for m in candidates(data, roots, different_months=different_months,
                                      aae_sources=aae_sources, separated_clocks=separated_clocks)
                if m["source"] not in completed]
    print(f"{len(completed)} previously applied · {len(eligible)} eligible before live checks")
    if paired:
        # Prefer a simple first pilot with no same-number video.
        eligible.sort(key=lambda m: bool(supporting[str(roots[0] / m["source"])][1]))
    selected = eligible[:limit]
    require(selected, "No further eligible renames in this mode")
    if different_months or separated_clocks:
        videos = verify_video_evidence(data["files"], selected, roots, mount["share"][0])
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
    if paired:
        return prepare_pairs(db, state, mount, parent, report, selected, supporting, restored, limit)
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
    if separated_clocks:
        plan.update(separated_clocks=True, videos=videos)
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
    if plan.get("live_photos"):
        require(plan.get("parent") and plan.get("mode") == "single-writer"
                and not plan.get("paired") and not plan.get("video_moves"), "Invalid Live Photo plan")
        maximum *= 2
        for base in live_bases(plan):
            live_members(plan, base)
    if plan.get("video_moves"):
        require(plan.get("parent") and plan.get("mode") == "single-writer" and not plan.get("paired"),
                "Invalid video plan")
        for move in plan["moves"]:
            video_paths(move)
    if plan.get("paired"):
        require(plan.get("parent") and plan.get("mode") == "single-writer"
                and len(plan["moves"]) % 2 == 0, "Invalid pair plan")
        maximum *= 2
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
            if plan.get("video_moves"):
                digest = event["sha256"]
                require(re.fullmatch("[a-f0-9]{64}", digest)
                        and plan["moves"][i]["sha256"] in (None, digest), "Invalid video hash history")
                plan["moves"][i]["sha256"] = digest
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


def observed_positions(plan):
    if plan.get("live_photos"):
        for base in live_bases(plan):
            with pair_access(plan, base) as (_, _, states):
                yield from states[1:] if plan["moves"][base].get("anchor") else states
        return
    if plan.get("video_moves"):
        hashed = [i for i, m in enumerate(plan["moves"]) if m.get("sha256")]
        tick = video_progress(plan["moves"], hashed, 1)
        for move in plan["moves"]:
            with video_dirs(plan, move) as (a, b):
                yield video_state(plan, move, a, b, read=bool(move["sha256"]), tick=tick)
        return
    device = plan["mount"]["share"][0]
    if plan.get("paired"):
        for i in range(0, len(plan["moves"]), 2):
            with pair_access(plan, i) as (_, _, states):
                yield from states
        return
    with batch_access(plan) as access:
        for move in plan["moves"]:
            fd, index = access(move)
            yield position(fd, move, device, index=index)


def reconcile(db, start=None):
    plan, count, pending, sigs = replay(db, start)
    require(start is None or not pending, "Earlier plan was interrupted")
    device = plan["mount"]["share"][0]
    resolution = None
    started = time.monotonic()
    progress("Verifying", 0, len(sigs), started)
    with closing(observed_positions(plan)) as observations:
        for i, (moved, sig) in enumerate(observations):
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
    if plan.get("live_photos"):
        print("Live Photos. SHA-256 verification covers both the still and MOV.")
        print("A still with no listed rename stays in place. A pair can be interrupted between operations.")
    if plan.get("video_moves"):
        size = sum(plan["moves"][i]["sig"][1] for i in order)
        if plan.get("medium_videos"):
            print("Over 5 through 10 seconds. Undated images stay in Other. Ownership remains uncertain.")
        if plan.get("clock_videos"):
            print("Camera numbers overlap but recorded clocks differ by over 28 hours and 5 seconds. Stills stay in place.")
        if plan.get("long_videos"):
            print("Over 10 seconds. Potential companion images stay in Other. Ownership remains uncertain.")
        if plan.get("relocated_sidecars"):
            print("Relocated AAE sidecars · matching photos have separated capture times.")
        print(f"Standalone video moves · {len(order)} videos · {size:,} bytes. SHA-256 before and after each move.")
    if plan.get("paired"):
        print("Paired changes. Timing suggests ownership but cannot establish it. Both files will be checked.")
    if plan.get("aae_evidence"):
        print("Photo renames only. AAE timing suggests other owners. Sidecars and likely owners stay in place.")
    if plan.get("different_months"):
        print("Photo renames only. Same-number videos have separate capture months in the saved scan.")
    if plan.get("separated_clocks"):
        print("Photo renames only. Video months remain uncertain. Recorded clocks differ by over 28h 5s.")
    if plan.get("mode") == "single-writer":
        print("Single-writer mode. A file created between the final check and rename could be overwritten.")
    else:
        print("Exclusive rename mode.")
    print("Mobile root", repr(plan["mount"]["roots"][0]))
    def line(i):
        move = plan["moves"][i]
        a, b = move["source"], move["target"]
        if plan.get("live_photos"):
            mobile, other = plan["mount"]["roots"]
            root = other if move["member"] == "movie" else mobile
            a, b = str(Path(root) / a), str(Path(mobile) / b)
        elif plan.get("video_moves"):
            mobile, other = plan["mount"]["roots"]
            a, b = str(Path(other) / a), str(Path(mobile) / b)
        elif plan.get("paired"):
            mobile, other = plan["mount"]["roots"]
            a, b = str(Path(other if i % 2 else mobile) / a), str(Path(mobile) / b)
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
        if per_file:
            return unstarted_plan(db, state)
        plan, count, pending, sigs = replay(db)
        if plan.get("video_moves"):
            require(not pending, "Interrupted video move. Run status before continuing")
            verify_mount(plan)
            return plan, count, sigs
        return reconcile(db)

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
    print(direction, len(order), "file operations. Review every path.")
    if plan.get("video_moves"):
        safety_label = " VIDEO MOVES"
        if not per_file:
            print("Files are checked individually. A later failure leaves earlier verified moves in place.")
    elif plan.get("live_photos"):
        safety_label = " LIVE PHOTOS"
    elif plan.get("paired"):
        safety_label = " AAE PAIRS"
        if count % 2:
            print("One pair is partially moved. This operation will finish or reverse it.")
    else:
        safety_label = ""
    display(plan, order, reverse, state)
    safety = "WRITERS PAUSED" if reverse else "BACKUP AND RESTORE VERIFIED WRITERS PAUSED"
    if single_writer:
        safety += " SINGLE WRITER"
    if per_file:
        safety += " PER FILE"
    safety += safety_label
    token = direction + " " + checksum([plan, order, sigs, direction, per_file])[:12] + " " + safety
    if ask(f"Type {token} to confirm, or press Enter to cancel: ") != token:
        print("Cancelled.")
        return False
    require(validate() == (plan, count, sigs), "Batch changed during approval")
    if not reverse and plan.get("live_photos"):
        check_live_sources(plan)
    if not reverse and plan.get("aae_evidence"):
        verify_support(plan["aae_evidence"], verify_mount(plan), plan["mount"]["share"][0])
    if not reverse and plan.get("separated_clocks"):
        require(plan.get("videos"), "Missing supporting videos")
    if not reverse and (plan.get("paired") or plan.get("separated_clocks")) and plan["videos"]:
        verify_support(plan["videos"], verify_mount(plan), plan["mount"]["share"][0], "video")
    record(db, "approval", token=token, order=order, per_file=per_file)
    if plan.get("video_moves"):
        return execute_videos(db, plan, order, reverse, sigs)
    device = plan["mount"]["share"][0]
    started = time.monotonic()
    if plan.get("paired") or plan.get("live_photos"):
        for n, i in enumerate(order, 1):
            move_pair_member(db, plan, i, reverse, sigs)
            progress("Verified", n, len(order), started)
        return True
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
    follow = sub.add_parser("next", help="Prepare a follow-up plan from the current inventory")
    size = follow.add_mutually_exclusive_group()
    size.add_argument("--limit", type=int, help="Maximum items (1–1000, default 1 for pairs or videos, otherwise 100)")
    size.add_argument("--all", action="store_true", help="Prepare all eligible items in the selected mode")
    sub.add_parser("previous", help="Select the preceding plan after reversing the current one")
    summary = sub.add_parser("summary", help="Show remaining rename counts offline without checking the share")
    summary.add_argument("--exclusions", action="store_true", help="Explain skipped rename proposals by cause")
    summary.add_argument("--sidecars", action="store_true",
                         help="Cross-check blocked camera numbers with saved AAE timing leads offline")
    summary.add_argument("--video-moves", action="store_true",
                         help="Preview standalone video relocations against journaled paths offline")
    summary.add_argument("--live-photos", action="store_true",
                         help="Check proposed Live Photo reunifications against journaled paths offline")
    for command in (follow, summary):
        group = command.add_mutually_exclusive_group()
        if command is follow:
            group.add_argument("--live-photos", action="store_true",
                               help="Reunite Live Photos and clean both names when free (limit counts pairs)")
            group.add_argument("--medium-videos", action="store_true",
                               help="Videos over 5 through 10 seconds with undated source images")
            group.add_argument("--clock-videos", action="store_true",
                               help="Videos with separated companion clocks and distinct destination stems")
            group.add_argument("--long-videos", action="store_true",
                               help="Videos over 10 seconds held by undated source images, with fresh metadata checks")
            group.add_argument("--relocated-sidecars", action="store_true",
                               help="Only videos held by relocated AAE files with separated photo clocks")
            group.add_argument("--video-moves", action="store_true",
                               help="Move standalone videos from Other into existing capture-month folders")
            group.add_argument("--aae-pairs", action="store_true",
                               help="Rename photos and move likely AAE sidecars from Other (limit counts pairs)")
            group.add_argument("--aae-elsewhere", action="store_true",
                               help="Only photos whose same-number AAE timing leads all point elsewhere")
        group.add_argument("--separated-clocks", action="store_true",
                           help="Only photos with unknown-month videos and all clocks over 28h 5s apart")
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
                                         different_months=args.different_months,
                                         separated_clocks=args.separated_clocks, video_moves=args.video_moves,
                                         live_photos=args.live_photos), indent=2))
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
            limit = args.limit if args.limit is not None else (1 if args.aae_pairs or args.video_moves or args.relocated_sidecars or args.long_videos or args.medium_videos or args.clock_videos or args.live_photos else 100)
            prepare(db, state, verify_mount(plan), None if args.all else limit,
                    single_writer=plan.get("mode") == "single-writer", advance=True,
                    different_months=args.different_months, aae_elsewhere=args.aae_elsewhere,
                    paired=args.aae_pairs, separated_clocks=args.separated_clocks,
                    video_moves=args.video_moves, live_photos=args.live_photos,
                    relocated_sidecars=args.relocated_sidecars, long_videos=args.long_videos,
                    medium_videos=args.medium_videos, clock_videos=args.clock_videos)
        elif args.command == "previous":
            previous_plan(db)
        elif args.command == "status":
            plan, count, _ = reconcile(db)
            if plan.get("video_moves"):
                hashed = sum(bool(m.get("sha256")) for m in plan["moves"])
                print(f"SHA-256 checked for {hashed} videos. Remaining unstarted files checked by metadata.")
            if plan.get("live_photos"):
                complete = sum(m["member"] == "movie" for m in plan["moves"][:count])
                partial = int(bool(count) and plan["moves"][count-1]["member"] == "still")
                print(f"Live Photos complete {complete}, partial {partial}")
            if plan.get("paired"):
                print(f"{count // 2} complete pairs, {count % 2} partial pairs.")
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
