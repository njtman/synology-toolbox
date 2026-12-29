"""Inspect saved AAE edit sidecars for possible references to inventoried media."""
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
import datetime as dt
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import sys
import tempfile
import zlib
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from xml.parsers.expat import ExpatError

import photo_scan as scan
from photo_dashboard import latest_snapshot

MAX_BYTES = 8 * 1024 * 1024
CHANGES = {"rename", "move", "quarantine", "reunite"}
PARSE_ERRORS = (ValueError, TypeError, OverflowError, RecursionError, IndexError,
                KeyError, AttributeError, ExpatError)
NAME_FIELDS = {"originalfilename", "sourcefilename", "assetfilename", "filename"}
ID_FIELDS = {"contentidentifier", "mediagroupuuid", "assetidentifier", "assetuuid",
             "originalassetidentifier", "originalassetuuid"}


def unpack(value):
    """Decode at most one bounded stream. Never extract archive entries."""
    if not isinstance(value, bytes) or len(value) < 2:
        return "unrecognized_or_plain", value
    if value.startswith(b"\x1f\x8b"):
        codec, window = "gzip", 31
    elif (value[0] & 15 == 8 and value[0] <= 0x78
          and int.from_bytes(value[:2], "big") % 31 == 0):
        codec, window = "zlib", 15
    else:
        for magic, label in [(b"PK\x03\x04", "zip"), (b"BZh", "bzip2"),
                             (b"\xfd7zXZ\x00", "xz"), (b"bvx", "lzfse")]:
            if value.startswith(magic):
                return label + "_signature", value
        return "unrecognized_or_plain", value
    stream = zlib.decompressobj(window)
    try:
        decoded = stream.decompress(value, MAX_BYTES + 1)
    except zlib.error:
        return codec + "_invalid", None
    if len(decoded) > MAX_BYTES:
        return codec + "_over_limit", None
    if not stream.eof or stream.unused_data:
        return codec + "_invalid", None
    return codec, decoded


def decode_payload(value):
    if value is None:
        return "absent", None
    if isinstance(value, (dict, list)):
        return "structured", value
    if isinstance(value, str):
        value = value.encode()
    if not isinstance(value, bytes) or not value:
        return "empty_or_unknown", None
    try:
        if value.lstrip().startswith((b"{", b"[")):
            return "json", json.loads(value)
        if value.startswith(b"bplist") or value.lstrip().startswith(b"<"):
            return "plist", plistlib.loads(value)
    except PARSE_ERRORS:
        return "malformed", None
    return "opaque", None


def filename_pattern(item):
    hint = scan.aae_camera_hint(item["path"])
    if hint:
        return hint[0]
    stem = scan.COPY.sub("", scan.companion_stem(item))
    if re.fullmatch(r"img_e?\d+", stem):
        return "camera_number"
    if re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", stem):
        return "uuid"
    if re.search(r"(?:19|20)\d\d[-_]?\d\d[-_]?\d\d", stem):
        return "date_like"
    return "other"


def references(objects):
    # Traverse ordinary plist/JSON containers only. Do not instantiate archived objects.
    pending = list(objects)
    seen = set()
    names = set()
    identifiers = set()
    while pending:
        obj = pending.pop()
        if not isinstance(obj, (list, dict)) or id(obj) in seen:
            continue
        seen.add(id(obj))
        if isinstance(obj, list):
            pending.extend(obj)
            continue
        for field, value in obj.items():
            if isinstance(value, (list, dict)):
                pending.append(value)
            elif isinstance(value, str) and value.strip():
                label = str(field).casefold()
                if label in NAME_FIELDS:
                    names.add(scan.key(Path(value).name))
                elif label in ID_FIELDS:
                    identifiers.add(scan.key(value.strip()))
    return names, identifiers


def media_index(items):
    by_name = defaultdict(set)
    by_id = defaultdict(set)
    for i, item in enumerate(items):
        if item["ext"] not in scan.PHOTOS | scan.VIDEOS:
            continue
        by_name[scan.key(Path(item["path"]).name)].add(i)
        for tag, value in item["tags"].items():
            if tag.split(":")[-1] in {"ContentIdentifier", "MediaGroupUUID"} and value:
                by_id[scan.key(str(value).strip())].add(i)
    return by_name, by_id


