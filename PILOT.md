# Synology Photos rename pilot

Use this macOS utility on one Mac with the share mounted. It starts with up to ten standalone photos and can prepare follow-up plans for more independent renames. The opt-in AAE mode can also relocate a likely edit sidecar alongside its photo. Separate modes can move standalone videos and reunite Live Photos. The pilot cannot move still photos between folders, quarantine or delete files. The scanner and dashboard remain read-only on the archive.

## 1. Verify recovery

Confirm that the backup covers both photo roots. Check backup integrity and restore sample files to a separate location outside Photos. Include a photo, a large movie, both Live Photo components and an AAE file if available. Compare each restored file with its original, for example with `cmp "/path/to/original" "/path/to/restored"`. Exit status zero means identical bytes. Confirm that the recovery snapshot is still available. Pause phone uploads, sync tools and other writers before scanning and keep them paused through rollback. A local lock cannot stop another Mac, the NAS or another app.

## 2. Refresh the inventory and prepare a single-writer pilot

Use this mode only when the Mac pilot is the sole writer. Keep uploads and all other writers paused through verification and rollback. The pilot checks the destination immediately before an ordinary rename. **Another writer creating a file between the check and the rename could have that file overwritten.** The journal cannot restore an overwritten third-party file.

Use the original mounted paths with their exact capitalization. These commands refresh the inventory and prepare a private plan without changing any archive files. No share probe, NAS task or SSH session is required for this mode.

```sh
mobile="/Volumes/Example/Photos/MobileBackup"
other="/Volumes/Example/Photos/Other"
python3 scripts/photo_scan.py --mobile "$mobile" --other "$other" &&
  python3 scripts/photo_pilot.py prepare --single-writer --mobile "$mobile" --other "$other" --limit 10
```

Omitting `--single-writer` selects exclusive mode, which requires a successful disposable `probe` on the same mount. A failed probe never switches modes automatically. The prepared batch records the mode for both directions. Check it when reviewing the batch.

In single-writer mode, each group of up to 100 files reuses one open handle and one camera-name listing per folder. The utility checks the mount at group boundaries and on exit, including errors. It checks the open folder against the current path for each file. A new companion added after a folder listing could escape detection during that group, so keep all other writers paused. The utility still checks destination availability directly immediately before every rename, hashes the actual file before and after, and journals each intent and result.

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

Checking the previous batch cannot detect new companions in other folders. If uploads resumed or other writers made changes, stop and review the inventory before expanding scope.

## 5. Keep the completed pilot and prepare the next plan

Run `python3 scripts/photo_pilot.py summary` at any time between operations for aggregate counts. It reads the saved inventory and local journal without touching the share. The remaining eligible count includes unapplied candidates in the current plan. Live checks can still block a rename.

Use `python3 scripts/photo_pilot.py summary --exclusions` to break down excluded rename proposals offline. Each excluded file gets one primary reason. Overlapping reasons count all applicable checks. The separate camera-number breakdown covers only files that otherwise pass the standalone filter. Different recorded months suggest camera number reuse, but cannot rule out a companion. This report does not authorize changes or alter the filter.

If the completed renames look correct in Synology Photos and the original mount and inventory are still current, keep writers paused and run this command.

```sh
python3 scripts/photo_pilot.py next --limit 100
```

This command makes no archive changes. It inherits the prior roots and rename mode, excludes completed plans in this chain and verifies up to 100 new candidates. It reports how many independent files passed the inventory filters before live checks. A new scan, a changed mount or a partially applied plan blocks continuation.

For completed single-writer plans, preparation checks the local journal and recorded file identities without reading the completed photos again. This cannot detect later changes to those photos. Keep all other writers paused. To check the current plan against the share, run `status` before starting the next plan. Rolled-back plans still require live checks before reuse.

