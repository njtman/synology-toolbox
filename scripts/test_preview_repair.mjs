import assert from "node:assert/strict";
import test from "node:test";
import { createRepairAudit, createRepairPass } from "../skills/codex/synology-generate-previews/scripts/preview-repair.mjs";
import { readViewport, readFolderViewport } from "../skills/codex/synology-generate-previews/scripts/read-viewport.mjs";
import { createGridRunner, scrollStep } from "../skills/codex/synology-generate-previews/scripts/grid-runner.mjs";
import { createScanState, runMicroBatch } from "../skills/codex/synology-generate-previews/scripts/preview-scanner.mjs";

const folder = "sample/2000/01";
const marker = "test-image-error";
const bad = {
  name: "a.HEIC", mediaId: "1", errorTokens: [marker],
  broken: true, loaded: false, decoded: false,
};
const good = {
  name: "b.heic", mediaId: "2", errorTokens: [],
  broken: false, loaded: true, decoded: true,
};
const fixed = { ...good, name: bad.name, mediaId: bad.mediaId };
const grid = (...items) => ({
  scrollTop: 0, clientHeight: 800, scrollHeight: 800, items, spinnerVisible: false,
});
const start = (total = 2) => createRepairAudit(folder, total, ".HEIC");
function completed() {
  const audit = start();
  audit.observe(folder, 2, grid(bad, good));
  audit.confirmMarker("1", marker, folder, 2, grid(bad));
  return audit;
}

test("a fresh audit can confirm a clean folder without a known broken example", () => {
  const audit = start();
  const result = audit.observe(folder, 2, grid(fixed, good));
  assert.equal(result.done, true);
  assert.equal(result.loaded, 2);
  assert.equal(result.candidate, 0);
  assert.deepEqual(audit.candidateIds(), []);
});

test("a candidate alone never enables a manual command", () => {
  const audit = start();
  audit.observe(folder, 2, grid(bad, good));
  assert.deepEqual(audit.candidateIds(), ["1"]);
  assert.throws(() => audit.beginAttempt("1", ["1"], folder, 2, grid(bad)));
  assert.throws(() => audit.confirmMarker("1", "other-failed", folder, 2, grid(bad)));
  for (const sample of [fixed, { ...bad, decoded: true }, { ...bad, errorTokens: [] },
    { ...bad, name: "a.jpg" }, { ...bad, mediaId: good.mediaId }]) {
    assert.throws(() => audit.confirmMarker("1", marker, folder, 2, grid(sample)));
  }
});

test("a folder without a working example can still be audited", () => {
  const audit = start();
  const result = audit.observe(folder, 2, grid(bad, { ...good, name: "b.jpg" }));
  assert.equal(result.done, true);
  assert.equal(result.candidate, 1);
  assert.throws(() => audit.confirmMarker("1", marker, folder, 2, grid(bad)));
});

test("a confirmed marker does not authorize a different failure signal", () => {
  const audit = start(3);
  const extra = { ...bad, mediaId: "3", name: "c.heic", errorTokens: ["other-failed"] };
  audit.observe(folder, 3, grid(bad, good, extra));
  audit.confirmMarker("1", marker, folder, 3, grid(bad));
  assert.equal(audit.stillFailed("3", folder, 3, grid(extra)), false);
  assert.equal(audit.stillFailed("3", folder, 3, grid({ ...extra, errorTokens: [marker] })), false);
});

test("unresolved, hidden, contradictory and unrelated tiles never qualify", () => {
  const items = [bad, good, ...[
    { mediaId: null }, { decoded: true }, { broken: false, errorTokens: [] },
    { errorTokens: [] }, { loaded: true }, { name: "extra.mov" },
  ].map((delta, i) => ({ ...bad, mediaId: String(3 + i), name: i + ".heic", ...delta }))];
  const audit = start(items.length);
  const result = audit.observe(folder, items.length, grid(...items));
  assert.deepEqual(result, { seen: 8, total: 8, candidate: 1, loaded: 1, held: 5,
    other: 1, bottom: true, done: true });
  assert.deepEqual(audit.candidateIds(), ["1"]);
});

