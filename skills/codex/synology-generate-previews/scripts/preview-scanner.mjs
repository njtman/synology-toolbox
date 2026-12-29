import { searchQuery } from "./formats.mjs";
import { readSearchViewport } from "./read-viewport.mjs";
const DEFAULTS = Object.freeze({
  scrollPixels: 600,
  maxMoves: 3,
  settleMs: 1200,
  retryMs: 3000,
  maxPendingMs: 30000,
  bottomGrowthChecks: 6,
  bottomGrowthWaitMs: 2000,
});

const TARGET_EXTENSION = /\.(heic|mov|mp4)$/i;
const BROKEN_CLASS = /image-error|broken|load-fail|failed/;

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export function createScanState(year, month, total) {
  const parsedTotal = Number.parseInt(total, 10);
  if (!Number.isFinite(parsedTotal) || parsedTotal < 0) {
    throw new Error(`Invalid folder total: ${total}`);
  }

  return {
    year: Number(year),
    month: String(month).padStart(2, "0"),
    total: parsedTotal,
    seenAll: new Set(),
    targetLoaded: new Set(),
    broken: new Map(),
    scrolls: 0,
    done: false,
  };
}

export async function readViewport(tab) {
  return tab.playwright.evaluate(() => {
    const wrapper = document.querySelector('[data-testid="list-root-wrapper"]');
    if (!wrapper) {
      return { error: "missing-list-root-wrapper", items: [] };
    }

    const viewport = wrapper.getBoundingClientRect();
    const items = [];

    for (const tile of document.querySelectorAll('[data-testid="file-clickable-area"]')) {
      const rect = tile.getBoundingClientRect();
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

      // A partial bottom row may not trigger Image Assistant. Defer it until the
      // next overlapping scroll places it safely inside the real grid viewport.
      if (visibleRatio < 0.85) continue;

      const name =
        tile.querySelector(".synofoto-item-folder-item-name")?.textContent?.trim() || "";
      const zone = Array.from(tile.children).find((element) =>
        String(element.className).startsWith("file-draggable-zone-"),
      );
      const id = zone
        ? String(zone.className).replace(/^file-draggable-zone-/, "")
        : name;
      const image = tile.querySelector('img[data-testid="item-image"]');
      const classBlob = Array.from(tile.querySelectorAll("*"))
        .map((element) => String(element.className || ""))
        .join(" ")
        .toLowerCase();

      items.push({
        id,
        name,
        isTarget: /\.(heic|mov|mp4)$/i.test(name),
        loaded:
          Boolean(image) &&
          image.complete &&
          image.naturalWidth > 0 &&
          String(image.className).includes("loaded"),
        broken: /image-error|broken|load-fail|failed/.test(classBlob),
      });
    }

    return {
      scrollTop: wrapper.scrollTop,
      scrollHeight: wrapper.scrollHeight,
      clientHeight: wrapper.clientHeight,
      spinnerVisible: Boolean(
        document.querySelector(
          '.synofoto-loading, [data-testid*="loading"], [class*="spinner"]',
        ),
      ),
      totalText:
        document.querySelector('[data-testid="folder-wall-footer"]')?.textContent || "",
      items,
    };
  });
}

export function summarize(state) {
  const broken = state.broken.size;
  const targetLoaded = state.targetLoaded.size;
  return {
    ...(state.search ? { query: state.search.query } : { year: state.year, month: state.month }),
    total: state.total,
    seen: state.seenAll.size,
    targetLoaded,
    broken,
    otherMedia: state.seenAll.size - targetLoaded - broken,
    scrolls: state.scrolls,
    done: state.done,
  };
}

export async function createSearchState(tab, selectors) {
  const { folder, total, view } = await readSearchViewport(tab, selectors);
  if (view.scrollTop > 2 || view.spinnerVisible) throw new Error("Start at the top of settled results.");
  return { ...createScanState(0, 0, 0), total, search: { selectors: {...selectors}, folder, query: searchQuery(selectors.extension) }, names: new Map() };
}

async function readGrid(tab, state) {
  if (!state.search) return readViewport(tab);
  const { folder, total, view } = await readSearchViewport(tab, state.search.selectors);
  if (folder !== state.search.folder || total !== state.total) throw new Error("Search results changed.");
  for (const item of view.items) {
    item.id = item.mediaId;
    item.isTarget = !item.name || item.name.toLowerCase().endsWith(state.search.query);
    if (!item.id) continue;
    if (state.names.has(item.id) && state.names.get(item.id) !== item.name) throw new Error("Media identity changed.");
    state.names.set(item.id, item.name);
  }

  return view;
}

