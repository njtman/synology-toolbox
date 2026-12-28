# Synology Photos archive cleanup

**Phase 4 in progress.** The mounted share rejected exclusive renames. The owner verified the [single-writer pilot](PILOT.md) in Synology Photos and tested rollback. Follow-up plans remain restricted to independent same-folder renames. Every plan and rollback requires owner approval.

## 1. Build and test the scanner

- [x] Create a Python CLI under `scripts/` for macOS. Document prerequisites and usage with synthetic examples. Keep the first release read-only.
- [x] Accept two explicit folders on the mounted share, `Mobile Backup` and its sibling `Other`. Verify the mount and roots, skip system directories and avoid following links. Keep reports and checkpoints on the Mac outside the repository. Give AI access only to reports the owner chooses to share.
- [x] Inventory sizes and paths first. Limit concurrent reads, stream large files, retry transient failures with backoff and checkpoint locally. On reconnect, verify the mount and revalidate cached entries. Mark incomplete scans and unreadable or changing files clearly.
- [x] Test on synthetic folders, including interrupted reads, missing mounts, conflicting dates, duplicate names with different contents, matching contents with different names, Live Photos and sidecars. Verify the scan leaves the test tree intact and resumes correctly.

## 2. Review the first local scan

The owner runs the scanner. Produce a private report with proposed actions, current and proposed paths, evidence, related files and reasons for skipped items. Include a shareable summary with counts and sizes, omitting paths, filenames, hashes and personal metadata.

| Decision | Proposed rule |
| --- | --- |
| Exact duplicates | Compare across both roots. Group by size, stream SHA-256 for matching sizes and verify matches byte for byte. Prefer an intact copy in the correct year/month folder, then a clean name. Flag ambiguous choices. Keep distinct edits and encodings. |
| Live Photos and edits | Look for matching asset identifiers across folders and associated `.AAE` files. Treat possible companions as a group before deduplication or moving. Hold uncertain associations and partial group matches for review. |
| Numbered names | Remove a trailing copy suffix such as ` (1)` before the extension only when the clean name is free. Check existing and proposed names, including case and Unicode collisions. A suffix alone proves nothing about duplication. |
| Media in Other | Propose filing standalone videos and photos, including WhatsApp images, using the existing year/month naming pattern. Prefer original capture metadata. Record the date source. Flag missing or conflicting dates and timezone uncertainty affecting the month. Treat filenames and filesystem times as review clues only. |

- [ ] Review the summary and exceptions. Confirm the folder convention and keeper choices. Check the iPhone backup destination and video settings. The cause of the files appearing in `Other` is unknown.

## 3. Prepare a separately approved pilot

The [local rehearsal](scripts/photo_rehearsal.py) models the approval and recovery sequence with generated files. A production batch needs these additional checks before the [mounted-share pilot](https://github.com/njtman/synology-toolbox/issues/10).

1. Build a fresh manifest for one operation type. Bind the share identity, allowed roots, relative paths, file signatures, content checks, retained copies and related files to the exact batch. Exclude all unresolved items. Begin with at most ten independent renames.
2. Take a single-writer lock and verify every operation before prompting. Require separate confirmation for each direction and each batch. Revalidate the manifest after approval and the relevant files immediately before each move.
3. Keep quarantine outside the indexed tree on the same share. Use exclusive renames on mounts that pass the disposable test. For the rename pilot only, the owner can select single-writer mode with all other writers paused. A file created after the final absence check could be overwritten.
4. Persist the manifest, approval and ordered journal on the Mac, outside temporary storage. Flush intent before each move and verified completion afterward. After interruption, reopen the journal and check both paths against the saved identity and bytes. Stop if both paths exist, neither exists or content differs. Present the reconciled remainder for fresh approval.
5. For rollback, list verified moves in reverse order. Check that each original location is free, the current copy matches and the share is unchanged. Require approval for this exact reverse batch. Verify every restored file and journal the result.

- [ ] Establish a recovery copy or snapshot and test restoring sample files. Quarantine on the same NAS cannot protect against NAS loss.
- [ ] Choose a quarantine directory on the same share outside the indexed photo tree. Preserve original relative paths by batch and source root. Pause iPhone uploads and other writers.
- [x] Develop and test a separate rename-only pilot on synthetic data. Require explicit confirmation of the exact reviewed batch. Reject incomplete scans, stale inputs and unexpected destinations. Bind the selected rename mode to the plan. Provide no deletion command.
- [x] Journal pilot intent locally before each move and verify the result before marking it complete. Stop on a disconnect. Reconcile both paths before retrying. Test rollback in reverse order with the same conflict checks and separate approval.
- [x] Prepare independent follow-up rename plans with progress estimates, checkpoints and separate rollback for each plan.
- [ ] Support coordinated groups and separate action types. Recheck duplicate bytes against the retained copy before quarantine and stop on partial group moves.

## 4. Validate before scaling up

- [ ] Approve a small representative batch. Verify file counts, contents, companion links, playback and album membership in Synology Photos. Confirm each quarantined copy has a verified retained counterpart.
- [ ] Resume iPhone backup for a controlled test. Check for repeat uploads, unexpected moves and new numbered copies. Investigate discrepancies before continuing.
- [ ] Pause uploads again, refresh the scan and review each subsequent batch. Retain the quarantine and journal.

See Synology’s [iOS backup settings](https://kb.synology.com/en-eu/DSM/help/SynologyPhotos/iPhone) and [media and Live Photo support](https://kb.synology.com/en-me/DSM/tutorial/How_does_Synology_Photos_process_and_display_my_photos).
