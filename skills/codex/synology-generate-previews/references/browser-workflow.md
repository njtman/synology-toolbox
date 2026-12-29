# Browser workflow and recovery

## Preflight

1. Follow the available browser control documentation. Use the installed Browser skill when available.
2. Select Chrome explicitly and read its complete browser documentation when required.
3. Reuse the authenticated Synology Photos tab. Never expose its URL because it may contain a session token.
4. Keep Image Assistant running with its Chrome extension enabled.
5. Warn that macOS lock or sleep can suspend visible rendering, browser control, or Image Assistant.

## Search pass

Use `searchQueries(requested)` from `scripts/formats.mjs` for the ordered searches. Omit the argument for all three. For each query define `const extension = query.slice(1)` and set `selectors.extension = extension` before reading. Start a fresh session and runner each time. Use the same extension for the reader and session. Allow 60 seconds for video repair verification.

Use the top search field once. Enter the current extension, submit and open all matching media, including results beyond any suggestions or grouped highlights. Confirm the authorized space and any requested filters, check for an empty selection, wait for settled results and start at the top. Keep the tab, query, ordering and filters fixed. An explicit empty result requires no scrolling. Never infer zero from a loading screen.

Use visible evidence for `selectors.query` (committed query) and `selectors.scope` (stable space or results heading). Adapt `selectors.grid` if needed. No count, filename, hover or prior audit is required. Use the available tile ID, setting `selectors.keyAttribute` to the observed tile attribute if needed. Never select items during browse-only runs. Skip ambiguous failures and continue. If the grid differs, use equivalent visible checks. Report reaching the settled bottom, without claiming a complete inventory.

Load this skill's `scripts/preview-scanner.mjs` as `scanner`. Initialize once with `const state = await scanner.createSearchState(tab, selectors)`. Repeat `await scanner.runMicroBatch(tab, state)` and return only compact summaries. Each step leaves a row of overlap. For `wait-for-search-grid`, wait briefly and retry the same position for up to 30 seconds. For stalled pagination or a changed scope stop with the last confirmed count. Never refresh or restart by month. Finish at the settled bottom. The folder recovery instructions below apply only to folder runs.

## Folder navigation

- Prefer the main folder grid for month selection: `[data-testid="folder-click-area"]`.
- Use the breadcrumb year button to return from a month to its year.
- Use `.synofoto-filetree-scroll`, press `End`, and select `.synofoto-filetree-folder-name` when switching years.
- Do not click the photo-grid wrapper merely to focus it; that can open a media lightbox.
- After opening a month, read its total from `[data-testid="folder-wall-footer"]` and create fresh state.

## Scanning cadence

- Call `runMicroBatch` with its defaults: three positions, 600-pixel moves, and 1.2-second settling.
- The scanner waits in three-second increments for fully visible target previews, up to 30 seconds per position.
- A pending timeout means pause and recheck. It does not prove that a file is broken.
- Only Synology's explicit error/broken DOM state counts as broken.
- Report checkpoints at least every 60 seconds. For large folders, report the current `seen/total` and broken count.

## Recovery

### End reached before folder total

The virtual grid may be incomplete or pagination may have stalled.

1. Wait for any loading indicator and rerun a micro-batch.
2. If the scroll height and item count remain unchanged, refresh Chrome.
3. Reopen the same month.
4. Restart that month from the top with a new state object.
5. Never carry media IDs between months.

### Many tiles fail to render

Refresh the Chrome tab and restart the current month. Do not continue with a suspiciously small rendered set merely because the scrollbar reached its temporary end.

### Accidental lightbox

Use `button.synofoto-lightbox-toolbar-left-button` to return. Restart the current month from the top because the click may have changed focus and scroll position.

### Chrome disconnects

Reconnect to the same explicit Chrome family. Obtain a fresh tab binding from the existing browser binding. Ask the user to reopen or sign in only when the authenticated tab is no longer available.

### Screen-recording permission prompt

Explain that macOS may request Screen Recording when browser control reconnects through coordinate-based computer interaction. DOM-only browser operations should be preferred. Do not request or change macOS permissions without the user's approval.

## Browse-only report

List the formats scanned, the bottom status for each, unresolved thumbnail errors and browser issues. Distinguish explicitly empty searches from interrupted runs. Automatic generation during scrolling cannot establish a verified manual repair count.

## Folder completion criteria

A month is complete only when:

- `summary.done` is true;
- `summary.seen` equals Synology's reported folder total;
- no fully visible target tile remains pending;
- broken targets were recognized from explicit Synology DOM state.

Finalize the Chrome tab for handoff only after all browser work is finished.
