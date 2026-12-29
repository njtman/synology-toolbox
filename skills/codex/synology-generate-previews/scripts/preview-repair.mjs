import { searchQuery } from "./formats.mjs";
// The controller handles the approved scope and all UI actions. A repair
// pass stops on the current screen until each attempted item is verified.
const format = (item) => item.name.match(/\.([^.]+)$/)?.[1].toLowerCase();
const stableId = (id) => typeof id === "string" && /^\d+$/.test(id);
const healthy = (item) => item.loaded === true && item.decoded === true &&
  item.broken === false && item.errorTokens.length === 0;
const failed = (item) => item.broken === true && item.loaded === false &&
  item.decoded === false && item.errorTokens.length > 0;
export const MAX_GROUP = 8;

export function createRepairPass(folder, total, options) {
  return repairPass(folder, total, options);
}

function repairPass(folder, total, { scope, extension = "heic", groupSize = MAX_GROUP } = {}, marker) {
  const ids = Array.isArray(scope) ? new Set(scope) : null;
  if (scope !== "folder" && (!ids?.size || [...ids].some((id) => !stableId(id)))) {
    throw new Error("Specify the approved folder or an explicit list of approved media IDs.");
  }
  if (!Number.isInteger(groupSize) || groupSize < 1 || groupSize > MAX_GROUP) {
    throw new Error("Invalid group size.");
  }
  return folderSession(folder, total, extension, marker, { ids, groupSize });
}

export function createRepairAudit(folder, total, extension = "heic") {
  return folderSession(folder, total, extension);
}