test("incomplete coverage blocks repair and background recovery on an overlapping row is held", () => {
  const audit = start(3);
  const extra = { ...bad, mediaId: "3", name: "c.heic" };
  assert.equal(audit.observe(folder, 3, grid(bad, extra)).done, false);
  assert.deepEqual(audit.candidateIds(), []);
  assert.equal(audit.stillFailed("1", folder, 3, grid(bad)), false);
  const result = audit.observe(folder, 3, grid(good, { ...good, mediaId: "3", name: extra.name }));
  assert.equal(result.held, 1);
  assert.deepEqual(audit.candidateIds(), ["1"]);
});

test("an item fixed by Image Assistant between audit and submission is skipped", () => {
  const audit = completed();
  assert.equal(audit.stillFailed("1", folder, 2, grid(bad)), true);
  assert.throws(() => audit.beginAttempt("1", ["1"], folder, 2, grid(fixed)));
  assert.equal(audit.recovered("1", folder, 2, grid(fixed)), false);
});

test("preflight rejects stale scope, renamed or reused identities and ambiguous selections", () => {
  const audit = completed();
  const check = (...args) => audit.beginAttempt("1", ...args);
  assert.throws(() => check(["1"], "other", 2, grid(bad)));
  assert.throws(() => check(["1"], folder, 3, grid(bad)));
  for (const selected of [[], ["2"], ["1", "2"]]) {
    assert.throws(() => check(selected, folder, 2, grid(bad, good)));
  }
  for (const view of [grid(fixed), grid(bad, bad), grid({ ...bad, mediaId: "3" }),
    grid({ ...bad, name: "changed.heic" }), { ...grid(bad), spinnerVisible: true }]) {
    assert.throws(() => check(["1"], folder, 2, view));
  }
});

test("consume a single attempt and verify a newly loaded thumbnail on that same ID", () => {
  const audit = completed();
  assert.equal(audit.recovered("1", folder, 2, grid(fixed)), false);
  const submit = () => audit.beginAttempt("1", ["1"], folder, 2, grid(bad));
  submit();
  assert.throws(submit);
  assert.equal(audit.recovered("1", folder, 2, grid(bad)), false);
  assert.equal(audit.recovered("1", folder, 2, grid(good)), false);
  assert.equal(audit.recovered("1", folder, 2, grid(fixed)), true);
});

test("only a verified pilot can pass its marker to a fresh audit", () => {
  const audit = completed();
  const nextFolder = "sample/2000/02";
  assert.throws(() => audit.forFolder(nextFolder, 1));
  audit.beginAttempt("1", ["1"], folder, 2, grid(bad));
  assert.throws(() => audit.forFolder(nextFolder, 1));
  assert.equal(audit.recovered("1", folder, 2, grid(fixed)), true);
  const next = audit.forFolder(nextFolder, 1);
  assert.deepEqual(next.candidateIds(), []);
  assert.equal(next.observe(nextFolder, 1, grid(good)).candidate, 0);
  assert.deepEqual(next.candidateIds(), []);
  const more = audit.forFolder("sample/2000/03", 1);
  more.observe("sample/2000/03", 1, grid({ ...bad, mediaId: "9" }));
  assert.deepEqual(more.candidateIds(), ["9"]);
});

