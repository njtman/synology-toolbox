"""Metadata and filename rules for one-folder cleanup."""
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess
import unicodedata

PHOTOS = set("jpg jpeg heic heif png webp gif tiff tif dng avif bmp cr2 cr3 nef arw raf".split())
VIDEOS = set("mov mp4 m4v avi mpg mpeg mts m2ts 3gp mkv wmv webm".split())
SIDECARS = {"aae", "xmp"}
SKIP = {"@eadir", "#recycle", "#snapshot", ".snapshot", "@tmp"}
COPY = re.compile(r" \(([1-9][0-9]*)\)$")


def key(path):
    return unicodedata.normalize("NFD", str(path).casefold())


def normalized_stem(path):
    """Include sidecar naming variants as blockers, never as proof of ownership."""
    stem = path.stem
    ext = path.suffix[1:].lower()
    if ext in SIDECARS:
        if ext == "aae":
            candidate = stem.replace("IMG_O", "IMG_", 1) if stem.startswith("IMG_O") else stem.removesuffix("O")
            if re.fullmatch(r"IMG_[0-9]{4}", COPY.sub("", candidate)):
                stem = candidate
        if Path(stem).suffix[1:].lower() in PHOTOS | VIDEOS:
            stem = Path(stem).stem
    return key(COPY.sub("", stem))


def metadata(items, *, tags):
    command = ["exiftool", "-config", "", "-j", "-G1", "-n", "-api", "LargeFileSupport=1"]
    command.extend("-" + tag for tag in tags)
    result = subprocess.run(command + [str(i["path"]) for i in items],
                            capture_output=True, timeout=180)
    rows = json.loads(result.stdout)
    return {row.pop("SourceFile"): row for row in rows}


def identify_pairs(items):
    """Yield (unique pair, members), counting conflicting IDs against every match."""
    groups = defaultdict(list)
    conflicting = set()
    for item in items:
        ids = {str(v).strip().casefold() for k, v in item["tags"].items()
               if k.split(":")[-1] == "ContentIdentifier" and v and str(v).strip()}
        if len(ids) > 1:
            conflicting.update(ids)
        for identifier in sorted(ids):
            groups[identifier].append(item)

    for identifier, group in groups.items():
        photos = [i for i in group if i["ext"] in PHOTOS]
        movies = [i for i in group if i["ext"] == "mov"]
        if identifier not in conflicting and len(group) == 2 and len(photos) == len(movies) == 1:
            yield True, photos + movies
        else:
            yield False, group
