"use strict";
const byId = id => document.getElementById(id);
const snapshot = JSON.parse(byId("data").textContent);
const audit = JSON.parse(byId("audit").textContent);
byId("data").remove();
const files = snapshot.files;
const inventoryRows = new Map(files.map((file, i) => [file.inventory_index ?? i, file]));
const journal = snapshot.progress;
const operations = {renames:"Photo renames", videos:"Standalone videos", sidecars:"AAE relocations",
  live_pairs:"Live Photos reunited", live_stills:"Live Photo still renames"};
const labels = journal ? {review:"Review", quarantine:"Quarantine", completed:"Completed", keep:"Keep"} : {
  keep: "Keep", rename: "Rename", move: "Move", reunite: "Reunite",
  associate: "Associate", quarantine: "Quarantine", review: "Review"
};
const roots = ["Mobile Backup", "Other"];
const number = new Intl.NumberFormat("en-US").format;
const compact = new Intl.NumberFormat("en-US", {notation:"compact", maximumFractionDigits:1}).format;
const sizeFormat = new Intl.NumberFormat("en-US", {maximumFractionDigits:2}).format;
const collator = new Intl.Collator(undefined, {numeric:true, sensitivity:"base"});
const pathIndex = new Map();
const groups = new Map();
const keepers = new Set();
const totals = new Map();
const pageSize = 50;
const storageKey = "photo-review:<!--SNAPSHOT-->";
let deferred = new Set();
let persistent = false;
let action = "";
let view = journal ? "outstanding" : "all";
let matches = [];
let page = 0;
let sort = "";
let direction = 1;

const guidance = {
  "Outstanding rename": "The pilot left this filename unchanged. Check same-number videos, sidecars and naming conflicts before renaming.",
  "Outstanding video relocation": "This video remains in Other. Check for companions and duplicates before moving it.",
  "Outstanding relocation": "Check the capture month and destination before moving this file.",
  "Live Photo on hold": "Check for additional files with the same stem before moving this clip. Inspect its matching still below.",
  "AAE original on hold": "The likely original is under review or proposed for quarantine. Leave the sidecar in place.",
  "AAE destination conflict": "Another file occupies or claims the proposed sidecar name. Keep the original edit file in place.",
  "missing or uncertain capture month": "Check the recorded dates against the original on your phone. If you cannot confirm the month, defer the file. A copy date may reflect the backup.",
  "missing year/month folder": "Confirm the capture date and look for an existing month folder in the mobile library. Defer if the folder is absent or empty in the saved inventory.",
  "ambiguous year/month folder": "Multiple folders match this month. Check which device and folder should receive this file before choosing a destination.",
  "destination conflict": "The proposed path is occupied or claimed by another proposal. Search its filename and compare both files. Keep both until you can verify which one belongs there.",
  "review duplicate group": "Compare the verified copies below. Prefer the copy with its original companions and the correct capture folder. Defer the entire group if the best copy is unclear.",
  "possible companions by filename": "A matching filename could be reused. Compare the capture dates and related files below. Keep possible stills, movies and edits together until you can verify the relationship.",
  "matching name and capture time": "This photo and MOV have the same base name and capture times within five seconds. Check for motion in the original photo. Defer both if you cannot verify the pairing.",
  "possible edit companion": "A sidecar may contain edits for this file. Keep the edit with its original and defer changes if their relationship is unclear.",
  "protected companion group": "A linked file has another hold. Inspect its review reasons before considering a change to either component.",
  "partner requires review": "Open the linked partner and check its destination conflict. Keep both files together.",
  "preserve edit sidecar": "This file may contain editing instructions. Preserve it with the original. You can defer it without interpreting its contents.",
  "identifier photo_only": "The report found a still without its matching movie. Check the original Live Photo on your phone if available. Keep the still even if no movie is found.",
  "identifier mov_only": "The report found a movie without its matching still. Look for its original Live Photo before treating it as standalone video.",
  "identifier ambiguous": "The identifier does not establish one unique still and movie pair. Compare the related files and keep all components together.",
  "conflicting pair dates": "The still and movie indicate different months. Check capture time and timezone near the month boundary before selecting a folder.",
  "check pair location or basename": "Compare the linked still and movie paths. The name or location prevents a confident reunion. Defer both if uncertain.",
  "media group identifier": "This file may belong to a media group. Check for related originals before renaming or relocating it.",
  "unpaired still image time": "This movie may be part of a Live Photo. Look for the corresponding still before moving it."
};