test("viewport evidence excludes hidden errors and ambiguous IDs", async () => {
  const box = { top: 0, left: 0, right: 50, bottom: 50, width: 50, height: 50 };
  const element = (className, visible) => ({
    classList: className.split(" "), className, getClientRects: () => [box],
    getBoundingClientRect: () => box, checkVisibility: () => visible,
  });
  const thumbnail = { ...element("loaded", false), complete: true, naturalWidth: 80 };
  const tile = {
    children: [element("selected file-draggable-zone-17", true)],
    getBoundingClientRect: () => box,
    querySelectorAll: (s) => s.includes("image-error") ? [element(marker, true), element("other-failed", false)] : [thumbnail],
    querySelector: (s) => s.startsWith(".") ? { textContent: "a.heic" } : null,
  };
  const wrapper = { getBoundingClientRect: () => box, querySelectorAll: () => [tile] };
  let calls = 0;
  const tab = { playwright: { evaluate: (fn, selector) => {
    calls++;
    globalThis.document = {
      querySelector: (s) => s.includes("list-root-wrapper") ? wrapper : { textContent: "1,234 items" },
      querySelectorAll: (s) => s === ".crumb" ? [
        { innerText: folder, getClientRects: () => [box] },
      ] : [element("spinner", false)],
    };
    try { return fn(selector); } finally { delete globalThis.document; }
  } } };
  const result = await readFolderViewport(tab, ".crumb");
  assert.equal(result.folder, folder);
  assert.equal(result.total, 1234);
  assert.equal(result.view.spinnerVisible, false);
  assert.equal(calls, 1);
  const [item] = result.view.items;
  assert.equal(item.mediaId, "17");
  assert.deepEqual(item.errorTokens, [marker]);
  assert.equal(item.loaded, false);
  thumbnail.checkVisibility = () => true;
  assert.equal((await readViewport(tab)).items[0].loaded, true);
  tile.children.push(element("file-draggable-zone-18", true));
  assert.equal((await readViewport(tab)).items[0].mediaId, null);
});

test("general browsing simply reports failures and never needs a repair action", async () => {
  const tab = { playwright: { evaluate: () => grid(
    { ...bad, id: "1", isTarget: true }, { ...good, id: "2", isTarget: true },
  ) } };
  const { summary } = await runMicroBatch(tab, createScanState(2000, 1, 2));
  assert.equal(summary.done, true);
  assert.equal(summary.broken, 1);
  assert.equal(summary.targetLoaded, 1);
});

test("only approved, co-visible failures enter an exact group, each requiring verification", () => {
  const extra = { ...bad, mediaId: "3", name: "c.heic" };
  const later = { ...bad, mediaId: "4", name: "d.heic" };
  const excluded = { ...bad, mediaId: "5", name: "e.heic" };
  const audit = start(5);
  const first = { ...grid(bad, good, extra, excluded), scrollHeight: 1400 };
  const last = { ...grid(good, later), scrollHeight: 1400, scrollTop: 600 };
  audit.observe(folder, 5, first);
  audit.observe(folder, 5, last);
  audit.confirmMarker("1", marker, folder, 5, first);
  assert.deepEqual(audit.planRepairs(["1", "3", "4"]), [
    { top: 600, ids: ["4"] }, { top: 0, ids: ["1", "3"] },
  ]);
  audit.checkSelection(["1"], ["1"], folder, 5, first);
  for (const selection of [["1"], ["1", "5"], ["1", "1"], ["1", "3", "4"]]) {
    assert.throws(() => audit.beginGroup(["1", "3"], selection, folder, 5, first));
  }
  assert.throws(() => audit.beginGroup(["1", "5"], ["1", "5"], folder, 5, first));
  assert.throws(() => audit.beginGroup(["1", "4"], ["1", "4"], folder, 5, first));
  assert.throws(() => audit.beginGroup(["1", "3"], ["1", "3"], folder, 5, grid(fixed, extra)));
  audit.beginGroup(["1", "3"], ["3", "1"], folder, 5, first);
  assert.equal(audit.recovered("1", folder, 5, grid(fixed, extra)), true);
  assert.equal(audit.recovered("3", folder, 5, grid(fixed, extra)), false);
  assert.throws(() => audit.forFolder(folder, 5));
  assert.throws(() => audit.beginAttempt("4", ["4"], folder, 5, last));
  assert.equal(audit.recovered("3", folder, 5, grid({ ...extra, ...fixed, mediaId: "3", name: extra.name })), true);
  audit.beginAttempt("4", ["4"], folder, 5, last);
});

