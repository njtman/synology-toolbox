import assert from "node:assert/strict";
import test from "node:test";
import { createBrowsePass, createRepairPass } from "../skills/codex/synology-generate-previews/scripts/preview-repair.mjs";
import { readViewport, readFolderViewport } from "../skills/codex/synology-generate-previews/scripts/read-viewport.mjs";
import { createGridRunner, scrollStep } from "../skills/codex/synology-generate-previews/scripts/grid-runner.mjs";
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
const start = (total = 2) => createBrowsePass(folder, total, ".HEIC");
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
  const browse = start(items.length);
  const run = createGridRunner(browse, {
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
  assert.equal(browse.beginGroup, undefined);
  assert.equal(browse.work(), null);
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
  const browse = start();
  const run = createGridRunner(browse, { ...simulatedClock(),
    read: () => ({ folder, total: 2, view }), scroll: () => {} });
  assert.equal((await run()).reason, "scroll-stalled");
  assert.equal(browse.work(), null);
  const changed = createGridRunner(browse, { ...simulatedClock(),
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

import { readSearchViewport } from "../skills/codex/synology-generate-previews/scripts/read-viewport.mjs";
const selectors = {query: ".query", scope: ".space", count: ".count"};
function results() {
  const view = {...grid(good, {...good, mediaId:"3"}, {...bad, name:"a.heic.jpg"}),
    query:".heic", scope:"Personal", totalText:"3 results"};
  return { view, tab: {playwright:{evaluate: () => structuredClone(view)}} };
}

test("one search counts repeated names by ID and ignores false extension hits", async () => {
  const {tab} = results();
  const {folder, total, view} = await readSearchViewport(tab, selectors);
  const repair = createRepairPass(folder, total, {scope:"folder"});
  assert.equal(repair.observe(folder, total, view).covered, false);
  assert.equal(repair.work(), null);
});

test("search stops on scope drift or wrong query", async () => {
  for (const change of [{scope:"Shared"}, {query:".jpg"}]) {
    const {tab, view} = results();
    const start = await readSearchViewport(tab, selectors);
    const repair = createRepairPass(start.folder, start.total, {scope:"folder"});
    Object.assign(view, change);
    await assert.rejects(async () => {
      const next = await readSearchViewport(tab, selectors);
      repair.observe(next.folder, next.total, next.view);
    });
  }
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
    const browse = createBrowsePass(folder, null, extension);
    const result = await createGridRunner(browse, {
      ...simulatedClock(), read: () => readSearchViewport(tab, config), scroll: () => assert.fail()
    })();
    assert.equal(result.reason, "bottom-observed");
    assert.equal(result.summary.loaded, 1);
    assert.equal(result.summary.candidate, 0);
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

test("a lone error needs no example but must persist on the exact selection", () => {
  const pass = createRepairPass(folder, 1, {scope:"folder"});
  const args = [folder, 1, grid(bad)];
  pass.observe(...args);
  pass.confirmMarker("1", marker, ...args);
  for (const selected of [[], ["2"], ["1","2"], ["1","1"]]) {
    assert.throws(() => pass.beginAttempt("1", selected, ...args));
  }
  for (const item of [fixed, {...bad, errorTokens:[]}, {...bad, decoded:true},
                      {...bad, name:"changed.heic"}, {...bad, errorTokens:["different"]}]) {
    assert.throws(() => pass.beginAttempt("1", ["1"], folder, 1, grid(item)));
  }
  pass.beginAttempt("1", ["1"], ...args);
  assert.equal(pass.work(), "verify");
});

test("an unidentified search failure needs direct visual inspection", () => {
  const scope = "search:.heic/Personal";
  const pass = createRepairPass(scope, null, {scope:"folder"});
  assert.throws(() => pass.observe(scope, null, grid({...bad, mediaId:null})), /visually/);
  assert.deepEqual(pass.nextGroup(), []);
});
