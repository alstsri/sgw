// SGW Hunt — static viewer. Reads docs/data/<person>.json produced by export_viewer.py.
const PEOPLE = [
  { key: "adam", label: "Adam" },
  { key: "adam_finds", label: "Adam · Finds" },
  { key: "marissa", label: "Marissa" },
  { key: "coffee", label: "Coffee Review" },
  { key: "drops", label: "Roaster Drops" },
];
// Non-auction sets: coffee.json (kind "reviews") and drops.json (kind "drops").
const isReviews = () => state.data && ["reviews", "drops"].includes(state.data.kind);
const isDrops = () => state.data && state.data.kind === "drops";
// In the Finds set there's nothing to measure: the middle tier means "maybe".
const isFinds = () => state.person.endsWith("_finds");
const midLabel = () => (isFinds() ? "Maybe" : "Measure");

const state = { person: PEOPLE[0].key, rec: "all", type: "all", sort: "score", data: null };
const $ = (s) => document.querySelector(s);

// Favorites ("come back to this") persist per-browser across sweeps/reloads,
// keyed by the ShopGoodwill item id (stable; shared id space across people).
const FAV_KEY = "sgw_favorites";
function loadFavorites() {
  try { return new Set(JSON.parse(localStorage.getItem(FAV_KEY) || "[]")); }
  catch { return new Set(); }
}
const favorites = loadFavorites();
function saveFavorites() {
  try { localStorage.setItem(FAV_KEY, JSON.stringify([...favorites])); } catch {}
}
function toggleFavorite(id) {
  if (favorites.has(id)) favorites.delete(id); else favorites.add(id);
  saveFavorites();
}

// Map a hunter category to the type filter: Shoes/Clothing, or for Finds the
// kind of thing itself.
const FIND_TYPES = {
  blankets: "Blankets", mahjong: "Mahjong", needlepoint: "Needlepoint",
  audio: "Audio", crystals: "Crystals", postmodern: "Postmodern",
  coffee: "Coffee", ceramics: "Ceramics", modernism: "Modernism",
};
function typeOf(category) {
  const c = (category || "").toLowerCase();
  if (FIND_TYPES[c]) return FIND_TYPES[c];
  if (c === "shoes") return "Shoes";
  return "Clothing";
}

function fmtCountdown(endIso) {
  if (!endIso) return { text: "", soon: false, ended: true };
  const end = new Date(endIso.replace(" ", "T"));
  const ms = end - new Date();
  if (isNaN(end)) return { text: "", soon: false, ended: false };
  if (ms <= 0) return { text: "ended", soon: false, ended: true };
  const d = Math.floor(ms / 86400000);
  const h = Math.floor((ms % 86400000) / 3600000);
  const m = Math.floor((ms % 3600000) / 60000);
  let text = d > 0 ? `${d}d ${h}h` : h > 0 ? `${h}h ${m}m` : `${m}m`;
  return { text: text + " left", soon: ms < 86400000, ended: false };
}

// Marissa's hunter stores a size-match STATUS (accept/maybe/unknown) instead of a
// literal size. Relabel those for clarity; pass real size strings through as-is.
function sizeLabel(size) {
  if (!size || size === "not verified") return "";
  const s = size.toLowerCase();
  if (s === "accept") return "✓ fits";
  if (s === "maybe") return "verify fit";
  if (s === "unknown") return "size?";
  return size;
}

function card(item) {
  const cd = fmtCountdown(item.end_time);
  const a = document.createElement("a");
  a.className = "card";
  a.href = item.url;
  a.target = "_blank";
  a.rel = "noopener";
  const price = item.price != null ? `$${item.price}` : "—";
  const size = sizeLabel(item.size);
  a.innerHTML = `
    <div class="imgwrap">
      <img loading="lazy" src="${item.image}" alt="" onerror="this.parentElement.parentElement.remove()" />
      <span class="badge ${item.rec}" data-m="${item.rec}">${item.rec === "Need measurements" ? midLabel().toLowerCase() : item.rec}</span>
      <span class="score">${Number(item.score).toFixed(1)}</span>
      ${item.new ? `<span class="new-star" title="New since the last sweep">★</span>` : ""}
      <span class="countdown ${cd.soon ? "soon" : ""}">${cd.text}</span>
    </div>
    <div class="body">
      <div class="title">${item.title}</div>
      <div class="row">
        <span class="price">${price}</span>
        <span class="row-right">
          <span class="bids">${item.bids || 0} bid${item.bids === 1 ? "" : "s"}</span>
          <button class="heart ${favorites.has(item.id) ? "active" : ""}" data-id="${item.id}" aria-label="Save for later">♥</button>
        </span>
      </div>
      ${size ? `<div class="size" data-fit="${item.size}">${size}</div>` : ""}
      ${item.size_note ? `<div class="size-note">${item.size_note}</div>` : ""}
    </div>`;
  return a;
}