test("large selections are split and unscheduled groups cannot be submitted", () => {
  const items = Array.from({ length: 9 }, (_, i) => ({
    ...bad, name: i + ".heic", mediaId: String(i + 10),
  }));
  const audit = start(10);
  const view = grid(good, ...items);
  audit.observe(folder, 10, view);
  audit.confirmMarker("10", marker, folder, 10, view);
  const ids = audit.candidateIds();
  assert.throws(() => audit.beginGroup(ids.slice(0, 2), ids.slice(0, 2), folder, 10, view));
  assert.deepEqual(audit.planRepairs(ids).map((stop) => stop.ids.length), [8, 1]);
  assert.throws(() => audit.beginGroup(ids, ids, folder, 10, view));
});

function simulatedClock() {
  let t = 0;
  return { now: () => t, wait: (ms) => { t += ms; } };
}

test("a ready grid advances with no fixed waits and keeps coverage on overlapping rows", async () => {
  const items = Array.from({ length: 379 }, (_, i) => ({
    ...(i < 4 ? bad : good), name: i + (i < 357 ? ".heic" : ".jpg"), mediaId: String(i),
  }));
  const tileHeight = 160, clientHeight = 1100, columns = 6;
  const scrollHeight = Math.ceil(items.length / columns) * tileHeight;
  let scrollTop = 0;
  const audit = start(items.length);
  const run = createGridRunner(audit, {
    ...simulatedClock(),
    read() {
      const visible = items.filter((item, i) => {
        const top = Math.floor(i / columns) * tileHeight - scrollTop;
        return Math.min(clientHeight, top + tileHeight) - Math.max(0, top) >= 0.85 * tileHeight;
      });
      return { folder, total: items.length, view: { ...grid(...visible), tileHeight, scrollTop, clientHeight, scrollHeight } };
    },
    scroll(px) {
      assert.ok(px > 600 && px < clientHeight - tileHeight);
      scrollTop = Math.min(scrollHeight - clientHeight, scrollTop + px);
    },
  });
  const result = await run();
  assert.equal(result.reason, "complete");
  assert.equal(result.waitMs, 0);
  assert.equal(result.reads, result.positions);
  assert.equal(result.positions, 11);
  assert.deepEqual(result.summary, { seen: 379, total: 379, candidate: 4, loaded: 353, held: 0, other: 22,
    bottom: true, done: true });
  assert.equal(audit.planRepairs(audit.candidateIds()).length, 1);
  assert.ok(scrollStep({clientHeight: 600, tileHeight: 160}) < 600);
});

test("a slow thumbnail gets adaptive retries and the full timeout across checkpoints", async () => {
  const pending = { ...good, loaded: false, decoded: false };
  for (const [readyAt, waitMs, held] of [[100, 200, 0], [Infinity, 30_000, 1]]) {
    const clock = simulatedClock();
    const run = createGridRunner(start(1), {
      ...clock, read: () => ({ folder, total: 1, view: grid(clock.now() < readyAt ? pending : good) }),
      scroll: () => assert.fail("no scrolling needed"),
    });
    let result;
    for (let n = 0; n < 5; n++) {
      result = await run();
      if (result.reason !== "checkpoint") break;
    }
    assert.equal(result.reason, "complete");
    assert.equal(result.waitMs, waitMs);
    assert.equal(result.summary.held, held);
    assert.equal(result.summary.candidate, 0);
  }
});

test("stalled scrolling or a changed folder cannot authorize a repair", async () => {
  const view = { ...grid(bad), scrollHeight: 1600 };
  const audit = start();
  const run = createGridRunner(audit, { ...simulatedClock(),
    read: () => ({ folder, total: 2, view }), scroll: () => {} });
  assert.equal((await run()).reason, "scroll-stalled");
  assert.deepEqual(audit.candidateIds(), []);
  const changed = createGridRunner(audit, { ...simulatedClock(),
    read: () => ({ folder: "wrong", total: 2, view }), scroll: () => assert.fail() });
  await assert.rejects(changed(), /changed/);
});

