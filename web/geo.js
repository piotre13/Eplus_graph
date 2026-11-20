/* 3D geometry view (Three.js UMD, z-up). Exposes window.Geo = { show, hide, invalidate }. */
"use strict";
// Pure helpers (no THREE/DOM) so they can be unit-checked in node.
// Index buffer for the visible surfaces of one merged mesh. starts[k] = first triangle of owners[k] (surface position in surfs).
function layout(surfs, vbase, visible) {
  const index = [], starts = [], owners = [];
  surfs.forEach((s, i) => {
    if (!s.tris.length || !visible(s)) return;
    starts.push(index.length / 3); owners.push(i);
    for (const t of s.tris) index.push(vbase[i] + t[0], vbase[i] + t[1], vbase[i] + t[2]);
  });
  return { index, starts, owners };
}
// Raycaster faceIndex -> owner (binary search: last start <= face); -1 if none.
function pick(starts, owners, face) {
  let lo = 0, hi = starts.length - 1, r = -1;
  while (lo <= hi) { const m = (lo + hi) >> 1; if (starts[m] <= face) { r = m; lo = m + 1; } else hi = m - 1; }
  return r < 0 ? -1 : owners[r];
}
const hueOf = (i) => (i * 0.381966) % 1; // golden-angle stepping
const TYPE_COLORS = { wall: 0xd9c9a3, floor: 0x9b7b5a, roof: 0xc0504d, ceiling: 0xb8b8c8,
  window: 0x66aaff, door: 0x8a5a2b, glassdoor: 0x44cccc, shading: 0x6b7280 };
const TYPE_FALLBACK = 0x9aa0aa;

