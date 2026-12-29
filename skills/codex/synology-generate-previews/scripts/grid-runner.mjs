// Keep browser commands in the caller. The runner needs one read of the
// current grid and one documented, grid-only scroll action per position.
export function scrollStep({ clientHeight, tileHeight }) {
  // Leave a full tile of overlap plus a small margin for pixel rounding.
  const overlap = Math.ceil(tileHeight || clientHeight / 2) + 8;
  if (overlap >= clientHeight) throw new Error("Enlarge the grid to show a full row.");
  return Math.floor(clientHeight - overlap);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export function createGridRunner(session, { read, scroll, now = Date.now, wait = sleep }) {
  let summary = null;
  let lastTop = -1;
  let resumeTop = null;
  let pendingSince = null;
  let retry = 0;
  let positions = 0;
  let reads = 0;
  let waitMs = 0;

  // Yield to the operator on slow I/O. A loading tile keeps its original
  // 30-second allowance across calls. Never scroll through an empty grid.
  return async function runBatch() {
    const deadline = now() + 10_000;
    const stopAfter = positions + 12;
    const result = (reason) => ({
      reason, summary, resumeTop, positions, reads, waitMs, ...session.progress(),
    });
    if (session.work() === "repair") return result("repair");
    if (summary?.done) return result("complete");
    while (positions < stopAfter && now() < deadline) {
      const { folder, total, view } = await read();
      reads++;
      const loading = session.isPending(folder, total, view);
      // If the UI moved, restore the grid in one relative move rather than
      // replaying the scan. The offset alone never verifies a thumbnail.
      if (resumeTop !== null && Math.abs(view.scrollTop - resumeTop) > 2) {
        return { ...result("restore-position"), restoreBy: resumeTop - view.scrollTop };
      }

      // After Generate Preview, watch the original tiles in place. The same
      // read can resume traversal as soon as all submitted items are healthy.
      const verifying = session.work() === "verify";
      const waitingForRepair = verifying && !session.verifyVisible(folder, total, view);
      if (verifying && !waitingForRepair) {
        pendingSince = null;
        retry = 0;
        if (session.work() === "repair") return result("repair");
      }
      const stalled = view.scrollTop <= lastTop;
      if (waitingForRepair || stalled || loading) {
        pendingSince ??= now();
        const remaining = (stalled && !waitingForRepair ? 3000 : waitingForRepair ? (session.verifyMs ?? 30_000) : 30_000) - (now() - pendingSince);
        if (remaining > 0) {
          const ms = Math.min(200 * 2 ** Math.min(4, retry++), 2000, remaining, deadline - now());
          if (ms <= 0) return result(waitingForRepair ? "verify" : "checkpoint");
          await wait(ms);
          waitMs += ms;
          continue;
        }
        if (waitingForRepair) return result("verification-stalled");
        if (stalled) return result("scroll-stalled");
        if (view.spinnerVisible || !view.items.length) return result("grid-unavailable");
      }
      pendingSince = null;
      retry = 0;
      summary = session.observe(folder, total, view);
      if (resumeTop === null) positions++;
      if (session.work()) {
        resumeTop = view.scrollTop;
        return result(session.work());
      }
      resumeTop = null;
      if (summary.done) return result("complete");
      if (summary.bottom && total === null) {
        await wait(1500);
        const fresh = await read();
        reads++;
        if (session.isPending(fresh.folder, fresh.total, fresh.view)) return result("checkpoint");
        if (fresh.view.scrollTop !== view.scrollTop) return result("scroll-stalled");
        summary = session.observe(fresh.folder, fresh.total, fresh.view);
        if (session.work()) {
          resumeTop = fresh.view.scrollTop;
          return result(session.work());
        }
        if (summary.bottom) return result("bottom-observed");
      }
      if (summary.bottom) return result("incomplete-bottom");
      lastTop = view.scrollTop;
      await scroll(scrollStep(view));
    }
    return result(session.work() ?? "checkpoint");
  };
}