test("repair stops on the first screen and verifies every submission before scrolling", async () => {
  const pass = createRepairPass(folder, 4, { scope: "folder" });
  const extra = { ...bad, name: "c.heic", mediaId: "3" };
  const last = { ...good, name: "d.heic", mediaId: "4" };
  const first = { ...grid(good, bad, extra), scrollHeight: 1000 };
  const second = { ...grid(extra, last), scrollTop: 200, scrollHeight: 1000 };
  let view = first;
  let scrolls = 0;
  const run = createGridRunner(pass, { ...simulatedClock(),
    read: () => ({ folder, total: 4, view }),
    scroll: () => { scrolls++; view = second; },
  });
  const step = await run();
  assert.equal(step.reason, "repair");
  assert.equal(step.summary.seen, 3);
  assert.equal(scrolls, 0);
  assert.deepEqual(pass.nextGroup(), ["1", "3"]);
  assert.throws(() => pass.beginGroup(["1"], ["1"], folder, 4, first));
  pass.confirmMarker("1", marker, folder, 4, first);
  pass.beginGroup(["1", "3"], ["3", "1"], folder, 4, first);
  assert.throws(() => pass.skip("1"));
  assert.equal((await run()).reason, "verify");
  first.items[1] = fixed;
  assert.equal(pass.recovered("1", folder, 4, first), true);
  assert.equal(pass.recovered("3", folder, 4, first), false);
  assert.equal((await run()).unverified, 1);
  assert.equal(scrolls, 0);
  first.items[2] = { ...good, mediaId: "3", name: extra.name };
  assert.equal(pass.recovered("3", folder, 4, first), true);
  assert.throws(() => pass.beginAttempt("1", ["1"], folder, 4, first));
  const result = await run();
  assert.equal(result.reason, "complete");
  assert.equal(result.summary.seen, 4);
  assert.equal(result.controllerSession.verified, 2);
  assert.equal(result.unverified, 0);
  assert.equal(scrolls, 1);
  assert.equal(result.positions, 2);
  assert.deepEqual(pass.nextGroup(), []);
});

test("only in-scope IDs can be repaired and items that recover on their own are skipped", async () => {
  assert.throws(() => createRepairPass(folder, 3));
  assert.throws(() => createRepairPass(folder, 3, { scope: [] }));
  assert.throws(() => createRepairPass(folder, 3, { scope: "folder", groupSize: 9 }));
  const pass = createRepairPass(folder, 3, { scope: ["1"] });
  const view = grid(bad, good, { ...bad, name: "c.heic", mediaId: "3" });
  const run = createGridRunner(pass, { ...simulatedClock(),
    read: () => ({ folder, total: 3, view }),
    scroll: () => assert.fail("one screen"),
  });
  assert.equal((await run()).reason, "repair");
  assert.deepEqual(pass.nextGroup(), ["1"]);
  pass.confirmMarker("1", marker, folder, 3, view);
  assert.throws(() => pass.beginAttempt("3", ["3"], folder, 3, view));
  view.items[0] = fixed;
  assert.equal(pass.stillFailed("1", folder, 3, view), false);
  pass.skip("1");
  const result = await run();
  assert.equal(result.reason, "complete");
  assert.equal(result.skipped, 1);
  assert.equal(result.controllerSession, undefined);
});

test("a targeted fix stops at the requested item without walking the rest of the folder", async () => {
  const pass = createRepairPass(folder, 1000, { scope: ["1"] });
  const view = { ...grid(bad, good), scrollHeight: 40000 };
  const run = createGridRunner(pass, { ...simulatedClock(),
    read: () => ({ folder, total: 1000, view }),
    scroll: () => assert.fail("no extra folder scan"),
  });
  assert.equal((await run()).reason, "repair");
  pass.confirmMarker("1", marker, folder, 1000, view);
  pass.beginAttempt("1", ["1"], folder, 1000, view);
  view.items[0] = fixed;
  assert.equal(pass.recovered("1", folder, 1000, view), true);
  const result = await run();
  assert.equal(result.reason, "complete");
  assert.equal(result.summary.covered, false);
  assert.equal(result.summary.seen, 2);
  assert.equal(result.controllerSession.verified, 1);
  assert.equal(result.summary.unresolved, 0);
});

