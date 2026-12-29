# Chrome workflow

Use the existing authenticated Synology Photos tab. Keep Image Assistant enabled. Before manual repairs, explain once that [regenerating previews can trigger recognition and change album groupings](https://kb.synology.com/en-global/DSM/help/SynologyPhotos/managing_photos?version=7).

## Direct visual workflow

1. Submit one extension at a time in the top bar. Open the full results in the authorized space and wait for the new grid to settle. Respect narrower filters or use the specified folder. Never clear a user's selection.
2. Scroll with a row of overlap. In browse-only or audit mode, leave all selection controls and manual generation commands alone. A requested sample simply limits the pass.
3. For repairs, use the persistent preview error on the tile. A loading placeholder, timeout, generic network error or playback issue is insufficient. Start with an empty selection, select only the broken tile and invoke **Generate Preview** once. Clear only your own selection if needed.
4. Stay in place. Verify the thumbnail actually renders and the error clears. If the grid jumps or verification times out, record the uncertainty and never resubmit that attempt. Resume only when the scope and position are clear. Never reload to verify.
5. Pause at the bottom for lazy loading. Continue if the grid grows. Distinguish an explicitly empty result from a stalled grid. Preserve per-format notes across searches and reconnects. Follow the reporting rules in SKILL.md.

## Optional helpers for reliable grids

Use these only when the live markup supports them. Keep controller state in memory. See [folder selectors](dom-contract.md). For search, supply the visible query and space selectors and current extension. Use a stable tile key when available. Switch to visual checks for ambiguous tiles.

- Use `searchQueries()` in `scripts/formats.mjs` for the default order or pass the requested subset.
- Use `readSearchViewport(tab, selectors)` or `readFolderViewport(tab, breadcrumbSelector)` from `scripts/read-viewport.mjs`. The search reader returns a scope key as `folder` and a null total.
- In `scripts/preview-repair.mjs`, use `createBrowsePass(folder, total, extension)` for passive browsing or `createRepairPass(folder, total, {scope: "folder", extension})` for the whole authorized grid. Use an explicit list of media IDs for item-specific scope. Start fresh for every search or folder.
- Call `createGridRunner(session, {read, scroll})` from `scripts/grid-runner.mjs` with a fresh viewport reader and grid-only scroll action. Repeat the returned function on checkpoints. On repair, inspect `session.nextGroup()`. Confirm the persistent preview-specific token with `confirmMarker`. Recheck `stillFailed` before selection and `checkSelection` after each click. Use singles unless every selected tile is verifiable. Call `beginGroup` with the intended and selected keys and fresh folder, total and view immediately before submission. Skip recovered tiles with `skip`.
- Run the same runner to verify in place. Restore a displaced grid only by the reported relative offset after confirming scope. Stop on unresolved stalls. Finish at `bottom-observed` for search or `complete` for scoped work. Controller counters cover one session only and exclude direct actions.
