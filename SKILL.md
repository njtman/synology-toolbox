---
name: synology-generate-previews
description: Safely traverse existing Synology Photos year/month folders in a connected Chrome browser so Synology Image Assistant can generate missing HEIC, HEIF, and HEVC previews. Use when a user wants to process an imported Synology Photos library, resume preview generation, work around the 120-item Generate Preview limit, diagnose incomplete thumbnail traversal, or report broken media without modifying originals.
---

# Synology Generate Previews

Use the user's authenticated Chrome session to expose every media tile to Synology Image Assistant. Traverse folders conservatively, verify every item against Synology's folder count, and never modify originals.

## Required setup

- Use the Browser skill and select Chrome explicitly. Do not substitute the in-app browser.
- Require Synology Photos to be signed in in that Chrome profile.
- Require Synology Image Assistant to be installed and enabled in the same Chrome profile.
- Ask the user to keep the Mac plugged in, awake, unlocked, and Chrome open. Do not promise progress while the screen is locked or the Mac is asleep.
- Start in a year or month folder. Ask for a starting point only when it cannot be inferred safely.

Read [references/browser-workflow.md](references/browser-workflow.md) before controlling Synology Photos. Read [references/dom-contract.md](references/dom-contract.md) when selectors fail or Synology's UI differs from the documented structure.

## Safety boundary

Only navigate folders and scroll the photo grid. Never select, delete, move, copy, rename, rotate, download, upload, generate previews manually, change a folder cover, or alter metadata. Avoid opening individual media. If a lightbox opens accidentally, use its Back control and resume the current month from the top.

Do not inspect or persist cookies, storage, credentials, NAS tokens, or private URLs. Do not include personal filenames in the skill package or source control. Reporting filenames explicitly marked broken is acceptable in the live task unless the user asks for redaction.

## Run the workflow

1. Connect to the user's Chrome browser and reuse the existing Synology Photos tab.
2. Confirm the target year/month and read the folder total from `[data-testid="folder-wall-footer"]`.
3. Load `scripts/preview-scanner.mjs` from this skill directory into the persistent JavaScript browser-control session.
4. Create a new scan state for the month with `createScanState(year, month, total)`.
5. Call `runMicroBatch(tab, state)` repeatedly. Each call examines at most three positions and uses overlapping 600-pixel scrolls.
6. Report a concise checkpoint at least every 60 seconds during large folders.
7. Continue only when all fully visible target previews are loaded or explicitly broken. Never treat an ordinary timeout as a broken file.
8. Mark a folder complete only when `summary.done` is true and `seen === total`.
9. Record loaded target previews, explicitly broken targets, and non-target media counts. Reset state before opening the next month.
10. If a folder stalls, follow the recovery procedure instead of guessing completion.

Example module loading pattern; replace `<skill-directory>` with this skill's absolute directory:

```js
var scanner = await import("file://<skill-directory>/scripts/preview-scanner.mjs");
globalThis.previewState = scanner.createScanState(2024, "08", 1044);
var checkpoint = await scanner.runMicroBatch(synologyTab, globalThis.previewState);
nodeRepl.write(checkpoint);
```

Keep each browser-control call bounded. Do not run an entire large year in one call.

## Completion and handoff

For each month, report the folder total, loaded HEIC/HEIF/HEVC count, broken target count, and other-media count. At the end, report the exact completed range and any unprocessed folders or blockers. State that originals were not modified.

Leave the Synology tab open for the user. If browser tab finalization is supported, preserve it with handoff status after all browser actions are finished.