test("unexpected grid displacement returns a direct offset and cannot repeat an attempt", async () => {
  const pass = createRepairPass(folder, 3, { scope: "folder", groupSize: 1 });
  const first = { ...grid(good), scrollHeight: 1000 };
  const last = { ...grid(bad, { ...bad, mediaId: "3", name: "c.heic" }),
    scrollTop: 200, scrollHeight: 1000 };
  let view = first;
  const run = createGridRunner(pass, { ...simulatedClock(),
    read: () => ({ folder, total: 3, view }), scroll: () => { view = last; },
  });
  assert.equal((await run()).resumeTop, 200);
  assert.deepEqual(pass.nextGroup(), ["1"]);
  pass.confirmMarker("1", marker, folder, 3, last);
  assert.throws(() => pass.beginGroup(["1", "3"], ["1", "3"], folder, 3, last));
  pass.beginAttempt("1", ["1"], folder, 3, last);
  last.items[0] = fixed;
  assert.equal(pass.recovered("1", folder, 3, last), true);
  assert.deepEqual(pass.nextGroup(), ["3"]);
  pass.skip("3");
  view = first;
  const displaced = await run();
  assert.equal(displaced.reason, "restore-position");
  assert.equal(displaced.resumeTop, 200);
  assert.equal(displaced.restoreBy, 200);
  view = last;
  assert.equal((await run()).reason, "complete");
});

test("live verification watches a delayed group together without moving the grid", async () => {
  const clock = simulatedClock();
  const pass = createRepairPass(folder, 4, { scope: "folder" });
  const extra = { ...bad, mediaId: "3", name: "c.heic" };
  const first = { ...grid(good), scrollHeight: 1192 };
  let top = 0;
  const moves = [];
  const current = () => ({
    ...grid(good, clock.now() >= 200 ? fixed : bad,
      clock.now() >= 600 ? { ...extra, ...good, name: extra.name, mediaId: "3" } : extra,
      { ...good, name: "d.heic", mediaId: "4" }),
    scrollHeight: 1192, scrollTop: top,
  });
  const run = createGridRunner(pass, { ...clock,
    read: () => ({ folder, total: 4, view: top ? current() : first }),
    scroll: (px) => { top += px; moves.push(px); },
  });
  assert.equal((await run()).reason, "repair");
  assert.deepEqual(moves, [392]);
  pass.confirmMarker("1", marker, folder, 4, current());
  pass.beginGroup(["1", "3"], ["3", "1"], folder, 4, current());
  const result = await run();
  assert.equal(result.reason, "complete");
  assert.equal(result.controllerSession.verified, 2);
  assert.equal(result.unverified, 0);
  assert.equal(result.reads, 5); // two original positions plus three group reads
  assert.equal(result.waitMs, 600);
  assert.equal(top, 392);
  assert.deepEqual(moves, [392]);
});

test("stale or mismatched tiles stay unverified, with no scroll, timeout retry or resubmit", async () => {
  const pass = createRepairPass(folder, 3, { scope: "folder" });
  const extra = { ...bad, mediaId: "3", name: "c.heic" };
  let view = grid(bad, good, extra);
  const run = createGridRunner(pass, { ...simulatedClock(),
    read: () => ({ folder, total: 3, view }),
    scroll: () => assert.fail("must stay at the submitted group"),
  });
  assert.equal((await run()).reason, "repair");
  pass.confirmMarker("1", marker, folder, 3, view);
  pass.beginGroup(["1", "3"], ["1", "3"], folder, 3, view);
  view = grid(fixed, good, { ...good, mediaId: "3", name: "wrong.heic" });
  let result = await run();
  assert.equal(result.reason, "verify");
  assert.equal(result.controllerSession.verified, 1);
  assert.equal(result.unverified, 1);
  view = grid(fixed, good, { ...extra, broken: false, errorTokens: [] });
  for (let i = 0; i < 4 && result.reason === "verify"; i++) result = await run();
  assert.equal(result.reason, "verification-stalled");
  assert.equal(result.waitMs, 30_000);
  assert.equal(result.unverified, 1);
  assert.throws(() => pass.beginAttempt("3", ["3"], folder, 3, grid(extra)));
  assert.deepEqual(pass.nextGroup(), []);
  view = grid(fixed, good, { ...good, name: extra.name, mediaId: "3" });
  const late = await run();
  assert.equal(late.reason, "complete");
  assert.equal(late.controllerSession.verified, 2);
});

