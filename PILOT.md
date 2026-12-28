# Synology Photos rename pilot

Use this macOS pilot on one Mac with the share mounted. It can rename up to ten standalone photos in their current month folders. It cannot move media between folders, reunite pairs, associate edits, quarantine files or delete anything. The scanner and dashboard remain read-only on the archive.

## 1. Verify recovery

Confirm that the backup covers both photo roots. Check backup integrity and restore sample files to a separate location outside Photos. Include a photo, a large movie, both Live Photo components and an AAE file if available. Compare each restored file with its original, for example with `cmp "/path/to/original" "/path/to/restored"`. Exit status zero means identical bytes. Confirm that the recovery snapshot is still available. Pause phone uploads, sync tools and other writers before scanning and keep them paused through rollback. A local lock cannot stop another Mac, the NAS or another app.

## 2. Test the mounted share

Use the exact spelling of both original paths. These examples expect a share mounted under /Volumes with a photo tree directly below the mount.

```sh
mobile="/Volumes/Example/Photos/MobileBackup"
other="/Volumes/Example/Photos/Other"
python3 scripts/photo_pilot.py probe --mobile "$mobile" --other "$other"
```

Check the displayed test directory before typing PROBE. This creates a unique directory at the share root, outside the photo tree. It leaves two tiny random files there. It tests a collision against a disposable occupied target, an exclusive rename and its reversal. It checks identity and contents. Unsupported operations, changed identifiers, or an unexpected replacement stop the pilot. Never substitute an ordinary rename. A successful probe tests this mount under these conditions. It cannot guarantee server behavior under concurrent access or a network fault.

### If the disposable probe fails

Stop before scanning or preparing a pilot. For an existing test directory, use the exact path printed by the failed probe.

```sh
python3 scripts/photo_pilot.py diagnose "/Volumes/Example/SynologyPilotTest-0123456789abcdef"
```

This read-only command checks the volume's exclusive rename capability and the presence of the three expected test names. It does not read file contents, open the journal or create another folder. An unsupported result blocks this route. An unknown flag means macOS did not provide a definitive answer. Even a supported flag requires a successful disposable probe. A failed probe alone requires no archive rollback.

### Optional NAS-local compatibility check after a failed Mac probe

This independent check tests [Linux RENAME_NOREPLACE](https://man7.org/linux/man-pages/man2/rename.2.html) in a newly created folder under the task user's home. It requires Python 3 with ctypes and a non-root account. It never opens the archive or grants the Mac pilot permission to proceed. A successful result only establishes that a future NAS-local implementation may be feasible.

1. Review [the complete disposable script](scripts/photo_nas_probe.sh). On the Mac, copy it with `pbcopy < scripts/photo_nas_probe.sh`.
2. In DSM Control Panel → [Task Scheduler](https://kb.synology.com/en-global/DSM/help/DSM/AdminCenter/system_taskscheduler?version=7), create a scheduled user-defined script. Choose the account that owns the home share, leave **Enabled** unchecked and paste the clipboard contents into the user-defined script field under Task Settings. Keep the task disabled to avoid repeat runs.
3. Run the task manually once. In File Station, inspect `home/SynologyNativeTest-…/result.json`. The two disposable files remain in that folder with the result. If no result appears, inspect the task output for a startup or permissions error. Never retry as root.
4. Stop here if the Mac probe failed, even if the native test succeeded. The following steps are for mounts that passed the Mac probe.

## 3. Scan and prepare

```sh
python3 scripts/photo_scan.py --mobile "$mobile" --other "$other"
python3 scripts/photo_pilot.py prepare --mobile "$mobile" --other "$other" --limit 10
```

The scan refreshes the full inventory with its normal cache and duplicate checks. Earlier scans lack the private mount binding. Preparation uses the newest complete original scan on this mount and refuses incomplete results. It does not use offline estimates or dashboard deferrals for authorization. Use a smaller limit for fewer files. Preparation writes only local state. Review each proposed path. If any is unsuitable, stop.

Eligible files have a single numbered IMG_#### suffix, a HEIC or JPEG extension and a recorded capture date agreeing with the folder. The pilot excludes held files, verified duplicates, linked files, competing camera numbers in the month, and camera numbers shared with inventoried movies or recognized sidecars across either root. It verifies file signatures and SHA-256, checks directory identity, and requires the clean name to be free. The selection is intentionally conservative.

## 4. Separately approve a live pilot

Run only after verifying the backup, restore, paused writers and every proposed rename. Keep this terminal private. Paths and approval tokens should stay local.

```sh
python3 scripts/photo_pilot.py apply
```

Review the displayed batch and type the exact confirmation only if each statement is true. Press Enter to cancel. The tool cannot verify your external backup or stop other writers for you. It rechecks the batch after approval and each source immediately before the exclusive same-directory rename. It verifies each resulting path, file identity and digest. Never change folders or mounts while it runs.

## 5. Inspect and roll back

```sh
python3 scripts/photo_pilot.py status
```

Status checks both paths and bytes, and can reconcile an interrupted intent locally. It makes no archive changes. Check the renamed files and album membership in Synology Photos. Test rollback while writers are still paused.

```sh
python3 scripts/photo_pilot.py rollback
```

Review the reverse order and give separate approval. Run status again. Expect zero files at proposed names. Verify the originals and test controlled upload resumption before expanding scope. After rollback, prepare a new pilot only from a refreshed inventory.

## If interrupted

Keep the private journal at `~/Library/Application Support/SynologyPhotoScan/pilot.sqlite` and any SQLite companion files. Do not edit, relocate or delete them. Keep writers paused. Restore connectivity to the original mount and run status first. The tool stops on changed mount identity, changed files, an occupied reverse destination, two copies or neither path present. Stop for manual reconciliation if any check fails. Do not create a new plan to bypass a failed check.

If status succeeds, review the verified count. Apply can resume remaining moves after fresh approval, or rollback can reverse the verified prefix. Once rollback starts, finish it before preparing another pilot. The journal can recover from a process exit on this Mac. It cannot recover a lost local disk or automatically trust a remounted share with a different device identity.
