---
name: synology-generate-previews
description: Generate missing Synology Photos previews and fix broken HEIC, MOV and MP4 thumbnails in connected Chrome. Use for full-library runs, individual formats, scoped folders or browse-only requests.
---

# Synology Photos previews

Before each run, reread this file and the relevant workflow from disk. Start with fresh controller state and reload any helpers you use.

Use the signed-in Synology Photos tab in Chrome with Image Assistant running and enabled. Keep the Mac awake. Work in the authorized space. No Python, mounted share or preliminary audit is needed.

Treat “image previews for all my content” as a full run across all three supported formats, including video thumbnails. Continue automatically between searches without requesting a format or applying sample limits unless the user asks for a narrower run.

## Run one pass per format

- By default search for `.heic`, then `.mov`, then `.mp4`. Honor explicit formats and subsets. Photos only means HEIC. Videos only means MOV then MP4. Apply limits across the request unless explicitly specified per format.
- Replace the previous search in the top bar. Submit one extension at a time. Open the full results grid, wait for the new results and start at the top. Skip explicitly empty results. Keep folder, date and item restrictions. Use scoped folder view when search cannot enforce them.
- Scroll with a row of overlap. Let Image Assistant generate previews as you go. No total count, filename lookup or media ID is required. Ignore visible mismatched extensions. At the bottom allow lazy loading to settle. Reset grid state before the next search.
- **Default repair** When a thumbnail still shows an explicit preview error after loading settles, select it directly, use Generate Preview once and watch it render in place. Keep scrolling without refreshing. Allow up to 30 seconds for photos and 60 seconds for video thumbnails. Skip healthy, slow or ambiguous items. Report uncertain submissions without retrying them. A playback issue alone does not establish a broken thumbnail.
- **Browse only or audit** Never select tiles or invoke Generate Preview. Automatic generation may still occur while browsing.

Read [the repair workflow](references/repair.md) for selection and verification, or [browse-only guidance](references/browser-workflow.md) for passive runs. Prefer direct visual repair for every format. The scripted helpers are optional.

Never change originals, metadata or settings. Never select entire folders or use Select All. Preserve existing user selections. Keep filenames, identifiers and URLs private. Leave the tab open.

## End-of-run report

Keep a short note per format across searches and reconnects. Report which formats were scanned, whether each reached the settled bottom, confirmed empty results, and any skipped or interrupted passes. Mention browser automation issues and remaining visible failures.

Separate verified repairs (the same broken thumbnail visibly loaded after submission) from uncertain outcomes (an action was attempted but the result could not be confirmed). A click, notification or disappearing error alone is insufficient. If uncertain, never retry automatically.

Prefer a qualitative summary. Include repair totals only when every action was tracked exactly once and each claimed success was verified. Omit counts, including zero, if records are incomplete, reset, mixed with untracked visual actions or inconsistent with observations. Never infer run totals from controller counters or remaining broken tiles.
