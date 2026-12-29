"""Read selected video holds and their potential companions. Emit only counts."""
from collections import Counter
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys

import photo_video_holds as holds
from photo_video_holds import pilot, scan, dashboard

TAGS = ("Duration ImageWidth ImageHeight ExifImageWidth ExifImageHeight CompressorID VideoCodec "
        "ContentIdentifier MediaGroupUUID StillImageTime LivePhotoAuto LivePhotoVitalityScore "
        "LivePhotoVideoIndex Software CreatorTool Encoder Make Model").split()


def inspect(item, root, device):
    path = Path(item["path"])
    rel = path.relative_to(root)
    pilot.require(".." not in rel.parts and item["root"] == 1 and
                  path.suffix.lower()[1:] == item["ext"], "Unexpected path")
    with pilot.directory(root, rel.parent.parts, device) as folder:
        def check():
            info = os.stat(rel.name, dir_fd=folder, follow_symlinks=False)
            pilot.require(stat.S_ISREG(info.st_mode) and info.st_dev == device and
                          scan.signature(info)[:3] == tuple(item["sig"][:3]), "Changed file")
        check()
        args = ["exiftool", "-config", "", "-j", "-n", "-G1:4", "-api", "LargeFileSupport=1"]
        if item["ext"] in scan.VIDEOS:
            args.append("-ee")
        result = subprocess.run(args + ["-" + tag for tag in TAGS] + [str(path)],
                                capture_output=True, timeout=120, check=True)
        check()
    row, = json.loads(result.stdout)
    return {k: v for k, v in row.items() if k.split(":")[-1] in TAGS}


def values(tags, *keys):
    return [v for k, v in tags.items() if k.split(":")[-1] in keys and v not in (None, "")]


def duration(tags):
    durations = [float(v) for v in values(tags, "Duration") if isinstance(v, (int, float))
                 and math.isfinite(v) and v > 0]
    if not durations:
        return "unknown"
    seconds = max(durations)
    return "up_to_5s" if seconds <= 5 else "5_to_10s" if seconds <= 10 else "over_10s"


def dimensions(tags):
    w = values(tags, "ImageWidth", "ExifImageWidth")
    h = values(tags, "ImageHeight", "ExifImageHeight")
    return tuple(sorted((w[0], h[0]))) if w and h and all(isinstance(x, int) and x > 0
                                                          for x in (w[0], h[0])) else None


def software(tags):
    text = " ".join(map(str, values(tags, "Software", "CreatorTool", "Encoder"))).lower()
    if any(app in text for app in ("whatsapp", "telegram", "messenger", "signal messenger")):
        return "messaging_hint"
    return "other" if text else "absent"


def summarize(pairs, metadata):
    videos = {v["path"] for v, _ in pairs}
    photos = set(metadata) - videos
    result = dict(videos=len(videos), images=len(photos))
    for label, paths in (("video", videos), ("image", photos)):
        rows = [metadata[path] for path in paths]
        result[label + "_software"] = Counter(map(software, rows))
        result[label + "_dimensions"] = Counter("known" if dimensions(t) else "unknown" for t in rows)
        result[label + "_camera"] = sum(bool(values(t, "Make", "Model")) for t in rows)
        result[label + "_markers"] = {key: sum(bool(values(t, key)) for t in rows)
            for key in ("ContentIdentifier", "MediaGroupUUID", "StillImageTime", "LivePhotoAuto",
                        "LivePhotoVitalityScore", "LivePhotoVideoIndex")}
    codecs, sizes, outcomes, times = Counter(), Counter(), Counter(), Counter()
    for clip, images in pairs:
        v = metadata[clip["path"]]
        stills = [metadata[i["path"]] for i in images]
        ids = holds.identifiers({"tags": v})
        photo_ids = set().union(*(holds.identifiers({"tags": t}) for t in stills))
        codec = {str(c).lower() for c in values(v, "CompressorID", "VideoCodec")}
        codecs["HEVC" if codec & {"hvc1","hev1","hevc"} else "H264" if codec & {"avc1","h264"}
               else "other" if codec else "unknown"] += 1
        size = dimensions(v)
        other = [dimensions(t) for t in stills]
        sizes["same_dimensions" if size and size in other else "different_dimensions"
              if size and all(other) else "unknown"] += 1
        length = duration(v)
        times[length] += 1
        if ids & photo_ids:
            reason = "shared_identifier"
        elif ids or photo_ids or any(values(t, "StillImageTime", "LivePhotoAuto", "LivePhotoVitalityScore")
                                     for t in [v, *stills]):
            reason = "identifier_or_marker"
        else:
            reason = "no_strong_marker_" + length
        outcomes[reason] += 1
    return dict(result, codecs=codecs, dimension_comparison=sizes, duration=times, outcomes=outcomes)


