---
name: synology-repair-previews
description: Fix broken Synology Photos previews in connected Chrome. Regenerate confirmed failures as they appear and verify each repair. Also supports a report-only scan when explicitly requested.
---

# Synology Preview Repair

**Repair as you go.** When the user asks to fix broken previews in a specified scope, start in that scope and fix confirmed failures on each screen before scrolling. No preliminary audit, candidate report, second approval of the same scope, or final rescan is needed. Use an audit only when the user asks to inspect or report without repairing.

## Run

- Keep Synology Image Assistant running and its extension enabled. Reuse the signed-in Synology Photos tab in Chrome. Keep settings unchanged. [Image Assistant can generate previews while browsing](https://kb.synology.com/en-au/DSM/tutorial/Quick_Start_Synology_Image_Assistant).
- Read [the browser workflow](references/browser-workflow.md) before using Chrome. Use one pass per requested folder. Check the folder count as you scroll to catch missing sections. Ask about scope only when genuinely unclear. Never expand from a test folder to a whole library without authorization.
- Only invoke **Generate Preview** on approved items still showing a specific preview error on a fresh check. Skip healthy, recovered, slow or ambiguous thumbnails. Start with one pilot unless the user already confirmed success. For an approved batch, group up to eight failures visible together when exact selection is verifiable. Verify every attempted repair before moving on. Never repeat an uncertain submission.
- **Verify in place.** Keep the same tab and grid position. Call the same runner after submission to check the updated tiles. Never reload the page, reopen the folder or replay earlier scrolls to verify a repair.
- When explicitly asked for a dry run or audit only, browse without selections or manual generation commands. For broad generation of missing previews after an import, use `synology-generate-previews`.

## Boundaries and results

Never modify originals or metadata, select entire folders, use Select All, download, upload, or inspect credentials, private URLs, tokens, storage or cookies. Keep names, IDs and evidence in memory.

Give a brief progress update during longer runs. Finish with the number fixed and any unresolved items or scope gaps. Omit healthy counts and audit tables unless requested. A verified thumbnail alone cannot establish that the large viewer image renders. Leave the Photos tab open.
