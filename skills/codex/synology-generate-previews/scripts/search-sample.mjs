import { searchQuery } from "./formats.mjs";
// Read-only controller. Keys come from observed tile identifiers, never positions.
export function createSearchSample(limit = 500, extension = "heic") {
  const expected = searchQuery(extension);
  if (!Number.isSafeInteger(limit) || limit < 1 || limit > 500) throw Error("Invalid sample limit");
  const seen = new Map();
  let scope, previous, top;
  return function observe({ query, space, items, scrollTop, bottom, loading }) {
    if (query?.trim().toLowerCase() !== expected || !space?.trim() || (scope && space !== scope))
      throw Error("Search scope changed");
    if (!Number.isFinite(scrollTop) || scrollTop < 0 || (top === undefined && scrollTop > 2))
      throw Error("Start at the top");
    scope = space;
    if (loading || !items?.length) return { reason: "wait", sampled: seen.size };
    const keys = new Set(items.map(item => item.tileKey));
    if (keys.size !== items.length || items.some(i => !String(i.tileKey ?? "").trim()))
      throw Error("Missing or ambiguous tile keys");
    if (previous && (scrollTop <= top || !items.some(i => previous.has(i.tileKey))))
      throw Error("No forward motion or overlapping tile keys");
    const before = seen.size;
    for (const item of items) {
      const prior = seen.get(item.tileKey);
      if (prior && ((prior.name && item.name && prior.name !== item.name) ||
          (prior.mediaId && item.mediaId && prior.mediaId !== item.mediaId)))
        throw Error("Reused tile key");
      if (!prior && seen.size >= limit) continue;
      seen.set(item.tileKey, {
        name: item.name || prior?.name, mediaId: item.mediaId || prior?.mediaId,
        status: item.loaded && !item.broken ? "loaded" :
          item.broken && !item.loaded ? "marker" : "uncertain",
      });
    }
    if (seen.size === before && !bottom) throw Error("No new tile keys");
    previous = keys;
    top = scrollTop;
    const rows = [...seen.values()];
    return {
      reason: seen.size === limit ? "limit" : bottom ? "bottom-observed" : "scroll",
      sampled: seen.size, filenames: rows.filter(i => i.name).length,
      mediaIds: rows.filter(i => i.mediaId).length,
      loaded: rows.filter(i => i.status === "loaded").length,
      markers: rows.filter(i => i.status === "marker").length,
      uncertain: rows.filter(i => i.status === "uncertain").length,
    };
  };
}
