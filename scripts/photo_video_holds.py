"""Explain outstanding standalone video holds from local records only."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

import photo_dashboard as dashboard
import photo_pilot as pilot
import photo_scan as scan


def identifiers(item):
    return {str(v).strip().casefold() for k, v in item["tags"].items()
            if k.split(":")[-1] in {"ContentIdentifier", "MediaGroupUUID"} and v and str(v).strip()}


def sidecar_check(clip, edits, photos, links, active):
    """Require every journal pair and check all stills sharing the camera number."""
    number = pilot.camera(Path(clip["path"]).stem)
    paired = set()
    for edit in edits:
        path = Path(edit["path"])
        owner = active.get(links.get(str(path)))
        if not owner or owner.get("operation") != "renames" or owner["ext"] not in scan.PHOTOS:
            return "missing_pair"
        photo = Path(owner["path"])
        if (photo.parent != path.parent or pilot.camera(photo.stem) != number
                or path.stem.casefold() != f"img_o{number}"
                or pilot.camera(Path(edit["original_path"]).stem) != number):
            return "inconsistent_pair"
        if pilot.different_month_result(owner, [clip]) != "eligible":
            return "paired_photo_uncertain"
        paired.add(str(photo))
    if not paired or len(paired) != len(edits):
        return "ambiguous_pair"
    other = [p for p in photos if p["path"] not in paired]
    checks = [pilot.different_month_result(p, [clip]) for p in other]
    holds = {c or "uncertain_month" for c in checks if c != "eligible"}
    if holds:
        return "other_photo_" + "_and_".join(sorted(holds))
    return "all_separated"


def missing_profile(clip, candidates):
    """One outcome per video, even when several source images share its number."""
    images = [i for i in candidates if i["ext"] in scan.PHOTOS]
    stem = scan.key(Path(clip["path"]).stem)
    exact = [i for i in images if scan.key(Path(i["path"]).stem) == stem]
    undated = [i for i in images if not pilot.capture_clocks(i)]
    dates = {scan.assess_month(i["tags"])[1] for i in undated}
    linked = any(identifiers(i) or any(i.get(field) for field in
                 ("partner", "related", "association", "still_image_time", "verified", "retained"))
                 or any(k.split(":")[-1] == "StillImageTime" for k in i["tags"])
                 for i in images)
    if not pilot.capture_clocks(clip):
        status = "video_clock_unusable"
    elif linked or len(images) != len(candidates):
        status = "additional_relationship"
    elif exact:
        status = "exact_stem"
    else:
        status = "suffix_difference_only"
    return dict(status=status, video_format=clip["ext"],
                image_formats="+".join(sorted({i["ext"] for i in images})),
                image_count=str(len(images)), exact_count=str(len(exact)),
                date_evidence=next(iter(dates)) if len(dates) == 1 else "mixed_or_unknown",
                video_name="camera" if pilot.camera(stem) else "other")


def diagnose(data, *, separated_videos=None, missing_pairs=None, clock_videos=None):
    roots = tuple(map(Path, data["mount"]["roots"]))
    originals = {x["path"]: x for x in data["original_files"]}
    locations = {}
    rows = []
    for current in data["files"]:
        old = current.get("original_path", current["path"])
        if old != current["path"]:
            locations[old] = current["path"]
        # Preserve historical duplicate flags so the pilot hold stays visible.
        rows.append(originals[old])
    held = {}
    preview = pilot.video_move_preview(rows, roots, locations, held_paths=held)
    sources, destinations, edits = (defaultdict(list) for _ in range(3))
    photos = defaultdict(list)
    for item in data["files"]:
        if item["ext"] not in scan.PHOTOS | scan.SIDECARS:
            continue
        path = Path(item["path"])
        number = pilot.camera(scan.companion_stem(item))
        if number and item["ext"] in scan.PHOTOS:
            photos[number].append(item)
        folder = scan.key(path.parent)
        destinations[folder, number or scan.key(path.stem)].append(item)
        if path.is_relative_to(roots[1]):
            sources[folder, scan.COPY.sub("", scan.key(path.stem))].append(item)
        if number and item["ext"] in scan.SIDECARS:
            edits[number].append(item)

    sidecar_checks = Counter()
    outcomes = defaultdict(Counter)
    evidence = Counter()
    source_movies = Counter((scan.key(Path(i["path"]).parent),
                             scan.COPY.sub("", scan.key(Path(i["path"]).stem)))
                            for i in data["files"] if i["root"] == 1 and i["ext"] in scan.VIDEOS)
    profiles = defaultdict(Counter)
    missing_formats = Counter()
    missing_names = Counter()
    active = {i["path"]: i for i in data["files"]}
    for path, reason in held.items():
        clip = originals[path]
        if reason == "duplicate_group":
            outcome = "active_duplicate" if active[path].get("verified") else "only_copy_after_purge"
        elif reason in {"possible_source_companion", "possible_destination_companion", "sidecar_number"}:
            src, dst = Path(path), Path(clip["destination"])
            number = pilot.camera(src.stem)
            nearby = sources[scan.key(src.parent), scan.key(scan.COPY.sub("", src.stem))]
            target = destinations[scan.key(dst.parent), number or scan.key(dst.stem)]
            related = {i["path"]: i for i in nearby + target + edits[number]}
            flags = set()
            formats = set()
            names = set()
            for item in related.values():
                if item["ext"] in scan.SIDECARS:
                    flags.add("journaled_sidecar" if item.get("operation") == "sidecars" else "unresolved_sidecar")
                    continue
                if identifiers(clip) & identifiers(item):
                    flags.add("shared_identifier")
                elif identifiers(item) or item.get("partner"):
                    flags.add("identified_photo")
                photo, video = pilot.capture_clocks(item), pilot.capture_clocks(clip)
                if not photo or not video:
                    flags.add("missing_clock")
                    formats.add(item["ext"] if not photo else "video_clock")
                    names.add("exact_stem" if scan.key(Path(item["path"]).stem) == scan.key(src.stem)
                              else "different_stem")
                elif any(abs((x-y).total_seconds()) <= 28*3600+5 for x in photo for y in video):
                    flags.add("close_clocks")
                elif scan.capture_month(item["tags"]) == scan.capture_month(clip["tags"]):
                    flags.add("separated_same_month")
                else:
                    flags.add("separated_clocks")
            evidence.update(flags)
            missing_formats.update(formats)
            missing_names.update(names)
            outcome = next((f for f in ("shared_identifier", "unresolved_sidecar", "missing_clock",
                            "close_clocks", "identified_photo", "journaled_sidecar",
                            "separated_same_month", "separated_clocks") if f in flags), "unknown")
        else:
            outcome = "unchanged_hold"
        if clock_videos is not None and outcome in {"separated_same_month", "separated_clocks"}:
            images = list(related.values())
            # Never create an exact still/movie pair or override another relationship.
            if (images and all(i["ext"] in scan.PHOTOS and not any(i.get(k) for k in
                    ("partner", "related", "association", "verified", "retained", "still_image_time"))
                    and not any(tag.split(":")[-1] == "StillImageTime" for tag in i["tags"])
                    and Path(i["path"]).parent in (src.parent, dst.parent)
                    and not (Path(i["path"]).parent == dst.parent
                             and scan.key(Path(i["path"]).stem) == scan.key(dst.stem))
                    for i in images)):
                def image_signatures(parent):
                    return {Path(i["path"]).name: list(i["sig"]) for i in images
                            if Path(i["path"]).parent == parent}
                clock_videos.append(dict(clip, source_images=image_signatures(src.parent),
                                         destination_images=image_signatures(dst.parent)))
        if reason == "sidecar_number" and outcome == "journaled_sidecar":
            check = sidecar_check(clip, edits[number], photos[number], data.get("paired_photos", {}), active)
            sidecar_checks[check] += 1
            if check == "all_separated" and separated_videos is not None:
                separated_videos.append(clip)
        if reason == "possible_source_companion" and outcome == "missing_clock":
            if missing_pairs is not None:
                missing_pairs.append((clip, [i for i in related.values() if i["ext"] in scan.PHOTOS]))
            profile = missing_profile(clip, list(related.values()))
            if profile["status"] == "suffix_difference_only":
                final_match = any(scan.key(Path(i["path"]).stem) == scan.key(dst.stem) for i in nearby)
                profile["suffix_after_move"] = "same_stem" if final_match else "still_different"
                profile["suffix_source_videos"] = str(source_movies[
                    scan.key(src.parent), scan.COPY.sub("", scan.key(src.stem))])
            for field, value in profile.items():
                profiles[field][value] += 1
            profiles["status_by_video_format"][profile["status"] + "_" + clip["ext"]] += 1
        outcomes[reason][outcome] += 1
    return dict(offline=True, assessed=preview["assessed"], held=preview["held"],
                passed_offline=preview["passed_offline"], outcomes=outcomes,
                overlapping_evidence=evidence, missing_clock_formats=missing_formats,
                missing_clock_names=missing_names, relocated_sidecar_checks=sidecar_checks,
                missing_companion_details=profiles)


def run(state):
    scan.check_state(state)
    report = pilot.latest(state)
    _, data = dashboard.dashboard_snapshot(state, report)
    pilot.require("original_files" in data, "Journal required")
    return diagnose(data)


if __name__ == "__main__":
    try:
        print(json.dumps(run(Path.home() / "Library/Application Support/SynologyPhotoScan"), indent=2))
    except Exception as exc:
        sys.exit(f"Offline diagnostic stopped ({type(exc).__name__}). Check inventory and journals.")
