export async function readViewport(tab, breadcrumbSelector = null) {
  return tab.playwright.evaluate((selector) => {
    const wrapper = document.querySelector('[data-testid="list-root-wrapper"]');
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
        tile.querySelector(".synofoto-item-folder-item-name")?.textContent?.trim() || "";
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

      items.push({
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
      breadcrumb: selector ? Array.from(document.querySelectorAll(selector))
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
      totalText:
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