// Coffee Review card: roaster logo, score, coffee, roaster, price, date.
function reviewCard(item) {
  const a = document.createElement("a");
  a.className = "card review";
  a.href = item.url;
  a.target = "_blank";
  a.rel = "noopener";
  a.innerHTML = `
    <div class="imgwrap">
      ${item.image ? `<img loading="lazy" src="${item.image}" alt="" />` : ""}
      <span class="badge review-score">${item.score}</span>
      ${item.new ? `<span class="new-star" title="New since the last check">★</span>` : ""}
    </div>
    <div class="body">
      <div class="title">${item.title}</div>
      <div class="roaster">${item.roaster}</div>
      <div class="row">
        <span class="price">${item.price || "—"}</span>
        <span class="row-right">
          <span class="bids">${item.review_date}</span>
          <button class="heart ${favorites.has(item.id) ? "active" : ""}" data-id="${item.id}" aria-label="Save for later">♥</button>
        </span>
      </div>
    </div>`;
  return a;
}

// Roaster Drops card: bag photo, roaster, coffee, price, rare-lot badge.
function dropCard(item) {
  const a = document.createElement("a");
  a.className = "card drop";
  a.href = item.url;
  a.target = "_blank";
  a.rel = "noopener";
  a.innerHTML = `
    <div class="imgwrap">
      ${item.image ? `<img loading="lazy" src="${item.image}" alt="" />` : ""}
      ${item.rare ? `<span class="badge rare">rare</span>` : ""}
      ${item.new ? `<span class="new-star" title="New since the last check">★</span>` : ""}
    </div>
    <div class="body">
      <div class="title">${item.title}</div>
      <div class="roaster">${item.roaster}</div>
      <div class="row">
        <span class="price">${item.price || "—"}</span>
        <span class="row-right">
          <span class="bids">${item.first_seen ? "seen " + item.first_seen.slice(5) : ""}</span>
          <button class="heart ${favorites.has(item.id) ? "active" : ""}" data-id="${item.id}" aria-label="Save for later">♥</button>
        </span>
      </div>
    </div>`;
  return a;
}

function renderReviews(grid) {
  let items = state.data.items.slice();
  if (state.rec === "new") items = items.filter((it) => it.new);
  else if (state.rec === "fav") items = items.filter((it) => favorites.has(it.id));
  if (isDrops()) {
    if (state.type === "rare") items = items.filter((it) => it.rare);
    else if (state.type !== "all") items = items.filter((it) => it.roaster === state.type);
    const failed = Object.entries(state.data.status || {}).filter(([, v]) => v.startsWith("failed")).map(([k]) => k);
    $("#meta").textContent = `${items.length} coffees in stock · ${state.data.source_run}` +
      (failed.length ? ` · couldn't reach: ${failed.join(", ")}` : "");
  } else {
    $("#meta").textContent = `${items.length} coffees at 95+ · ${state.data.source_run}`;
  }
  if (!items.length) { grid.innerHTML = '<div class="empty">Nothing here yet.</div>'; return; }
  for (const it of items) grid.appendChild(isDrops() ? dropCard(it) : reviewCard(it));
}

