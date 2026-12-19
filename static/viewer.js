/* WiseWatch viewer page: the live cameras and the live sightings list, nothing else.
   Plain JavaScript. Everything shown is put on the page with textContent, never as HTML. */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const el = (tag, attrs = {}, ...kids) => {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else n.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids) if (kid) n.append(kid);
    return n;
  };

  const NAMES = { person: "Person", bicycle: "Bicycle", car: "Car", motorcycle: "Motorbike", bus: "Bus", truck: "Truck",
    backpack: "Backpack", handbag: "Handbag", suitcase: "Suitcase", umbrella: "Umbrella", dog: "Dog", cat: "Cat" };
  const MAX_FEED = 40;
  const tiles = new Map();   // camera id -> its tile, so a poll only touches what changed

  async function api(path) {
    let res;
    try { res = await fetch(path, { headers: { Accept: "application/json" } }); }
    catch (e) { throw new Error("WiseWatch is not answering. Is the start window still open?"); }
    if (res.status === 401) { location.href = "/login"; throw new Error("Please sign in again."); }
    if (!res.ok) throw new Error(`Request failed (${res.status})`);
    return res.json();
  }

  const snapUrl = (p) => (p ? `/snapshots/${p.split("/").map(encodeURIComponent).join("/")}` : "");
  const streamUrl = (id) => `/api/cameras/${encodeURIComponent(id)}/stream`;
  const objName = (o) => NAMES[o] || (o ? o[0].toUpperCase() + o.slice(1) : "Object");
  function title(ev) {
    if (!ev.colour) return objName(ev.object);
    if (ev.object === "person") return `Person in ${ev.colour}`;
    return `${ev.colour[0].toUpperCase()}${ev.colour.slice(1)} ${objName(ev.object).toLowerCase()}`;
  }
  function ago(ts) {
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 10) return "just now";
    if (s < 60) return `${Math.round(s)} s ago`;
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    return new Date(ts * 1000).toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
  }
  function showBanner(msg) {
    const b = $("#banner");
    if (!msg) { b.hidden = true; return; }
    b.replaceChildren(el("div", { text: msg }));
    b.hidden = false;
  }

  // ------------------------------------------------------------ cameras
  const camMeta = (c) => (c.status !== "running" ? (c.problem ? "Problem" : c.status === "off" ? "Off" : c.status || "Off") : `${c.active_tracks || 0} in view`);
  const NO_PICTURE = "No picture from this camera right now.";

  function makeTile(c) {
    const tile = el("button", { class: "cam", type: "button", "data-cam": c.id, "aria-label": `Open ${c.name} large` });
    const im = el("img", { alt: `${c.name}, live view` });
    const off = el("div", { class: "cam-off", hidden: true });
    im.addEventListener("error", () => {
      off.textContent = NO_PICTURE;
      off.hidden = false;
      setTimeout(() => { if (im.isConnected && !im.hasAttribute("data-paused")) im.src = `${streamUrl(c.id)}?t=${Date.now()}`; }, 5000);
    });
    im.addEventListener("load", () => { off.hidden = true; });
    im.src = streamUrl(c.id);
    tile.append(im, off, el("span", { class: "cam-scan", "aria-hidden": "true" }),
      el("div", { class: "cam-top" },
        el("span", { class: "cam-name" }, el("span", { class: "dot", "aria-hidden": "true" }), el("span", { class: "cam-title" })),
        el("span", { class: "cam-live" }, el("span", { class: "rec", "aria-hidden": "true" }), "REC")),
      el("div", { class: "cam-bar" }, el("span", { class: "cam-meta" }), el("span", { class: "cam-clock" })));
    tile.addEventListener("click", () => openCam(c.id));
    return tile;
  }

  function applyCams(list) {
    const box = $("#cams"), seen = new Set();
    for (const c of list) {
      seen.add(c.id);
      let rec = tiles.get(c.id);
      if (!rec) { rec = { el: makeTile(c), info: c }; tiles.set(c.id, rec); box.append(rec.el); }
      rec.info = c;
      const t = rec.el;
      $(".cam-title", t).textContent = c.name;
      $(".cam-meta", t).textContent = camMeta(c);
      $(".cam-name .dot", t).className = "dot" + (c.status === "running" ? " ok" : "");
      if (c.problem) { const off = $(".cam-off", t); off.textContent = NO_PICTURE; off.hidden = false; }
    }
    for (const [id, rec] of tiles) if (!seen.has(id)) { $("img", rec.el).removeAttribute("src"); rec.el.remove(); tiles.delete(id); }
    $("#noCams").hidden = tiles.size > 0;
  }

  async function loadCams() {
    try {
      const r = await api("/api/live");
      applyCams(r.cameras || []);
      showBanner("");
    } catch (e) { showBanner(e.message); }
  }

  function openCam(id) {
    const rec = tiles.get(id);
    if (!rec) return;
    const c = rec.info;
    $("#camTitle").textContent = c.name;
    $("#camBig").src = `${streamUrl(id)}?big=${Date.now()}`;
    $("#camBig").alt = `${c.name}, live view`;
    const f = $("#camFacts");
    f.replaceChildren(el("dt", { text: "Status" }), el("dd", { text: c.status === "running" ? "Running" : (c.status || "Off") }));
    if (c.problem) f.append(el("dt", { text: "Problem" }), el("dd", { text: NO_PICTURE }));
    pauseTiles(true);   // browsers allow about 6 connections per site: the grid rests while the big picture plays
    $("#camModal").showModal();
  }
  const camModal = $("#camModal");
  const closeCam = () => { if (camModal.open) camModal.close(); };   // the "close" handler below drops the big stream
  $("#camClose").addEventListener("click", closeCam);
  camModal.addEventListener("click", (e) => { if (e.target === camModal) closeCam(); });
  camModal.addEventListener("close", () => { $("#camBig").removeAttribute("src"); if (!document.hidden) pauseTiles(false); });

  // A hidden tab, or a grid behind the big picture, holds no camera streams open: it costs the server and network nothing.
  function pauseTiles(pause) {
    for (const [id, rec] of tiles) {
      const im = $("img", rec.el);
      if (pause) { im.setAttribute("data-paused", ""); im.removeAttribute("src"); }
      else { im.removeAttribute("data-paused"); im.src = `${streamUrl(id)}?t=${Date.now()}`; }
    }
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { if (camModal.open) camModal.close(); pauseTiles(true); }   // closing the big picture resumes the grid, so pause after it
    else { pauseTiles(false); loadCams(); }
  });

  document.querySelectorAll("[data-layout]").forEach((b) => b.addEventListener("click", () => {
    $("#cams").classList.toggle("focus", b.dataset.layout === "focus");
    document.querySelectorAll("[data-layout]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
  }));

  // ------------------------------------------------------------ live sightings
  function feedItem(ev) {
    const pic = el("img", { src: snapUrl(ev.snapshot), alt: title(ev), loading: "lazy", decoding: "async" });
    pic.addEventListener("error", () => { pic.style.visibility = "hidden"; }, { once: true });
    const cam = (tiles.get(ev.camera) && tiles.get(ev.camera).info.name) || ev.camera_name || ev.camera;
    return el("li", {},
      el("div", { class: "feed-item" }, pic,
        el("span", { class: "row-main" },
          el("span", { class: "row-title", text: title(ev) }),
          el("span", { class: "row-sub", "data-ts": ev.ts, "data-where": `${cam}${ev.zone ? " · " + ev.zone : ""}`, text: `${cam}${ev.zone ? " · " + ev.zone : ""} · ${ago(ev.ts)}` }))));
  }
  const shown = new Set();   // ids on the list, so a sighting that arrives twice is shown once
  function addFeed(ev) {
    if (ev.id != null) { if (shown.has(ev.id)) return; shown.add(ev.id); }
    const list = $("#feed");
    const empty = $(".empty", list); if (empty) empty.remove();
    const li = feedItem(ev);
    li.dataset.id = ev.id == null ? "" : ev.id;
    list.prepend(li);
    while (list.children.length > MAX_FEED) { shown.delete(Number(list.lastElementChild.dataset.id)); list.lastElementChild.remove(); }
  }
  async function loadFeed() {
    try {
      const evs = await api(`/api/live/feed?limit=25`);
      const list = $("#feed");
      list.replaceChildren();
      shown.clear();
      for (const e of evs.reverse()) addFeed(e);
      if (!evs.length) list.append(el("li", { class: "empty", text: "New sightings from the cameras show up here." }));
    } catch (e) { /* the banner from the camera poll covers it */ }
  }
  setInterval(() => {
    document.querySelectorAll("#feed [data-ts]").forEach((n) => { n.textContent = `${n.dataset.where} · ${ago(Number(n.dataset.ts))}`; });
  }, 15000);

  let ws, tries = 0;
  function connect() {
    ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    const st = $("#wsState");
    ws.onopen = () => { tries = 0; st.className = "live on"; st.lastChild.textContent = "Live"; loadFeed(); };   // fill anything missed while offline
    ws.onclose = () => {
      st.className = "live off"; st.lastChild.textContent = "Reconnecting";
      api("/api/me").catch(() => {});   // sends you to the login page if the login ran out
      setTimeout(connect, Math.min(10000, 1000 * 2 ** tries++));
    };
    ws.onmessage = (m) => {
      let msg; try { msg = JSON.parse(m.data); } catch (e) { return; }
      if (msg.type === "event" && msg.data) addFeed(msg.data);
    };
  }

  // ------------------------------------------------------------ clock and start
  setInterval(() => {
    const t = new Date().toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    $("#clock").textContent = t;
    document.querySelectorAll(".cam-clock").forEach((n) => { n.textContent = t; });
  }, 1000);

  (async function start() {
    try { const me = await api("/api/me"); $("#who").textContent = `Viewer: ${me.user}`; } catch (e) { /* sent to login */ }
    await loadCams();
    loadFeed();   // connect() reloads it on every (re)connect, so nothing missed while offline is lost
    connect();
    setInterval(() => { if (!document.hidden) loadCams(); }, 10000);
  })();
})();
