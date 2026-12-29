# Fix previews in one pass

## Connect once

- Use documented Chrome controls in the existing authenticated Synology Photos tab. Keep Image Assistant enabled and the Mac awake, unlocked and connected to power. Avoid screenshots when focused DOM reads suffice. Never inspect private URLs, storage or network requests.
- Confirm the requested folder and format from context. For folder runs only, use the folder grid (`[data-testid="folder-click-area"]`) and year breadcrumb (`button.synofoto-breadcrumbs-link`) for navigation. Never click the photo grid for focus.
- For folder runs only, verify the full visible breadcrumb including the month, and the count in `[data-testid="folder-wall-footer"]`. Read both with the tiles in one DOM call. If local markup differs, adapt using visible evidence. Never substitute a saved path or total for a live check.
- Prefer selecting and watching the broken tile directly in Chrome. For optional automation, use this skill's `scripts/read-viewport.mjs`, `scripts/preview-repair.mjs` and `scripts/grid-runner.mjs` as `scanner`, `repair` and `runner` in the controller where supported. When imports are unavailable, implement equivalent in-memory checks with documented controls. Keep decisions outside the page. Use bounded controller loops and follow required browser observations after each action.

## Bounded search test

For an explicitly requested read-only sample, start at the top of the current extension search in the approved space. Use this procedure instead of the full-result reader. No selections, Generate Preview, downloads, lightbox, or folder traversal. Image Assistant may still generate previews while browsing.

1. Inspect visible grid markup. Check one tile by hovering for a filename tooltip and inspect user-facing title, alt and accessible labels. Report which source works. Only count actual filenames and independently confirmed media IDs. Never infer either from a tile key. Check whether a total is visible, but continue if absent.
2. Import `scripts/search-sample.mjs` and create `const observe = createSearchSample(500, extension)` once, reducing the limit if requested. Use a focused DOM read adapted to the actual search UI. Pass `observe({query, space, items, scrollTop, bottom, loading})` every position. Verify the visible active query and space each time. Include at least 85% visible tiles in grid order with `{tileKey, loaded, broken, name, mediaId}`. Use the observed unique tile key as a string, never a position or URL. Leave unavailable names and media IDs null. Require decoded thumbnails for loaded and visible specific error markers for broken. Keep identifiers in controller memory.
3. Wait for lazy loading to settle, up to 30 seconds. On scroll, advance within the grid with a full visible row of overlap. Stop on errors, limit, or observed bottom. Report partial counts if stopped. Never restart a stalled run automatically. Report only aggregate counts, elapsed time and evidence availability. These are distinct observed tile keys, potentially recycled by the UI. A marker is unvalidated until checked against a known failure. Never claim unique files, verified repairs or full search coverage from this test.

## Track outcomes across passes

For each requested format record whether it was scanned, reached the settled bottom, returned explicitly empty results or stopped early. Preserve observations across format changes. Note persistent failures, submissions whose outcome could not be confirmed and any browser issues. A confirmed repair requires seeing that same thumbnail render after the command. Summarize these outcomes separately.

Controller progress belongs to one session. Visual actions bypass it and fresh sessions reset it. Never sum checkpoints or use the final checkpoint as a run total. If the controller reports no activity after visible actions, omit the count and flag the tracking discrepancy. Only report a number when complete, deduplicated verification records support it.

## Search pass

Use `searchQueries(requested)` from `scripts/formats.mjs` for the ordered searches. Omit the argument for all three. For each query define `const extension = query.slice(1)` and set `selectors.extension = extension` before reading. Start a fresh session and runner each time. Use the same extension for the reader and session. Allow 60 seconds for video repair verification.

Use the top search field once. Enter the current extension, submit and open all matching media, including results beyond any suggestions or grouped highlights. Confirm the authorized space and any requested filters, check for an empty selection, wait for settled results and start at the top. Keep the tab, query, ordering and filters fixed. An explicit empty result requires no scrolling. Never infer zero from a loading screen.

Use visible evidence for `selectors.query` (committed query) and `selectors.scope` (stable space or results heading). Adapt `selectors.grid` if needed. No count, filename, hover or prior audit is required. Use the available tile ID, setting `selectors.keyAttribute` to the observed tile attribute if needed. For selection use only a key that stays attached to the same item during selection and redraw, never a grid position. Skip ambiguous failures and continue. If the grid differs, use equivalent visible checks. Report reaching the settled bottom, without claiming a complete inventory.

**Direct visual workflow (default for search).** Scroll with a row of overlap. When a visible preview error persists after loading settles, use that tile’s own selection control with no prior selection. Invoke Generate Preview once while only that broken tile is selected. Watch it render without navigating away. If the grid changes unexpectedly or the result stays uncertain, report it as unverified and never repeat the submission. Continue to the settled bottom. No identifiers, totals or filename lookup required. The scripted instructions below are optional optimizations for grids with reliable tile keys.