def edit_time(value):
    if isinstance(value, dt.datetime):
        # plistlib returns naive UTC dates on older Python versions.
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    if isinstance(value, str) and len(value.strip()) >= 19:
        try:
            return dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            pass
    return None


def chronology(edit, capture):
    if edit is None:
        return "unknown_edit"
    if capture is None:
        return "unknown_capture"

    def utc_bounds(stamp):
        local = stamp.replace(tzinfo=None) - dt.datetime(1970, 1, 1)
        offset = stamp.utcoffset()
        if offset is not None:
            return local - offset, local - offset
        margin = dt.timedelta(hours=14)
        return local - margin, local + margin

    earliest, latest = utc_bounds(capture)
    start, end = utc_bounds(edit)
    if earliest > end:
        return "after_edit"
    if latest <= start:
        return "by_edit"
    return "timezone_uncertain"


def gap_bucket(seconds):
    for limit, label in ((60, "up_to_1m"), (300, "1_to_5m"), (3600, "5m_to_1h"),
                         (14400, "1_to_under_4h"), (18000, "4_to_5h"), (86400, "5_to_24h")):
        if seconds < limit or (seconds == limit and limit != 14400):
            return label
    return "over_24h"


def clock_gaps(edit, capture):
    if edit is None or capture is None:
        return dict(basis="missing_edit" if edit is None else "missing_capture")
    raw = edit.replace(tzinfo=None) - capture.replace(tzinfo=None)
    gaps = dict(raw_seconds=raw.total_seconds())
    if edit.utcoffset() is None:
        return dict(gaps, basis="unknown_edit_zone")
    basis = "explicit_offsets"
    if capture.utcoffset() is None:
        # Test one local-clock hypothesis. Never select an offset to minimize the gap.
        try:
            zone = ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            return dict(gaps, basis="zone_unavailable")
        capture = capture.replace(tzinfo=zone)
        if capture.utcoffset() != capture.replace(fold=1).utcoffset():
            return dict(gaps, basis="dst_overlap_or_gap")
        basis = "assumed_eastern"
    delta = (raw - edit.utcoffset() + capture.utcoffset()).total_seconds()
    return dict(gaps, basis=basis, adjusted_seconds=delta)


def summarize_gaps(stats, numbered, rows):
    exact = [row for row in rows if row["same_copy"]]
    unique = len(exact) == 1
    group = ("unique_copy" if unique else "multiple_copies" if len(exact) > 1
             else "no_matching_copy" if numbered else "unnumbered")
    report = stats.setdefault(group, dict(sidecars=0, basis=Counter(), raw_absolute=Counter(),
                                          adjusted=Counter(), within_5m=Counter()))
    report["sidecars"] += 1
    for row in exact if unique else rows:
        report["basis"][row["basis"]] += 1
        if "raw_seconds" in row:
            report["raw_absolute"][gap_bucket(abs(row["raw_seconds"]))] += 1
        if "adjusted_seconds" in row:
            seconds = row["adjusted_seconds"]
            label = "before_capture" if seconds < 0 else gap_bucket(seconds)
            report["adjusted"][label] += 1

    # Count competing files even when the copy number singles out one candidate.
    close = [row for row in rows if "adjusted_seconds" in row
             and 0 <= row["adjusted_seconds"] <= 300]
    if not rows:
        outcome = "no_candidates"
    elif len(close) > 1:
        outcome = "multiple"
    elif close:
        outcome = "one_same_copy" if close[0]["same_copy"] else "one_other" if numbered else "one"
    else:
        outcome = "none"
    if any("adjusted_seconds" not in row for row in rows):
        outcome += "_incomplete"
    report["within_5m"][outcome] += 1