window.Geo = (() => {
  let data = null, loading = null, renderer, scene, camera, controls, raf = 0, ro, root = null;
  let mode = "zone", hidden = new Set(), table = new Map(), sel = null, radius = 1, down = null;
  const ray = new THREE.Raycaster();
  // Per-surface data stays accessible for picking/colour modes: surfaces[i] <-> meshes by zone.
  const group = { zones: [], fen: null };

  const host = () => document.getElementById("geo");

  function init() {
    if (renderer) return;
    renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(window.devicePixelRatio);
    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera(45, 1, 0.1, 10000);
    camera.up.set(0, 0, 1);
    controls = new THREE.OrbitControls(camera, renderer.domElement);
    scene.add(new THREE.AmbientLight(0xffffff, 0.6));
    const sun = new THREE.DirectionalLight(0xffffff, 0.8);
    sun.position.set(1, -2, 3);
    scene.add(sun);
    host().appendChild(renderer.domElement);
    ro = new ResizeObserver(resize);
    ro.observe(host());
    const cv = renderer.domElement;
    cv.addEventListener("pointerdown", (e) => { down = [e.clientX, e.clientY]; });
    cv.addEventListener("pointerup", (e) => {
      if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 4 && data) onPick(e);
      down = null;
    });
    document.getElementById("geocolor").addEventListener("change", (e) => data && setMode(e.target.value));
  }

  function resize() {
    const h = host(), w = h.clientWidth, ht = h.clientHeight;
    if (!renderer || !w || !ht) return;
    renderer.setSize(w, ht);
    camera.aspect = w / ht;
    camera.updateProjectionMatrix();
  }

  function clearScene() {
    if (root) {
      root.traverse((o) => { o.geometry && o.geometry.dispose(); o.material && o.material.dispose(); });
      scene.remove(root);
    }
    root = new THREE.Group();
    scene.add(root);
    group.zones = []; group.fen = null; sel = null;
  }

  const keyOf = (s) => (mode === "zone" ? s.zone || "" : (s.type || "").toLowerCase());
  const entries = () => group.zones.concat(group.fen ? [group.fen] : []);

  // Merge surfaces into one mesh; colour is a per-vertex attribute (recoloured by paint), index buffer holds only visible surfaces.
  function buildEntry(surfs, material, edgeMat) {
    const pos = [], vbase = [];
    for (const s of surfs) { vbase.push(pos.length / 3); for (const v of s.verts) pos.push(v[0], v[1], v[2]); }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
    g.setAttribute("color", new THREE.Float32BufferAttribute(new Array(pos.length).fill(1), 3));
    const mesh = new THREE.Mesh(g, material);
    const e = { surfs, vbase, mesh, edges: null, starts: [], owners: [] };
    mesh.userData.entry = e;
    relayout(e);
    g.computeVertexNormals();
    if (edgeMat) { e.edges = new THREE.LineSegments(new THREE.EdgesGeometry(g, 30), edgeMat); mesh.add(e.edges); }
    return e;
  }

  function relayout(e) {
    const L = layout(e.surfs, e.vbase, (s) => !hidden.has(keyOf(s)));
    e.starts = L.starts; e.owners = L.owners;
    e.mesh.geometry.setIndex(L.index);
    e.mesh.visible = L.index.length > 0;
    if (e.edges && L.index.length) { e.edges.geometry.dispose(); e.edges.geometry = new THREE.EdgesGeometry(e.mesh.geometry, 30); }
  }

  function buildTable() {
    table = new Map();
    if (mode === "zone") data.zones.forEach((z, i) => table.set(z, { label: z || "(none)", color: new THREE.Color().setHSL(hueOf(i), 0.5, 0.6) }));
    else for (const s of data.surfaces) {
      const k = keyOf(s);
      if (!table.has(k)) table.set(k, { label: s.type || "(none)", color: new THREE.Color(TYPE_COLORS[k] ?? TYPE_FALLBACK) });
    }
  }

  // Rewrite only the colour buffer.
  function paint() {
    for (const e of entries()) {
      const arr = e.mesh.geometry.attributes.color.array;
      e.surfs.forEach((s, i) => {
        const c = (table.get(keyOf(s)) || { color: new THREE.Color(TYPE_FALLBACK) }).color;
        for (let v = 0; v < s.verts.length; v++) { const o = (e.vbase[i] + v) * 3; arr[o] = c.r; arr[o + 1] = c.g; arr[o + 2] = c.b; }
      });
      e.mesh.geometry.attributes.color.needsUpdate = true;
    }
  }

  function legend() {
    const box = document.getElementById("geolegend");
    box.innerHTML = "";
    for (const [k, t] of table) {
      const row = document.createElement("div");
      row.className = "geo-leg" + (hidden.has(k) ? " off" : "");
      const sw = document.createElement("span");
      sw.className = "geo-sw"; sw.style.background = "#" + t.color.getHexString();
      row.append(sw, document.createTextNode(t.label));
      row.onclick = () => {
        hidden.has(k) ? hidden.delete(k) : hidden.add(k);
        row.classList.toggle("off", hidden.has(k));
        for (const e of entries()) if (e.surfs.some((s) => keyOf(s) === k)) relayout(e);
        select(-1);
      };
      box.appendChild(row);
    }
  }

  function setMode(m) { mode = m; hidden = new Set(); select(-1); buildTable(); paint(); entries().forEach(relayout); legend(); }

  function select(idx, surf) {
    if (sel) { root && root.remove(sel); sel.geometry.dispose(); sel.material.dispose(); sel = null; }
    if (idx < 0 || !surf) return;
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(surf.verts.flat(), 3));
    g.setIndex(surf.tris.flat());
    sel = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: 0xffd34d, side: THREE.DoubleSide, transparent: true,
      opacity: 0.85, polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4 }));
    root.add(sel);
  }

  function onPick(ev) {
    const r = renderer.domElement.getBoundingClientRect();
    ray.setFromCamera(new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1), camera);
    const hits = ray.intersectObjects(entries().map((e) => e.mesh).filter((m) => m.visible), false);
    if (!hits.length) return select(-1);
    // Windows sit (near-)coplanar with their wall: prefer a fenestration hit within a small distance of the nearest hit.
    let h = hits[0];
    const fm = group.fen && group.fen.mesh;
    const f = hits.find((x) => x.object === fm);
    if (f && f.distance - hits[0].distance <= radius * 0.002) h = f;
    const e = h.object.userData.entry, k = pick(e.starts, e.owners, h.faceIndex);
    if (k < 0) return select(-1);
    select(0, e.surfs[k]);
    showDetail(e.surfs[k].index);
  }

  function render() {
    const h = host();
    h.querySelectorAll(".geo-empty").forEach((n) => n.remove());
    if (!data || !data.surfaces.length || !data.bbox) {
      const d = document.createElement("div");
      d.className = "geo-empty"; d.textContent = "No geometry found in this IDF";
      h.appendChild(d);
      if (root) { scene.remove(root); root = null; }
      return;
    }
    clearScene();
    mode = "zone"; hidden = new Set(); sel = null;
    document.getElementById("geocolor").value = "zone";
    buildTable();
    const edgeMat = new THREE.LineBasicMaterial({ color: 0x20242c });
    data.zones.concat([""]).forEach((zone) => {
      const surfs = data.surfaces.filter((s) => s.kind !== "fenestration" && (s.zone || "") === zone);
      if (!surfs.length) return;
      const e = buildEntry(surfs, new THREE.MeshStandardMaterial({
        vertexColors: true, side: THREE.DoubleSide, flatShading: true }), edgeMat);
      root.add(e.mesh);
      group.zones.push(e);
    });
    const fens = data.surfaces.filter((s) => s.kind === "fenestration");
    if (fens.length) {
      // shortcut: windows overlay walls via polygonOffset, walls are not cut; upgrade if hole-cutting is needed.
      const mat = new THREE.MeshStandardMaterial({
        vertexColors: true, transparent: true, opacity: 0.35, side: THREE.DoubleSide,
        polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2, depthWrite: false });
      group.fen = buildEntry(fens, mat, null);
      root.add(group.fen.mesh);
    }
    paint(); legend();
    frame();
  }

  function frame() {
    const [mn, mx] = data.bbox;
    const c = new THREE.Vector3((mn[0] + mx[0]) / 2, (mn[1] + mx[1]) / 2, (mn[2] + mx[2]) / 2);
    const r = radius = Math.max(new THREE.Vector3(mx[0] - mn[0], mx[1] - mn[1], mx[2] - mn[2]).length() / 2, 1);
    camera.near = r / 100; camera.far = r * 100;
    camera.position.set(c.x + r * 1.6, c.y - r * 1.6, c.z + r * 1.2);
    camera.updateProjectionMatrix();
    controls.target.copy(c);
    controls.update();
  }

  function loop() {
    raf = requestAnimationFrame(loop);
    controls.update();
    renderer.render(scene, camera);
  }

  async function show() {
    init();
    resize();
    if (!raf) loop();
    if (!data) {
      if (!loading) {
        loading = fetch("/api/geometry").then((r) => {
          if (!r.ok) throw new Error(`geometry failed (${r.status})`);
          return r.json();
        });
      }
      const mine = loading;
      try { const d = await mine; if (mine === loading) { data = d; loading = null; } else return; }
      catch (e) { loading = null; console.error(e); toast(e.message || String(e), 5000); return; }
    }
    render();
    resize();
  }

  function hide() { cancelAnimationFrame(raf); raf = 0; }

  function invalidate() {
    data = null; loading = null;
    // If the 3D tab is visible (model switched while on it), refresh now.
    if (!host().classList.contains("hidden")) show();
  }

  return { show, hide, invalidate, _pure: { layout, pick, hueOf }, get data() { return data; }, group };
})();
