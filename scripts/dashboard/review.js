"use strict";
const byId = id => document.getElementById(id);
const snapshot = JSON.parse(byId("data").textContent);
byId("data").remove();
const files = snapshot.files;
const labels = {
  keep: "Keep", rename: "Rename", move: "Move", reunite: "Reunite",
  quarantine: "Quarantine", review: "Review"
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
let action = "";
let view = "all";
let matches = [];
let page = 0;
let sort = "";
let direction = 1;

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
for (const file of files) {
  pathIndex.set(file.path, file);
  totalSize += file.size;
  file.name = filename(file.path);
  file.year = file.month ? file.month.slice(0,4) : "Unknown";
  file.suffix = suffixOf(file.name);
  file.reasons = [...new Set(file.reasons || [])];
  file.live = Boolean(file.partner || file.reasons.some(reason =>
    reason.startsWith("identifier ") || reason === "unpaired still image time"));
  file.search = [file.path, file.destination, file.retained, file.partner].join("\n").normalize().toLowerCase();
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
  snapshot.offline ? "Reclassified" : "Scanned",
  new Date(snapshot.timestamp).toLocaleString(undefined, {dateStyle:"medium", timeStyle:"short"}),
  number(snapshot.skipped) + " entries skipped"
].join(" · ");
byId("total").textContent = number(files.length) + " files · " + bytes(totalSize);

const views = {
  all: ["All files", () => true],
  duplicates: ["Duplicates", f => Boolean(f.group)],
  live: ["Live Photos", f => f.live]
};
for (const [id, [label, test]] of Object.entries(views)) {
  const button = add(byId("views"), "button", label);
  button.dataset.view = id;
  add(button, "small", number(files.filter(test).length));
  button.onclick = () => {
    view = id;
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
  select.onchange = refresh;
}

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
  const query = byId("search").value.trim().normalize().toLowerCase();
  const active = filters.filter(field => byId(field).value).map(field => [field, byId(field).value]);
  for (const field of filters) byId(field).classList.toggle("active", Boolean(byId(field).value));
  for (const button of byId("views").children) button.setAttribute("aria-pressed", button.dataset.view === view);
  for (const button of byId("actions").children) button.setAttribute("aria-pressed", button.className === action);
  matches = files.filter(file => (!action || file.action === action) && views[view][1](file)
    && (!query || file.search.includes(query))
    && active.every(([field, value]) => field === "reason"
      ? file.reasons.includes(value) : String(file[field]) === value));
  if (sort) matches.sort(compareRows);
  let text = number(matches.length) + " files · " + bytes(matches.reduce((sum,f) => sum + f.size, 0));
  if (view === "duplicates") text += " · " + number(new Set(matches.map(f => f.group)).size) + " groups";
  byId("result").textContent = text;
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
    add(add(row, "td"), "span", labels[file.action], "badge " + file.action);
    const proposal = add(row, "td");
    if (file.action === "review") {
      add(proposal, "span", file.reasons[0] || "Manual review");
      if (file.reasons.length > 1) add(proposal, "small", "+" + (file.reasons.length - 1) + " more");
    } else if (file.retained) {
      add(proposal, "span", "Keep " + filename(file.retained));
      add(proposal, "small", "Quarantine this copy");
    } else if (file.destination) pathCell(proposal, file.destination);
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
  section("Current path", file.path);
  if (file.reasons.length) section("Review reasons", file.reasons.join("\n"));
  if (file.destination) section(file.action === "review" ? "Blocked destination" : "Proposed path", file.destination);
  if (file.retained) section("Quarantine proposal", "The quarantine folder will be chosen before any moves.");
  if (file.group) {
    add(details, "h3", "Verified duplicates · Group " + file.group);
    for (const copy of groups.get(file.group)) {
      const label = keepers.has(copy.path) ? "Retained copy" : labels[copy.action];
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
  view = "all";
  sort = "";
  refresh();
};
refresh();