test("a jump while verifying is handled before crediting any loaded thumbnail", async () => {
  const pass = createRepairPass(folder, 2, { scope: "folder" });
  let view = { ...grid(good), scrollHeight: 1192 };
  const target = { ...grid(bad), scrollTop: 392, scrollHeight: 1192 };
  const run = createGridRunner(pass, { ...simulatedClock(),
    read: () => ({ folder, total: 2, view }), scroll: () => { view = target; },
  });
  assert.equal((await run()).reason, "repair");
  pass.confirmMarker("1", marker, folder, 2, target);
  pass.beginAttempt("1", ["1"], folder, 2, target);
  view = { ...target, scrollTop: 0, items: [fixed] };
  const result = await run();
  assert.equal(result.reason, "restore-position");
  assert.equal(result.restoreBy, 392);
  assert.equal(result.unverified, 1);
  view.scrollTop += result.restoreBy;
  assert.equal((await run()).controllerSession.verified, 1);
});

import { createSearchState } from "../skills/codex/synology-generate-previews/scripts/preview-scanner.mjs";
import { readSearchViewport } from "../skills/codex/synology-generate-previews/scripts/read-viewport.mjs";
const selectors = {query: ".query", scope: ".space", count: ".count"};
function results() {
  const view = {...grid(good, {...good, mediaId:"3"}, {...bad, name:"a.heic.jpg"}),
    query:".heic", scope:"Personal", totalText:"3 results"};
  return { view, tab: {playwright:{evaluate: () => structuredClone(view)}} };
}

test("one search counts repeated names by ID and ignores false extension hits", async () => {
  const {tab} = results();
  const state = await createSearchState(tab, selectors);
  const {summary} = await runMicroBatch(tab, state, {bottomGrowthWaitMs:0});
  assert.equal(summary.done, true);
  assert.equal(summary.targetLoaded, 2);
  assert.equal(summary.otherMedia, 1);
  const {folder, total, view} = await readSearchViewport(tab, selectors);
  const repair = createRepairPass(folder, total, {scope:"folder"});
  assert.equal(repair.observe(folder, total, view).covered, false);
  assert.equal(repair.work(), null);
});

test("search stops on scope drift or wrong query", async () => {
  for (const change of [{scope:"Shared"}, {query:".jpg"}]) {
    const {tab, view} = results();
    const state = await createSearchState(tab, selectors);
    const start = await readSearchViewport(tab, selectors);
    const repair = createRepairPass(start.folder, start.total, {scope:"folder"});
    Object.assign(view, change);
    await assert.rejects(runMicroBatch(tab, state));
    await assert.rejects(async () => {
      const next = await readSearchViewport(tab, selectors);
      repair.observe(next.folder, next.total, next.view);
    });
  }
});

import { createSearchSample } from "../skills/codex/synology-generate-previews/scripts/search-sample.mjs";
test("read-only sample accepts missing metadata and counts overlapping keys once", () => {
  const observe = createSearchSample(3);
  const page = {query:".heic", space:"Personal", scrollTop:0,
    items:[{tileKey:"a",loaded:true},{tileKey:"b",loaded:true}]};
  assert.equal(observe(page).sampled, 2);
  const result = observe({...page, scrollTop:100, items:[page.items[1],{tileKey:"c",broken:true},{tileKey:"d"}]});
  assert.deepEqual(result,{reason:"limit",sampled:3,filenames:0,mediaIds:0,loaded:2,markers:1,uncertain:0});
});
test("read-only sample rejects scope drift, duplicate keys and gaps", () => {
  const page = {query:".heic", space:"Personal", scrollTop:0,items:[{tileKey:"a"}]};
  const observe = createSearchSample();
  observe(page);
  for (const change of [{space:"Shared"},{items:[...page.items,...page.items]},{items:[{tileKey:"c"}]}])
    assert.throws(() => observe({...page,scrollTop:100,...change}));
});

