# Synology Toolbox

A collection of community utilities and agent skills for Synology NAS and DSM.

## Available tools

- [Photo archive scanner](scripts/photo_scan.py) inventories two sibling folders on a mounted Mac network share and reports possible cleanup actions. It opens archive files for reading only.
- [Rename pilot](PILOT.md) tests exclusive moves on disposable files and prepares up to ten independent photo renames. Its separate apply and rollback commands can change real filenames after approval.
- [Synology Photos Preview Generator](skills/codex/synology-generate-previews/SKILL.md) is a Codex skill that browses an existing photo library in Chrome so Synology Image Assistant can generate missing previews. It checks folder coverage and reports preview failures while leaving originals intact.
- [Synology Preview Repair](skills/codex/synology-repair-previews/SKILL.md) audits broken thumbnails in Chrome. It can invoke Generate Preview for approved items that still show a confirmed error and verify the result.

## Scan a photo archive on macOS

Use Python 3.9 or newer and ExifTool on your PATH (`brew install exiftool` if needed). Mount the SMB or NFS share in Finder under `/Volumes`. Run this from the repository root, substituting the actual folders for the two examples. You can drag each folder from Finder into Terminal after its option.

```sh
python3 scripts/photo_scan.py \
  --mobile "/Volumes/Example/Photos/Mobile Backup" \
  --other "/Volumes/Example/Photos/Other"
```

The scanner reads visible supported images, videos and AAE/XMP sidecars recursively. It skips links, hidden entries and Synology system folders. It reads metadata in batches and compares duplicate candidates over the network. Large videos may take time. Press Ctrl-C to interrupt and rerun the same command to resume. The scanner repeats inventory and byte comparisons, reusing cached metadata and hashes for matching share and file signatures.

Inventory progress goes to stderr at startup, every five seconds and when the directory walk ends. A waiting message means the folder and file counts have stayed the same since the previous update.

Each run prints aggregate results and its report directory under `~/Library/Application Support/SynologyPhotoScan/`. Keep the SQLite cache and `private.json` local. They contain sensitive paths and metadata. Only `summary.json` is designed for sharing.

- Exit 0 means the scan completed for supported files. Check the skipped counts and review exceptions.
- Exit 1 means incomplete results. Inspect the private report's errors and rescan before considering any proposals. Exit 2 means the scan stopped, and 130 means it was interrupted.
- All actions are proposals. A quarantine entry identifies the retained copy. Possible companions and ambiguous duplicates stay under review. Move suggestions require one existing matching year/month folder, such as `2023/08` or `2023/August`. Missing dates and conflicting destinations require review.

Run synthetic tests with `python3 -B -m unittest discover -s scripts -v`. The tests use temporary folders and simulate the share check.

### Check the folder layout offline

Pass the original mobile root, including any spaces in its name. The scanner recognizes both `YYYY/MM` and `iPhone/YYYY/MM` under that root. If both match the same month, it flags the ambiguity.

```sh
python3 scripts/photo_scan.py --mobile "/Volumes/Example/Photos/MobileBackup" --check-layout
```

This reads the latest local private report. It counts matching folders for media in Other before duplicate, companion and collision checks. Empty folders and folders without inventoried files are invisible in this mode. A fresh scan verifies current destinations.

### Check Live Photo matches offline

Run `python3 scripts/photo_scan.py --check-pairs` to summarize the latest local private report. Each shared content identifier with exactly one still and one MOV counts as a candidate pair. The output distinguishes pairs split across roots, pairs within one root, single files and ambiguous groups. Video index counts are reported separately. This diagnostic prints counts only and leaves the scan report intact.

### Reclassify the last scan offline

```sh
python3 scripts/photo_scan.py --reclassify
```

This uses the newest local scan's saved metadata and byte comparison results. It requires a complete inventory. The command infers sibling folders from recorded paths. If only one root had files, supply the original absolute `--mobile` path. Each run writes new reports under the source scan's `offline-*` directory. Only the summary is intended for sharing.

- A video index alone is informational. A unique content identifier shared by a photo and MOV protects both components. A pair already together with matching basenames in the mobile tree stays together.
- A `reunite` proposal counts one MOV in Other. It requires a matching basename after copy suffix removal, a still in a unique matching month folder, compatible available dates and a free target. The proposed movie takes the still's exact basename.
- A reused camera number alone has no effect on photo/video matching. Content identifiers take priority. For photos and MOVs without identifiers, the scanner flags matching normalized names only when the recorded capture times are within five seconds. This is a review heuristic. Explicit offsets are compared when both are present, otherwise the scanner compares clock readings.
- Unmatched identifiers, duplicate components, possible edit companions and conflicts require review. Sidecars stay protected. The scanner prefers nearby originals and skips ambiguous cross-folder links when the same name is reused. Review reasons can overlap.