function advice(reason) {
  return guidance[reason] || "Check the recorded dates and related files. Defer this item if you cannot confirm a safe change.";
}

function loadDecisions() {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) || "[]");
    deferred = new Set(saved.filter(i => Number.isInteger(i) &&
      (inventoryRows.get(i)?.action === "review" || inventoryRows.get(i)?.association)));
    persistent = true;
  } catch {
    persistent = false;
  }
}

function decide(items, defer) {
  for (const file of items) {
    if (file.action !== "review" && !file.association) continue;
    if (defer) deferred.add(file.index);
    else deferred.delete(file.index);
  }
  if (persistent) {
    try {
      localStorage.setItem(storageKey, JSON.stringify([...deferred]));
    } catch {
      persistent = false;
    }
  }
  refresh();
}

function storageMessage() {
  return persistent ? "Decisions stay in this browser for this report." : "Session only. Closing this tab loses decisions.";
}

function updateQueue() {
  const held = [...deferred].filter(i => inventoryRows.get(i).action === "review").length;
  const pending = (totals.get("review")?.count || 0) - held;
  const scope = byId("scope");
  scope.options[0].text = "Pending · " + number(pending);
  scope.options[1].text = "Deferred · " + number(held);
  const label = scope.value === "pending" ? "Defer" : "Return to pending";
  byId("bulk").textContent = label + " (" + number(matches.length) + " matching)";
  byId("bulk").disabled = matches.length === 0;
  byId("storage").textContent = storageMessage();
  byId("guidance").textContent = byId("reason").value ? advice(byId("reason").value) :
    "Choose a review reason for guidance, or open a file to inspect the evidence. Deferring keeps a file on hold and hides it from Pending.";
}

function add(parent, tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  parent.append(node);
  return node;
}

function bytes(value) {
  const units = ["B","KB","MB","GB","TB","PB"];
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit++;
  }
  return sizeFormat(value) + " " + units[unit];
}

function tally(items, field) {
  const counts = new Map();
  for (const item of items) {
    const value = item[field];
    counts.set(value, (counts.get(value) || 0) + 1);
  }
  return counts;
}

function filename(path) {
  return path.slice(path.lastIndexOf("/") + 1);
}

function suffixOf(name) {
  const suffix = name.slice(0, name.lastIndexOf(".")).match(/(?: \([1-9]\d*\))+$/);
  if (!suffix) return "None";
  return suffix[0].includes(") (") ? "Nested" : suffix[0].trim();
}

let totalSize = 0;
for (const [index, file] of files.entries()) {
  file.index = file.inventory_index ?? index;
  file.mismatch = audit?.[index];
  pathIndex.set(file.path, file);
  totalSize += file.size;
  file.name = filename(file.path);
  file.year = file.month ? file.month.slice(0,4) : "Unknown";
  file.suffix = suffixOf(file.name);
  file.reasons = [...new Set(file.reasons || [])];
  file.live = Boolean(file.partner || file.reasons.some(reason =>
    reason.startsWith("identifier ") || reason === "unpaired still image time"));
  file.search = [file.path, file.original_path, file.destination, file.retained, file.partner, ...(file.association || [])].join("\n").normalize().toLowerCase();
  if (file.group) {
    if (!groups.has(file.group)) groups.set(file.group, []);
    groups.get(file.group).push(file);
  }
  if (file.retained) keepers.add(file.retained);
  if (!totals.has(file.action)) totals.set(file.action, {count:0, size:0});
  const bucket = totals.get(file.action);
  bucket.count++;
  bucket.size += file.size;
}

