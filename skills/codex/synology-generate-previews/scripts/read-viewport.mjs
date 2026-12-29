import { searchQuery } from "./formats.mjs";
export async function readViewport(tab, breadcrumbSelector = null) {
  return tab.playwright.evaluate((selector) => {
    const search = typeof selector === "object" && selector !== null ? selector : null;
    const visible = (css) => Array.from(document.querySelectorAll(css))
      .filter(node => node.getClientRects().length && node.checkVisibility?.() !== false);
    const unique = (css) => {
      const matches = visible(css);
      if (matches.length !== 1) throw new Error("Ambiguous search scope or count.");
      return matches[0];
    };
    const wrapper = search ? unique(search.grid || '[data-testid="list-root-wrapper"]') : document.querySelector('[data-testid="list-root-wrapper"]');
    if (!wrapper) {
      return { error: "missing-list-root-wrapper", items: [] };
    }

    const viewport = wrapper.getBoundingClientRect();
    const items = [];
    let tileHeight = 0;
    const visibleInGrid = (element) => {
      if (!element.getClientRects().length || !element.checkVisibility?.({
        opacityProperty: true, visibilityProperty: true,
      })) return false;
      const box = element.getBoundingClientRect();
      return box.width > 0 && box.height > 0 && box.bottom > viewport.top &&
        box.top < viewport.bottom && box.right > viewport.left && box.left < viewport.right;
    };

    for (const tile of wrapper.querySelectorAll('[data-testid="file-clickable-area"]')) {
      const rect = tile.getBoundingClientRect();
      if (rect.top < viewport.bottom && rect.bottom > viewport.top) {
        tileHeight = Math.max(tileHeight, rect.height);
      }
      const visibleHeight = Math.max(
        0,
        Math.min(rect.bottom, viewport.bottom) - Math.max(rect.top, viewport.top),
      );
      const visibleWidth = Math.max(
        0,
        Math.min(rect.right, viewport.right) - Math.max(rect.left, viewport.left),
      );
      const visibleRatio =
        (visibleHeight * visibleWidth) / Math.max(1, rect.width * rect.height);

      // Defer the partial bottom row until the next overlapping scroll.
      if (visibleRatio < 0.85) continue;

      const name =
        tile.querySelector(search?.name || ".synofoto-item-folder-item-name")?.textContent?.trim() || "";
      const images = Array.from(tile.querySelectorAll('img[data-testid="item-image"]'));
      const decoded = images.filter((image) => image.complete && image.naturalWidth > 0);
      const mediaIds = Array.from(tile.children).flatMap((child) =>
        Array.from(child.classList, (token) => /^file-draggable-zone-(\d+)$/.exec(token)?.[1])
          .filter(Boolean),
      );
      const errorTokens = [];
      let broken = false;
      const errors = tile.querySelectorAll(
        '[class*="image-error" i], [class*="broken" i], [class*="load-fail" i], [class*="failed" i]',
      );
      for (const element of errors) {
        const tokens = Array.from(element.classList).filter((token) =>
          /image-error|broken|load-fail|failed/i.test(token),
        );
        if (!tokens.length) continue;
        broken = true;
        if (visibleInGrid(element)) errorTokens.push(...tokens);
      }

      const tileKey = search?.keyAttribute ? tile.getAttribute(search.keyAttribute)?.trim() : null;
      items.push({
        tileKey,
        mediaId: mediaIds.length === 1 ? mediaIds[0] : null,
        errorTokens,
        decoded: decoded.length > 0,
        name,
        loaded: decoded.some((image) =>
          String(image.className).includes("loaded") && visibleInGrid(image)),
        broken,
      });
    }

    return {
      // Use a selector confirmed against the live UI, including the current month.
      breadcrumb: !search && selector ? Array.from(document.querySelectorAll(selector))
        .filter((node) => node.getClientRects().length)
        .map((node) => node.innerText.trim()).join("/") : null,
      tileHeight,
      scrollTop: wrapper.scrollTop,
      scrollHeight: wrapper.scrollHeight,
      clientHeight: wrapper.clientHeight,
      spinnerVisible: Array.from(document.querySelectorAll(
        '.synofoto-loading, [data-testid*="loading"], [class*="spinner"]',
      )).some((node) => node.getClientRects().length && node.checkVisibility?.({
        opacityProperty: true, visibilityProperty: true,
      }) !== false),
      query: search ? (unique(search.query).value ?? unique(search.query).innerText).trim().toLowerCase() : null,
      scope: search ? unique(search.scope).innerText.trim() : null,
      totalText: search ? "" :
        document.querySelector('[data-testid="folder-wall-footer"]')?.textContent || "",
      items,
    };
  }, breadcrumbSelector);
}

// Read scope and tiles together, avoiding separate browser calls for the
// breadcrumb and footer on every scroll, selection and verification.
export async function readFolderViewport(tab, breadcrumbSelector) {
  const view = await readViewport(tab, breadcrumbSelector);
  const count = view.totalText?.trim().match(/^(\d+|\d{1,3}(?:,\d{3})+)\s+items?$/i);
  if (!view.breadcrumb || !count) {
    throw new Error("Verify the full visible breadcrumb and the folder count.");
  }
  return { folder: view.breadcrumb, total: Number(count[1].replaceAll(",", "")), view };
}

// Selectors come from the visible results UI, never a private URL or API.
export async function readSearchViewport(tab, selectors) {
  if (!selectors?.query || !selectors.scope) throw new Error("Identify the active search and space.");
  const view = await readViewport(tab, selectors);
  const query = searchQuery(selectors.extension);
  if (view.query !== query || !view.scope) throw new Error("Verify search format and space.");
  const keys = new Set();
  for (const item of view.items) {
    if (!item.mediaId && item.tileKey) item.mediaId = "tile:" + item.tileKey;
    if (!item.mediaId) continue;
    if (keys.has(item.mediaId)) throw new Error("Ambiguous tile identity.");
    keys.add(item.mediaId);
  }
  return { folder: "search:" + query + "/" + view.scope, total: null, view };
}