def compare_camera(item, edit, media, stats):
    hint = scan.aae_camera_hint(item["path"])
    if not hint:
        return []
    _, base, stem = hint
    rows = []
    for candidate in media.get(base, ()):
        capture = scan.capture_time(candidate)
        relation = chronology(edit, capture)
        same = stem != base and scan.companion_stem(candidate) == stem
        rows.append(dict(path=candidate["path"], action=candidate["action"],
                         relation=relation, same_copy=same, **clock_gaps(edit, capture)))
        stats["candidate_times"][relation] += 1
    summarize_gaps(stats.setdefault("gaps", {}), stem != base, rows)
    possible = [row for row in rows if row["relation"] != "after_edit"]
    if not rows:
        outcome = "no_candidates"
    elif edit is None:
        outcome = "unknown_edit"
    elif not possible:
        outcome = "all_after_edit"
    elif len(possible) > 1:
        outcome = "multiple_remaining"
    elif possible[0]["relation"] != "by_edit":
        outcome = "one_remaining_uncertain"
    else:
        outcome = "one_by_edit"
    stats["camera_outcomes"][outcome] += 1
    if stem != base:
        exact = [row for row in rows if row["same_copy"]]
        if len(exact) == 1:
            stats["unique_copy_times"][exact[0]["relation"]] += 1
        remaining = [row for row in possible if row["same_copy"]]
        if len(remaining) == 1 and remaining[0]["relation"] == "by_edit":
            key = "sole_remaining" if len(possible) == 1 else "other_numbers_possible"
            stats["one_copy_by_edit"][key] += 1
    return rows


def inspect_bytes(raw, index):
    try:
        fields = plistlib.loads(raw)
    except PARSE_ERRORS:
        return {"status": "invalid_plist"}, set(), None
    if not isinstance(fields, dict):
        return {"status": "unexpected_structure"}, set(), None
    encoding, data = unpack(fields.get("adjustmentData"))
    payload_type, payload = decode_payload(data)
    if data is None and encoding != "unrecognized_or_plain":
        payload_type = "undecoded"
    edit = edit_time(fields.get("adjustmentTimestamp"))
    names, identifiers = references([fields, payload])
    by_name, by_id = index
    # Treat even apparently unique matches as leads, especially for reused filenames.
    name_hits = {i for name in names for i in by_name.get(name, ())}
    id_hits = {i for identifier in identifiers for i in by_id.get(identifier, ())}
    hits = name_hits | id_hits
    if not names and not identifiers:
        evidence = "no_readable_reference"
    elif not hits:
        evidence = "reference_without_match"
    elif name_hits and id_hits and not name_hits.intersection(id_hits):
        evidence = "conflicting_references"
    elif len(hits) > 1:
        evidence = "multiple_candidates"
    elif id_hits:
        evidence = "one_identifier_candidate"
    else:
        evidence = "one_filename_candidate"
    return dict(status="parsed", container="binary" if raw.startswith(b"bplist") else "xml",
                encoding=encoding, edit_time_status=("usable" if edit else
                    "unsupported" if "adjustmentTimestamp" in fields else "absent"),
                payload=payload_type, evidence=evidence, has_filename=bool(names),
                has_identifier=bool(identifiers), has_edit_time="adjustmentTimestamp" in fields,
                has_format="adjustmentFormatIdentifier" in fields), hits, edit


def read_sidecar(root, item, device):
    path = Path(item["path"])
    relative = path.relative_to(root)
    if ".." in relative.parts or path.suffix.casefold() != ".aae":
        raise ValueError("Unexpected sidecar path")
    # Pin each directory, refusing links and nested mounts, including during a retry.
    with ExitStack() as stack:
        flags = os.O_RDONLY | os.O_NOFOLLOW
        parent = None
        for directory in (root, *relative.parts[:-1]):
            parent = os.open(directory, flags | os.O_DIRECTORY, dir_fd=parent)
            stack.callback(os.close, parent)
            if os.fstat(parent).st_dev != device:
                raise ValueError("Volume changed")
        fd = os.open(path.name, flags | os.O_NONBLOCK, dir_fd=parent)
        stream = stack.enter_context(os.fdopen(fd, "rb"))
        info = os.fstat(fd)
        expected = tuple(item["sig"])
        if (not stat.S_ISREG(info.st_mode) or info.st_dev != device
                or scan.signature(info) != expected):
            raise ValueError("Sidecar changed")
        if info.st_size > MAX_BYTES:
            return None
        raw = stream.read(MAX_BYTES + 1)
        current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if (len(raw) != info.st_size or scan.signature(os.fstat(fd)) != expected
                or scan.signature(current) != expected):
            raise ValueError("Sidecar changed during read")
        return raw


