/* IDF Graph frontend */
"use strict";

const state = {
  meta: null,
  catColor: {},
  catShape: {},
  enabled: new Set(),
  cy: null,
};

const el = (id) => document.getElementById(id);

function toast(msg, ms = 2600) {
  const t = el("toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), ms);
}

/* ---------------- init (one-time wiring) ---------------- */
async function init() {
  el("apply").addEventListener("click", loadGraph);
  el("fit").addEventListener("click", () => state.cy && state.cy.fit(null, 40));
  document.querySelectorAll("#viewtabs button").forEach((b) => b.addEventListener("click", () => {
    const geo = b.dataset.view === "geo";
    document.querySelectorAll("#viewtabs button").forEach((x) => x.classList.toggle("active", x === b));
    el("cy").classList.toggle("hidden", geo);
    el("geo").classList.toggle("hidden", !geo);
    if (geo) Geo.show(); else { Geo.hide(); state.cy && state.cy.resize(); }
  }));
  el("panelclose").addEventListener("click", () => el("panel").classList.add("hidden"));
  // Edge-type toggles: instant client-side filter, no re-layout.
  ["refs", "plumbing", "hideiso"].forEach((id) =>
    el(id).addEventListener("change", applyEdgeFilter));
  // Event delegation: survives category list rebuilds on model switch.
  el("cats").addEventListener("change", (e) => {
    const cat = e.target.dataset.cat;
    if (!cat) return;
    if (e.target.checked) state.enabled.add(cat);
    else state.enabled.delete(cat);
  });
  el("changemodel").addEventListener("click",
    () => openPicker(!!(state.meta && state.meta.loaded)));
  el("pickerclose").addEventListener("click", closePicker);
  setupPicker();
  setupSearch();

  const meta = await (await fetch("/api/meta")).json();
  if (meta.loaded) { applyMeta(meta); await loadGraph(); }
  else openPicker(false);
}

/* ---------------- apply a loaded model ---------------- */
function applyMeta(meta) {
  state.meta = meta;
  state.enabled = new Set();
  state.catColor = {};
  state.catShape = {};

  el("fileinfo").textContent = meta.filename;
  el("versioninfo").innerHTML =
    `E+ <b>${escapeHtml(meta.version || "?")}</b> · edges: ` +
    (meta.idd.loaded
      ? `<span style="color:#4cc9f0">${escapeHtml(meta.idd.mode)}</span>`
      : `${escapeHtml(meta.idd.mode)}`);

  const catsDiv = el("cats");
  catsDiv.innerHTML = "";
  for (const c of meta.categories) {
    state.catColor[c.name] = c.color;
    state.catShape[c.name] = c.shape;
    if (!c.default_hidden) state.enabled.add(c.name);
    const row = document.createElement("label");
    row.className = "cat";
    row.innerHTML = `
      <input type="checkbox" data-cat="${c.name}" ${c.default_hidden ? "" : "checked"} />
      <span class="shape ${c.shape}" style="background:${c.color}" title="${c.shape}"></span>
      <span class="nm">${c.name}</span>
      <span class="ct">${c.count}</span>`;
    catsDiv.appendChild(row);
  }
  state.catColor["Other"] = state.catColor["Other"] || "#ced4da";

  el("stats").innerHTML =
    `<h2>Model</h2>${meta.object_count} objects · ${meta.node_count} nodes · ${meta.edge_count} edges`;

  initCy();
}

/* ---------------- model picker ---------------- */
function setupPicker() {
  const dz = el("dropzone");
  const fi = el("fileinput");
  el("browsebtn").addEventListener("click", () => fi.click());
  fi.addEventListener("change", () => { if (fi.files[0]) uploadFile(fi.files[0]); });
  ["dragover", "dragenter"].forEach((ev) =>
    dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("drag"); }));
  ["dragleave"].forEach((ev) =>
    dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("drag"); }));
  dz.addEventListener("drop", (e) => {
    e.preventDefault(); dz.classList.remove("drag");
    const f = e.dataTransfer.files[0];
    if (f) uploadFile(f);
  });
}

