# Synology Photos DOM contract

These selectors were observed in Synology Photos folder view. Treat them as a compatibility contract to verify at runtime, not as permanent product APIs.

| Purpose | Selector or pattern |
| --- | --- |
| Photo-grid scroll viewport | `[data-testid="list-root-wrapper"]` |
| Media tile | `[data-testid="file-clickable-area"]` |
| Media filename | `.synofoto-item-folder-item-name` |
| Stable media ID | Direct child class `file-draggable-zone-<id>` |
| Preview image | `img[data-testid="item-image"]` |
| Loaded preview | Image is complete, has `naturalWidth > 0`, and class contains `loaded` |
| Broken preview | Descendant class matches `image-error`, `broken`, `load-fail`, or `failed` |
| Folder total | `[data-testid="folder-wall-footer"]` with text such as `177 items` |
| Main folder tile | `[data-testid="folder-click-area"]` |
| Breadcrumb link | `button.synofoto-breadcrumbs-link` |
| File-tree viewport | `.synofoto-filetree-scroll` |
| File-tree folder name | `.synofoto-filetree-folder-name` |
| Lightbox back button | `button.synofoto-lightbox-toolbar-left-button` |

## Visibility rule

Calculate intersection against the photo-grid viewport, not the browser window. Process a tile only when at least 85% of its area is inside that viewport. This prevents waiting forever on a bottom row that is visually present but not sufficiently exposed to trigger Image Assistant.

## Identity and totals

Use the numeric suffix from `file-draggable-zone-<id>` as the primary identity. Fall back to the filename only if no ID exists. Track all visible media toward the folder total, but wait only for HEIC, HEIF, and HEVC targets. Report other media separately.

## Compatibility failure

Stop and inspect the DOM when a required selector is absent. Do not compensate with blind coordinate clicking or assume that an empty result means an empty folder. Update this contract and the scanner together after confirming a Synology UI change.