def sidecar_reads(items, roots, device, verify, progress):
    sidecars = [item for item in items if item["ext"] == "aae"]
    for item in sidecars:
        if item["root"] not in (0, 1):
            raise ValueError("Unexpected root")
        path = Path(item["path"])
        if not path.is_relative_to(roots[item["root"]]) or ".." in path.parts or path.suffix.lower() != ".aae":
            raise ValueError("The saved sidecar inventory does not match these roots")
    verify()
    for n, item in enumerate(sidecars, 1):
        if progress and (n == 1 or n % 25 == 0 or n == len(sidecars)):
            print(f"Checking AAE {n}/{len(sidecars)}", file=sys.stderr, flush=True)
        root = roots[item["root"]]
        try:
            raw = scan.retry(lambda: read_sidecar(root, item, device), verify)
        except (OSError, ValueError):
            verify()
            yield item, None, "unreadable_or_changed"
        else:
            if raw is None:
                yield item, None, "over_size_limit"
            else:
                yield item, raw, "read"
    verify()


def format_summary(items, roots, device, verify, *, progress=False):
    """Count outer plist format metadata without decoding adjustmentData."""
    status = Counter()
    identifiers = Counter()
    patterns = defaultdict(Counter)
    versions = defaultdict(Counter)
    pattern_versions = defaultdict(lambda: defaultdict(Counter))
    for item, raw, outcome in sidecar_reads(items, roots, device, verify, progress):
        if raw is None:
            status[outcome] += 1
            continue
        try:
            fields = plistlib.loads(raw)
        except PARSE_ERRORS:
            status["invalid_plist"] += 1
            continue
        if not isinstance(fields, dict):
            status["unexpected_structure"] += 1
            continue
        status["parsed"] += 1
        identifier = fields.get("adjustmentFormatIdentifier")
        if identifier is None or identifier == "":
            identifier = "missing"
        elif not isinstance(identifier, str) or not re.fullmatch(
                r"com[.]apple[.][A-Za-z0-9][A-Za-z0-9._-]{0,119}", identifier, re.I | re.ASCII):
            identifier = "other_or_unrecognized"
        version = fields.get("adjustmentFormatVersion")
        if version is None:
            version = "missing"
        elif not isinstance(version, (str, int, float)) or not re.fullmatch(
                r"[0-9]{1,8}(?:[.][0-9]{1,8}){0,3}", str(version)):
            version = "other"
        identifiers[identifier] += 1
        pattern = filename_pattern(item)
        patterns[pattern][identifier] += 1
        pattern_versions[pattern][identifier][str(version)] += 1
        versions[identifier][str(version)] += 1
    return dict(sidecars=sum(status.values()), status=status, formats=identifiers,
                by_filename_pattern=patterns, versions_by_format=versions,
                versions_by_filename_pattern=pattern_versions)


def diagnose(items, roots, device, verify, *, progress=False):
    index = media_index(items)
    sidecars = [item for item in items if item["ext"] == "aae"]
    counts = {field: Counter() for field in ("status", "container", "encoding", "payload",
                                             "evidence", "edit_time_status")}
    timing = {field: Counter() for field in ("camera_outcomes", "candidate_times",
                                             "unique_copy_times", "one_copy_by_edit")}
    media = defaultdict(list)
    for item in items:
        if item["ext"] in scan.PHOTOS | scan.VIDEOS:
            media[scan.COPY.sub("", scan.companion_stem(item))].append(item)
    fields = Counter()
    affected = set()
    details = []
    for item, raw, outcome in sidecar_reads(items, roots, device, verify, progress):
        hits = set()
        camera = []
        result = {"status": outcome}
        if raw is not None:
            result, hits, edit = inspect_bytes(raw, index)
            if result["status"] == "parsed":
                camera = compare_camera(item, edit, media, timing)
        for field, counter in counts.items():
            if field in result:
                counter[result[field]] += 1
        for field in ("has_filename", "has_identifier", "has_edit_time", "has_format"):
            if result.get(field):
                fields[field] += 1
        affected.update(i for i in hits if items[i]["action"] in CHANGES)
        candidates = [dict(path=items[i]["path"], action=items[i]["action"]) for i in sorted(hits)]
        details.append(dict(path=item["path"], candidates=candidates, camera_candidates=camera, **result))
    summary = dict(sidecars=len(sidecars), **counts, fields_present=fields, timing=timing,
                   filename_patterns=Counter(filename_pattern(i) for i in sidecars),
                   distinct_candidate_actions=Counter(items[i]["action"] for i in affected))
    return summary, details


def inventory_source(state):
    scan.check_state(state)
    reports = [p for p in state.glob("*/private.json")
               if not p.parent.is_symlink() and not p.is_symlink()]
    if not reports:
        raise ValueError("No saved inventory")
    return latest_snapshot(max(reports, key=lambda p: p.stat().st_mtime_ns))