async function openPicker(canCancel) {
  el("pickerclose").classList.toggle("hidden", !canCancel);
  el("picker").classList.remove("hidden");
  const list = el("examplelist");
  list.innerHTML = "loading…";
  try {
    const d = await (await fetch("/api/examples")).json();
    if (!d.examples.length) {
      list.innerHTML = `<span class="muted">no .idf files in ${escapeHtml(d.dir)}</span>`;
      return;
    }
    list.innerHTML = "";
    for (const ex of d.examples) {
      const row = document.createElement("div");
      row.className = "ex-item";
      row.innerHTML =
        `<span class="shape ellipse" style="background:#4cc9f0"></span>` +
        `<span class="ex-name">${escapeHtml(ex.name)}</span>` +
        `<span class="ex-size">${ex.size_kb} KB</span>`;
      row.addEventListener("click", () => loadExampleByName(ex.name));
      list.appendChild(row);
    }
  } catch (e) {
    list.innerHTML = `<span class="muted">failed to list examples</span>`;
  }
}

function closePicker() { el("picker").classList.add("hidden"); }

async function loadModel(meta, label) {
  // Switch to the graph view first, then render (so a slow/large layout
  // never leaves the picker stuck on "loading").
  closePicker();
  Geo.invalidate();
  toast(`rendering ${label} …`, 60000);
  try {
    applyMeta(meta);
    await loadGraph();
  } catch (e) {
    console.error("render failed", e);
    toast(`render failed: ${e.message || e}`, 6000);
  }
}

