# Synology Toolbox

Tools for cleaning up photo filenames, reuniting Apple Live Photos, and fixing missing previews in Synology Photos.

| What you want to do | Where to start |
| --- | --- |
| Remove copy numbers like ` (1)` and ` (2)` | [Photo cleanup](#photo-cleanup) |
| Bring split Live Photos back together | [Photo cleanup](#photo-cleanup) with `--only live-photos` |
| Fix broken thumbnails in the web app | [Preview skill](#generate-and-repair-previews) |

## Photo cleanup

The macOS command-line tool scans one folder and its subfolders. It opens a private dashboard in your browser. **The scan makes no changes to your photos.** You can stop at the dashboard, or approve a batch from Terminal. No AI account, NAS login in the script, or SSH access is required.

### 1. Scan a folder

Use Python 3.9+ and ExifTool (`brew install exiftool` with Homebrew). Mount the share in Finder, pause uploads and other writers, and open Terminal in the repository folder. Start with a disposable copy of a small folder. Replace the example path below with yours.

```sh
python3 scripts/photo_cleanup.py scan "/Volumes/Example/Photos"
```

Choose a folder containing both halves of any split pairs. For example, if your stills are in `Photos/MobileBackup` and movies in `Photos/Other`, select `Photos`. Folder names, dates and nesting are up to you. You can also scan a local folder.

Both fixes are enabled by default. Add **one** of `--only renames` or `--only live-photos` to limit the batch. Add `--no-open` to print the dashboard path without launching a browser.

### 2. Review the dashboard

Search by filename, folder or reason. Each row represents one photo or one pair. The paths show the original and planned locations. Held groups stay untouched and require no decision.

| Example input | Proposed result |
| --- | --- |
| `Trips/Beach (2).jpg` | `Trips/Beach.jpg` |
| `Trips/Day (1).HEIC` and `Other/Day (1).MOV` with a unique shared content identifier | `Trips/Day.HEIC` and `Trips/Day.MOV` |
| `Trips/Day.HEIC` and a matching `Other/Day.MOV` | Only the MOV moves |
| `Beach (1).jpg` and `Beach (2).jpg` competing for one name | Both held, even if identical |

Standalone cleanup covers JPEG, HEIC, HEIF and PNG with a space and a positive number in parentheses before the extension. Live Photos need one still and one MOV sharing an embedded ContentIdentifier and matching base names after suffix removal. A filename alone cannot establish a pair. The tool leaves standalone videos alone. It never deletes duplicates, edits image data, or changes capture dates.

Possible companions, metadata warnings, occupied names, ambiguous identifiers and unusual suffixes can all prevent a change. Some checks deliberately err on the side of holding unrelated files with reused names. Hidden entries, links and Synology system folders are skipped. Coverage is limited to the selected tree and recognized formats. Include related files in your scan.

### 3. Apply once

**Verify that you can restore files from your backup first.** Keep the Mac awake and leave uploads, sync clients and other writers paused. Copy the apply command from the dashboard. Replace `RUN_ID` in these examples with the 12 characters printed by the scan.

```sh
python3 scripts/photo_cleanup.py apply RUN_ID
```

The confirmation applies to **all eligible groups in that run**, regardless of dashboard filters. To narrow the scope, scan a smaller tree that still includes possible companions or choose one fix when scanning. Each group is checked before changing it. The tool reads file contents over the share to verify SHA-256 before and after moves. Large batches can take time.

The default requires exclusive rename support. If the share reports “Operation not supported” for an exclusive rename, review the run. Only if you can guarantee a single writer, append `--single-writer` to apply or rollback. This mode checks the destination immediately before ordinary rename. **Another writer creating a file in that gap could lose it.** Rollback cannot recover that third-party file.

### Resume or undo

```sh
python3 scripts/photo_cleanup.py review RUN_ID
python3 scripts/photo_cleanup.py rollback RUN_ID
```

Review works offline and shows the recorded state. Reload the dashboard after a batch. Verified means the file checks passed at execution time. Check playback separately in Synology Photos.

If the connection drops, stop other writers, reconnect the same share and review the original run. Earlier verified groups stay in place. A Live Photo can be interrupted between its two moves. Rerun the same apply command to resume, or use rollback to reverse started groups in reverse order. The tool checks saved hashes before resuming a partial group or reversing a move. If the mount identity changes or a path conflicts, investigate before proceeding. Keep the journal and avoid starting overlapping runs. A scan interrupted before a run ID is printed can be repeated.

Older two-folder pilot journals are incompatible with this tool. To finish or reverse an older batch, use the version that created its journal.

### Privacy

Plans, dashboards and journals live under `~/Library/Application Support/SynologyToolbox/Cleanup/`. Keep them private and backed up. They include paths and file fingerprints. No archive is needed for the [synthetic tests](#development).

## Generate and repair previews

Open Synology Photos in connected Chrome with Image Assistant enabled. The skill searches for `.heic`, `.mov` and `.mp4` separately. It fixes persistent thumbnail errors as it scrolls. A thumbnail check does not verify video playback. Browse-only runs and audits follow the same scrolling workflow with manual repairs disabled. No separate scan or repair plan is needed.

> Use $synology-generate-previews to generate and repair image previews for all my content in Synology Photos.

The skill prefers direct visual repair and checks each thumbnail in place. The final report describes which formats were scanned, whether scrolling reached the bottom for each, any unresolved failures and browser issues. It separates visibly verified repairs from uncertain attempts. Repair counts appear only when complete verification records support them. A controller can miss direct Chrome actions, so missing counts never imply zero repairs.

Optional narrower requests

- “Repair MP4 thumbnails only.”
- “Browse MOV and HEIC results without manual repairs.”

Run the synthetic checks with `make test-previews`.

## Development

Run `make test` for the one-folder cleanup workflow and dashboard. The tests use disposable files and require Python and Node.js. The ExifTool integration test runs when ExifTool is installed.

Use `make test-previews` for browser automation changes. GitHub Actions runs both suites on Ubuntu with `make test-all`. The exclusive rename integration test uses the macOS API and skips automatically on Ubuntu. Run `make test` locally on macOS to include it.

The cleanup CLI is in [photo_cleanup.py](scripts/photo_cleanup.py). [cleanup_plan.py](scripts/cleanup_plan.py) selects candidates, [photo_metadata.py](scripts/photo_metadata.py) matches Live Photos, [photo_files.py](scripts/photo_files.py) verifies files, and [cleanup.html](scripts/dashboard/cleanup.html) renders the local report. Browser workflows live in [skills/codex](skills/codex/).

Issues and pull requests are welcome. When contributing a utility, include its prerequisites, a usage example, and what it changes on the NAS. Use sanitized examples and omit credentials, session tokens, private NAS addresses, and personal filenames.

This is an independent project. See [LICENSE](LICENSE) for the MIT license.