test("repair a visible error without a filename, count or numeric media ID", async () => {
  const {tab,view} = results();
  view.totalText = "";
  view.items = [{...bad, name:"", mediaId:null, tileKey:"visible-item"}];
  const start = await readSearchViewport(tab,{query:".query",scope:".space"});
  const pass = createRepairPass(start.folder,null,{scope:"folder"});
  const args = [start.folder,null,start.view];
  pass.observe(...args);
  const [id] = pass.nextGroup();
  assert.equal(id,"tile:visible-item");
  pass.confirmMarker(id,marker,...args);
  pass.beginGroup([id],[id],...args);
  start.view.items = [{...good,name:"",mediaId:id}];
  assert.equal(pass.verifyVisible(...args),true);
});

import { searchQueries } from "../skills/codex/synology-generate-previews/scripts/formats.mjs";

test("default sequential searches and explicit subsets", () => {
  assert.deepEqual(searchQueries(), [".heic", ".mov", ".mp4"]);
  assert.deepEqual(searchQueries("MP4"), [".mp4"]);
  assert.deepEqual(searchQueries([".MOV", "mp4", "mov"]), [".mov", ".mp4"]);
  assert.throws(() => searchQueries(".heic OR .mov"));
  assert.throws(() => searchQueries([]));
});

for (const extension of ["mov", "mp4"]) {
  test(extension + " isolates its search, skips false hits and verifies a repaired thumbnail", async () => {
    const {tab, view} = results();
    const config = {...selectors, extension};
    view.query = extension === "mp4" ? ".mov" : ".heic";
    await assert.rejects(readSearchViewport(tab, config));
    view.query = "." + extension;
    view.items = [{...bad, name:""}, {...bad, mediaId:"9", name:"other.jpg"}];
    const {folder, total, view: gridView} = await readSearchViewport(tab, config);
    const pass = createRepairPass(folder, total, {scope:"folder", extension});
    assert.equal(pass.verifyMs,60000);
    const args = [folder,total,gridView];
    pass.observe(...args);
    assert.deepEqual(pass.nextGroup(), ["1"]);
    pass.confirmMarker("1",marker,...args);
    pass.beginGroup(["1"],["1"],...args);
    gridView.items[0] = {...fixed,name:""};
    assert.equal(pass.verifyVisible(...args),true);
    view.items = [{...good,name:"clip."+extension.toUpperCase()}, {...bad,name:"other.jpg"}];
    const state = await createSearchState(tab, config);
    const {summary} = await runMicroBatch(tab,state,{bottomGrowthWaitMs:0});
    assert.equal(summary.query,view.query);
    assert.equal(summary.targetLoaded,1);
    assert.equal(summary.broken,0);
  });
}

test("fresh controller sessions cannot turn direct or earlier repairs into a zero total", () => {
  const first = createRepairPass(folder, 2, {scope:"folder"});
  const context = [folder, 2, grid(bad, good)];
  first.observe(...context);
  first.confirmMarker("1", marker, ...context);
  first.beginAttempt("1", ["1"], ...context);
  assert.equal(first.progress().unverified, 1);
  assert.equal(first.verifyVisible(folder, 2, grid(fixed, good)), true);
  assert.deepEqual(first.progress().controllerSession, {submitted:1, verified:1});
  const next = createRepairPass("search:.mov/Personal", null, {scope:"folder", extension:"mov"});
  assert.equal("repaired" in next.progress(), false);
  assert.equal("controllerSession" in next.progress(), false);
});