byId("source").textContent = [
  journal ? "Pilot journal · Inventory from" : snapshot.offline ? "Reclassified" : "Scanned",
  new Date(snapshot.timestamp).toLocaleString(undefined, {dateStyle:"medium", timeStyle:"short"}),
  number(snapshot.skipped) + " entries skipped"
].join(" · ");
byId("total").textContent = number(files.length) + " files · " + bytes(totalSize);

if (journal) {
  const {review = 0, quarantine = 0} = journal.totals;
  const remaining = review + quarantine;
  const settled = files.length - remaining;
  byId("journal").hidden = false;
  document.body.classList.add("reconciled");
  byId("remaining").textContent = number(remaining);
  byId("split").textContent = number(review) + " to review · " + number(quarantine) + " proposed for quarantine";
  byId("resolved").textContent = number(settled) + " kept or completed";
  byId("meter").max = files.length || 1;
  byId("meter").value = settled;
  byId("percent").textContent = (100 * settled / (files.length || 1)).toFixed(2) + "%";
  for (const [key, label] of Object.entries(operations)) {
    const cell = add(byId("milestones"), "div");
    add(cell, "strong", number(journal.operations[key] || 0));
    add(cell, "small", label);
  }
  if (journal.purge) {
    const {removed, bytes: size, groups} = journal.purge;
    const result = byId("purge");
    result.hidden = false;
    add(result, "strong", number(removed) + " duplicate copies removed · " + bytes(size));
    add(result, "div", "SHA-256 verified after removal for every retained copy. " +
      number(groups) + " duplicate groups remain in the saved inventory.");
  }
  document.querySelector("footer").textContent = "Offline totals reflect the saved inventory and logged changes. Later uploads and unlogged changes are excluded.";
}
const views = {
  ...(journal ? {outstanding: ["Outstanding", f => ["review","quarantine"].includes(f.action)]} : {}),
  all: ["All files", () => true],
  duplicates: [journal?.purge ? "Remaining duplicates" : "Duplicates", f => Boolean(f.group)],
  live: ["Live Photos", f => f.live]
};
if (audit) views.folders = ["Folder mismatches", f => Boolean(f.mismatch)];
for (const [id, [label, test]] of Object.entries(views)) {
  const button = add(byId("views"), "button", label);
  button.dataset.view = id;
  add(button, "small", number(files.filter(test).length));
  button.onclick = () => {
    view = id;
    if (journal) action = "";
    sort = id === "duplicates" ? "group" : "";
    direction = 1;
    refresh();
  };
}

for (const [id, label] of Object.entries(labels)) {
  const {count, size} = totals.get(id) || {count:0, size:0};
  const button = add(byId("actions"), "button", undefined, id);
  add(button, "span", label);
  add(button, "strong", number(count));
  add(button, "small", bytes(size));
  button.onclick = () => {
    action = action === id ? "" : id;
    if (journal) view = "all";
    refresh();
  };
  if (count) add(byId("distribution"), "i", undefined, id).style.flex = count;
}

const filterLabels = {
  root:"Both folders", year:"All years", ext:"All file types", suffix:"All suffixes", reason:"All review reasons"
};
const filters = Object.keys(filterLabels);
function display(key, value) {
  if (key === "root") return roots[value];
  if (key === "ext") return value.toUpperCase();
  return value;
}

for (const field of filters) {
  const select = byId(field);
  select.add(new Option(filterLabels[field], ""));
  const counts = field === "reason" ? new Map() : tally(files, field);
  if (field === "reason") {
    for (const file of files) {
      for (const reason of file.reasons) counts.set(reason, (counts.get(reason) || 0) + 1);
    }
  }
  for (const value of [...counts.keys()].sort(collator.compare)) {
    select.add(new Option(display(field, value) + " · " + number(counts.get(value)), value));
  }
  select.onchange = () => {
    if (field === "reason" && select.value) action = "review";
    refresh();
  };
}