def signed_bin(seconds):
    if abs(seconds) > 86400:
        return "below_-24h" if seconds < 0 else "above_24h"
    minutes = round(seconds / 900) * 15
    if abs(seconds - minutes * 60) > 60:
        return "off_grid"
    hours, mins = divmod(abs(minutes), 60)
    return f"{'-' if minutes < 0 else '+'}{hours:02}:{mins:02}"


def offset_summary(details):
    groups = {}
    for item in details:
        if item["status"] != "parsed" or not scan.aae_camera_hint(item["path"]):
            continue
        rows = item["camera_candidates"]
        exact = [row for row in rows if row["same_copy"]]
        unique = len(exact) == 1
        group = "unique_copy" if unique else "other_sidecars"
        counts = groups.setdefault(group, dict(sidecars=0, unavailable=0,
                                              raw=Counter(), adjusted_negative=Counter(),
                                              adjusted_nonnegative=Counter()))
        counts["sidecars"] += 1
        for row in exact if unique else rows:
            if "basis" not in row:
                raise ValueError("This diagnostic predates saved clock gaps")
            if "raw_seconds" in row:
                counts["raw"][signed_bin(row["raw_seconds"])] += 1
            if "adjusted_seconds" not in row:
                counts["unavailable"] += 1
                continue
            delta = row["adjusted_seconds"]
            field = "adjusted_negative" if delta < 0 else "adjusted_nonnegative"
            counts[field][signed_bin(delta)] += 1
    return dict(offline=True, sidecars=len(details), **groups)


def timing_match(row):
    """Test close clock alignment, never infer a capture zone or assign ownership."""
    basis = row["basis"]
    if basis == "explicit_offsets":
        return "match" if abs(row["adjusted_seconds"]) <= 60 else "outside"
    if basis != "assumed_eastern":
        return "unknown"
    # Assume the edit clock is UTC. Ignore the earlier Eastern correction.
    # Edit minus capture has the opposite sign to the local UTC offset.
    delta = row["raw_seconds"]
    quarter = round(delta / 900)
    if not -56 <= quarter <= 48 or abs(delta - quarter * 900) > 60:
        return "outside"
    return "fractional" if quarter % 4 else "match"


def evaluate_leads(details):
    claims = Counter()
    unresolved = Counter()
    leads = []
    groups = {}
    outcomes = Counter()
    holds = Counter()
    for item in details:
        for ref in item.get("candidates", []):
            unresolved[scan.key(ref["path"])] += 1
        hint = scan.aae_camera_hint(item["path"])
        if item["status"] != "parsed" or not hint:
            outcomes["unparsed_or_unsupported"] += 1
            continue
        rows = item["camera_candidates"]
        if any("basis" not in row for row in rows):
            raise ValueError("This diagnostic predates saved clock gaps")
        numbered = hint[1] != hint[2]
        copies = sum(row["same_copy"] for row in rows)
        group = ("unnumbered" if not numbered else "unique_copy" if copies == 1
                 else "multiple_copies" if copies else "no_matching_copy")
        counts = groups.setdefault(group, Counter())
        matches = []
        uncertain = set()
        for row in rows:
            result = timing_match(row)
            if result == "match":
                matches.append(row)
            elif result != "outside":
                uncertain.add(result)
                unresolved[scan.key(row["path"])] += 1
        # Ambiguous sidecars still compete with otherwise unique leads.
        claims.update({scan.key(row["path"]) for row in matches})
        if item["edit_time_status"] != "usable":
            outcome = "missing_edit"
        elif not matches:
            outcome = "none_incomplete" if uncertain else "none"
        elif len(matches) > 1:
            outcome = "multiple"
        else:
            outcome = "one"
            row = matches[0]
            reasons = set()
            if "unknown" in uncertain:
                reasons.add("incomplete_timing")
            if "fractional" in uncertain:
                reasons.add("fractional_hour_competitor")
            if numbered and not row["same_copy"]:
                reasons.add("copy_mismatch")
            if item["evidence"] != "no_readable_reference":
                refs = {scan.key(ref["path"]) for ref in item["candidates"]}
                if refs != {scan.key(row["path"])} or item["evidence"] == "conflicting_references":
                    reasons.add("reference_conflict_or_unresolved")
                if scan.key(row["path"]) in refs:
                    unresolved[scan.key(row["path"])] -= 1
            leads.append((item["path"], row["path"], reasons))
        counts[outcome] += 1
        outcomes[outcome] += 1

    clear = {}
    for sidecar, original, reasons in leads:
        path = scan.key(original)
        if claims[path] > 1:
            reasons.add("shared_timing_match")
        if unresolved[path]:
            reasons.add("other_sidecar_unresolved")
        if reasons:
            holds.update(reasons)
        else:
            clear[sidecar] = original
    summary = dict(offline=True, sidecars=len(details), outcomes=outcomes, by_group=groups,
                shared_targets=sum(n > 1 for n in claims.values()),
                one_match_holds=holds, held_one_match=len(leads) - len(clear),
                unopposed_timing_leads=len(clear))
    return summary, clear