def long_candidates(data, limit, *, medium=False):
    """Select only missing-clock source holds. Preserve all other vetoes."""
    pairs = []
    holds.diagnose(data, missing_pairs=pairs)
    root = Path(data["mount"]["roots"][1])
    device = data["mount"]["share"][0]
    def order(pair):
        clip, photos = pair
        src = Path(clip["path"])
        exact = any(scan.key(Path(i["path"]).stem) == scan.key(src.stem) for i in photos)
        return exact, clip["size"], clip["path"]

    edits = {pilot.camera(scan.companion_stem(i)) for i in data["files"]
             if i["ext"] in scan.SIDECARS}
    selected = []
    cache = {}
    for pos, (clip, photos) in enumerate(sorted(pairs, key=order), 1):
        print(f"Checking duration and companion evidence {pos}/{len(pairs)}", flush=True)
        src = Path(clip["path"])
        if pilot.camera(src.stem) in edits - {None}:
            continue
        if not photos or holds.missing_profile(clip, photos)["status"] not in (
                "exact_stem", "suffix_difference_only"):
            continue
        if any(Path(i["path"]).parent != src.parent or pilot.capture_clocks(i) for i in photos):
            continue
        tags = inspect(clip, root, device)
        lengths = values(tags, "Duration")
        if not lengths or not all(isinstance(v, (float, int)) and math.isfinite(v) and (5 < v <= 10 if medium else v > 10)
                                  for v in lengths):
            continue
        for image in photos:
            if image["path"] not in cache:
                cache[image["path"]] = inspect(image, root, device)
        if any(values(row, "ContentIdentifier", "MediaGroupUUID", "StillImageTime",
                      "LivePhotoAuto", "LivePhotoVitalityScore", "LivePhotoVideoIndex")
               for row in [tags, *(cache[i["path"]] for i in photos)]):
            continue
        evidence = {Path(i["path"]).name: list(i["sig"]) for i in photos}
        selected.append(dict(clip, source_images=evidence))
        if len(selected) == limit:
            break
    return selected


def run():
    state = Path.home() / "Library/Application Support/SynologyPhotoScan"
    scan.check_state(state)
    _, data = dashboard.dashboard_snapshot(state, pilot.latest(state))
    pairs = []
    holds.diagnose(data, missing_pairs=pairs)
    items = {i["path"]: i for v, images in pairs for i in [v, *images]}
    pilot.require(len(pairs) == 96 and len(items) == 189, "Inventory scope changed")
    roots = tuple(map(Path, data["mount"]["roots"]))
    pilot.require(pilot.identity(roots) == data["mount"], "Mount changed")
    metadata = {}
    for n, item in enumerate(items.values(), 1):
        if n == 1 or n % 20 == 0 or n == len(items):
            print(f"Checking {n}/{len(items)}", file=sys.stderr, flush=True)
        metadata[item["path"]] = inspect(item, roots[1], data["mount"]["share"][0])
    pilot.require(pilot.identity(roots) == data["mount"], "Mount changed")
    return summarize(pairs, metadata)


if __name__ == "__main__":
    try:
        print(json.dumps(run(), indent=2))
    except Exception as exc:
        sys.exit(f"Stopped ({type(exc).__name__}, errno {getattr(exc, 'errno', None)}). No changes.")