Review the displayed paths. Run `python3 scripts/photo_pilot.py apply` separately to approve the exact plan, then `python3 scripts/photo_pilot.py status` to verify it. Each phase estimates its own remaining time. Check the results in Synology Photos before increasing the limit. The --limit option accepts up to 1,000 files, divided into groups of 100 with one initial approval. Each move has its own durable journal entry. A restart requires fresh confirmation for the remainder.

Rollback affects only the active plan, including all its completed groups. To go further back, first roll back the current plan and check status. Then run `python3 scripts/photo_pilot.py previous` to verify and select the preceding completed plan. This selection makes no archive changes. A separate rollback approval is required for each plan. You can also use `previous` to leave an unapplied follow-up plan. Keep the same inventory throughout the chain.

### Overnight standalone renames

After verifying a smaller follow-up plan, you can explicitly select every remaining eligible independent rename from the same inventory. Keep the Mac plugged in with the lid open and the share connected. Pause other writers until verification finishes. Run these from the repository on the Mac.

```sh
caffeinate -i python3 scripts/photo_pilot.py next --all &&
  caffeinate -i python3 scripts/photo_pilot.py apply
```

The first command prepares a plan without renaming photos. The second rechecks the plan and waits for typed confirmation before making changes. Review the full private text list at the printed path. Only a preview appears in the terminal for large plans. One approval covers the exact plan, broken into groups of 100. Each phase has a separate progress bar and ETA. The Mac stays awake during idle time while the commands run.

After completion, run `caffeinate -i python3 scripts/photo_pilot.py status`. The single-writer limitation applies in both directions. Rollback covers the entire applied portion of this plan, leaving earlier plans intact.

### Start a saved overnight plan with per-file checks

If the single-writer `--all` plan is already prepared and no rename in that plan has started, you can run the following directly. This includes stopping during either full verification pass before the first rename. Do not prepare the plan again.

```sh
caffeinate -i python3 scripts/photo_pilot.py apply --per-file
```

This mode checks the saved plan, journal, current inventory selection and mount before and after fresh approval. It skips the two full-plan file checks. It still verifies each file's identity, SHA-256, folder and destination immediately before the rename and verifies the resulting path and contents afterward. A problem later in the list can leave earlier files renamed. Keep other writers paused. If the journal contains any rename intent for the current plan, the option refuses to start. Use status and the ordinary recovery steps below.

## 6. Reused camera numbers in different months

After the independent renames finish, preview the additional group from the saved inventory.

```sh
python3 scripts/photo_pilot.py summary --different-months
```

Read `different_months.remaining` for the number of additional candidates before live checks. The preview reads only local state. Each photo must pass every original standalone check except the global video-number exclusion. A same-number sidecar, a shared folder, duplicate evidence or a photo asset identifier still blocks it. Every matching video must have a reliable capture month different from the photo's. Each recognized photo and video clock reading must differ by more than 28 hours and five seconds to allow for opposite timezone offsets and the scanner's companion window. A video already proposed for the photo's folder also blocks that photo. This is a conservative timing heuristic.

With the same inventory, mount and paused writers, prepare only this group.

```sh
caffeinate -i python3 scripts/photo_pilot.py next --different-months --all
```

Preparation checks the matching videos' saved file signatures, checks the selected photos and prints a private review list. It does not change archive files. If a video has changed, stop and investigate. No full inventory is needed. If preparation was interrupted before saving the new plan, repeat the same command. The new candidate checks restart.

After reviewing the plan, use `caffeinate -i python3 scripts/photo_pilot.py apply --per-file` for a fresh single-writer all-files plan. The earlier approval does not carry forward. Only photos in this group are renamed. No videos or sidecars move. Standard status, interruption recovery and separate rollback still apply.

### Investigate unknown video months

Run `python3 scripts/photo_pilot.py summary --exclusions` and read `exclusions.video_diagnostic`. The scope is the `video_unknown_month` photo proposals. A single video can block several photos, and a photo can have several same-number clips. The report counts distinct unknown-month video paths once and counts each photo once. The scanner reports the first date issue per video. A photo gets `mixed_causes` when its clips have different issues.