def uniqueness_summary(details):
    return evaluate_leads(details)[0]


def saved_details(inventory):
    # Reclassification creates sibling snapshots. Only reuse evidence under this scan.
    reports = []
    parents = [inventory.parent]
    parents.extend(p for p in inventory.parent.glob("offline-*")
                   if not p.is_symlink() and p.is_dir())
    for folder in (p for parent in parents for p in parent.glob("aae-*")):
        if folder.is_symlink() or not folder.is_dir():
            continue
        report = folder / "aae-private.json"
        if not report.is_symlink() and report.is_file():
            reports.append(report)
    if not reports:
        raise ValueError("No AAE diagnostic for this inventory")
    latest = max(reports, key=lambda p: p.stat().st_mtime_ns)
    return json.loads(latest.read_text())


def validated_leads(by_path, details):
    """Check that all sidecars and camera candidates belong to this saved inventory."""
    sidecars = {path for path, item in by_path.items() if item["ext"] == "aae"}
    if (len(details) != len(sidecars) or {d["path"] for d in details} != sidecars
            or any(d["status"] != "parsed" for d in details)):
        raise ValueError("Expected a complete AAE diagnostic for this inventory")
    media = defaultdict(set)
    for path, item in by_path.items():
        if item["ext"] in scan.PHOTOS | scan.VIDEOS:
            media[scan.COPY.sub("", scan.companion_stem(item))].add(path)
    for entry in details:
        hint = scan.aae_camera_hint(entry["path"])
        if not hint:
            continue
        rows = entry["camera_candidates"]
        expected = media[hint[1]]
        if len(rows) != len(expected) or {r["path"] for r in rows} != expected:
            raise ValueError("AAE candidate paths differ from this inventory")
        for row in rows:
            same = hint[1] != hint[2] and scan.companion_stem(by_path[row["path"]]) == hint[2]
            if same != row["same_copy"]:
                raise ValueError("AAE copy evidence differs from this inventory")

    return evaluate_leads(details)[1]


def propose_associations(plan, details):
    by_path = {str(item["path"]): item for item in plan.items}
    leads = validated_leads(by_path, details)
    reserved = set(plan.occupied)
    reserved.update(scan.key(item["destination"]) for item in plan.items if item.get("destination"))
    proposals = defaultdict(list)
    blocked = Counter()
    for source, original in leads.items():
        sidecar, asset = by_path[source], by_path[original]
        if sidecar["reasons"] != ["preserve edit sidecar"]:
            blocked["sidecar_hold"] += 1
            continue
        if asset["action"] not in {"keep", "rename", "move", "reunite"}:
            blocked["original_" + asset["action"]] += 1
            sidecar["reasons"].append("AAE original on hold")
            sidecar["related"] = [asset["path"]]
            continue
        target = asset.get("destination", asset["path"]).with_suffix(sidecar["path"].suffix)
        proposals[scan.key(target)].append((sidecar, asset, target))
    for key, group in proposals.items():
        for sidecar, asset, target in group:
            if key in reserved or len(group) > 1:
                blocked["destination_conflict"] += 1
                sidecar["reasons"].append("AAE destination conflict")
                sidecar["related"] = [asset["path"]]
                continue
            members = [sidecar, asset]
            if asset.get("partner"):
                members.append(by_path[str(asset["partner"])])
            sidecar.update(action="associate", destination=target, reasons=[])
            for member in members:
                member["association"] = [i["path"] for i in members]
    return dict(unopposed=len(leads), proposed=len(leads) - sum(blocked.values()),
                blocked=blocked, unresolved=len(details) - len(leads))