Offline estimates cannot see empty folders, skipped entries or changes since the scan. Recheck the mounted archive before acting on any proposal.

For verified, byte-identical numbered copies in one directory competing for the same free clean name, the lowest numeric suffix wins the tie. For example, the scanner proposes renaming `photo (1).jpg` to `photo.jpg` and quarantining `photo (2).jpg`. The summary counts these groups under `resolved_numbered_groups`. Companions, unrelated competing proposals and occupied targets still block this tie-breaker.

When different sizes or SHA-256 values distinguish a numbered file from every other claimant, the scanner preserves its filename. An in-place rename becomes **Keep**. A move retains the numbered filename only if the destination is free. The summary counts these files under `preserved_suffixes`. Uncertain matches and conflicting fallback paths stay in review.

### Audit existing month folders

```sh
python3 scripts/photo_scan.py --audit-folders
python3 scripts/photo_scan.py --dashboard
```

The audit compares the existing folder for every inventoried photo and video in the mobile root with its saved capture month. It counts uncertain dates and unrecognized layouts separately. The **Folder mismatches** tab shows current and recorded months, even for items marked Keep. Check **Recorded dates** before acting on a discrepancy. The action labels reflect the original proposals.

The audit reads the latest saved snapshot offline. It cannot detect empty folders or subsequent changes on the share. If the inventory has files in only one root, add the original absolute `--mobile` path to each command.

### Investigate exceptions offline

```sh
python3 scripts/photo_scan.py --investigate
```

This reads the same local snapshot as the dashboard and prints aggregate counts. It uses the original classifications, including items deferred in the browser. No paths, dates or identifiers appear in the output.

- **Uncertain dates** groups held files by extension and the first reason the scanner could not assign a month. WhatsApp-style names and calendar patterns can overlap. They are clues only.
- **Destination conflicts** counts blocked files and distinct target paths separately. An occupied target already exists in the inventory. Competing proposals point at the same path. Content stays unknown when saved evidence is insufficient.
- **Photo projection** models one destination per capture year/month and clean filename, across both roots. It excludes undated photos and proposed quarantine copies. This hypothetical grouping can reveal new collisions and split existing ones. For groups with differing bytes it compares recorded original clock times to the second. Neither equal nor differing timestamps establish visual identity.
- **AAE** counts exact names, copy suffix variants and possible edited names such as `IMG_E1234`. Multiple candidates may include a Live Photo pair or unrelated files. The action counts include each candidate path once. The report contains no AAE contents, so these matches cannot establish which file owns an edit.
- For camera sidecars such as `IMG_O0851.aae` and `IMG_0851O.aae`, the diagnostic looks for `IMG_0851` across both roots, preserving all four digits. It counts one possible file, one linked Live Photo pair, multiple possible originals and unmatched sidecars separately. This lookup leaves the saved proposals intact.

The two supported numbered forms are `IMG_0851 (2)O.aae` and `IMG_O0851 (2).aae`. The diagnostic counts candidates with the same copy number separately. Copy numbers may have been assigned independently. The lookup retains all candidates for that camera number. The ten most frequent unmatched patterns mask digits and letters other than the camera prefix and O/o.

### Include AAE association proposals