The clock check uses all matching videos, including those with known months. It reports the first failed check per photo. `all_clocks_separated` means every recognized time comparison exceeded 28 hours and five seconds and the marker and projected-folder checks passed. This does not establish a correct month or authorize a rename. `other_video_actions` covers all videos in Other in the original inventory. `linked_unknown_videos_in_other` covers only the distinct unknown-month videos there involved in these holds.

## 7. Compare remaining sidecar exclusions offline

Run `python3 scripts/photo_pilot.py summary --sidecars` after saving an AAE diagnostic for this inventory. The command checks the diagnostic against the inventory and reports aggregate counts for photos held solely by matching sidecar numbers or by sidecar and video numbers together. Each photo has one outcome. An unresolved sidecar keeps the entire camera number under consideration. For other photos, the report also checks whether a video would still block the rename under the different-month rules.

`timing_leads_point_elsewhere` means that every recognized same-number sidecar has an unopposed timing lead to another file and the photo passed any applicable video check. The evidence is circumstantial. This option never changes eligibility or prepares a plan.

## If interrupted

Keep the private journal at `~/Library/Application Support/SynologyPhotoScan/pilot.sqlite` and any SQLite companion files. Do not edit, relocate or delete them. Keep writers paused. Restore connectivity to the original mount and run status first. The tool stops on changed mount identity, changed files, an occupied reverse destination, two copies or neither path present. Stop for manual reconciliation if any check fails. Do not create a new plan to bypass a failed check.

If status succeeds, review the verified count. Apply can resume remaining moves after fresh approval, or rollback can reverse the verified prefix. Once rollback starts, finish it before preparing another pilot. The journal can recover from a process exit on this Mac. It cannot recover a lost local disk or automatically trust a remounted share with a different device identity.

## 8. Rename photos whose AAE timing leads point elsewhere

Use this opt-in batch only if you accept that timing can suggest the wrong owner. Check the latest offline `summary --sidecars` output first. The expected upper bound is `sidecars.outcomes.timing_leads_point_elsewhere`. Keep uploads and other writers paused.

```sh
caffeinate -i python3 scripts/photo_pilot.py next --aae-elsewhere --all
```

This prepares a photo-only plan from the existing inventory. Every same-number sidecar must have an unopposed timing lead to another file. Likely owners, explicit references, unresolved numbers, and photos failing the applicable video or standalone checks stay out. The pilot checks the file signatures of supporting sidecars, likely owners and same-number videos during preparation and again after approval. These checks cover inventoried files only. If the archive has changed outside the pilot, stop and investigate.

Review the plan before running the following command for a fresh single-writer batch. Confirm only after verifying backup and restore and pausing other writers.

```sh
caffeinate -i python3 scripts/photo_pilot.py apply --per-file
```

The pilot leaves sidecars, likely owners and videos in place. If interrupted, run `python3 scripts/photo_pilot.py status` before retrying and follow the recovery steps above. After completion, `python3 scripts/photo_pilot.py summary --sidecars` reports remaining cases offline.

## 9. Estimate coordinated photo and AAE changes offline

Run `python3 scripts/photo_pilot.py summary --sidecars` and read `sidecars.coordinated`. Each likely original counts as one pair. The hypothetical destinations are the proposed clean photo name and an `IMG_O####.aae` sibling in the same folder. This naming convention is an assumption for the estimate. Recognition by Apple Photos or Synology Photos remains untested.

The report checks inventory conflicts, sidecar holds, unresolved numbers, explicit references and applicable video rules. Each held pair contributes its first blocking reason. The nested `eligible_before_live_checks` is independent of the standalone count. No plan is created. Timing cannot establish ownership with certainty, and live file identities and destination availability still need checking.

## 10. Pilot one photo and its likely AAE sidecar

Use the existing single-writer inventory and journal. Confirm recovery coverage for both roots and keep all writers paused. Timing is circumstantial. The prefix O name is an organizational choice. A visible photo does not establish that an app recognized the edit.