async function loadExampleByName(name) {
  toast(`loading ${name} …`, 60000);
  let r;
  try {
    r = await fetch("/api/load_example", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
  } catch (e) { toast(`request failed: ${e.message || e}`); return; }
  if (!r.ok) { toast(`load failed (${r.status}): ${name}`); return; }
  await loadModel(await r.json(), name);
}

async function uploadFile(file) {
  if (!file.name.toLowerCase().endsWith(".idf")) { toast("not an .idf file"); return; }
  toast(`reading ${file.name} …`, 60000);
  const fd = new FormData();
  fd.append("file", file);
  let r;
  try {
    r = await fetch("/api/upload", { method: "POST", body: fd });
  } catch (e) { toast(`upload failed: ${e.message || e}`); return; }
  if (!r.ok) { toast(`upload failed (${r.status})`); return; }
  await loadModel(await r.json(), file.filename || file.name);
}

/* ---------------- cytoscape ---------------- */
function initCy() {
  // Rebuild from scratch on model switch (categories/colors may differ).
  if (state.cy) { state.cy.destroy(); state.cy = null; }
  // Per-category node shape selectors, built from /api/meta so backend is
  // the single source of truth for shape+color.
  const catStyles = [];
  for (const c of (state.meta.categories || [])) {
    state.catShape[c.name] = c.shape;
    catStyles.push({
      selector: `node[category = "${c.name}"]`,
      style: { "shape": c.shape, "background-color": c.color },
    });
  }

  state.cy = cytoscape({
    container: el("cy"),
    wheelSensitivity: 0.2,
    style: [
      {
        selector: "node",
        style: {
          "background-color": "data(color)",
          "shape": "ellipse",
          "label": "data(label)",
          "font-size": 8,
          "color": "#cdd6e3",
          "text-valign": "center",
          "text-halign": "right",
          "text-margin-x": 4,
          "width": "mapData(degree, 0, 30, 12, 46)",
          "height": "mapData(degree, 0, 30, 12, 46)",
          "border-width": 0,
          "text-opacity": 0,          // labels hidden until hover / select
        },
      },
      ...catStyles,
      {
        selector: "node.hover",
        style: {
          "text-opacity": 1, "font-size": 11, "color": "#fff",
          "z-index": 1000, "min-zoomed-font-size": 0,
          "border-width": 2, "border-color": "#fff",
        },
      },
      {
        selector: "edge",
        style: {
          "width": 1,
          "line-color": "#3a4150",
          "curve-style": "bezier",
          "opacity": 0.55,
        },
      },
      {
        selector: 'edge[kind = "ref"]',
        style: {
          "line-color": "#4c8",
          "target-arrow-color": "#4c8",
          "target-arrow-shape": "triangle",
          "arrow-scale": 0.7,
        },
      },
      {
        selector: 'edge[kind = "node"]',
        style: { "line-color": "#ffd166", "line-style": "dashed", "opacity": 0.4 },
      },
      { selector: ".faded", style: { "opacity": 0.07, "text-opacity": 0 } },
      {
        selector: ".hl",
        style: {
          "border-width": 3, "border-color": "#fff",
          "text-opacity": 1, "font-size": 11, "z-index": 999, "color": "#fff",
        },
      },
      { selector: ".hledge", style: { "line-color": "#fff", "opacity": 0.95, "width": 2 } },
    ],
  });

  state.cy.on("tap", "node", (evt) => {
    const n = evt.target;
    highlightNeighborhood(n);
    const idx = n.data("index");
    if (idx !== undefined && idx >= 0) showDetail(idx);
  });
  state.cy.on("tap", (evt) => {
    if (evt.target === state.cy) clearHighlight();
  });
  // Reveal label on hover only.
  state.cy.on("mouseover", "node", (evt) => {
    evt.target.addClass("hover");
    state.cy.container().style.cursor = "pointer";
  });
  state.cy.on("mouseout", "node", (evt) => {
    evt.target.removeClass("hover");
    state.cy.container().style.cursor = "default";
  });
}

async function loadGraph() {
  const cats = [...state.enabled].join(",");
  // Always fetch BOTH edge kinds; edge-type toggles are applied client-side
  // (instant, no re-layout).
  el("apply").textContent = "Loading…";
  const data = await (await fetch(
    `/api/graph?categories=${encodeURIComponent(cats)}&plumbing=true&refs=true`
  )).json();
  el("apply").textContent = "Apply & Re-layout";

  if (data.nodes.length > 3000 &&
      !confirm(`${data.nodes.length} nodes selected — this may be slow to lay out. Continue?`)) {
    return;
  }

  for (const n of data.nodes) {
    n.data.color = state.catColor[n.data.category] || "#ced4da";
  }

  state.cy.elements().remove();
  state.cy.add(data.nodes);
  state.cy.add(data.edges);
  applyEdgeFilter();          // honor current edge-type toggles
  runLayout();
  toast(`${data.nodes.length} nodes · ${data.edges.length} edges`);
}

// Toggle edge kinds and optionally isolated nodes — client-side, instant.
function applyEdgeFilter() {
  if (!state.cy) return;
  const showRef = el("refs").checked;
  const showNode = el("plumbing").checked;
  const hideIso = el("hideiso").checked;
  state.cy.batch(() => {
    state.cy.edges().forEach((e) => {
      const k = e.data("kind");
      const vis = (k === "ref" && showRef) || (k === "node" && showNode);
      e.style("display", vis ? "element" : "none");
    });
    state.cy.nodes().forEach((n) => {
      if (!hideIso) { n.style("display", "element"); return; }
      const hasVisible = n.connectedEdges().some(
        (e) => e.style("display") !== "none");
      n.style("display", hasVisible ? "element" : "none");
    });
  });
}

function runLayout() {
  const n = state.cy.nodes().length;
  const opts = {
    name: "fcose",
    quality: n > 1200 ? "draft" : "default",
    animate: false,
    randomize: true,
    packComponents: true,
    nodeRepulsion: 6500,
    idealEdgeLength: 70,
    gravity: 0.25,
    numIter: n > 1200 ? 1200 : 2500,
  };
  try {
    state.cy.layout(opts).run();
  } catch (e) {
    // fcose extension not registered — fall back to built-in cose.
    console.warn("fcose unavailable, falling back to cose", e);
    state.cy.layout({ name: "cose", animate: false }).run();
  }
  state.cy.fit(null, 40);
}

/* ---------------- highlight ---------------- */
function highlightNeighborhood(n) {
  clearHighlight();
  const hood = n.closedNeighborhood();
  state.cy.elements().addClass("faded");
  hood.removeClass("faded");
  n.addClass("hl");
  hood.edges().addClass("hledge");
}
function clearHighlight() {
  state.cy.elements().removeClass("faded hl hledge");
}

function focusNode(index) {
  const n = state.cy.nodes(`[index = ${index}]`);
  if (n.length === 0) {
    toast("That object is hidden by the current category filter — enable its category and re-apply.");
    return;
  }
  state.cy.animate({ center: { eles: n }, zoom: 1.4 }, { duration: 250 });
  highlightNeighborhood(n);
  showDetail(index);
}

/* ---------------- detail panel ---------------- */
async function showDetail(index) {
  const d = await (await fetch(`/api/object/${index}`)).json();
  const color = state.catColor[d.category] || "#ccc";

  const fieldRows = d.fields.map((f) => {
    const v = f.ref_index !== null
      ? `<span class="reflink" data-idx="${f.ref_index}">${escapeHtml(f.value)}</span>`
      : escapeHtml(f.value || "—");
    return `<tr><td class="lbl">${escapeHtml(f.label)}</td><td class="val">${v}</td></tr>`;
  }).join("");

  const refOut = refListHtml(d.references_out, "via");
  const refIn = refListHtml(d.references_in, "via");
  const plumb = d.plumbing.map((p) => `
    <li>
      <div><b>${escapeHtml(p.name)}</b> <span class="via">shared node</span></div>
      ${p.neighbors.map(nb =>
        `<div class="reflink" data-idx="${nb.index}">${escapeHtml(nb.label)} <span class="ty">${escapeHtml(nb.type)}</span></div>`
      ).join("")}
    </li>`).join("");

  const nameLine = (d.name && d.name !== d.type)
    ? `<div class="p-name2"><span class="lbl">name</span> ${escapeHtml(d.name)}</div>`
    : "";
  el("panelbody").innerHTML = `
    <div class="p-kicker">EnergyPlus object type</div>
    <div class="p-type-big">${escapeHtml(d.type)}</div>
    ${nameLine}
    <div class="p-meta">
      <span class="p-cat-pill" style="background:${color}">${d.category}</span>
      &nbsp; lines ${d.start_line}–${d.end_line}
    </div>

    <div class="p-section">Fields</div>
    <table class="fields">${fieldRows}</table>

    ${d.references_out.length ? `<div class="p-section">References → (${d.references_out.length})</div><ul class="refs">${refOut}</ul>` : ""}
    ${d.references_in.length ? `<div class="p-section">← Referenced by (${d.references_in.length})</div><ul class="refs">${refIn}</ul>` : ""}
    ${d.plumbing.length ? `<div class="p-section">Plumbing (shared nodes)</div><ul class="refs">${plumb}</ul>` : ""}

    <div class="p-section">Raw IDF</div>
    <pre class="raw">${escapeHtml(d.raw_text)}</pre>
  `;
  el("panel").classList.remove("hidden");

  el("panelbody").querySelectorAll(".reflink").forEach((node) => {
    node.addEventListener("click", () => focusNode(parseInt(node.dataset.idx, 10)));
  });
  el("panelbody").querySelectorAll("ul.refs li[data-idx]").forEach((node) => {
    node.addEventListener("click", () => focusNode(parseInt(node.dataset.idx, 10)));
  });
}

function refListHtml(list, key) {
  return list.map((r) => `
    <li data-idx="${r.index}">
      <div>${escapeHtml(r.label)} <span class="ty">${escapeHtml(r.type)}</span></div>
      <div class="via">${key}: ${escapeHtml(r.via || "")}</div>
    </li>`).join("");
}

/* ---------------- search ---------------- */
function setupSearch() {
  const box = el("search");
  const results = el("searchresults");
  box.addEventListener("input", () => {
    const q = box.value.trim().toLowerCase();
    if (q.length < 2) { results.classList.remove("show"); return; }
    const matches = state.cy.nodes().filter((n) => {
      const l = (n.data("label") || "").toLowerCase();
      const t = (n.data("type") || "").toLowerCase();
      return l.includes(q) || t.includes(q);
    }).slice(0, 40);
    results.innerHTML = matches.map((n) =>
      `<div class="sr-item" data-id="${n.id()}">${escapeHtml(n.data("label"))}<span class="t"> · ${escapeHtml(n.data("type"))}</span></div>`
    ).join("") || `<div class="sr-item">no matches in current view</div>`;
    results.classList.add("show");
    results.querySelectorAll(".sr-item[data-id]").forEach((item) => {
      item.addEventListener("click", () => {
        const node = state.cy.getElementById(item.dataset.id);
        const idx = node.data("index");
        state.cy.animate({ center: { eles: node }, zoom: 1.5 }, { duration: 250 });
        highlightNeighborhood(node);
        if (idx >= 0) showDetail(idx);
        results.classList.remove("show");
      });
    });
  });
  document.addEventListener("click", (e) => {
    if (!el("search").parentElement.contains(e.target)) results.classList.remove("show");
  });
}

/* ---------------- util ---------------- */
function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

init();