async function scanPosition(tab, state) {
  const view = await readGrid(tab, state);
  if (state.search && (view.spinnerVisible || !view.items.length)) {
    return { view: { ...view, error: "wait-for-search-grid" }, pending: [] };
  }
  if (view.error) return { view, pending: [] };

  for (const item of view.items) {
    if (state.search && !item.id) continue;
    state.seenAll.add(item.id);
    if (item.isTarget && item.broken) {
      state.targetLoaded.delete(item.id);
      state.broken.set(item.id, item.name);
    } else if (item.isTarget && item.loaded) {
      state.broken.delete(item.id);
      state.targetLoaded.add(item.id);
    }
  }

  const pending = view.items.filter(
    (item) => item.isTarget && !item.loaded && !item.broken,
  );
  return { view, pending };
}

async function scrollBy(tab, pixels, settleMs, grid) {
  const wrapper = tab.playwright.locator(grid || '[data-testid="list-root-wrapper"]');
  await wrapper.evaluate(
    (element, amount) =>
      element.scrollBy({ top: amount, left: 0, behavior: "instant" }),
    pixels,
  );
  await delay(settleMs);
}

async function waitForBottomGrowth(tab, state, view, options) {
  let current = view;
  for (let attempt = 0; attempt < options.bottomGrowthChecks; attempt += 1) {
    if (!state.search && state.seenAll.size >= state.total) return { view: current, grew: false };
    await delay(options.bottomGrowthWaitMs);
    const next = await readGrid(tab, state);
    if (next.scrollHeight > current.scrollHeight) return { view: next, grew: true };
    current = next;
  }
  return { view: current, grew: false };
}

export async function runMicroBatch(tab, state, overrides = {}) {
  const options = { ...DEFAULTS, ...overrides };
  const events = [];

  if (state.done) {
    return { events: [{ type: "already-complete" }], summary: summarize(state) };
  }

  for (let move = 0; move < options.maxMoves; move += 1) {
    let position = await scanPosition(tab, state);
    if (position.view.error) {
      return {
        events: [{ type: "blocked", reason: position.view.error }],
        summary: summarize(state),
      };
    }

    let waitedMs = 0;
    while (position.pending.length && waitedMs < options.maxPendingMs) {
      await delay(options.retryMs);
      waitedMs += options.retryMs;
      position = await scanPosition(tab, state);
      if (position.view.error) return { events: [{ type: "blocked", reason: position.view.error }], summary: summarize(state) };
    }

    if (position.pending.length) {
      events.push({
        type: "pending",
        at: position.view.scrollTop,
        waitedMs,
        names: position.pending.map((item) => item.name),
      });
      break;
    }

    let atBottom =
      position.view.scrollTop + position.view.clientHeight >=
      position.view.scrollHeight - 2;

    events.push({
      type: "clear",
      at: position.view.scrollTop,
      atBottom,
      seen: state.seenAll.size,
    });

    if (atBottom) {
      if (!state.search && state.seenAll.size >= state.total) {
        state.done = true;
        break;
      }

      const growth = await waitForBottomGrowth(tab, state, position.view, options);
      if (state.search && !growth.grew && !growth.view.spinnerVisible && growth.view.items.length) {
        const last = await scanPosition(tab, state);
        state.done = !last.view.error && !last.pending.length &&
          last.view.scrollTop + last.view.clientHeight >= last.view.scrollHeight - 2;
        break;
      }
      if (!growth.grew) {
        events.push({
          type: "blocked",
          reason: "end-reached-before-folder-total",
          seen: state.seenAll.size,
          total: state.total,
          spinnerVisible: growth.view.spinnerVisible,
        });
        break;
      }
      atBottom = false;
    }

    if (!atBottom) {
      const pixels = state.search ? Math.floor(position.view.clientHeight - position.view.tileHeight - 8) : options.scrollPixels;
      if (pixels < 1) throw new Error("Enlarge the grid to show a full row.");
      await scrollBy(tab, pixels, options.settleMs, state.search?.selectors.grid);
      state.scrolls += 1;
    }
  }

  return {
    events,
    summary: summarize(state),
    brokenNames: Array.from(state.broken.values()),
  };
}

export { DEFAULTS, TARGET_EXTENSION, BROKEN_CLASS };
