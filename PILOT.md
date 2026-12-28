# Synology Photos rename pilot

Use this macOS pilot on one Mac with the share mounted. It can rename up to ten standalone photos in their current month folders. It cannot move media between folders, reunite pairs, associate edits, quarantine files or run a deletion command. The scanner and dashboard remain read-only on the archive.

## 1. Verify recovery

Confirm that the backup covers both photo roots. Check backup integrity and restore sample files to a separate location outside Photos. Include a photo, a large movie, both Live Photo components and an AAE file if available. Compare each restored file with its original, for example with `cmp "/path/to/original" "/path/to/restored"`. Exit status zero means identical bytes. Confirm that the recovery snapshot is still available. Pause phone uploads, sync tools and other writers before scanning and keep them paused through rollback. A local lock cannot stop another Mac, the NAS or another app.

## 2. Refresh the inventory and prepare a single-writer pilot

Use this mode only when the Mac pilot is the sole writer. Keep uploads and all other writers paused through verification and rollback. The pilot checks the destination immediately before an ordinary same-folder rename. **Another writer creating a file between the check and the rename could have that file overwritten.** The journal cannot restore an overwritten third-party file.

Use the original mounted paths with their exact capitalization. These commands refresh the inventory and prepare a private plan without changing any archive files. No share probe, NAS task or SSH session is required for this mode.

```sh
mobile="/Volumes/Example/Photos/MobileBackup"
other="/Volumes/Example/Photos/Other"
python3 scripts/photo_scan.py --mobile "$mobile" --other "$other" &&
  python3 scripts/photo_pilot.py prepare --single-writer --mobile "$mobile" --other "$other" --limit 10
```

Omitting `--single-writer` selects exclusive mode, which requires a successful disposable `probe` on the same mount. A failed probe never switches modes automatically. The prepared batch records the mode for both directions. Check it when reviewing the batch.

The scan refreshes the full inventory with its normal cache and duplicate checks. Earlier scans lack the private mount binding. Preparation uses the newest complete original scan on this mount and refuses incomplete results. It does not use offline estimates or dashboard deferrals for authorization. Use a smaller limit for fewer files. Preparation writes only local state. Review each proposed path. If any is unsuitable, stop.

Eligible files have a single numbered IMG_#### suffix, a HEIC or JPEG extension and a recorded capture date agreeing with the folder. The pilot excludes held files, verified duplicates, linked files, competing camera numbers in the month, and camera numbers shared with inventoried movies or recognized sidecars across either root. It verifies file signatures and SHA-256, checks directory identity, and requires the clean name to be free. The selection is intentionally conservative.

## 3. Separately approve a live pilot

Run only after verifying the backup, restore, paused writers and every proposed rename. Keep this terminal private. Paths and approval tokens should stay local.

```sh
python3 scripts/photo_pilot.py apply
```

Review the displayed batch and type the exact confirmation only if each statement is true. Press Enter to cancel. The tool cannot verify your external backup or stop other writers for you. It rechecks the batch after approval and each source immediately before the same-directory rename. It verifies each resulting path, file identity and digest. Never change folders or mounts while it runs.

## 4. Inspect and roll back

```sh
python3 scripts/photo_pilot.py status
```

Status checks both paths and bytes, and can reconcile an interrupted intent locally. It makes no archive changes. Check the renamed files and album membership in Synology Photos. Test rollback while writers are still paused.

```sh
python3 scripts/photo_pilot.py rollback
```

Review the reverse order and give separate approval. Run status again. Expect zero files at proposed names. Verify the originals. If the same share stayed mounted, all other writers stayed paused and nothing else changed, you can repeat just the prepare command with a larger limit up to ten. Preparation checks the previous batch against the journal and rechecks the selected files. It accepts the exact change timestamp recorded after rollback and retains the previous hash. The restored photo may be selected again. The saved inventory stays unchanged.

If uploads resumed or files changed elsewhere, refresh the inventory first. Checking the previous batch cannot detect new companions in other folders. Test controlled upload resumption before scaling beyond the pilot.

## If interrupted

Keep the private journal at `~/Library/Application Support/SynologyPhotoScan/pilot.sqlite` and any SQLite companion files. Do not edit, relocate or delete them. Keep writers paused. Restore connectivity to the original mount and run status first. The tool stops on changed mount identity, changed files, an occupied reverse destination, two copies or neither path present. Stop for manual reconciliation if any check fails. Do not create a new plan to bypass a failed check.

If status succeeds, review the verified count. Apply can resume remaining moves after fresh approval, or rollback can reverse the verified prefix. Once rollback starts, finish it before preparing another pilot. The journal can recover from a process exit on this Mac. It cannot recover a lost local disk or automatically trust a remounted share with a different device identity.