After running the [AAE diagnostic](#inspect-aae-metadata) with clock gaps, run these commands offline.

```sh
python3 scripts/photo_scan.py --reclassify --associate
python3 scripts/photo_scan.py --dashboard
```

This option uses the newest saved AAE diagnostic under the same scan, including earlier offline snapshots. It requires a complete set of parsed sidecars and checks candidate paths and copy numbers against the inventory. Plain `--reclassify` omits associations. Each new snapshot has its own browser deferrals.

The `aae_associations` summary separates unopposed timing leads, proposed associations, blocked leads and unresolved sidecars. The classifier keeps unresolved sidecars in review. It also holds proposals for sidecars with other review reasons, originals under review or proposed for quarantine, and occupied or contested destinations.

Select **Associate** to inspect each proposed sidecar. Its proposed filename uses the original's final stem and the sidecar's existing extension, preserving extension case. For example, if `IMG_1234 (2).HEIC` becomes `IMG_1234.HEIC`, the proposal places `IMG_1234 (2)O.aae` beside it as `IMG_1234.aae`. The O marker is removed only in the proposed path. A timing match is a hypothesis. No files are moved or approved.

Open any linked file to inspect its proposed companions. **Defer linked proposal** marks the original, sidecar and any Live Photo partner together in this browser. They remain visible under their original actions with a Deferred badge. **Restore linked proposal** clears the group deferral. Neither button changes the saved inventory.

### Inspect AAE metadata

Run the [AAE diagnostic](scripts/photo_aae.py) on five temporary examples, including a deliberately malformed file.

```sh
python3 scripts/photo_aae.py --demo
```

For an archive check after backup, use the same two paths as the original scan. This mode reads the latest saved inventory locally and opens only its listed AAE sidecars on the mounted share. Use absolute paths and match the original capitalization.

```sh
python3 scripts/photo_aae.py \
  --mobile "/Volumes/Example/Photos/MobileBackup" \
  --other "/Volumes/Example/Photos/Other"
```

Add `--formats` to the mounted command above for a read-only count of adjustment format identifiers by filename pattern and versions by format. This rereads only inventoried AAE files, prints aggregate JSON and leaves saved reports unchanged. Only identifiers matching the `com.apple.` pattern and numeric versions are shown verbatim. Other values are grouped. Check that all sidecars parsed before comparing counts. Compare version counts within each format under `versions_by_filename_pattern`. A correlation alone cannot establish when a naming pattern was introduced. A format shared across naming patterns cannot establish the meaning of the letter O or identify an original.

The diagnostic compares explicit filename and identifier hints in XML or binary property lists and embedded plist or JSON against the saved inventory. It never opens referenced media. It decodes one gzip or zlib stream up to 8 MiB and flags several other compression signatures without extracting them. A parsed sidecar may still contain an opaque payload.

The separate `timing` section covers parsed camera sidecars with the four supported O patterns. It compares edit times with saved capture metadata across both roots. Each unknown time zone gets a 14-hour margin in either direction. Missing dates and overlapping time ranges keep candidates in consideration. The comparison assumes reliable clocks.

- `camera_outcomes` counts sidecars. `one_by_edit` means one file predates or coincides with the edit and every other candidate appears later.
- `candidate_times` counts sidecar–media comparisons, so a media file may appear more than once. Live Photo components count separately.
- `unique_copy_times` checks sidecars with exactly one same-numbered copy before time comparisons. An `after_edit` result suggests that the copy number may be misleading.
- `one_copy_by_edit` counts sidecars with exactly one remaining same-numbered file known to exist by edit time according to its capture metadata. Other copy numbers may remain plausible.

Use `timing.gaps` to compare sidecars with one matching copy number, multiple matching copies, no matching copy or no number. For `unique_copy`, the histograms describe just the matching file per sidecar. In other groups they count all camera-number candidates per sidecar, so counts can exceed the sidecar total.

- `raw_absolute` measures absolute clock differences before accounting for offsets. The bins are exclusive, with exactly four and five hours included in `4_to_5h`.
- `adjusted` measures edit time minus capture time. Negative intervals appear as `before_capture`. The `basis` counts show when the diagnostic used recorded offsets or tested an Eastern time assumption for a capture with no offset. This assumption follows America/New_York daylight saving rules and may be wrong for travel or UTC video timestamps. Ambiguous or nonexistent local times, unknown edit zones and missing dates yield no adjusted interval.
- `within_5m` counts each sidecar once across **all** candidates, including competing copy numbers. The window runs from zero to 300 seconds after capture, inclusive. An `_incomplete` suffix means at least one candidate lacked an adjusted interval.

Run `python3 scripts/photo_aae.py --offsets` offline to summarize signed differences (edit minus capture) from the latest AAE diagnostic beside the current inventory. This requires a diagnostic that saved clock gaps. It reads no archive files. Each gap within 60 seconds of a quarter-hour boundary is grouped under that boundary. For example, `+00:00` in `adjusted_negative` means the edit appeared up to a minute early. Other gaps within a day appear as `off_grid`. The unique-copy group counts only the same-number file. The other group counts all candidate comparisons. These bins describe clock differences and cannot establish a travel location or timezone.

Run `python3 scripts/photo_aae.py --uniqueness` on the same saved diagnostic to count timing matches per sidecar across all copy numbers. When both offsets are known, the recorded instants must be within 60 seconds. For a capture with no offset, this check assumes a UTC edit clock and tests raw differences within 60 seconds of whole-hour zones from UTC−12 through UTC+14. It ignores the previous Eastern correction. Fractional-hour candidates within 60 seconds of a quarter-hour boundary remain unresolved.

The `by_group` counts include each sidecar once. Compare `one` with `unopposed_timing_leads` to see how many single matches survive the checks for missing timing, fractional-hour alternatives, copy disagreement, conflicting references and competing sidecars. Even ambiguous sidecars can claim a target. The `one_match_holds` reasons may overlap. Uniqueness applies only to the candidate paths in the saved report. Live Photo components count separately.

Timing and filenames provide leads only. They never add to explicit reference counts, establish ownership, supply a capture date or change proposals. The private report retains all camera candidates and their available signed time differences, including those dated after the edit.

Each run writes aggregate `aae-summary.json` and sensitive `aae-private.json` under a fresh `aae-*` directory alongside the selected report. Share only the aggregate JSON from stdout. The private details map each sidecar to candidate paths and existing actions. Action counts deduplicate media referenced by several sidecars. Check the status and payload counts for gaps. Exit 1 indicates one or more unreadable, changed, oversized (over 8 MiB) or invalid sidecars. A changed mount stops the run.

### Review proposals in your browser

```sh
python3 scripts/photo_scan.py --dashboard
```

On macOS this opens a self-contained, read-only `review.html` in your default browser. With a pilot plan, the command uses the matching original inventory and replays the active journal history. Without a plan, it uses the latest scan and its most recent reclassification, if newer. It works with the share disconnected. It requires a completed report. The HTML contains private paths and dates. Keep it local alongside the source report. Running the command again replaces the generated HTML for that snapshot.

To rebuild without opening a browser, run `python3 scripts/photo_scan.py --build-dashboard`. This prints aggregate counts only. Both commands work locally. If the active plan has an unresolved operation, a partial pair or a different inventory, the rebuild stops before replacing the dashboard.

With a journal, **Outstanding** opens first and includes **Review** and **Quarantine**. Unfinished rename, move and reunion proposals are included in Review. Quarantine counts proposed copies only. Completed counts files with verified path changes. A Live Photo whose still was renamed contributes two changed files and one reunited pair. Search either the original or the journal path and open a completed file to see both. Changes outside the pilot are invisible until independently verified. Browser deferrals remain tied to their original inventory and browser.

Without a journal, select an action at the top to filter the file list. Select **Rename** to see the most common suffixes, or **Review** and a reason to investigate uncertain dates. The top totals and dropdown counts describe the full archive. Charts and result counts reflect the current filters. Click a chart bar to filter, or select **Reset filters** to start over.

Open a row to compare paths, inspect recorded dates, and follow links to related files. **Duplicates** counts files in verified groups, including retained copies. **Live Photos** counts individual candidate files, including unresolved identifiers. **Reunite** counts proposed movie moves. Press Escape to close the details panel.

Under **Review**, choose a reason to see what to check. Open a row to defer one file, or use **Defer** above the charts to confirm a filtered set across all pages. Switch from **Pending** to **Deferred** to return items to the queue. Deferral leaves the archive and source report intact. All files still includes deferred items.

The dashboard saves only row numbers under a snapshot-specific key in this browser’s local storage. Keep using the same report and browser. A different snapshot or clearing browser data resets the queue. When storage is unavailable, the dashboard indicates that decisions last only for the current tab.

### Rehearse approval and rollback on a Mac

```sh
python3 scripts/photo_rehearsal.py
```

This demonstration creates two sample operations in a temporary local directory. It accepts no archive paths or reports. Review the printed paths and enter the exact phrase shown to approve the batch. Press Enter to cancel. A second, separate prompt offers to reverse both moves.

The demonstration verifies a retained copy before moving a duplicate into quarantine. It journals intent before each exclusive move and verifies the resulting file. The temporary files and example journal expire on exit. Recovery tests simulate interruptions inside the rehearsal. Mounted-share support, persistent recovery across restarts and live approval are tracked in [issue #10](https://github.com/njtman/synology-toolbox/issues/10).

## Choose a preview skill

Open this repository in Codex, sign in to Synology Photos in connected Chrome and leave Synology Image Assistant running with its extension enabled. Keep the Mac awake. Both skills work from the photo grid and leave original files alone.

| Goal | Skill | Explicit Generate Preview commands |
| --- | --- | --- |
| Browse imported folders to generate missing previews | [synology-generate-previews](skills/codex/synology-generate-previews/SKILL.md) | Never |
| Fix broken previews as they appear | [synology-repair-previews](skills/codex/synology-repair-previews/SKILL.md) | Single pilot, then up to eight approved failures visible together. Each item is verified. |

The repair skill rechecks visible failures and watches each repaired thumbnail load in place. It continues from the same screen without reloading the page. If the grid stays stale for 30 seconds, the skill stops there and reports unverified items. Ask for an audit only if you want a report without explicit repairs.

Image Assistant may generate missing previews automatically while browsing. A thumbnail check cannot verify the larger viewer image.

- “Use `skills/codex/synology-generate-previews/SKILL.md` to browse January 2025 for missing previews.”
- “Use `skills/codex/synology-repair-previews/SKILL.md` to fix broken HEIC previews in January 2025.”

Run the synthetic checks with `node --test scripts/test_preview_repair.mjs`.

## Repository layout

- `skills/codex/` holds Codex skills.
- `skills/claude/` is reserved for future Claude skills.
- `scripts/` is reserved for future standalone utilities, including Bash and Python scripts.

Issues and pull requests are welcome. When contributing a utility, include its prerequisites, a usage example, and what it changes on the NAS. Use sanitized examples and omit credentials, session tokens, private NAS addresses, and personal filenames.

This is an independent project. See [LICENSE](LICENSE) for the MIT license.