byId("scope").onchange = refresh;
byId("bulk").onclick = () => {
  clearTimeout(searchTimer);
  refresh();
  const defer = byId("scope").value === "pending";
  const message = defer ? "Defer all matching review items" : "Return all matching items to pending";
  if (matches.length && confirm(message + " across all pages (" + number(matches.length) + " files)?")) {
    decide(matches, defer);
  }
};

function chartButton(parent, field, value, count) {
  const button = add(parent, "button");
  button.title = display(field, value) + " · " + number(count) + " files";
  button.setAttribute("aria-label", button.title);
  button.onclick = () => {
    const select = byId(field);
    select.value = select.value === value ? "" : value;
    refresh();
  };
  return button;
}

function charts() {
  const years = byId("years");
  const bars = byId("bars");
  years.replaceChildren();
  bars.replaceChildren();
  const counts = tally(matches, "year");
  const maximum = Math.max(1, ...counts.values());
  for (const year of [...counts.keys()].sort()) {
    const count = counts.get(year);
    const button = chartButton(years, "year", year, count);
    add(button, "span", compact(count));
    add(button, "i").style.height = Math.max(3, 76 * count / maximum) + "px";
    add(button, "span", year === "Unknown" ? "N/A" : year);
  }
  const field = action === "rename" && !byId("suffix").value ? "suffix" : "ext";
  byId("breakdown").textContent = field === "ext" ? "Top file types" : "Top filename suffixes";
  const ranked = [...tally(matches, field)].sort((a,b) => b[1] - a[1]).slice(0,5);
  for (const [value, count] of ranked) {
    const button = chartButton(bars, field, value, count);
    add(button, "span", display(field, value));
    const track = add(button, "b");
    add(track, "i").style.width = Math.max(1, 100 * count / ranked[0][1]) + "%";
    add(button, "span", number(count));
  }
  document.querySelector(".charts").hidden = matches.length === 0;
}

function compareRows(a, b) {
  if (sort === "size" || sort === "group") return direction * (a[sort] - b[sort]);
  return direction * collator.compare(a[sort] || "", b[sort] || "");
}

function refresh() {
  const reviewing = action === "review";
  byId("queue").hidden = !reviewing;
  if (!reviewing) byId("reason").value = "";
  const query = byId("search").value.trim().normalize().toLowerCase();
  const active = filters.filter(field => byId(field).value).map(field => [field, byId(field).value]);
  for (const field of filters) byId(field).classList.toggle("active", Boolean(byId(field).value));
  for (const button of byId("views").children) button.setAttribute("aria-pressed", button.dataset.view === view);
  for (const button of byId("actions").children) button.setAttribute("aria-pressed", button.className === action);
  matches = files.filter(file => (!action || file.action === action) && views[view][1](file)
    && (!reviewing || deferred.has(file.index) === (byId("scope").value === "deferred"))
    && (!query || file.search.includes(query))
    && active.every(([field, value]) => field === "reason"
      ? file.reasons.includes(value) : String(file[field]) === value));
  if (sort) matches.sort(compareRows);
  let text = number(matches.length) + " files · " + bytes(matches.reduce((sum,f) => sum + f.size, 0));
  if (view === "duplicates") text += " · " + number(new Set(matches.map(f => f.group)).size) + " groups";
  byId("result").textContent = text;
  if (reviewing) updateQueue();
  charts();
  page = 0;
  renderPage();
}

function pathCell(cell, path) {
  add(cell, "span", filename(path));
  add(cell, "small", path.slice(0, path.lastIndexOf("/")));
  cell.title = path;
}