Prepare one pair without changing the archive. The default for this mode is one pair, preferring a photo without a same-number video.

```sh
python3 scripts/photo_pilot.py next --aae-pairs --limit 1
```

Stop if preparation fails. Check both absolute paths and ensure the plan shows the intended photo rename and a sidecar moving from Other into the photo's folder. Run `python3 scripts/photo_pilot.py apply` and review both paths again before entering the approval phrase. Run `python3 scripts/photo_pilot.py status` to verify both operations. Confirm the photo opens in Synology Photos and inspect the sidecar location in Finder.

Test `python3 scripts/photo_pilot.py rollback` and run `status` again. Expect zero of two operations at the proposed names. Both files should be at their original paths. Keep this plan active so the next preparation can reconcile any timestamp changes from rollback.

Each pair uses two sequential renames on the same share. The pilot hashes both files before and after each operation and journals each intent and result separately. It moves the photo first and reverses the sidecar first. The two operations are not atomic. The single-writer overwrite risk applies in both directions.

If interrupted, keep writers paused and run `status`. A partial pair has the photo at its clean name and the edit at its original path. After successful reconciliation, ordinary `apply` resumes a forward batch or `rollback` reverses all completed operations in this plan. Continue interrupted rollbacks with `rollback`. If identity checks fail, preserve the journal and investigate before changing anything.

After validating the pilot, `next --aae-pairs --all` prepares the remaining eligible pairs. Review the private plan before approving. A fresh all-pairs plan supports `apply --per-file` with both members checked together. The offline summary counts one photo per completed pair.

## 11. Rename photos with well-separated video timestamps

Preview the opt-in group with `python3 scripts/photo_pilot.py summary --separated-clocks`. Read `separated_clocks.remaining` for the count before live checks. This uses the saved inventory and journal.

At least one same-number video must have an uncertain capture month. Any known same-month video, same-number sidecar, unusable clock, photo identifier, Live Photo marker checked by the pilot, or video projected into the photo's folder blocks selection. Every recognized photo and video clock comparison must exceed 28 hours and five seconds. The pilot checks individual dates even when an earlier tag already raised a timezone ambiguity. Widely separated timestamps suggest unrelated files but inaccurate device clocks can mislead this test. All other standalone safeguards still apply.

With recovery verified and writers paused, prepare the batch using the existing inventory.

```sh
caffeinate -i python3 scripts/photo_pilot.py next --separated-clocks --all
```

Review the private list. Only same-folder photo renames should appear. The pilot checks supporting video signatures at preparation and again after approval. No video is moved or assigned a date. In single-writer mode another writer can still overwrite or create a destination during a rename.

For a successfully prepared, unstarted single-writer batch, use `caffeinate -i python3 scripts/photo_pilot.py apply --per-file`. Check the offline counts again after completion. If interrupted, run `python3 scripts/photo_pilot.py status` before deciding whether to resume with ordinary `apply` or reverse this plan with `rollback`.

## 12. Preview standalone video relocations offline

Run `python3 scripts/photo_pilot.py summary --video-moves` and inspect `video_moves`. This reads the saved inventory and local journal, including completed photo and AAE operations. It covers only video move proposals in Other. Live Photo reunifications, quarantine and review stay separate.

Each proposal gets one outcome. The preview checks paths, capture month, duplicate and linked-media flags, occupied or competing destinations, possible companions and shared sidecar numbers. Shared numbers are conservative holds for investigation. The name and byte totals cover proposals that passed these offline checks. Bytes describe file sizes, not transfer volume. The summary cannot see unrecorded changes on the share. It creates no execution plan and moves no files.

## 13. Move standalone videos from Other

Keep all other writers paused. Confirm the recovery copy covers both roots, the sample restore worked, and the journal and mount are still available. This opt-in mode inherits the single-writer race described in section 2. A concurrent writer can lose a file between the destination check and rename.

Prepare one small video, preferring an unchanged name. Preparation reads the local inventory and journal, checks live folders, companions, signatures and destination availability, and creates a local plan. No video contents are streamed at this stage.