def inspect_inventory(roots, state, *, formats=False):
    source = inventory_source(state)
    data = scan.read_report(source)
    items = data["files"]
    if len(items) != data["summary"]["files"]:
        raise ValueError("Inventory count mismatch")
    for item in items:
        if item["root"] not in (0, 1) or not Path(item["path"]).is_relative_to(roots[item["root"]]):
            raise ValueError("Use the two original scan roots")
    share = scan.check_share(roots)

    def verify():
        if scan.check_share(roots) != share:
            raise RuntimeError("Share changed during diagnostic")

    if formats:
        return format_summary(items, roots, share[0], verify, progress=True)
    summary, details = diagnose(items, roots, share[0], verify, progress=True)
    output = Path(tempfile.mkdtemp(prefix="aae-", dir=source.parent))
    scan.write_json(output / "aae-private.json", details)
    scan.write_json(output / "aae-summary.json", summary)
    print(f"Private diagnostic saved under {output}", file=sys.stderr)
    return summary


def demo():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        roots = base / "MobileBackup", base / "Other"
        for root in roots:
            root.mkdir()
        items = [dict(path=str(roots[0] / "example.heic"), ext="heic", action="rename",
                      tags={"Apple:ContentIdentifier": "example-id"}),
                 dict(path=str(roots[0] / "IMG_0001 (2).jpg"), ext="jpg", action="rename",
                      tags={"ExifIFD:DateTimeOriginal": "2020:01:01 12:00:00"}),
                 dict(path=str(roots[0] / "IMG_0001.jpg"), ext="jpg", action="keep",
                      tags={"ExifIFD:DateTimeOriginal": "2024:01:01 12:00:00"})]
        samples = [
            plistlib.dumps({"adjustmentData": zlib.compress(plistlib.dumps(
                               {"contentIdentifier": "example-id"}, fmt=plistlib.FMT_BINARY))}),
            plistlib.dumps({"originalFilename": "example.heic"}, fmt=plistlib.FMT_BINARY),
            plistlib.dumps({"adjustmentData": b"opaque", "adjustmentTimestamp": dt.datetime(2021, 1, 1)}),
            plistlib.dumps({"adjustmentData": b'{"sourceFilename":"missing.jpg"}'}),
            b"invalid fixture",
        ]
        for n, raw in enumerate(samples):
            path = roots[1] / ("IMG_0001 (2)O.AAE" if n == 2 else f"fixture-{n}.AAE")
            path.write_bytes(raw)
            items.append(dict(root=1, path=str(path), ext="aae", sig=scan.signature(path.stat())))
        summary, _ = diagnose(items, roots, base.stat().st_dev, lambda: None)
        return dict(synthetic=True, **summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--demo", action="store_true", help="Run only generated examples")
    modes.add_argument("--formats", action="store_true",
                         help="Read inventoried AAE files only and print aggregate format counts")
    modes.add_argument("--offsets", action="store_true", help="Analyze saved AAE clock gaps offline")
    modes.add_argument("--uniqueness", action="store_true", help="Check saved AAE timing leads offline")
    parser.add_argument("--mobile", type=Path, help="Original mounted mobile folder")
    parser.add_argument("--other", type=Path, help="Original mounted Other folder")
    args = parser.parse_args()
    if args.offsets or args.uniqueness:
        if args.demo or args.mobile or args.other:
            parser.error("Offline checks run alone without archive paths")
        details = saved_details(inventory_source(Path.home() / "Library/Application Support/SynologyPhotoScan"))
        summary = uniqueness_summary(details) if args.uniqueness else offset_summary(details)
    elif args.demo:
        if args.mobile or args.other:
            parser.error("--demo takes no archive paths")
        summary = demo()
    else:
        if not args.mobile or not args.other:
            parser.error("Choose --demo or provide both --mobile and --other")
        roots = tuple(Path(os.path.abspath(p.expanduser())) for p in (args.mobile, args.other))
        state = Path.home() / "Library/Application Support/SynologyPhotoScan"
        summary = inspect_inventory(roots, state, formats=args.formats)
    print(json.dumps(summary, indent=2))
    if not (args.demo or args.offsets or args.uniqueness) and summary["status"].get("parsed", 0) != summary["sidecars"]:
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        sys.exit(f"AAE diagnostic stopped: {exc}")