function renderPage() {
  for (const button of document.querySelectorAll("[data-sort]")) {
    const active = sort === button.dataset.sort;
    button.textContent = button.dataset.label + (active ? (direction === 1 ? " ↑" : " ↓") : "");
    button.parentNode.setAttribute("aria-sort", active ? (direction === 1 ? "ascending" : "descending") : "none");
  }
  const start = page * pageSize;
  const end = Math.min(start + pageSize, matches.length);
  const pageCount = Math.ceil(matches.length / pageSize);
  byId("jump").max = Math.max(1, pageCount);
  byId("jump").value = page + 1;
  byId("jump").disabled = pageCount <= 1;
  byId("page").textContent = "of " + number(Math.max(1, pageCount));
  byId("prev").disabled = !page;
  byId("next").disabled = end === matches.length;
  byId("empty").hidden = matches.length > 0;
  const body = byId("records");
  body.replaceChildren();
  for (const file of matches.slice(start,end)) {
    const row = add(body, "tr");
    row.onclick = () => inspect(file);
    const current = add(row, "td");
    add(current, "button", file.name).title = file.path;
    const extra = file.group ? "Group " + file.group + " · " + roots[file.root] : file.path.slice(0,file.path.lastIndexOf("/"));
    add(current, "small", extra);
    if (file.mismatch) add(current, "small", "Folder " + file.mismatch.current + " · Capture " + file.month, "warning");
    if (file.association) add(current, "small", "Linked AAE proposal");
    add(add(row, "td"), "span", deferred.has(file.index) ? "Deferred" : labels[file.action], "badge " + file.action);
    const proposal = add(row, "td");
    if (file.operation) {
      add(proposal, "span", operations[file.operation]);
      add(proposal, "small", "From " + filename(file.original_path));
    } else if (file.action === "review") {
      add(proposal, "span", file.reasons[0] || "Manual review");
      if (file.reasons.length > 1) add(proposal, "small", "+" + (file.reasons.length - 1) + " more");
    } else if (file.retained) {
      add(proposal, "span", "Keep " + filename(file.retained));
      add(proposal, "small", "Quarantine this copy");
    } else if (file.destination) pathCell(proposal, file.destination);
    else if (file.preserved_suffix) add(proposal, "small", "Keep numbered filename");
    else add(proposal, "small", keepers.has(file.path) ? "Retained copy" : "Keep in place");
    add(row, "td", file.month || "Unknown");
    add(row, "td", bytes(file.size));
    add(row, "td", "›");
  }
}