function render() {
  const grid = $("#grid");
  grid.innerHTML = "";
  if (!state.data) { grid.innerHTML = '<div class="empty">Loading…</div>'; return; }
  if (isReviews()) return renderReviews(grid);
  let items = state.data.items.slice();
  // Hide already-ended listings
  items = items.filter((it) => !fmtCountdown(it.end_time).ended);
  if (state.rec === "new") items = items.filter((it) => it.new);
  else if (state.rec === "fav") items = items.filter((it) => favorites.has(it.id));
  else if (state.rec !== "all") items = items.filter((it) => it.rec === state.rec);
  if (state.type !== "all") items = items.filter((it) => typeOf(it.category) === state.type);
  if (state.sort === "end") {
    items.sort((a, b) => new Date(a.end_time.replace(" ", "T")) - new Date(b.end_time.replace(" ", "T")));
  }
  $("#meta").textContent = `${items.length} live · swept from ${state.data.source_run}`;
  if (!items.length) { grid.innerHTML = '<div class="empty">No live items in this filter.</div>'; return; }
  for (const it of items) grid.appendChild(card(it));
}

async function load(person) {
  state.person = person;
  state.data = null;
  render();
  try {
    const res = await fetch(`data/${person}.json?t=${Date.now()}`);
    state.data = await res.json();
  } catch (e) {
    state.data = { items: [], source_run: "—" };
  }
  state.type = "all";
  const mid = document.querySelector('#filters [data-rec="Need measurements"]');
  if (mid) mid.textContent = midLabel();
  // Review sets have no Buy/Watch tiers, types or end times.
  document.body.classList.toggle("reviews-mode", isReviews());
  document.body.classList.toggle("drops-mode", isDrops());
  if (isReviews() && !["all", "new", "fav"].includes(state.rec)) {
    state.rec = "all";
    $("#filters").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x.dataset.rec === "all"));
  }
  buildTypes();
  render();
}

function buildTypes() {
  const wrap = $("#types");
  wrap.innerHTML = "";
  if (isDrops()) {
    // Filter drops by roaster, plus a "Rare lots" shortcut.
    const roasters = [...new Set(state.data.items.map((it) => it.roaster))];
    [["all", "All roasters"], ["rare", "Rare lots"], ...roasters.map((r) => [r, r])].forEach(([k, label], i) => {
      const b = document.createElement("button");
      b.textContent = label;
      b.dataset.type = k;
      if (i === 0) b.className = "active";
      wrap.appendChild(b);
    });
    return;
  }
  const present = new Set((state.data.items || []).map((it) => typeOf(it.category)));
  const order = ["Shoes", "Clothing", ...Object.values(FIND_TYPES)].filter((t) => present.has(t));
  if (order.length < 2) return; // no point showing one button
  const all = document.createElement("button");
  all.textContent = "All types";
  all.dataset.type = "all";
  all.className = "active";
  wrap.appendChild(all);
  order.forEach((t) => {
    const b = document.createElement("button");
    b.textContent = t;
    b.dataset.type = t;
    wrap.appendChild(b);
  });
}

function buildTabs() {
  const tabs = $("#tabs");
  PEOPLE.forEach((p) => {
    const b = document.createElement("button");
    b.textContent = p.label;
    if (p.key === state.person) b.className = "active";
    b.onclick = () => {
      tabs.querySelectorAll("button").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      load(p.key);
    };
    tabs.appendChild(b);
  });
}

$("#grid").addEventListener("click", (e) => {
  const btn = e.target.closest(".heart");
  if (!btn) return;
  e.preventDefault();
  e.stopPropagation();
  const raw = btn.dataset.id;
  toggleFavorite(/^\d+$/.test(raw) ? Number(raw) : raw);
  render();
});

$("#filters").addEventListener("click", (e) => {
  if (e.target.tagName !== "BUTTON") return;
  $("#filters").querySelectorAll("button").forEach((x) => x.classList.remove("active"));
  e.target.classList.add("active");
  state.rec = e.target.dataset.rec;
  render();
});

$("#types").addEventListener("click", (e) => {
  if (e.target.tagName !== "BUTTON") return;
  $("#types").querySelectorAll("button").forEach((x) => x.classList.remove("active"));
  e.target.classList.add("active");
  state.type = e.target.dataset.type;
  render();
});

$("#sort").addEventListener("click", (e) => {
  if (e.target.tagName !== "BUTTON") return;
  $("#sort").querySelectorAll("button").forEach((x) => x.classList.remove("active"));
  e.target.classList.add("active");
  state.sort = e.target.dataset.sort;
  render();
});

buildTabs();
load(state.person);
// Refresh countdowns every minute
setInterval(render, 60000);