```sh
python3 scripts/photo_pilot.py next --video-moves --limit 1
```

Stop if preparation fails. Review both absolute paths. Apply only if the prompt says VIDEO MOVES and the source, name and month look right.

```sh
caffeinate -i python3 scripts/photo_pilot.py apply
```

The pilot reads each file for SHA-256 immediately before moving it, records the hash in the journal intent, performs a same-share rename, and verifies identity and SHA-256 at the new path. It never falls back to copying and deleting. Hash progress counts both reads. Check `python3 scripts/photo_pilot.py status` and confirm playback in Synology Photos. Status rereads videos with known hashes. Unstarted videos without hashes receive metadata checks.

For the one-file test, run `python3 scripts/photo_pilot.py rollback`, then `python3 scripts/photo_pilot.py status`. Expect zero of one at the proposed destination and the original file back in Other. Leave the reversed plan selected so preparation can reuse the verified signature.

After the pilot passes, prepare ten videos with `next --video-moves --limit 10`. This includes the reversed pilot if still eligible. Review, apply and check playback. Use `summary --video-moves` for offline counts, including previously applied videos separately from photo renames. For the remaining batch use `next --video-moves --all`, check the private list and use ordinary `apply`. Keep the Mac awake during long operations.

A failure leaves earlier verified moves in place. Keep the journal, run `status` and stop if reconciliation fails. After successful reconciliation, ordinary `apply` resumes forward work or `rollback` reverses the completed portion of the current plan in reverse order. Continue interrupted rollbacks with `rollback`. Both directions check each video immediately before and after moving it.

## 14. Preview Live Photo reunifications offline

Run `python3 scripts/photo_pilot.py summary --live-photos` and inspect `live_photos`. This reads the original inventory and journal, including later standalone video moves. It checks only existing reunification proposals. Each must have a unique still and MOV with a shared content identifier, reciprocal partner records and a compatible capture month. The preview flags conflicting paths and additional files sharing the same stem in either folder.

Read `live_photos.cleanup` for the estimated numbers of pairs already clean, able to drop the numbered suffix, or retaining it. The preview reserves both clean names together. Existing companions, projected conflicts and competing pairs keep the original numbered stem. A held pair stays untouched. The MOV always takes the final still's stem. `previously_applied` counts completed Live Photos separately from standalone photo renames and video moves. Each held pair has one primary reason. The preview does not access the share, prepare a plan, or test playback in Synology Photos.

## 15. Reunite one Live Photo and clean both filenames

Confirm the recovery copy and restore, keep writers paused, and keep the original mount and journal in place. This single-writer operation has the overwrite risk described in section 2. ExifTool must be available. Start with one pair, preferably one needing both operations.

```sh
python3 scripts/photo_pilot.py summary --live-photos
python3 scripts/photo_pilot.py next --live-photos --limit 1
```

Preparation checks both current content identifiers against the inventory, hashes both files and checks both folders. For a numbered pair, review the proposed still rename and MOV relocation. If a clean name is taken at preparation, the still stays put and only the MOV moves, keeping the still's numbered stem. A conflict after preparation stops execution. Stop if preparation fails.

Run `python3 scripts/photo_pilot.py apply` only after checking the plan and the LIVE PHOTOS confirmation phrase. Then run `python3 scripts/photo_pilot.py status`. Expect one complete pair and zero partial pairs. Two operations means the still was renamed and the movie moved. One means the movie moved beside an unchanged still. Check that Synology Photos displays a single playable Live Photo after indexing. A successful filesystem check alone cannot confirm playback.

Test `python3 scripts/photo_pilot.py rollback` and `python3 scripts/photo_pilot.py status`. Check for zero complete and zero partial pairs and both original paths restored. Leave the reversed pilot selected for the next preparation. The next batch can use `next --live-photos --limit 10`. The limit counts pairs. For a fresh `--all` plan, review the private path list and use `apply --per-file` to check each pair at execution time.