Use the same session and runner below. Replace the folder reader with `const read = () => scanner.readSearchViewport(tab, selectors)`, then initialize `const { folder, total } = await read()` once before creating the session. Here `folder` is the search scope key and `scope: "folder"` covers that authorized result grid. Use this reader for every subsequent check including selection and verification. Never reset the session between dates. Stop on scope or query changes. Keep total null throughout search. Leave partial or unverified work clearly reported.

## Start at the top

Repair only within the requested scope. Honor narrower limits. Explain once that [manual regeneration can rerun recognition and change album groupings](https://kb.synology.com/en-global/DSM/help/SynologyPhotos/managing_photos?version=7). No separate audit or sample files are necessary.

```js
// For an approved folder of media. Substitute the requested extension.
// For specific items use an array of approved numeric ID strings instead of "folder".
const session = repair.createRepairPass(folder, total, { scope: "folder", extension });
// Folder runs only. For search use the reader defined above.
// const read = () => scanner.readFolderViewport(tab, breadcrumbSelector);
const runBatch = runner.createGridRunner(session, { read, scroll: scrollGrid });
const step = await runBatch(); // Repeat in the same controller while work remains.
```

Use `groupSize: 1` for individual repairs. For an initial pilot, submit just one item and verify it before scaling up. Honor a previously confirmed pilot. If the request explicitly limits work to a single pilot, stop after that item.

For **report-only** requests substitute `repair.createRepairAudit(folder, total, extension)` and never select or submit. The same runner then visits all positions without stopping for repair.

## Follow the runner

- `checkpoint` — continue the same runner. It covers up to 12 positions or about ten seconds per call. Use `scrollGrid(pixels)` for a vertical scroll within the verified grid. Keep a full row of overlap. Inspect tiles at least 85% visible. Advance immediately on ready tiles and retry loading tiles from 200 ms up to two seconds apart for at most 30 seconds.
- `repair` — stay at `step.resumeTop` and handle `session.nextGroup()` below. Do not scroll on to finish counting the folder first.
- `verify` — call the same `runBatch()` again. It polls the live grid for all outstanding IDs together, starting immediately and backing off from 200 ms to two seconds. Never reload, select again or scroll past unverified items.
- `verification-stalled` — after 30 seconds for photos or 60 seconds for videos, stop in place. Report the uncertain outcome. A stale grid cannot establish whether the job failed. Never automatically resubmit. A later check can read the same tiles again with the same runner.
- `restore-position` — if Synology itself moved the grid, confirm the folder and empty selection, then use one relative grid scroll of `step.restoreBy` pixels. Resume with the same runner. Stop if the saved position cannot be restored. Never retrace the folder from the top or identify items by position alone.
- `bottom-observed` — finish the search pass.
- `complete` — move to the next approved folder or finish. A specific ID list can finish as soon as all requested items are accounted for. Only `summary.covered` indicates full folder coverage for a repair pass. No additional full pass is needed. A verified marker may be reused with `session.forFolder(newFolder, newTotal, { scope: "folder" })` only for another approved folder of the same format and UI.
- `incomplete-bottom` — allow pagination, then retry the same position. If coverage stays short, the grid stalls or the folder changes, stop and report the gap and verified repairs. Never restart a submitted job. Never claim full coverage unless all items were seen.

## Repair the current screen

1. Keep IDs private. Use a new `read()` to verify the same tile key and preview-specific error on each queued tile. For the first confirmed failure, identify its exact visible error class in `errorTokens` and compare with working thumbnails of that format. Call `session.confirmMarker(id, token, folder, total, view)` using fresh values. An unloaded image, timeout, generic failure, unsupported format, network issue or missing assistant is insufficient. For an unsubmitted item that recovered or cannot be confirmed, call `session.skip(id)` and continue. Never skip a submitted item.
2. Require an empty selection. Use `session.stillFailed(id, folder, total, view)` before selecting each item. Restrict the group to confirmed, co-visible IDs. Use each tile's own selection control. After each click re-read the grid and full selection. Verify the global count and call `session.checkSelection(intendedSoFar, selectedIds, folder, total, view)`. Use singles if multiple selections cannot be verified. Never use ranges, blind clicks or a count alone.
3. Verify the exact **Generate Preview** command applies to the whole selection. Immediately before invoking it call `session.beginGroup(ids, selectedIds, folder, total, view)` on fresh evidence. Stop on any mismatch. Invoke once. Clear only the selection you made if it remains.
4. Once the command is accepted and the selection is clear, call `runBatch()` on the same page. It calls `session.verifyVisible(folder, total, view)` on each fresh read. Each submitted ID must show a matching filename when available, a decoded and loaded thumbnail and no error. Neither a job notification nor a disappearing error alone counts. The runner advances from the current screen only once every submitted thumbnail passes. Do not reload or navigate to force a redraw.
5. When larger images were affected, have the user confirm the initial pilot renders before scaling up, unless already confirmed. Follow the per-format reporting rules above. Keep raw controller output private.