function folderSession(folder, total, extension, marker = null, pass = null) {
  extension = extension.replace(/^\./, "").toLowerCase();
  const search = total === null && folder?.startsWith("search:" + searchQuery(extension) + "/");
  const target = item => search && !item.name || format(item) === extension;
  const identifiable = id => stableId(id) || (search && typeof id === "string" && /^tile:.+/.test(id));
  let started = false;
  if (!folder?.trim() || (!search && (!Number.isSafeInteger(total) || total < 1)) || !/^[a-z0-9]+$/.test(extension)) {
    throw new Error("Check the folder breadcrumb, item count and file extension.");
  }
  const seen = new Map();
  const submitted = new Set();
  const awaitingVerification = new Set();
  const queued = new Set();
  const skipped = new Set();
  const counts = { loaded: 0, candidate: 0, held: 0, other: 0 };
  let approved = null;
  let done = false;

  function check(currentFolder, currentTotal, view) {
    if (currentFolder !== folder || currentTotal !== total || !view || view.error ||
        !(view.clientHeight > 0 && view.scrollHeight > 0)) {
      throw new Error("Folder, count or grid changed. Stop and recheck the folder.");
    }
  }

  function classify(item) {
    if (!target(item)) return "other";
    if (healthy(item)) return "loaded";
    if (!identifiable(item.mediaId) || !failed(item)) return "held";
    return !marker || item.errorTokens.includes(marker) ? "candidate" : "held";
  }

  function work() {
    if (awaitingVerification.size) return "verify";
    if (queued.size) return "repair";
    return null;
  }

  function progress() {
    return {
      // Only this controller session sees these submissions. Direct UI work is external.
      ...(submitted.size ? { controllerSession: {
        submitted: submitted.size,
        verified: submitted.size - awaitingVerification.size,
      } } : {}),
      unverified: awaitingVerification.size,
      skipped: skipped.size,
    };
  }

  function observe(currentFolder, currentTotal, view) {
    check(currentFolder, currentTotal, view);
    if (work()) throw new Error("Resolve the current group before advancing.");
    if (done) throw new Error("Folder already complete.");
    if (!started && view.scrollTop !== 0) throw new Error("Start at the top of the folder.");
    for (const item of view.items) {
      if (search && !identifiable(item.mediaId)) continue;
      if (!search && !item.name) throw new Error("Missing tile name. Inspect the grid.");
      const key = identifiable(item.mediaId) ? item.mediaId : "unverified:" + item.name;
      const previous = seen.get(key);
      if (previous && previous.name !== item.name) throw new Error("Media identity changed.");
      if (submitted.has(key) || skipped.has(key)) continue;
      let status = classify(item);
      // Keep only error evidence that survived every overlapping view.
      const tokens = previous
        ? previous.tokens.filter((token) => item.errorTokens.includes(token))
        : [...item.errorTokens];
      if (previous && previous.status !== status) status = "held";
      if (status === "candidate" && !tokens.length) status = "held";
      if (previous) counts[previous.status]--;
      counts[status]++;
      seen.set(key, { name: item.name, status, tokens, top: view.scrollTop });
    }
    started = true;
    if (!search && seen.size > total) throw new Error("More tiles than the reported folder total.");
    if (pass && !view.spinnerVisible) {
      for (const { mediaId } of view.items) {
        if (seen.get(mediaId)?.status === "candidate" && !submitted.has(mediaId) &&
            !skipped.has(mediaId) && (!pass.ids || pass.ids.has(mediaId))) {
          queued.add(mediaId);
        }
      }
    }
    const bottom = view.scrollTop + view.clientHeight >= view.scrollHeight - 2;
    const covered = !search && bottom && seen.size === total;
    const targetsSeen = pass?.ids && [...pass.ids].every((id) => seen.has(id));
    done = Boolean(!view.spinnerVisible && !work() && (covered || targetsSeen));
    if (pass) {
      const unresolved = pass.ids
        ? [...pass.ids].filter((id) => {
            const status = seen.get(id)?.status;
            return status === "held" || status === "other" || (covered && !status);
          }).length
        : counts.held;
      return { seen: seen.size, total, bottom, done, covered, unresolved };
    }
    return { seen: seen.size, total, ...counts, bottom, done };
  }

  function current(id, currentFolder, currentTotal, view) {
    check(currentFolder, currentTotal, view);
    const original = seen.get(id);
    const eligible = pass ? queued.has(id) || submitted.has(id) : done;
    if (!eligible) return null;
    if (original?.status !== "candidate" || view.spinnerVisible) return null;
    const matches = view.items.filter((item) => item.mediaId === id);
    if (matches.length !== 1 || matches[0].name !== original.name) return null;
    return matches[0];
  }

  function stillFailed(id, ...context) {
    const item = current(id, ...context);
    return Boolean(!submitted.has(id) && item && marker && failed(item) &&
      seen.get(id).tokens.includes(marker) && item.errorTokens.includes(marker));
  }

  function candidateIds() {
    if (pass || !done) return [];
    return [...seen].filter(([, item]) => item.status === "candidate").map(([id]) => id);
  }

  // Selection order may differ from grid order. Neither counts nor a subset
  // of the visible selection can establish identity.
  function checkSelection(ids, selectedIds, ...context) {
    if (awaitingVerification.size || !Array.isArray(ids) || !Array.isArray(selectedIds) ||
        !ids.length || ids.length > (pass?.groupSize ?? MAX_GROUP) || new Set(ids).size !== ids.length ||
        selectedIds.length !== ids.length || new Set(selectedIds).size !== ids.length ||
        (!pass && !approved && ids.length > 1) ||
        !ids.every((id) => (!approved || approved.has(id)) &&
          selectedIds.includes(id) && stillFailed(id, ...context))) {
      throw new Error("Selection or preview state changed. Do not submit.");
    }
  }

  function beginGroup(ids, selectedIds, ...context) {
    checkSelection(ids, selectedIds, ...context);
    // Consume the entire attempt before the UI action, even if the response is lost.
    for (const id of ids) {
      queued.delete(id);
      submitted.add(id);
      awaitingVerification.add(id);
    }
  }

  function recovered(id, ...context) {
    const item = current(id, ...context);
    const success = submitted.has(id) && Boolean(item && healthy(item));
    if (success) awaitingVerification.delete(id);
    return success;
  }

  return {
    verifyMs: ["mov", "mp4"].includes(extension) ? 60_000 : 30_000,
    observe,
    work,
    progress,
    nextGroup() {
      if (!pass || awaitingVerification.size) return [];
      return [...queued].slice(0, pass.groupSize);
    },
    skip(id) {
      if (awaitingVerification.size || !queued.delete(id)) {
        throw new Error("Only an unsubmitted item on this screen can be skipped.");
      }
      skipped.add(id);
    },
    isPending(currentFolder, currentTotal, view) {
      check(currentFolder, currentTotal, view);
      return view.spinnerVisible || !view.items.length || view.items.some((item) =>
        (!pass?.ids || pass.ids.has(item.mediaId)) &&
        ((!search && !item.name) || (target(item) && !healthy(item) && !item.broken)));
    },
    // Keep IDs in the browser session. Only share aggregate counts.
    candidateIds,
    // The last observed position is a navigation hint. Always re-read the
    // visible grid before selecting, even when the position has not changed.
    planRepairs(approvedIds) {
      if (pass || !done || approved || submitted.size) throw new Error("Use only after a separate audit.");
      const requested = new Set(approvedIds);
      if (!requested.size || [...requested].some((id) => seen.get(id)?.status !== "candidate")) {
        throw new Error("Approval must cover only current repair candidates.");
      }
      approved = requested;
      const stops = new Map();
      for (const id of candidateIds()) {
        if (!approved.has(id) || submitted.has(id)) continue;
        const { top } = seen.get(id);
        if (!stops.has(top)) stops.set(top, []);
        stops.get(top).push(id);
      }
      return [...stops].sort(([a], [b]) => b - a).flatMap(([top, ids]) => {
        const groups = [];
        for (let start = 0; start < ids.length; start += MAX_GROUP) {
          groups.push({ top, ids: ids.slice(start, start + MAX_GROUP) });
        }
        return groups;
      });
    },
    // Match a visible error against working thumbnails of the same format.
    confirmMarker(id, token, ...context) {
      const item = current(id, ...context);
      if (!item || !failed(item) || (!search && !counts.loaded) || !token || (marker && marker !== token) ||
          !seen.get(id).tokens.includes(token) || !item.errorTokens.includes(token)) {
        throw new Error("Cannot confirm a persistent preview error. Do not submit.");
      }
      marker = token;
    },
    stillFailed,
    checkSelection,
    beginGroup,
    beginAttempt(id, selectedIds, ...context) {
      beginGroup([id], selectedIds, ...context);
    },
    recovered,
    // One current grid read covers the whole group. A partial result leaves
    // the remaining IDs pending and cannot authorize scrolling or submission.
    verifyVisible(...context) {
      for (const id of awaitingVerification) recovered(id, ...context);
      return awaitingVerification.size === 0;
    },
    // Reuse only the verified format and error marker in the same session.
    forFolder(newFolder, newTotal, options) {
      if (!submitted.size || work()) {
        throw new Error("Verify every submitted repair before reusing the error marker.");
      }
      // Never inherit approval across folders.
      if (options) return repairPass(newFolder, newTotal, { ...options, extension }, marker);
      return folderSession(newFolder, newTotal, extension, marker);
    },
  };
}