const dialog = document.querySelector("dialog");
const historyStack = [];
function inspect(file) {
  if (!dialog.open) {
    historyStack.length = 0;
    dialog.showModal();
  }
  historyStack.push(file);
  byId("back").hidden = historyStack.length < 2;
  const details = byId("details");
  details.replaceChildren();
  add(details, "span", labels[file.action], "badge " + file.action);
  add(details, "h2", file.name).id = "title";
  add(details, "small", [roots[file.root], bytes(file.size), file.month || "Unknown capture date"].join(" · "));
  function section(label, text) {
    add(details, "h3", label);
    add(details, "div", text, "detail");
  }
  function linked(path, prefix) {
    const other = pathIndex.get(path);
    const text = prefix + "\n" + path;
    if (!other || file === other) add(details, "div", text, "detail");
    else add(details, "button", text, "link").onclick = () => inspect(other);
  }
  section(journal ? "Journal path" : "Current path", file.path);
  if (file.original_path) section("Original path", file.original_path);
  if (file.preserved_suffix) {
    section("Numbered filename preserved", "Another file with different contents would share the clean name. The existing suffix distinguishes this file.");
  }
  if (file.mismatch) {
    const status = {
      unique: "One matching month folder is visible in the inventory.",
      missing: "No matching month folder is visible in the inventory.",
      ambiguous: "Several folders match the capture month."
    };
    section("Check folder before renaming",
      "Filed under " + file.mismatch.current + " · Recorded capture " + file.month + "\n" +
      status[file.mismatch.destination] + " Verify the recorded dates below before using the original proposal.");
  }
  if (file.action === "review") {
    const held = deferred.has(file.index);
    const button = add(details, "button", held ? "Return to pending" : "Defer this file", "decision");
    add(details, "small", storageMessage());
    button.onclick = () => {
      decide([file], !held);
      historyStack.pop();
      inspect(file);
    };
    for (const reason of file.reasons) {
      add(details, "h3", reason);
      add(details, "p", advice(reason), "advice");
    }
  }
  if (file.destination) section(file.action === "review" ? "Blocked destination" : "Proposed path", file.destination);
  if (file.association) {
    const members = file.association.map(path => pathIndex.get(path));
    const held = deferred.has(file.index);
    section("Coordinated AAE proposal", "One camera number and timing match survived the checks. A timezone may be inferred. This does not prove ownership. Review these files together.");
    for (const [index, member] of members.entries()) {
      if (member === file) continue;
      const role = ["Edit sidecar", "Likely original", "Live Photo companion"][index];
      linked(member.path, role + " · " + labels[member.action]);
      if (member.destination) section(role + " proposed path", member.destination);
    }
    const button = add(details, "button", held ? "Restore linked proposal" : "Defer linked proposal", "decision");
    add(details, "small", storageMessage() + " Linked files stay visible with their action.");
    button.onclick = () => {
      decide(members, !held);
      historyStack.pop();
      inspect(file);
    };
  }
  if (file.retained) section("Quarantine proposal", "The quarantine folder will be chosen before any moves.");
  if (file.group) {
    add(details, "h3", "Verified duplicates · Group " + file.group);
    for (const copy of groups.get(file.group)) {
      let label = labels[copy.action];
      if (keepers.has(copy.path)) {
        label = "Retained copy";
        if (copy.destination && copy.action !== "review") label += " → " + copy.destination;
      }
      linked(copy.path, label + (copy === file ? " · Selected" : ""));
    }
  }
  if (file.partner) {
    add(details, "h3", "Live Photo candidate · Matching content identifier");
    linked(file.partner, pathIndex.get(file.partner)?.root === file.root ? "Same root" : "Split between roots");
  }
  if (file.dates) section("Recorded dates", Object.entries(file.dates).map(([k,v]) => k + "  " + v).join("\n"));
  const related = [...new Set(file.related || [])].filter(path =>
    path !== file.partner && !(file.group && pathIndex.get(path)?.group === file.group));
  if (related.length) {
    add(details, "h3", "Related files");
    for (const path of related) linked(path, "Inspect related file");
  }
  dialog.scrollTop = 0;
  byId("close").focus();
}

byId("back").onclick = () => {
  historyStack.pop();
  inspect(historyStack.pop());
};
byId("close").onclick = () => dialog.close();
dialog.onclick = event => {
  if (event.clientX < dialog.getBoundingClientRect().left && event.target === dialog) dialog.close();
};
byId("prev").onclick = () => { page--; renderPage(); };
byId("next").onclick = () => { page++; renderPage(); };
byId("jump").onchange = event => {
  const input = event.target;
  if (input.value && input.validity.valid) page = Number(input.value) - 1;
  renderPage();
};
byId("jump").onkeydown = event => {
  if (event.key === "Enter") event.target.blur();
};
for (const button of document.querySelectorAll("[data-sort]")) {
  button.dataset.label = button.textContent;
  button.onclick = () => {
    direction = sort === button.dataset.sort ? -direction : 1;
    sort = button.dataset.sort;
    refresh();
  };
}
let searchTimer;
byId("search").oninput = () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(refresh, 140);
};
byId("clear").onclick = () => {
  for (const field of [...filters, "search"]) byId(field).value = "";
  action = "";
  byId("scope").value = "pending";
  view = journal ? "outstanding" : "all";
  sort = "";
  refresh();
};
loadDecisions();
refresh();
