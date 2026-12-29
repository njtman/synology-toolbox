# Fix previews in one pass

## Connect once

- Use documented Chrome controls in the existing authenticated Synology Photos tab. Keep Image Assistant enabled and the Mac awake, unlocked and connected to power. Avoid screenshots when focused DOM reads suffice. Never inspect private URLs, storage or network requests.
- Confirm the requested folder and format from context. Use the folder grid (`[data-testid="folder-click-area"]`) and year breadcrumb (`button.synofoto-breadcrumbs-link`) for navigation. Never click the photo grid for focus.
- Verify the full visible breadcrumb including the month, and the count in `[data-testid="folder-wall-footer"]`. Read both with the tiles in one DOM call. If local markup differs, adapt using visible evidence. Never substitute a saved path or total for a live check.
- Use this skill's `scripts/read-viewport.mjs`, `scripts/preview-repair.mjs` and `scripts/grid-runner.mjs` as `scanner`, `repair` and `runner` in the controller where supported. When imports are unavailable, implement equivalent in-memory checks with documented controls. Keep decisions outside the page. Use bounded controller loops and follow required browser observations after each action.

## Start at the top

A request to fix broken previews in a folder authorizes the targeted repair in that folder. Honor narrower limits. Explain once that [manual regeneration can rerun recognition and change album groupings](https://kb.synology.com/en-global/DSM/help/SynologyPhotos/managing_photos?version=7). No separate audit or sample files are necessary.

```js
// For an approved folder of HEIC photos. Substitute the requested extension.
// For specific items use an array of approved numeric ID strings instead of "folder".
const session = repair.createRepairPass(folder, total, { scope: "folder", extension: "heic" });
const read = () => scanner.readFolderViewport(tab, breadcrumbSelector);
const runBatch = runner.createGridRunner(session, { read, scroll: scrollGrid });
const step = await runBatch(); // Repeat in the same controller while work remains.
```

Use `groupSize: 1` for individual repairs. For an initial pilot, submit just one item and verify it before scaling up. Honor a previously confirmed pilot. If the request explicitly limits work to a single pilot, stop after that item.

For **report-only** requests substitute `repair.createRepairAudit(folder, total, "heic")` and never select or submit. The same runner then visits all positions without stopping for repair.

## Follow the runner

- `checkpoint` — continue the same runner. It covers up to 12 positions or about ten seconds per call. Use `scrollGrid(pixels)` for a vertical scroll within the verified grid. Keep a full row of overlap. Inspect tiles at least 85% visible. Advance immediately on ready tiles and retry loading tiles from 200 ms up to two seconds apart for at most 30 seconds.
- `repair` — stay at `step.resumeTop` and handle `session.nextGroup()` below. Do not scroll on to finish counting the folder first.
- `verify` — call the same `runBatch()` again. It polls the live grid for all outstanding IDs together, starting immediately and backing off from 200 ms to two seconds. Never reload, select again or scroll past unverified items.
- `verification-stalled` — after 30 seconds of checks, stop in place. Report how many items remain unverified. A stale grid cannot establish whether the job failed. Never automatically resubmit. A later check can read the same tiles again with the same runner.
- `restore-position` — if Synology itself moved the grid, confirm the folder and empty selection, then use one relative grid scroll of `step.restoreBy` pixels. Resume with the same runner. Stop if the saved position cannot be restored. Never retrace the folder from the top or identify items by position alone.
- `complete` — move to the next approved folder or finish. A specific ID list can finish as soon as all requested items are accounted for. Only `summary.covered` indicates full folder coverage for a repair pass. No additional full pass is needed. A verified marker may be reused with `session.forFolder(newFolder, newTotal, { scope: "folder" })` only for another approved folder of the same format and UI.
- `incomplete-bottom` — allow pagination, then retry the same position. If coverage stays short, the grid stalls or the folder changes, stop and report the gap and verified repairs. Never restart a submitted job. Never claim full coverage unless all items were seen.

## Repair the current screen

1. Keep IDs private. Use a new `read()` to verify the same ID, name and preview-specific error on each queued tile. For the first confirmed failure, identify its exact visible error class in `errorTokens` and compare with working thumbnails of that format. Call `session.confirmMarker(id, token, folder, total, view)` using fresh values. An unloaded image, timeout, generic failure, unsupported format, network issue or missing assistant is insufficient. For an unsubmitted item that recovered or cannot be confirmed, call `session.skip(id)` and continue. Never skip a submitted item.
2. Require an empty selection. Use `session.stillFailed(id, folder, total, view)` before selecting each item. Restrict the group to confirmed, co-visible IDs. Use each tile's own selection control. After each click re-read the grid and full selection. Verify the global count and call `session.checkSelection(intendedSoFar, selectedIds, folder, total, view)`. Use singles if multiple selections cannot be verified. Never use ranges, blind clicks or a count alone.
3. Verify the exact **Generate Preview** command applies to the whole selection. Immediately before invoking it call `session.beginGroup(ids, selectedIds, folder, total, view)` on fresh evidence. Stop on any mismatch. Invoke once. Clear only the selection you made if it remains.
4. Once the command is accepted and the selection is clear, call `runBatch()` on the same page. It calls `session.verifyVisible(folder, total, view)` on each fresh read. Each submitted ID must show the same filename, a decoded and loaded thumbnail and no error. Neither a job notification nor a disappearing error alone counts. The runner advances from the current screen only once every submitted thumbnail passes. Do not reload or navigate to force a redraw.
5. When larger images were affected, have the user confirm the initial pilot renders before scaling up, unless already confirmed. Report only the repair count and any skips, uncertain submissions or coverage gaps. Keep raw controller output private.