The still rename and MOV relocation are separate journaled operations. Rollback returns the MOV first. If interrupted, run `status` and stop on any failed reconciliation. After a successful status check, use ordinary `apply` to finish forward work or `rollback` to reverse the completed portion of this plan. Finish an interrupted rollback with `rollback`.

### Investigate held standalone videos

Run `python3 scripts/photo_video_holds.py` from the repository root. This reads the local inventory, journal and available purge receipts. It prints aggregate counts only. Each video has one primary outcome. Evidence, missing-clock formats and name matches can overlap. A journaled sidecar indicates a completed relocation, without proving ownership. Clock separation uses every recognized reading and allows 28 hours plus five seconds for timezone uncertainty. This diagnostic never changes move eligibility or reads the mounted archive.

For videos held solely by relocated sidecars, `relocated_sidecar_checks` follows the paired photo in the operation journal. The `all_separated` count requires a different capture month and separated clocks for every matching photo, including other photos sharing the camera number. It is a diagnostic count only.

### Move videos held only by relocated sidecars

Keep writers paused. Run `python3 scripts/photo_pilot.py next --relocated-sidecars --limit 1` to prepare one video. The selector uses the journaled pairs and all matching photo clocks described above. It excludes ordinary video candidates. Review the paths, then use `caffeinate -i python3 scripts/photo_pilot.py apply` and `python3 scripts/photo_pilot.py status`. The standard video verification and rollback commands apply. Only the video moves. For the remaining batch replace `--limit 1` with `--all` after checking the pilot. Live checks can stop the batch if new companions appear.

The `missing_companion_details` section covers source-companion holds whose primary outcome is a missing clock. Each distribution counts videos once. For suffix-only matches, it compares the proposed video basename with the source image basenames and counts remaining source videos sharing that normalized stem. A suffix difference alone cannot rule out a companion. These results never authorize moves.

### Targeted companion metadata check

`python3 scripts/photo_video_metadata.py` reads the mounted share. It is scoped to the current 96 missing-clock source holds and 93 distinct candidate stills. A changed cohort size or mismatched mount stops the run. It checks file signatures and uses ExifTool to inspect selected fields, including embedded video metadata. Output contains aggregate counts only. The routine does not persist metadata or change eligibility. Duration buckets and dimension differences are descriptive. Missing markers do not rule out an association, and a software tag alone cannot establish provenance.

### Pilot a longer video held by an undated source image

With uploads and other writers paused, use `python3 scripts/photo_pilot.py next --long-videos --limit 1`. This reads current metadata until one candidate passes. Every duration reported must exceed 10 seconds. The pilot rejects known Live Photo markers, additional links and unexpected source companions. An image can still be related despite these checks. Only the video moves. The matching images remain in Other.

Review the prepared paths with `python3 scripts/photo_pilot.py status` and approve with `caffeinate -i python3 scripts/photo_pilot.py apply`. Verify status and playback before preparing more. After a successful pilot, replace `--limit 1` with `--all` to prepare the remaining qualifying videos. The original duration count is an upper bound. The usual video SHA-256 checks and rollback apply.

### Remaining standalone video groups

Use one mode at a time with writers paused. Prepare one with `python3 scripts/photo_pilot.py next --medium-videos --limit 1`. This requires every reported duration to be over five and at most ten seconds, with the same metadata and source image checks as the longer videos. Duration and absent markers cannot prove ownership.

Use `--clock-videos` separately for videos whose known companion clocks are all more than 28 hours and five seconds apart from the video clocks. A destination image with the exact proposed stem blocks this mode. Both folders are checked for unexpected or changed companion images. Keep the distinct image names intact during later rename work.

For each group review paths, approve with `caffeinate -i python3 scripts/photo_pilot.py apply` and check `python3 scripts/photo_pilot.py status`. Check playback before preparing more with the same mode and `--all`. Only videos move. Standard SHA-256 and rollback procedures apply.
