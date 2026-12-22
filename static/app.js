/* WiseWatch dashboard. Plain JavaScript, no build step, works offline. */
(() => {
  "use strict";

  const I = window.I18N, t = I.t, N = I.n, A = window.WWA || { notify() {}, prefs: {} };
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => root.querySelectorAll(sel);
  const el = (tag, attrs = {}, ...kids) => {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k === "html") n.innerHTML = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false) n.append(kid);
    return n;
  };

  const ME = { user: "", role: "" };   // who is signed in; set by loadMe()
  const state = {
    status: null,
    cams: {},          // id -> camera info
    tab: "search",
    feed: [],
    unseenAlerts: 0,
    unseenUnusual: 0,
    unFilter: null,
    followPick: null,
  };

  // ------------------------------------------------------------ helpers
  async function api(path, opts = {}) {
    const init = { headers: {}, ...opts };
    if (opts.body && typeof opts.body !== "string") {
      init.body = JSON.stringify(opts.body);
      init.headers["Content-Type"] = "application/json";
    }
    let res;
    try {
      res = await fetch(path, init);
    } catch (e) {
      throw new Error(t("WiseWatch is not answering. Is the start window still open?"));
    }
    if (res.status === 401) {
      // the login ran out or someone signed out in another tab: back to the login page
      location.href = "/login?next=" + encodeURIComponent("/" + location.hash);
      throw new Error(t("Please sign in again."));
    }
    let data = null;
    try { data = await res.json(); } catch (e) { /* not json */ }
    if (!res.ok) {
      const msg = data && data.detail ? (typeof data.detail === "string" ? I.server(data.detail) : JSON.stringify(data.detail)) : t("Request failed ({code})", { code: res.status });
      throw new Error(msg);
    }
    return data;
  }

  const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
  const fmtNum = (n) => I.num(n);

  const COLOURS = {
    red: "#EF4444", orange: "#F97316", yellow: "#EAB308", green: "#22C55E", blue: "#3B82F6",
    purple: "#A855F7", pink: "#EC4899", white: "#F1F5F9", grey: "#94A3B8", gray: "#94A3B8",
    black: "#111827", brown: "#92400E",
  };
  const NAMES = {
    person: "Person", bicycle: "Bicycle", car: "Car", motorcycle: "Motorbike", bus: "Bus", truck: "Truck",
    backpack: "Backpack", handbag: "Handbag", suitcase: "Suitcase", umbrella: "Umbrella",
    dog: "Dog", cat: "Cat",
  };
  // How loud each unusual act is: red is an alert, amber a warning.
  const SEV = { fall: "red", left_behind: "red", running: "amber", loitering: "amber", crowd: "amber" };
  const ACT = { running: "Running", fall: "Possible fall", left_behind: "Bag left behind", loitering: "Loitering", crowd: "Sudden crowd" };
  const sevOf = (ev) => (ev && ev.action ? SEV[ev.action] || "amber" : null);
  const actLabel = (ev) => I.tc("action", ev.action_label || ACT[ev.action] || ev.action);
  const tagList = (ev) => ev.tag_list || (ev.tags ? String(ev.tags).split(",").filter(Boolean) : []);
  const PLURAL = { person: "people", bus: "buses", motorcycle: "motorbikes" };

  function objName(obj) { return t(NAMES[obj] || (obj ? obj[0].toUpperCase() + obj.slice(1) : "Object")); }
  function evTitle(ev) {
    const o = ev.object;
    if (!ev.colour) return objName(o);
    if (o === "person") return t("Person in {colour}", { colour: I.colour(ev.colour, o, "clothes").toLowerCase() });
    return t("{colour} {object}", { colour: I.colour(ev.colour, o, "adj"), object: objName(o).toLowerCase() });
  }
  function cdot(colour) {
    return colour ? el("span", { class: "cdot", style: `background:${COLOURS[colour] || "#64748B"}`, "aria-hidden": "true" }) : null;
  }

  function dayLabel(d) {
    const now = new Date();
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const diff = Math.round((start - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000);
    if (diff === 0) return t("Today");
    if (diff === 1) return t("Yesterday");
    if (diff < 7) return I.date(d, { weekday: "long" });
    return I.date(d, { day: "numeric", month: "short" });
  }
  function clock(d) { return I.time(d, { hour: "numeric", minute: "2-digit" }); }
  function fmtWhen(ts) { const d = new Date(ts * 1000); return `${dayLabel(d)} ${clock(d)}`; }
  function ago(ts) {
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 10) return t("just now");
    if (s < 60) return t("{n} s ago", { n: fmtNum(Math.round(s)) });
    if (s < 3600) return t("{n} min ago", { n: fmtNum(Math.round(s / 60)) });
    return fmtWhen(ts);
  }
  function duration(sec) {
    sec = Math.round(sec);
    if (sec < 60) return t("{n} s", { n: fmtNum(sec) });
    const m = Math.floor(sec / 60), s = sec % 60;
    return s ? t("{m} min {s} s", { m: fmtNum(m), s: fmtNum(s) }) : t("{m} min", { m: fmtNum(m) });
  }
  const snapUrl = (p) => (p ? `/snapshots/${p.split("/").map(encodeURIComponent).join("/")}` : "");
  const camName = (id, fallback) => t((state.cams[id] && state.cams[id].name) || fallback || id);
  const camOf = (ev) => camName(ev.camera, ev.camera_name);
  const zoneOf = (ev) => (ev.zone ? t(ev.zone) : "");
  const hasClip = (ev) => ev.has_clip !== undefined ? ev.has_clip : !!(state.cams[ev.camera] && state.cams[ev.camera].is_file && ev.video_pos != null);

  function img(src, alt) {
    const i = el("img", { src, alt, loading: "lazy", decoding: "async" });
    i.addEventListener("error", () => { i.style.visibility = "hidden"; }, { once: true });
    return i;
  }

  function toast(title, sub, opts = {}) {
    if (!opts.error && window.WWIsland) return window.WWIsland.show(title, sub, { ...opts, pic: opts.snapshot ? snapUrl(opts.snapshot) : "" });
    const t = el("div", { class: "toast" + (opts.error ? " err" : "") + (opts.sev ? " " + opts.sev : ""), role: "status" },
      opts.snapshot ? img(snapUrl(opts.snapshot), opts.alt || title) : null,
      el("div", { class: "row-main", onclick: opts.onclick || null },
        el("span", { class: "row-title", text: title }),
        sub ? el("span", { class: "row-sub", text: sub }) : null),
      el("button", { class: "icon-btn", "aria-label": "Dismiss", onclick: () => t.remove() },
        svgX()));
    $("#toasts").prepend(t);
    setTimeout(() => t.remove(), opts.ms || 8000);
  }
  function svgX() {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true");
    s.innerHTML = '<path d="M6 6l12 12M18 6 6 18" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>';
    return s;
  }
  const PLAY = '<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M2 1l9 5-9 5z" fill="currentColor"/></svg>';

  function chips(target, understood, extra) {
    const box = typeof target === "string" ? $(target) : target;
    box.replaceChildren();
    for (const u of understood || []) {
      const c = el("span", { class: "chip" + (u.label === "not understood" ? " unknown" : "") },
        el("b", { text: t(u.label) }), I.server(u.value));
      box.append(c);
    }
    if (extra) box.append(extra);
  }

  // ------------------------------------------------------------ event card + modal
  function eventCard(ev, opts = {}) {
    const title = evTitle(ev);
    const where = [camOf(ev), zoneOf(ev)].filter(Boolean).join(" · ");
    const sev = sevOf(ev);
    const tags = tagList(ev);
    const thumb = el("div", { class: "thumb" },
      img(snapUrl(ev.snapshot), title),
      opts.tag ? el("span", { class: "tag live", text: opts.tag }) : null,
      sev ? el("span", { class: `badge ${sev}`, text: actLabel(ev) }) : null,
      hasClip(ev) ? el("span", { class: "play", html: PLAY }) : null);
    // small, far-away objects: zoom the picture toward the box so the card shows what matched
    if (!ev.found && ev.w && ev.h && ev.x != null) {
      const z = Math.min(2.2, Math.max(1, 0.42 / Math.max(ev.w, ev.h * 0.8)));
      if (z > 1.05) {
        const pic = $("img", thumb);
        pic.style.setProperty("--z", z.toFixed(2));
        pic.style.transformOrigin = `${(ev.x * 100).toFixed(1)}% ${(ev.y * 100).toFixed(1)}%`;
      }
    }
    if (ev.found && ev.found.box) {
      const [x1, y1, x2, y2] = ev.found.box;
      thumb.classList.add("has-found");
      thumb.append(el("span", { class: "found", style: `left:${x1 * 100}%;top:${y1 * 100}%;width:${(x2 - x1) * 100}%;height:${(y2 - y1) * 100}%` }));
    }
    const card = el("button", { class: "card" + (sev ? ` sev-${sev}` : ""), type: "button", "data-ev": ev.id,
      "aria-label": t("{what}, {where}, {when}. Open the clip.", { what: `${sev ? actLabel(ev) + ": " : ""}${title}${ev.plate ? ", " + t("plate {plate}", { plate: ev.plate }) : ""}`, where, when: fmtWhen(ev.ts) }) },
      thumb,
      el("div", { class: "card-body" },
        el("span", { class: "card-title" }, cdot(ev.colour), title),
        el("span", { class: "card-sub", text: where }),
        el("span", { class: "card-time", text: fmtWhen(ev.ts) }),
        ev.plate ? plateChip(ev) : null,
        ev.found ? el("span", { class: "also", text: t("Looks like a {word}, {pct}% sure", { word: ev.found.word, pct: Math.round(ev.found.conf * 100) }) }) : null,
        !ev.found && tags.length ? el("span", { class: "also" }, el("b", { text: "Also seen: " }), tags.slice(0, 3).join(", ")) : null,
        ev.with && ev.with.length ? el("span", { class: "with", text: t("With {things}", { things: ev.with.map(evTitle).map((s) => s.toLowerCase()).join(", ") }) }) : null));
    card.addEventListener("click", () => openEvent(ev));
    return card;
  }

  function plateChip(ev) {
    return el("span", { class: "plate", title: "Number plate as read from the picture" }, ev.plate,
      ev.plate_conf ? el("small", { text: `${Math.round(ev.plate_conf * 100)}%` }) : null);
  }

  async function openEvent(ev) {
    // the list rows carry less than the full record: fetch it for the motion path
    if (ev.id && ev.path === undefined) {
      try { ev = { ...ev, ...(await api(`/api/events/${ev.id}`)) }; } catch (e) { /* show what we have */ }
    }
    const modal = $("#eventModal");
    const media = $("#evMedia");
    media.replaceChildren();
    const title = evTitle(ev);
    $("#evTitle").textContent = title;
    if (hasClip(ev)) {
      const v = el("video", { controls: true, controlsList: "nodownload noremoteplayback", disablePictureInPicture: true, muted: true, playsinline: true, preload: "auto", poster: snapUrl(ev.snapshot), "aria-label": t("Clip of {title}", { title }) });
      v.muted = true;
      v.src = `/media/${encodeURIComponent(ev.camera)}`;
      const start = Math.max(0, (ev.video_pos || 0) - 1.5);
      v.addEventListener("loadedmetadata", () => { v.currentTime = Math.min(start, Math.max(0, v.duration - 0.5)); v.play().catch(() => {}); }, { once: true });
      // a clip the browser cannot play falls back to the saved picture; the motion path stays on top
      v.addEventListener("error", () => { const still = img(snapUrl(ev.snapshot), title); v.replaceWith(still); still.addEventListener("load", () => window.dispatchEvent(new Event("resize"))); }, { once: true });
      media.append(v);
    } else {
      media.append(img(snapUrl(ev.snapshot), title));
    }
    if (ev.path && ev.path.length > 1) media.append(trail(ev.path, sevOf(ev)));
    const sev = sevOf(ev);
    const ah = $("#evAction");
    ah.replaceChildren();
    if (sev) ah.append(el("div", { class: `action-head ${sev === "red" ? "red" : ""}` }, el("span", { class: `sev ${sev === "red" ? "red" : ""}`, "aria-hidden": "true" }), t("{what} flagged. Check the clip to judge it.", { what: actLabel(ev) })));
    const facts = $("#evFacts");
    facts.replaceChildren();
    const add = (k, v) => { if (v) facts.append(el("dt", { text: k }), el("dd", { text: v })); };
    add("Camera", camOf(ev));
    add("Zone", ev.zone ? zoneOf(ev) : "Outside the marked zones");
    add("When", fmtWhen(ev.ts));
    add("Colour", ev.colour ? I.colour(ev.colour, ev.object) : "");
    add("Plate", ev.plate ? (ev.plate_conf ? t("{plate} ({pct}% sure)", { plate: ev.plate, pct: Math.round(ev.plate_conf * 100) }) : ev.plate) : "");
    add("Also seen", tagList(ev).join(", "));
    add("On camera", ev.seen_seconds ? duration(ev.seen_seconds) : "");
    add("Sure", ev.conf ? `${Math.round(ev.conf * 100)}%` : "");
    add(I.tc("fact", "From"), ev.source === "demo" ? "Sample history" : ev.source === "live" ? "Live camera" : ev.source === "upload" ? "Your video" : ev.source);
    if (ev.with && ev.with.length) add("Seen with", ev.with.map(evTitle).join(", "));
    const actions = $("#evActions");
    actions.replaceChildren();
    if (ev.object === "person" && ev.id) {
      actions.append(el("button", { class: "btn btn-primary", type: "button", onclick: () => { modal.close(); showTab("follow"); loadFollow(ev.id); } }, "Follow this person"));
    }
    if (ev.snapshot) actions.append(el("a", { class: "btn", href: snapUrl(ev.snapshot), download: "", text: "Save the picture" }));
    document.dispatchEvent(new CustomEvent("ww-open", { detail: ev }));
    modal.showModal();
  }
  // The tracked path, drawn over the clip. Points are 0-1 across and down the picture.
  function trail(path, sev) {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 100 100"); s.setAttribute("preserveAspectRatio", "none");
    s.setAttribute("class", "trail"); s.setAttribute("aria-hidden", "true");
    const colour = sev === "red" ? "#F2545B" : sev === "amber" ? "#F5A524" : "#3DD68C";
    const pts = path.map(([x, y]) => `${(x * 100).toFixed(2)},${(y * 100).toFixed(2)}`).join(" ");
    const [ex, ey] = path[path.length - 1];
    s.innerHTML = `<polyline points="${pts}" fill="none" stroke="${colour}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke" opacity=".9"/>`
      + `<circle cx="${(path[0][0] * 100).toFixed(2)}" cy="${(path[0][1] * 100).toFixed(2)}" r="1" fill="none" stroke="${colour}" stroke-width="2" vector-effect="non-scaling-stroke"/>`
      + `<circle cx="${(ex * 100).toFixed(2)}" cy="${(ey * 100).toFixed(2)}" r="1.1" fill="${colour}"/>`;
    // keep the overlay on the picture itself, not the letterbox around it
    let media = $("img, video", $("#evMedia"));
    const fit = () => {
      if (!media) return;
      const w = media.videoWidth || media.naturalWidth, h = media.videoHeight || media.naturalHeight;
      const box = media.getBoundingClientRect(), par = $("#evMedia").getBoundingClientRect();
      if (!w || !h || !box.width) return;
      const scale = Math.min(box.width / w, box.height / h);
      const dw = w * scale, dh = h * scale, k = media.offsetWidth / box.width;     // k: the page may be zoomed (boot.js)
      s.style.left = `${(box.left - par.left + (box.width - dw) / 2) * k}px`;
      s.style.top = `${(box.top - par.top + (box.height - dh) / 2) * k}px`;
      s.style.width = `${dw * k}px`; s.style.height = `${dh * k}px`;
    };
    if (media) { media.addEventListener("loadedmetadata", fit); media.addEventListener("load", fit); }
    state.fitTrail = () => { media = $("img, video", $("#evMedia")); fit(); };
    requestAnimationFrame(fit); setTimeout(fit, 400);
    return s;
  }

  window.addEventListener("resize", () => { if (state.fitTrail && $("#eventModal").open) state.fitTrail(); });

  function closeModal(m) {
    const v = $("video", m);
    if (v) { v.pause(); v.removeAttribute("src"); v.load(); }
    if (m.open) m.close();
  }
  for (const id of ["eventModal", "camModal"]) {
    const m = document.getElementById(id);
    m.addEventListener("click", (e) => { if (e.target === m) closeModal(m); });
    m.addEventListener("close", () => { const v = $("video", m); if (v) v.pause(); if (id === "camModal") $("#camBig").removeAttribute("src"); });
  }
  $("#evClose").addEventListener("click", () => closeModal($("#eventModal")));
  $("#camClose").addEventListener("click", () => closeModal($("#camModal")));

  // ------------------------------------------------------------ tabs
  const TABS = ["overview", "search", "unusual", "watch", "report", "follow", "videos", "saved", "alerts", "audit"];
  const TAB_NAMES = { overview: "Overview", search: "Search", unusual: "Unusual", watch: "Live Watch", report: "Night Report", follow: "Follow", videos: "Your videos", saved: "Saved", alerts: "Alerts & reports", audit: "Audit log" };
  const still = () => calm() || document.documentElement.dataset.motion === "reduce";
  // The blue marker in the menu glides to the chosen view.
  const mark = el("span", { class: "tab-mark", "aria-hidden": "true" });
  function moveMark(glide) {
    const on = document.querySelector('.tab[aria-selected="true"]'), more = $("#moreBtn");
    if (!on) return;
    const inMore = !!on.closest(".more-pop") && more.offsetWidth > 0, at = inMore ? more : on;
    $("#moreText").textContent = inMore ? t(TAB_NAMES[on.dataset.tab]) : t("More");
    more.classList.toggle("on", inMore);
    if (!at.offsetHeight) return;
    if (!mark.isConnected) { $(".tabs").append(mark); $(".tabs").classList.add("marked"); }
    mark.style.transition = glide && !still() ? "" : "none";
    mark.style.height = `${at.offsetHeight}px`; mark.style.width = `${at.offsetWidth}px`;
    mark.style.transform = `translate(${at.offsetLeft}px, ${at.offsetTop}px)`;
  }
  new ResizeObserver(() => moveMark(false)).observe($(".tabs"));      // the menu narrowed, or lost a row for this role
  // Did a mouse or finger ask for this? A keyboard shortcut answers at once, with no motion.
  let byPointer = 0;
  addEventListener("pointerdown", () => { byPointer = performance.now(); }, true);
  addEventListener("keydown", () => { byPointer = 0; }, true);
  function showTab(name, push = true) {
    if (!TABS.includes(name)) name = "overview";
    const changed = state.tab !== name;
    const glide = changed && performance.now() - byPointer < 800;
    document.body.classList.toggle("glide", glide);
    state.tab = name;
    document.body.dataset.view = name;
    closeDrawer();
    if (changed && push) window.scrollTo({ top: 0, behavior: "auto" });
    for (const t of TABS) {
      const btn = document.getElementById(`tab-${t}`);
      const on = t === name;
      btn.setAttribute("aria-selected", on ? "true" : "false");
      btn.tabIndex = on ? 0 : -1;
      document.getElementById(`panel-${t}`).hidden = !on;
    }
    moveMark(glide);
    if (push && location.hash !== `#${name}`) history.replaceState(null, "", `#${name}`);
    runStreams();
    if (name === "watch") { state.unseenAlerts = 0; updateBadge(); loadWatches(); loadAlerts(); }
    if (name === "report" && !state.reportLoaded) loadReport();
    if (name === "follow") loadPeople();
    if (name === "unusual") { state.unseenUnusual = 0; updateBadge(); loadUnusual(); }
    if (name === "videos") loadVideos();
    if (name === "audit") loadAudit();
    if (name !== "alerts" && window.__r3Loaded) import("/static/r3.js").then((m) => m.hide && m.hide());
    if (name === "saved") document.dispatchEvent(new Event("ww-saved"));
    if (name === "alerts") {
      // an ES module with its own detector, loaded the first time it is opened
      const panel = $("#panel-alerts");
      panel.inert = true;      // until its code is here: a quick click would otherwise be lost without a word
      import("/static/r3.js")
        .then((m) => { window.__r3Loaded = true; m.show && m.show(); })
        .catch((e) => toast("Could not open this view", e.message, { error: true }))
        .finally(() => { panel.inert = false; });
    }
  }
  document.querySelectorAll("[data-go]").forEach((a) => {
    a.addEventListener("click", (e) => { e.preventDefault(); showTab(a.dataset.go); });
    if (a.getAttribute("role") === "link") a.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); showTab(a.dataset.go); } });
  });
  document.querySelectorAll(".tab").forEach((b) => {
    b.addEventListener("click", () => showTab(b.dataset.tab));
    b.addEventListener("keydown", (e) => {
      const i = TABS.indexOf(b.dataset.tab);
      if (["ArrowRight", "ArrowLeft", "ArrowDown", "ArrowUp"].includes(e.key)) {
        const fwd = e.key === "ArrowRight" || e.key === "ArrowDown";
        const n = TABS[(i + (fwd ? 1 : TABS.length - 1)) % TABS.length];
        showTab(n); document.getElementById(`tab-${n}`).focus(); e.preventDefault();
      }
    });
  });
  window.addEventListener("hashchange", () => showTab(location.hash.slice(1), false));
  function updateBadge() {
    const b = $("#alertBadge");
    b.hidden = state.unseenAlerts === 0;
    b.textContent = state.unseenAlerts;
    const u = $("#unusualBadge");
    u.hidden = state.unseenUnusual === 0;
    u.textContent = state.unseenUnusual;
  }

  // ------------------------------------------------------------ status + overview
  async function loadStatus() {
    try {
      const s = await api("/api/status");
      state.status = s;
      for (const c of s.cameras) state.cams[c.id] = c;
      $("#banner").hidden = true;      // first, so a warning from renderStatus stays
      renderStatus(s);
    } catch (e) {
      showBanner(e.message);
    }
  }
  function showBanner(msg) {
    const b = $("#banner");
    b.replaceChildren(el("div", { text: msg }));
    b.hidden = false;
  }
  function renderStatus(s) {
    const pm = $("#pillModel");
    pm.className = "pill " + (s.model.loaded ? "ok" : "bad");
    $(".pill-text", pm).textContent = s.model.loaded ? (s.model.label || "Detection on").split(" (")[0] : "Detection off";
    pm.title = s.model.loaded ? t("Object detection is running with {weights}", { weights: s.model.weights }) : (s.model.error || t("The detection model did not load"));
    const f = s.features || {};
    const pl = $("#pillPlates");
    const plOn = f.plates && f.plates.on;
    pl.className = "pill " + (plOn ? "ok" : "warn");
    $(".pill-text", pl).textContent = plOn ? "Plates on" : "Plates off";
    pl.title = plOn ? "Number plates are read when they are big and sharp enough" : ((f.plates && f.plates.error) || "Plate reading is off");
    if (!s.model.loaded && s.model.error) showBanner(s.model.error);
    else if (s.disk && s.disk.low) showBanner(t("The disk is almost full, so new sightings are saved without pictures. Free some space on the WiseWatch computer."));
    else if (s.model.card_failed) showBanner(t("The graphics card stopped working, so WiseWatch now uses the slower processor. Restart WiseWatch to use the card again."));

    const pp = $("#pillPhone");
    const wa = s.alerts && (s.alerts.whatsapp || s.alerts.telegram);
    pp.className = "pill " + (wa ? "ok" : "warn");
    $(".pill-text", pp).textContent = s.alerts.dashboard ? "Alerts on dashboard" : s.alerts.whatsapp ? "WhatsApp on" : s.alerts.telegram ? "Telegram on" : "Alerts here only";
    pp.title = s.alerts.dashboard ? "Alerts from your watches show on this dashboard" : wa ? "Alerts go to your phone" : "WhatsApp is not set up yet, so alerts show on this dashboard only";
    if (s.alerts.dashboard) pp.className = "pill ok";

    $("#phoneTitle").textContent = s.alerts.whatsapp ? "WhatsApp alerts are on" : "WhatsApp is not set up yet";
    $("#phoneText").innerHTML = s.alerts.whatsapp
      ? t("Each alert goes to your phone with the place and time.") + (s.alerts.telegram ? " " + t("Telegram is set up as the backup.") : "")
      : t("Alerts show here for now. To get them on your phone, put your number and free CallMeBot key in the <code>.env</code> file, then start WiseWatch again.");
    const demoN = (s.demo && s.demo.events) || 0;
    $("#dataText").textContent = demoN
      ? t("{n} sightings of sample history from the last 7 days, built from the two sample videos so every feature has data from the start. Live camera sightings are kept apart from it.", { n: fmtNum(demoN) })
      : "No sample history right now. Only real camera sightings are shown.";
    $("#demoClear").disabled = !demoN;
    renderCamInfo();
  }

  async function loadOverview() {
    loadVideos();
    try {
      const o = await api("/api/overview");
      countTo($("#statEvents"), o.events);
      countTo($("#statUnusual"), o.unusual);
      countTo($("#statAlerts"), o.alerts);
      countTo($("#statPlates"), o.plates);
      drawTimeline(o.hours);
      loadMarks();
    } catch (e) { /* status banner covers it */ }
  }

  // The 24-hour strip under the cameras: green bars for sightings, a marker for every unusual act.
  const DAY = 86400;
  function drawTimeline(hours) {
    const bars = $("#tlBars");
    const now = Math.floor(Date.now() / 3600000) * 3600;
    const map = new Map(hours.map((h) => [h.hour_ts, h.n]));
    const rows = [];
    drawTimeline.rows = rows;
    for (let i = 23; i >= 0; i--) { const t = now - i * 3600; rows.push({ t, n: map.get(t) || 0 }); }
    const max = Math.max(1, ...rows.map((r) => r.n));
    if (!bars.children.length) buildHours(bars);       // built once, then only updated: a refresh must not steal the focus
    [...$$(".tl-hour", bars)].forEach((b, i) => {
      b.style.setProperty("--v", Math.max(3, (rows[i].n / max) * 100).toFixed(1));
      b.style.setProperty("--h", new Date(rows[i].t * 1000).getHours());       // its place on the round clock
      b.setAttribute("aria-label", hourText(rows[i]));
    });
    const peak = rows.reduce((a, b) => (b.n > a.n ? b : a), rows[0]);
    bars.setAttribute("aria-label", t("Sightings per hour over the last 24 hours") + (peak.n ? t(", busiest at {time}", { time: clock(new Date(peak.t * 1000)) }) : ""));
    const axis = $("#tlAxis");
    axis.replaceChildren(...[0, 6, 12, 18, 23].map((i) => el("span", { text: i === 23 ? "Now" : clock(new Date(rows[i].t * 1000)) })));
  }
  const hourText = (r) => t("{time}: {n} sightings", { time: clock(new Date(r.t * 1000)), n: fmtNum(r.n) });
  // Every hour is a button: point at it to read it, press it to see what was there.
  function buildHours(bars) {
    const tip = el("div", { class: "tip tl-tip", hidden: true });
    const show = (b, i) => { tip.textContent = hourText(drawTimeline.rows[i]); tip.hidden = false; tip.style.left = `${Math.min(bars.offsetWidth - 70, Math.max(70, b.offsetLeft + b.offsetWidth / 2))}px`; };
    const hide = () => { tip.hidden = true; };
    for (let i = 0; i < 24; i++) {
      const b = el("button", { class: "tl-hour" + (i === 23 ? " now" : ""), type: "button", tabindex: i === 23 ? "0" : "-1",
        onclick: () => searchHour(drawTimeline.rows[i].t), onmouseenter: () => show(b, i), onfocus: () => show(b, i), onmouseleave: hide, onblur: hide }, el("i"));
      b.firstChild.style.animationDelay = `${i * 14}ms`;
      bars.append(b);
    }
    bars.append(tip);
    bars.addEventListener("keydown", (e) => {          // one Tab stop, then the arrow keys
      const all = [...$$(".tl-hour", bars)], at = all.indexOf(document.activeElement);
      const to = e.key === "ArrowLeft" ? at - 1 : e.key === "ArrowRight" ? at + 1 : e.key === "Home" ? 0 : e.key === "End" ? 23 : -1;
      if (at < 0 || !all[to]) return;
      e.preventDefault(); all[at].tabIndex = -1; all[to].tabIndex = 0; all[to].focus();
    });
  }
  function searchHour(ts) {
    const d = new Date(ts * 1000), h = (n) => `${n % 12 || 12} ${n % 24 < 12 ? "am" : "pm"}`;
    const q = `between ${h(d.getHours())} and ${h(d.getHours() + 1)} ${d.toDateString() === new Date().toDateString() ? "today" : "yesterday"}`;
    showTab("search"); $("#q").value = q; runSearch(q);
  }
  async function loadMarks() {
    try {
      const r = await api("/api/unusual?hours=24&limit=80");
      state.unusualRecent = r.events;
      const box = $("#tlMarks");
      box.replaceChildren();
      const end = Date.now() / 1000, start = Math.floor(end / 3600) * 3600 - 23 * 3600;
      const span = end - start;
      // newest last, so it sits on top
      for (const ev of [...r.events].reverse()) {
        const x = Math.min(99, Math.max(1, ((ev.ts - start) / span) * 100));
        const m = el("button", { class: "tl-mark" + (sevOf(ev) === "red" ? " red" : "") + (end - ev.ts < 600 ? " fresh" : ""), type: "button",
          style: `left:${x}%;--a:${(new Date(ev.ts * 1000).getHours() + new Date(ev.ts * 1000).getMinutes() / 60) * 15}deg`, title: `${actLabel(ev)} · ${camOf(ev)} · ${clock(new Date(ev.ts * 1000))}`,
          "aria-label": t("{what} on {camera} at {time}. Open it.", { what: actLabel(ev), camera: camOf(ev), time: clock(new Date(ev.ts * 1000)) }) });
        m.addEventListener("click", () => openEvent(ev));
        box.append(m);
      }
      renderUnusualFeed(r.events);
      document.dispatchEvent(new CustomEvent("ww-unusual", { detail: r.events }));
    } catch (e) { /* ignore */ }
  }
  function unusualItem(ev, fresh) {
    const sev = sevOf(ev);
    return el("li", {},
      el("button", { class: "feed-item", type: "button", onclick: () => openEvent(ev) },
        el("span", { class: `sev${sev === "red" ? " red" : ""}${fresh ? " pulse" : ""}`, "aria-hidden": "true" }),
        img(snapUrl(ev.snapshot), actLabel(ev)),
        el("span", { class: "row-main" },
          el("span", { class: "row-title", text: actLabel(ev) }),
          el("span", { class: "row-sub", text: `${camOf(ev)}${ev.zone ? " · " + zoneOf(ev) : ""} · ${fmtWhen(ev.ts)}` }))));
  }
  function renderUnusualFeed(evs) {
    const list = $("#unusualFeed");
    const now = Date.now() / 1000;
    list.replaceChildren(...evs.slice(0, 12).map((ev) => unusualItem(ev, now - ev.ts < 600)));
    if (!evs.length) list.append(el("li", { class: "empty", text: "Nothing unusual in the last 24 hours." }));
  }


  // ------------------------------------------------------------ cameras
  function renderCams() {
    const box = $("#cams");
    box.replaceChildren();
    for (const c of Object.values(state.cams)) {
      const tile = el("button", { class: "cam", type: "button", "aria-label": t("Open {name} large", { name: t(c.name) }), "data-cam": c.id });
      const im = el("img", { alt: t("{name}, live view with detections", { name: t(c.name) }), src: `/api/cameras/${encodeURIComponent(c.id)}/stream` });
      const off = el("div", { class: "cam-off", hidden: true });
      im.addEventListener("error", () => {
        paintOff(off, state.cams[c.id]);
        setTimeout(() => { if (im.hasAttribute("src")) im.src = `/api/cameras/${encodeURIComponent(c.id)}/stream?t=${Date.now()}`; }, 5000);
      });
      im.addEventListener("load", () => { off.hidden = true; });
      tile.append(im, off, el("span", { class: "cam-scan", "aria-hidden": "true" }),
        el("div", { class: "cam-top" },
          el("span", { class: "cam-name" }, el("span", { class: "dot " + (c.status === "running" ? "ok" : ""), "aria-hidden": "true" }), t(c.name)),
          el("span", { class: "cam-live", "aria-hidden": "true" }, el("span", { class: "rec" }), "REC")),
        el("div", { class: "cam-bar" },
          el("span", { class: "cam-meta", "aria-hidden": "true", text: camMeta(c) }),
          el("span", { class: "cam-clock", "aria-hidden": "true", text: "" })));
      tile.addEventListener("click", () => openCam(c.id));
      box.append(tile);
    }
    document.dispatchEvent(new Event("ww-cams"));
  }
  // A picture nobody can see costs the same as one that is watched: stop it, and start it again when it comes into view.
  let restTimer = 0;
  function runStreams() {
    clearTimeout(restTimer);
    if (document.hidden) { restTimer = setTimeout(() => $$("#cams .cam img").forEach((im) => im.removeAttribute("src")), 20000); return; }
    const all = state.tab === "overview" || document.body.classList.contains("wallmode");
    for (const tile of $$("#cams .cam")) {
      const im = $("img", tile), want = all || tile.classList.contains("main");
      if (want && !im.hasAttribute("src")) im.src = `/api/cameras/${encodeURIComponent(tile.dataset.cam)}/stream`;
      else if (!want) im.removeAttribute("src");
    }
  }
  document.addEventListener("visibilitychange", runStreams);
  // ------------------------------------------------------------ wall mode: only the cameras, full screen
  function wallNews(ev) { $("#wallLast").textContent = ev ? [sevOf(ev) ? actLabel(ev) : evTitle(ev), camOf(ev), zoneOf(ev), clock(new Date(ev.ts * 1000))].filter(Boolean).join(" · ") : t("Waiting for the first sighting"); }
  function wallMode(on) {
    if (on === document.body.classList.contains("wallmode")) return;
    if (on) {
      showTab("overview");
      const n = $$(".cam").length;
      $("#cams").style.setProperty("--cols", n < 2 ? 1 : n < 5 ? 2 : n < 10 ? 3 : 4);
      document.documentElement.requestFullscreen?.().catch(() => {});     // refused: it still fills the window
    } else if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    document.body.classList.toggle("wallmode", on);
    $(on ? "#wallExit" : "#wallBtn").focus();
  }
  $("#wallBtn").addEventListener("click", () => wallMode(true));
  $("#wallExit").addEventListener("click", () => wallMode(false));
  document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) wallMode(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !document.querySelector("dialog[open]")) wallMode(false); });

  // a camera tile lights up for a few seconds when it flags something
  function flashCam(ev) {
    const tile = $(`.cam[data-cam="${CSS.escape(ev.camera)}"]`);
    if (!tile) return;
    const sev = sevOf(ev);
    tile.classList.remove("alarm"); void tile.offsetWidth; tile.classList.add("alarm");
    $(".cam-flag", tile)?.remove();
    const flag = el("span", { class: `cam-flag${sev === "red" ? " red" : ""}`, text: actLabel(ev) });
    tile.append(flag);
    setTimeout(() => { flag.remove(); tile.classList.remove("alarm"); }, 8000);
  }
  setInterval(() => {
    const now = I.time(new Date(), { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    document.querySelectorAll(".cam-clock").forEach((n) => { n.textContent = now; });
  }, 1000);
  // A camera without a picture says so in plain words, over the last thing it saw. The technical text is in its tooltip.
  function paintOff(off, c) {
    off.hidden = false;
    if (off.dataset.why === (c.error || "")) return;
    off.dataset.why = c.error || "";
    off.title = c.error || "";
    const card = /cuda|gpu/i.test(c.error || "");
    off.replaceChildren(el("div", { class: "off-in" }, el("strong", { text: t("No live picture") }),
      el("span", { text: t(card ? "The graphics card stopped. Close WiseWatch and start it again." : "Check the camera, then start WiseWatch again.") })));
    api(`/api/events?camera=${encodeURIComponent(c.id)}&limit=1`).then((evs) => { if (evs[0] && evs[0].snapshot) off.style.setProperty("--last", `url("${snapUrl(evs[0].snapshot)}")`); }).catch(() => {});
  }
  // Camera health: tell the guard once when a camera goes quiet, and once when it is back.
  const down = new Set();
  function checkHealth(c) {
    const bad = c.status === "error";
    if (bad === down.has(c.id)) return;
    down[bad ? "add" : "delete"](c.id);
    document.dispatchEvent(new CustomEvent("ww-health", { detail: Object.values(state.cams).filter((x) => down.has(x.id)) }));
    const text = t(bad ? "{name} stopped sending pictures" : "{name} is back", { name: t(c.name) });
    toast(text, "", { sev: bad ? "red" : null, ms: bad ? 9000 : 4000 });
    A.notify(text, bad ? { sev: "red", urgent: true } : {});
  }
  function camMeta(c) {
    if (c.status !== "running") return t(c.error ? "Problem" : c.status === "off" ? "Off" : c.status);
    return t("{n} in view", { n: fmtNum(c.active_tracks || 0) });
  }
  function renderCamInfo() {
    if (!$("#cams").children.length && Object.keys(state.cams).length) renderCams();
    for (const c of Object.values(state.cams)) {
      const tile = $(`.cam[data-cam="${CSS.escape(c.id)}"]`);
      if (!tile) continue;
      checkHealth(c);
      $(".cam-meta", tile).textContent = camMeta(c);
      $(".cam-name .dot", tile).className = "dot " + (c.status === "running" ? "ok" : "");
      const off = $(".cam-off", tile);
      if (c.error) paintOff(off, c);
      else if (!off.hidden && c.status === "running" && $("img", tile).naturalWidth) off.hidden = true;
    }
  }
  function openCam(id) {
    const c = state.cams[id];
    $("#camTitle").textContent = t(c.name);
    $("#camBig").src = `/api/cameras/${encodeURIComponent(id)}/stream?big=${Date.now()}`;
    $("#camBig").alt = t("{name}, live view", { name: t(c.name) });
    const f = $("#camFacts");
    f.replaceChildren();
    const add = (k, v) => f.append(el("dt", { text: k }), el("dd", { text: v }));
    add(t("Status"), c.status === "running" ? t("Running") : t(c.status));
    add(t("Zones"), (c.zones || []).map((z) => t(z)).join(", ") || t("None"));
    add(t("Checks"), t("{n} frames a second", { n: c.fps || "-" }));
    add(t("Speed"), c.ms_per_frame ? t("{n} ms a frame", { n: fmtNum(Math.round(c.ms_per_frame)) }) : "-");
    add(t("Sightings"), fmtNum(c.events));
    if (c.error) add(t("Problem"), c.error);
    // the small picture grows into the big one
    const from = document.querySelector(`.cam[data-cam="${CSS.escape(c.id)}"] img`), to = $("#camModal img");
    if (!document.startViewTransition || still() || !from || !to) { $("#camModal").showModal(); return; }
    from.style.viewTransitionName = "ww-cam";
    document.startViewTransition(() => {
      from.style.viewTransitionName = ""; to.style.viewTransitionName = "ww-cam";
      $("#camModal").showModal();
    }).finished.finally(() => { to.style.viewTransitionName = ""; });
  }

  // ------------------------------------------------------------ live feed (websocket)
  function feedItem(ev) {
    const title = evTitle(ev);
    const li = el("li", {},
      el("button", { class: "feed-item", type: "button", onclick: () => openEvent(ev) },
        img(snapUrl(ev.snapshot), title),
        el("span", { class: "row-main" },
          el("span", { class: "row-title" }, title),
          el("span", { class: "row-sub", "data-ts": ev.ts, text: `${camName(ev.camera, ev.camera_name)}${ev.zone ? " · " + zoneOf(ev) : ""} · ${ago(ev.ts)}` }))));
    return li;
  }
  const waiting = [], KEEP = 12;
  let feedTimer = 0;
  function addFeed(ev, animate = true) {
    const list = $("#feed");
    if (!animate) { list.prepend(feedItem(ev)); while (list.children.length > KEEP) list.lastElementChild.remove(); return; }
    waiting.unshift(ev); if (waiting.length > 3) waiting.pop();
    if (!feedTimer) feedTimer = setTimeout(flushFeed, 5000);
  }
  function flushFeed() {
    feedTimer = 0;
    const list = $("#feed");
    if (document.hidden || state.tab !== "overview" || list.matches(":hover, :focus-within")) { if (waiting.length) feedTimer = setTimeout(flushFeed, 3000); return; }
    const fresh = waiting.splice(0).map(feedItem);
    if (!fresh.length) return;
    list.prepend(...fresh);
    while (list.children.length > KEEP) list.lastElementChild.remove();
    if (still() || !list.checkVisibility()) return;
    const step = list.children[1] ? list.children[1].offsetLeft - list.children[0].offsetLeft : 0;
    list.animate([{ transform: `translateX(${-step * fresh.length}px)` }, { transform: "none" }], { duration: 700, easing: "cubic-bezier(.32, .72, 0, 1)" });
  }
  async function loadFeed() {
    try {
      const evs = await api("/api/events?limit=25&source=live");
      const list = $("#feed");
      list.replaceChildren();
      wallNews(evs[0]);
      evs.reverse().forEach((e) => addFeed(e, false));
      if (!evs.length) list.append(el("li", { class: "empty", text: "New sightings from the cameras show up here." }));
    } catch (e) { /* ignore */ }
  }
  setInterval(() => {
    document.querySelectorAll("#feed [data-ts]").forEach((n) => {
      const parts = n.textContent.split(" · ");
      parts[parts.length - 1] = ago(Number(n.dataset.ts));
      n.textContent = parts.join(" · ");
    });
  }, 15000);

  let ws, wsTries = 0;
  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}/ws`);
    const st = $("#wsState");
    ws.onopen = () => { wsTries = 0; st.className = "live on"; st.lastChild.textContent = "Live"; };
    ws.onclose = () => {
      st.className = "live off"; st.lastChild.textContent = "Reconnecting";
      api("/api/me").catch(() => {});  // sends you to the login page if the login ran out
      setTimeout(connect, Math.min(10000, 1000 * 2 ** wsTries++));
    };
    ws.onmessage = (m) => {
      let msg; try { msg = JSON.parse(m.data); } catch (e) { return; }
      if (msg.type === "event") {
        const empty = $("#feed .empty"); if (empty) empty.remove();
        addFeed(msg.data);
        wallNews(msg.data);
        document.dispatchEvent(new CustomEvent("ww-sighting", { detail: { ev: msg.data, title: evTitle(msg.data), sub: [camOf(msg.data), zoneOf(msg.data)].filter(Boolean).join(" · "), pic: snapUrl(msg.data.snapshot), open: () => openEvent(msg.data) } }));
        if (msg.data.action) onUnusual(msg.data);
      } else if (msg.type === "alert") {
        onAlert(msg.data);
      } else if (msg.type === "alert_status") {
        onAlertStatus(msg.data);
      } else if (msg.type === "plate") {
        onPlate(msg.data);
      } else if (msg.type === "tags") {
        onTags(msg.data);
      }
    };
  }

  function onUnusual(ev) {
    const sev = sevOf(ev);
    flashCam(ev);
    const list = $("#unusualFeed");
    const empty = $(".empty", list); if (empty) empty.remove();
    list.prepend(unusualItem(ev, true));
    while (list.children.length > 12) list.lastElementChild.remove();
    if (state.tab !== "unusual") { state.unseenUnusual++; updateBadge(); } else loadUnusual();
    const head = t("{what} on {camera}", { what: actLabel(ev), camera: camOf(ev) });
    toast(head, t("{when}. Tap to see it.", { when: `${ev.zone ? zoneOf(ev) + " · " : ""}${clock(new Date(ev.ts * 1000))}` }),
      { snapshot: ev.snapshot, onclick: () => openEvent(ev), sev: sev === "red" ? "red" : "amber", ms: 9000 });
    A.notify(`${head}${ev.zone ? ", " + zoneOf(ev) : ""}`, { sev: sev === "red" ? "red" : "amber", urgent: sev === "red", quiet: true });
    loadOverview();
  }
  function onPlate(p) {
    toast(t("Plate read: {plate}", { plate: p.plate }), `${camName(p.camera, p.camera_name)} · ${t("{pct}% sure", { pct: Math.round((p.conf || 0) * 100) })}`, { ms: 5000 });
    (p.event_ids || []).forEach((id) => {
      document.querySelectorAll(`.card[data-ev="${id}"] .card-body`).forEach((b) => {
        if (!$(".plate", b)) b.append(plateChip({ plate: p.plate, plate_conf: p.conf }));
      });
    });
    const n = $("#statPlates"); n.textContent = fmtNum(Number(n.textContent.replace(/\D/g, "")) + 1);
  }
  function onTags(t) {
    document.querySelectorAll(`.card[data-ev="${t.event_id}"] .card-body`).forEach((b) => {
      if (!$(".also", b) && t.tags.length) b.append(el("span", { class: "also" }, el("b", { text: "Also seen: " }), t.tags.slice(0, 3).join(", ")));
    });
  }

  // ------------------------------------------------------------ search
  const EXAMPLES = I.examples("search");
  function renderExamples(box, list, onpick) {
    for (const q of list) box.append(el("button", { class: "ex", type: "button", onclick: () => onpick(q) }, q));
  }
  renderExamples($("#qExamples"), EXAMPLES, (q) => { $("#q").value = q; runSearch(q); });

  const parseLive = debounce(async (q, target) => {
    if (!q.trim()) { $(target).replaceChildren(); return; }
    try { const r = await api(`/api/parse?q=${encodeURIComponent(q)}`); chips(target, r.understood); } catch (e) { /* ignore */ }
  }, 220);
  $("#q").addEventListener("input", (e) => parseLive(e.target.value, "#qChips"));
  $("#searchForm").addEventListener("submit", (e) => { e.preventDefault(); runSearch($("#q").value); });

  async function runSearch(q, opts = {}) {
    const grid = $("#results");
    const hint = $("#resHint");
    $("#closer").hidden = true;
    $("#weakRow").hidden = true;
    grid.replaceChildren(...Array.from({ length: 8 }, () => el("div", { class: "skeleton" })));
    try {
      if (!q.trim()) {
        const evs = await api("/api/events?limit=24");
        $("#resTitle").textContent = "Latest sightings";
        $("#resCount").textContent = "";
        hint.hidden = true;
        grid.replaceChildren(...evs.map((e) => eventCard(e, { tag: e.source === "live" ? "Live" : null })));
        return;
      }
      const r = await api(`/api/search?q=${encodeURIComponent(q)}&limit=60${opts.weak ? "&min_conf=0" : ""}`);
      chips("#qChips", r.understood);
      if (r.hidden_weak) {   // weak detections are hidden unless asked for: they are often false alarms
        $("#weakText").textContent = r.results.length
          ? N("{n} weaker match hidden (the camera was not sure of it).", "{n} weaker matches hidden (the camera was not sure of them).", r.hidden_weak)
          : "";
        $("#weakRow").hidden = false;
        $("#weakBtn").onclick = () => runSearch(q, { weak: true });
      }
      $("#resTitle").textContent = t("Results for “{q}”", { q });
      $("#resCount").textContent = r.count ? N("{n} match", "{n} matches", r.count) : "";
      hint.hidden = !r.hint || !!r.look_closer;
      hint.textContent = I.server(r.hint || "");
      if (r.look_closer) {
        $("#closerText").textContent = t("Nothing tracked is marked “{word}” yet. Look closer checks the recent saved pictures for it with the wider object list. It takes a few seconds and is less sure than the main search.", { word: r.look_closer });
        $("#closerBtn").textContent = t("Look closer for “{word}”", { word: r.look_closer });
        $("#closerBtn").dataset.word = r.look_closer;
        $("#closerBtn").dataset.q = q;
        $("#closer").hidden = false;
      }
      if (!r.results.length) {
        grid.replaceChildren(el("p", { class: "empty", text: "Nothing matched. Try fewer words, another colour or a wider time." }));
        return;
      }
      grid.replaceChildren(...r.results.map((e) => eventCard(e, { tag: e.source === "live" ? "Live" : null })));
    } catch (e) {
      grid.replaceChildren(el("p", { class: "empty", text: e.message }));
    }
  }

  $("#closerBtn").addEventListener("click", async () => {
    const btn = $("#closerBtn"), grid = $("#results");
    const word = btn.dataset.word, q = btn.dataset.q || "";
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = "Looking through the pictures";
    grid.replaceChildren(...Array.from({ length: 4 }, () => el("div", { class: "skeleton" })));
    try {
      const r = await api("/api/look-closer", { method: "POST", body: { word, q, seconds: 12 } });
      $("#resCount").textContent = t("{n} found in {total} pictures", { n: fmtNum(r.results.length), total: fmtNum(r.scanned || r.pictures) });
      grid.replaceChildren(...r.results.map((e) => eventCard(e)));
      if (!r.results.length) grid.append(el("p", { class: "empty", text: t("No {word} found in the recent pictures that fit the place and time.", { word }) }));
      $("#closer").hidden = true;
    } catch (e) {
      grid.replaceChildren(el("p", { class: "empty", text: e.message }));
    }
    btn.disabled = false; btn.textContent = label;
  });

  // ------------------------------------------------------------ unusual
  const UN_ORDER = ["fall", "left_behind", "running", "loitering", "crowd"];
  async function loadUnusual() {
    const grid = $("#unGrid");
    if (!grid.children.length) grid.replaceChildren(...Array.from({ length: 4 }, () => el("div", { class: "skeleton" })));
    try {
      const r = await api("/api/unusual?hours=168&limit=120");
      const box = $("#unFilters");
      const total = Object.values(r.counts).reduce((a, b) => a + b, 0);
      const mk = (key, label, n) => {
        const b = el("button", { class: "filter", type: "button", "aria-pressed": state.unFilter === key ? "true" : "false" },
          key ? el("span", { class: `sev${SEV[key] === "red" ? " red" : ""}`, "aria-hidden": "true" }) : null, label, el("span", { class: "n", text: fmtNum(n) }));
        b.addEventListener("click", () => { state.unFilter = key; loadUnusual(); });
        return b;
      };
      box.replaceChildren(mk(null, t("All, last 7 days"), total), ...UN_ORDER.map((k) => mk(k, I.tc("action", ACT[k]), r.counts[k] || 0)));
      const evs = state.unFilter ? r.events.filter((e) => e.action === state.unFilter) : r.events;
      grid.replaceChildren(...evs.map((e) => eventCard(e, { tag: e.source === "live" ? "Live" : null })));
      if (!evs.length) grid.append(el("p", { class: "empty", text: state.unFilter
        ? t("No {what} flagged in the last 7 days.", { what: I.tc("action", ACT[state.unFilter]).toLowerCase() })
        : "Nothing unusual flagged in the last 7 days. Upload a video of someone running or leaving a bag to see it work." }));
    } catch (e) {
      grid.replaceChildren(el("p", { class: "empty", text: e.message }));
    }
  }

  // ------------------------------------------------------------ your videos
  const drop = $("#drop"), fileIn = $("#videoFile");
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("over")));
  drop.addEventListener("drop", (e) => { e.preventDefault(); if (e.dataTransfer.files[0]) uploadVideo(e.dataTransfer.files[0]); });
  fileIn.addEventListener("change", () => { if (fileIn.files[0]) uploadVideo(fileIn.files[0]); fileIn.value = ""; });

  function uploadVideo(file) {
    const err = $("#videoError");
    err.hidden = true;
    const list = $("#videoList");
    const empty = $(".empty", list); if (empty) empty.remove();
    const bar = el("i");
    const sub = el("span", { class: "row-sub", text: "Sending to WiseWatch" });
    const row = el("li", { class: "row-item video-row" },
      el("div", { class: "row-main" }, el("span", { class: "row-title", text: file.name }), sub, el("div", { class: "progress" }, bar)));
    list.prepend(row);
    const fd = new FormData();
    fd.append("file", file);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/videos");
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) { bar.style.width = `${(e.loaded / e.total) * 40}%`; sub.textContent = t("Sending {pct}%", { pct: Math.round((e.loaded / e.total) * 100) }); } };
    xhr.onload = () => {
      let data = null; try { data = JSON.parse(xhr.responseText); } catch (e) { /* not json */ }
      if (xhr.status >= 400) {
        row.remove();
        err.textContent = (data && data.detail) || "The video could not be added.";
        err.hidden = false;
        return;
      }
      toast(t("Video added"), t("{name} is being read now. Its sightings show up as it goes.", { name: file.name }), { ms: 5000 });
      loadVideos();
    };
    xhr.onerror = () => { row.remove(); err.textContent = "WiseWatch is not answering. Is the start window still open?"; err.hidden = false; };
    xhr.send(fd);
  }
  let videoTimer = null;
  async function loadVideos() {
    clearTimeout(videoTimer);
    const list = $("#videoList");
    try {
      const vids = await api("/api/videos");
      $("#videoCount").textContent = vids.length ? t("{n} added", { n: fmtNum(vids.length) }) : "";
      list.replaceChildren(...vids.slice().reverse().map(videoRow));
      if (!vids.length) list.append(el("li", { class: "empty", text: "No videos added yet." }));
      if (vids.some((v) => v.state === "reading") && (state.tab === "videos" || state.tab === "overview")) videoTimer = setTimeout(loadVideos, 1500);
    } catch (e) {
      list.replaceChildren(el("li", { class: "empty", text: e.message }));
    }
  }
  function videoRow(v) {
    const reading = v.state === "reading";
    const pct = Math.round((v.progress || 0) * 100);
    const mine = ME.role === "admin" || ME.role === "supervisor" || (v.owner && v.owner.toLowerCase() === ME.user.toLowerCase());   // a user deletes only their own
    const del = mine ? el("button", { class: "icon-btn", type: "button", "aria-label": t("Delete {name} and its sightings", { name: v.name }) }, trashIcon()) : null;
    if (del) del.addEventListener("click", async () => {
      try { await api(`/api/videos/${encodeURIComponent(v.id)}`, { method: "DELETE" }); toast(t("Video deleted"), t("{name} and its sightings are gone.", { name: v.name }), { ms: 3500 }); loadVideos(); loadStatus(); }
      catch (e) { toast("Could not delete the video", e.message, { error: true }); }
    });
    const show = el("button", { class: "btn btn-sm", type: "button", disabled: !v.events }, "Show sightings");
    show.addEventListener("click", async () => {
      showTab("search");
      $("#q").value = "";
      const grid = $("#results");
      $("#resTitle").textContent = t("Sightings in {name}", { name: v.name });
      $("#resHint").hidden = true; $("#closer").hidden = true;
      try {
        const evs = await api(`/api/events?camera=${encodeURIComponent(v.id)}&limit=200`);
        $("#resCount").textContent = t("{n} shown", { n: fmtNum(evs.length) });
        grid.replaceChildren(...evs.map((e) => eventCard(e)));
      } catch (e) { grid.replaceChildren(el("p", { class: "empty", text: e.message })); }
    });
    return el("li", { class: "row-item video-row" },
      el("div", { class: "row-main" },
        el("span", { class: "row-title", text: v.name }),
        el("span", { class: "row-sub", text: v.state === "error" ? (v.error || "This video could not be read.")
          : reading ? t("Reading {pct}% · {n} sightings so far", { pct, n: fmtNum(v.events) }) : t("{n} sightings · ready to search", { n: fmtNum(v.events) }) }),
        reading ? el("div", { class: "progress" }, el("i", { style: `width:${40 + pct * 0.6}%` })) : null),
      el("div", { class: "row-actions" }, show, del));
  }

  // ------------------------------------------------------------ live watch
  const WATCH_IDEAS = I.examples("watch");
  renderExamples($("#wExamples"), WATCH_IDEAS, (q) => { $("#w").value = q; previewWatch(q); $("#w").focus(); });

  const previewWatch = debounce(async (text) => {
    const err = $("#watchError");
    err.hidden = true;
    if (!text.trim()) { $("#wChips").replaceChildren(); return; }
    try {
      const r = await api("/api/watches/preview", { method: "POST", body: { text } });
      const n = r.count;
      chips("#wChips", r.understood, el("span", { class: "chip count", text: n ? N("Would have pinged for {n} sighting in the last {days} days", "Would have pinged for {n} sightings in the last {days} days", n, { days: r.days || 7 }) : t("No matches in the last {days} days yet", { days: r.days || 7 }) }));
    } catch (e) { /* ignore */ }
  }, 300);
  $("#w").addEventListener("input", (e) => previewWatch(e.target.value));
  $("#watchForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#w");
    const err = $("#watchError");
    const text = input.value.trim();
    if (!text) { err.textContent = "Type what to watch for, for example: red bike at the main gate."; err.hidden = false; input.focus(); return; }
    try {
      await api("/api/watches", { method: "POST", body: { text } });
      input.value = "";
      $("#wChips").replaceChildren();
      err.hidden = true;
      toast(t("Watch started"), t("WiseWatch is now watching for “{text}”.", { text }), { ms: 4000 });
      loadWatches();
      loadStatus();
    } catch (ex) {
      err.textContent = ex.message; err.hidden = false;
    }
  });

  async function loadWatches() {
    const list = $("#watchList");
    try {
      const ws_ = await api("/api/watches");
      $("#watchCount").textContent = ws_.length ? t("{n} set", { n: fmtNum(ws_.length) }) : "";
      list.replaceChildren();
      if (!ws_.length) { list.append(el("li", { class: "empty", text: "No watches yet. Type one above." })); return; }
      for (const w of ws_) {
        const sw = el("label", { class: "switch", title: w.active ? "Pause this watch" : "Turn this watch on" },
          el("input", { type: "checkbox", checked: !!w.active, "aria-label": t("Watch for {text} is on", { text: w.text }) }), el("span"));
        $("input", sw).addEventListener("change", async (ev) => {
          try { await api(`/api/watches/${w.id}`, { method: "PATCH", body: { active: ev.target.checked } }); }
          catch (ex) { ev.target.checked = !ev.target.checked; toast("Could not change the watch", ex.message, { error: true }); }
        });
        const del = el("button", { class: "icon-btn", type: "button", "aria-label": t("Delete the watch for {text}", { text: w.text }) }, trashIcon());
        del.addEventListener("click", async () => {
          try { await api(`/api/watches/${w.id}`, { method: "DELETE" }); loadWatches(); }
          catch (ex) { toast("Could not delete the watch", ex.message, { error: true }); }
        });
        const c = el("div", { class: "chips" });
        chips(c, w.understood);
        list.append(el("li", { class: "row-item" },
          el("div", { class: "row-main" },
            el("span", { class: "row-title", text: `“${w.text}”` }),
            c,
            el("span", { class: "row-sub", text: w.alerts ? N("{n} alert, last {when}", "{n} alerts, last {when}", w.alerts, { when: fmtWhen(w.last_fired) }) : t("No alerts yet") })),
          el("div", { class: "row-actions" }, sw, del)));
      }
    } catch (e) {
      list.replaceChildren(el("li", { class: "empty", text: e.message }));
    }
  }
  function trashIcon() {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true");
    s.innerHTML = '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>';
    return s;
  }

  function statusBadge(a) {
    const map = {
      sent: ["sent", a.channel === "telegram" ? "Sent to Telegram" : "Sent to WhatsApp"],
      not_configured: ["here", "Shown here only"],
      shown: ["here", "Shown on your dashboard"],
      sending: ["sending", "Sending"],
      failed: ["failed", "Not sent"],
    };
    const [cls, text] = map[a.status] || ["here", a.status];
    return el("span", { class: `status ${cls}`, title: a.detail || "", "data-alert": a.id, text });
  }
  const atZone = (ev) => (ev.zone ? t("{what} at the {zone}", { what: evTitle(ev), zone: zoneOf(ev) }) : evTitle(ev));
  function alertRow(a) {
    const ev = a.event;
    const li = el("li", { class: "row-item" + (ev ? " click" : ""), "data-alert-row": a.id },
      el("div", { class: "row-thumb" }, ev ? img(snapUrl(ev.snapshot), evTitle(ev)) : null),
      el("div", { class: "row-main" },
        el("span", { class: "row-title", text: ev ? atZone(ev) : (a.message || "Alert").split("\n")[0] }),
        el("span", { class: "row-sub", text: `${ev ? camName(ev.camera, ev.camera_name) + " · " : ""}${fmtWhen(a.ts)} · ${t("watch “{text}”", { text: a.watch_text || "" })}` }),
        statusBadge(a),
        a.status === "failed" && a.detail ? el("span", { class: "row-sub", text: a.detail }) : null));
    if (ev) { li.tabIndex = 0; li.setAttribute("role", "button"); li.addEventListener("click", () => openEvent(ev)); li.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openEvent(ev); } }); }
    return li;
  }
  async function loadAlerts() {
    const list = $("#alertList");
    try {
      const rows = await api("/api/alerts?limit=30");
      $("#alertCount").textContent = rows.length ? t("{n} recent", { n: fmtNum(rows.length) }) : "";
      list.replaceChildren(...rows.map(alertRow));
      if (!rows.length) list.append(el("li", { class: "empty", text: "Alerts show up here the moment a watch matches." }));
    } catch (e) {
      list.replaceChildren(el("li", { class: "empty", text: e.message }));
    }
  }
  function onAlert(a) {
    const ev = a.event || {};
    const list = $("#alertList");
    const empty = $(".empty", list); if (empty) empty.remove();
    list.prepend(alertRow(a));
    if (state.tab !== "watch") { state.unseenAlerts++; updateBadge(); }
    const head = t("Alert: {what}", { what: atZone(ev) });
    toast(head, `${camName(ev.camera, ev.camera_name)} · ${t("watch “{text}”", { text: a.watch_text })}`,
      { snapshot: ev.snapshot, onclick: () => openEvent(ev), ms: 9000 });
    A.notify(`${head}, ${camName(ev.camera, ev.camera_name)}`, { sev: "red", urgent: true, quiet: true });
    loadOverview();
  }
  function onAlertStatus(s) {
    document.querySelectorAll(`.status[data-alert="${s.id}"]`).forEach((b) => b.replaceWith(statusBadge(s)));
  }
  $("#testAlert").addEventListener("click", async () => {
    const out = $("#testResult");
    const btn = $("#testAlert");
    btn.disabled = true; out.textContent = "Sending a test message to your phone.";
    try {
      const r = await api("/api/alerts/test", { method: "POST" });
      out.textContent = r.status === "sent" ? "Sent. Check your phone." : r.detail || "Not sent.";
    } catch (e) { out.textContent = e.message; }
    btn.disabled = false;
  });

  // ------------------------------------------------------------ night report
  $("#runReport").addEventListener("click", async () => {
    const btn = $("#runReport");
    btn.disabled = true; btn.textContent = "Running the report";
    try { renderReport(await api("/api/report/run", { method: "POST" })); toast("Report ready", "The last 24 hours are on the page.", { ms: 3500 }); }
    catch (e) { toast("The report did not run", e.message, { error: true }); }
    btn.disabled = false; btn.textContent = "Run the report now";
  });
  async function loadReport() {
    try { renderReport(await api("/api/report/latest")); state.reportLoaded = true; }
    catch (e) { $("#flagList").replaceChildren(el("li", { class: "empty", text: e.message })); }
  }
  function renderReport(r) {
    const end = new Date(r.end_ts * 1000);
    $("#repLead").textContent = t("{n} sightings between {from} and {to}", { n: fmtNum(r.total), from: fmtWhen(r.start_ts), to: fmtWhen(r.end_ts) }) + (r.history_days >= 2 ? t(", compared with the {days} days before.", { days: r.history_days }) : ".");
    $("#repTotal").textContent = fmtNum(r.total);
    $("#repBusy").textContent = r.busiest && r.busiest[0] ? I.server(r.busiest[0].label) : "-";
    $("#repFlags").textContent = (r.flags || []).length;

    // chart
    const box = $("#repChart");
    box.replaceChildren();
    box.parentElement.classList.add("bars-wrap");
    const tl = r.timeline || [];
    const busyHours = new Set((r.flags || []).filter((f) => f.kind === "busy").map((f) => Math.floor(f.ts / 3600)));
    const lateHours = new Set((r.flags || []).filter((f) => f.kind === "late").map((f) => Math.floor(f.ts / 3600)));
    const max = Math.max(1, ...tl.map((t) => Math.max(t.total, t.normal || 0)));
    const tip = el("div", { class: "tip", hidden: true });
    tl.forEach((row, i) => {
      const hot = busyHours.has(Math.floor(row.hour_ts / 3600));
      const late = lateHours.has(Math.floor(row.hour_ts / 3600));
      const b = el("div", { class: "bar" + (hot ? " hot" : "") + (late ? " late" : ""), tabindex: "0",
        "aria-label": `${row.label}: ${t("{n} sightings", { n: fmtNum(row.total) })}${row.normal != null ? t(", about {n} is normal", { n: fmtNum(Math.round(row.normal)) }) : ""}` },
        el("i", { style: `height:${(row.total / max) * 100}%;animation-delay:${i * 22}ms` }),
        row.normal != null ? el("span", { class: "norm", style: `bottom:${(row.normal / max) * 100}%` }) : null,
        i % 3 === 0 ? el("small", { text: row.label }) : null);
      const show = () => {
        tip.textContent = `${row.label}: ${t("{n} sightings", { n: fmtNum(row.total) })}${row.normal != null ? t(", normal about {n}", { n: fmtNum(Math.round(row.normal)) }) : ""}`;
        tip.hidden = false;
        tip.style.left = `${b.offsetLeft + b.offsetWidth / 2}px`;
        tip.style.top = `${b.offsetTop + b.offsetHeight * (1 - Math.max(row.total, row.normal || 0) / max)}px`;
      };
      b.addEventListener("mouseenter", show); b.addEventListener("focus", show);
      b.addEventListener("mouseleave", () => { tip.hidden = true; }); b.addEventListener("blur", () => { tip.hidden = true; });
      box.append(b);
    });
    box.append(tip);

    // flags
    const fl = $("#flagList");
    fl.replaceChildren();
    if (!r.flags || !r.flags.length) fl.append(el("li", { class: "empty", text: "Nothing unusual. A normal day on every camera." }));
    for (const f of r.flags || []) {
      const li = el("li", { class: `row-item sev-${f.severity}${f.event_id ? " click" : ""}` },
        el("div", { class: "row-thumb" }, f.snapshot ? img(snapUrl(f.snapshot), f.title) : flagIcon(f.kind)),
        el("div", { class: "row-main" },
          el("span", { class: "row-title", text: I.server(f.title) }),
          el("span", { class: "row-sub", text: I.server(f.detail) })));
      if (f.event_id) {
        li.tabIndex = 0; li.setAttribute("role", "button");
        const open = async () => { try { const ev = await api(`/api/events/${f.event_id}`); openEvent(ev); } catch (e) { toast("Could not open it", e.message, { error: true }); } };
        li.addEventListener("click", open);
        li.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
      }
      fl.append(li);
    }

    // busiest
    const bl = $("#busyList");
    bl.replaceChildren(...(r.busiest || []).map((b) => el("li", {},
      el("div", { class: "row-main" },
        el("span", { class: "row-title", text: I.server(b.label) }),
        el("span", { class: "row-sub", text: I.server(`Mostly ${b.camera}`) })),
      el("strong", { text: fmtNum(b.total) }))));
    if (!(r.busiest || []).length) bl.append(el("li", { class: "empty", text: "No sightings yet." }));

    // mix
    const mix = $("#mixList");
    mix.replaceChildren();
    const objs = Object.entries(r.by_object || {}).sort((a, b) => b[1] - a[1]).slice(0, 6);
    const omax = Math.max(1, ...objs.map((o) => o[1]));
    for (const [o, n] of objs) {
      mix.append(el("div", { class: "mix-row" },
        el("span", { text: t(PLURAL[o] || ((NAMES[o] || o).toLowerCase() + "s")) }),
        el("div", { class: "mix-bar" }, el("i", { style: `width:${(n / omax) * 100}%` })),
        el("span", { text: fmtNum(n) })));
    }
    $("#repMsg").textContent = r.message || "";
    void end;
  }
  function flagIcon(kind) {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 72 48"); s.setAttribute("aria-hidden", "true");
    const c = kind === "busy" ? "#F5A524" : kind === "late" ? "#F2545B" : "#3DD68C";
    s.innerHTML = `<rect width="72" height="48" fill="#14181C"/><rect x="16" y="26" width="8" height="12" rx="2" fill="${c}" opacity=".5"/><rect x="28" y="18" width="8" height="20" rx="2" fill="${c}"/><rect x="40" y="22" width="8" height="16" rx="2" fill="${c}" opacity=".7"/><rect x="52" y="30" width="8" height="8" rx="2" fill="${c}" opacity=".4"/>`;
    return s;
  }

  // ------------------------------------------------------------ follow
  function personButton(p) {
    const ev = { object: "person", colour: p.colour };
    const b = el("button", { class: "person", type: "button", "aria-pressed": state.followPick === p.event_id ? "true" : "false", "data-ev": p.event_id },
      img(snapUrl(p.snapshot), evTitle(ev)),
      el("span", { class: "row-main" },
        el("span", { class: "row-title" }, cdot(p.colour), " ", evTitle(ev)),
        el("span", { class: "row-sub", text: `${t(p.camera_name)} · ${fmtWhen(p.first_ts)}` })));
    b.addEventListener("click", () => loadFollow(p.event_id));
    return b;
  }
  async function loadPeople() {
    try {
      const [ex, ppl] = await Promise.all([api("/api/follow-examples?limit=6"), api("/api/people?limit=30")]);
      const exBox = $("#followExamples");
      exBox.replaceChildren(...ex.map((p) => el("li", {}, personButton(p))));
      if (!ex.length) exBox.append(el("li", { class: "empty", text: "No one linked across cameras in the last day yet." }));
      const exIds = new Set(ex.map((p) => p.event_id));
      $("#peopleList").replaceChildren(...ppl.filter((p) => !exIds.has(p.event_id)).map((p) => el("li", {}, personButton(p))));
      if (!state.followPick && ex.length) loadFollow(ex[0].event_id);
    } catch (e) {
      $("#followExamples").replaceChildren(el("li", { class: "empty", text: e.message }));
    }
  }
  async function loadFollow(eventId) {
    state.followPick = eventId;
    document.querySelectorAll(".person").forEach((b) => b.setAttribute("aria-pressed", Number(b.dataset.ev) === eventId ? "true" : "false"));
    const box = $("#followPath");
    box.replaceChildren(el("div", { class: "skeleton", style: "aspect-ratio:auto;height:280px" }));
    try {
      const r = await api(`/api/follow/${eventId}`);
      const ev = r.event;
      const span = r.path.length ? r.path[r.path.length - 1].last_ts - r.path[0].first_ts : 0;
      const head = el("div", { class: "path-head" },
        el("span", { class: "path-title" }, cdot(ev.colour), evTitle(ev)),
        el("span", { class: "muted", text: r.cameras_visited > 1
          ? t("Seen on {n} cameras over {span}, starting {when}.", { n: fmtNum(r.cameras_visited), span: duration(span), when: fmtWhen(r.path[0].first_ts) })
          : t("Seen on {camera} only. No matching person on a neighbouring camera within the walking time.", { camera: camName(ev.camera) }) }));
      const path = el("div", { class: "path" });
      r.path.forEach((p, i) => {
        if (i > 0) {
          const prev = r.path[i - 1];
          const gap = p.first_ts - prev.last_ts;
          path.append(el("div", { class: "gap", "aria-hidden": "true" },
            el("span", { text: gap > 0 ? t("{span} later", { span: duration(gap) }) : t("same moment") }),
            arrow()));
        }
        const pev = { id: p.first_event, object: p.object, colour: p.colour, camera: p.camera, camera_name: p.camera_name, zone: p.zone, ts: p.first_ts, snapshot: p.snapshot, source: p.source };
        const card = eventCard(pev);
        card.addEventListener("click", async (e) => {
          e.stopImmediatePropagation();
          try { openEvent(await api(`/api/events/${p.first_event}`)); } catch (ex) { openEvent(pev); }
        }, { capture: true });
        path.append(el("div", { class: "hop" + (p.picked ? " picked" : "") },
          card,
          el("div", { class: "match" },
            el("span", { text: p.picked ? "Picked" : "Match" }),
            el("div", { class: "mix-bar" }, el("i", { style: `width:${Math.round((p.match || 0) * 100)}%` })),
            el("span", { text: `${Math.round((p.match || 0) * 100)}%` })),
          el("span", { class: "row-sub", text: t("On camera {span}", { span: duration(p.seconds || 0) }) })));
      });
      box.replaceChildren(head, path);
    } catch (e) {
      box.replaceChildren(el("p", { class: "empty", text: e.message }));
    }
  }
  function arrow() {
    const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 100 14"); s.setAttribute("preserveAspectRatio", "none");
    s.innerHTML = '<path class="flow" d="M2 7H90" stroke="currentColor" stroke-width="2" fill="none"/><path d="M88 2l8 5-8 5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>';
    return s;
  }

  // ------------------------------------------------------------ sidebar: phone drawer and narrow mode
  const side = $("#side"), scrim = $("#scrim");
  function openDrawer() {
    document.body.classList.add("drawer"); scrim.hidden = false;
    $("#menuBtn").setAttribute("aria-expanded", "true");
    const t = side.querySelector('.tab[aria-selected="true"]'); if (t) t.focus();
  }
  function closeDrawer() {
    if (!document.body.classList.contains("drawer")) return;
    document.body.classList.remove("drawer"); scrim.hidden = true;
    $("#menuBtn").setAttribute("aria-expanded", "false");
  }
  $("#menuBtn").addEventListener("click", openDrawer);
  $("#sideClose").addEventListener("click", () => { closeDrawer(); $("#menuBtn").focus(); });
  scrim.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

  // ------------------------------------------------------------ overview extras
  const calm = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  // Numbers roll up from where they were, once, so a change catches the eye.
  function countTo(node, to) {
    to = Number(to || 0);
    const from = Number(node.dataset.n || 0);
    node.dataset.n = String(to);
    if (from === to || calm()) { node.textContent = fmtNum(to); return; }
    const t0 = performance.now(), ms = 900;
    const step = (t) => {
      const k = Math.min(1, (t - t0) / ms), e = 1 - Math.pow(1 - k, 3);
      node.textContent = fmtNum(Math.round(from + (to - from) * e));
      if (k < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
  function tickClock() {
    const d = new Date();
    $("#wallClock").textContent = I.time(d, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    const h = d.getHours();
    const part = h < 5 ? "Late night" : h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : h < 21 ? "Good evening" : "Late evening";
    const g = $("#greeting"), text = t(part);
    if (g.textContent !== text) g.textContent = text;
  }
  tickClock(); setInterval(tickClock, 1000);

  document.querySelectorAll("[data-layout]").forEach((b) => b.addEventListener("click", () => {
    const focus = b.dataset.layout === "focus";
    $("#cams").classList.toggle("focus", focus);
    document.querySelectorAll("[data-layout]").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    try { localStorage.setItem("ww-layout", b.dataset.layout); } catch (err) { /* private mode */ }
  }));
  try { if (localStorage.getItem("ww-layout") === "focus") document.querySelector('[data-layout="focus"]').click(); } catch (err) { /* private mode */ }

  // ------------------------------------------------------------ audit log (admin)
  const ROLE_NAMES = { admin: "admin", supervisor: "supervisor", operator: "operator" };
  const AUDIT_KINDS = {
    login: ["Signed in", "ok", "✔"], logout: ["Signed out", "ok", "↩"], action: ["Changed something", "warn", "✎"],
    login_failed: ["Wrong password", "bad", "✖"], denied: ["Refused: wrong role (403)", "bad", "⛔"],
    rate_limited: ["Slowed down: too many requests (429)", "bad", "⏱"], stream: ["Opened a live camera", "ok", "▶"],
    recording: ["Opened a recording", "ok", "▣"], stream_refused: ["Too many live pictures open", "bad", "⛔"],
  };
  async function loadAudit() {
    const rows = $("#auditRows"), info = $("#auditInfo"), kindSel = $("#auditKind");
    const qs = new URLSearchParams({ limit: "200" });
    if (kindSel.value) qs.set("kind", kindSel.value);
    if ($("#auditUser").value.trim()) qs.set("user", $("#auditUser").value.trim());
    if ($("#auditText").value.trim()) qs.set("q", $("#auditText").value.trim());
    try {
      const r = await api("/api/audit?" + qs);
      if (kindSel.options.length <= 1) {
        for (const k of r.kinds) kindSel.append(el("option", { value: k, text: t((AUDIT_KINDS[k] || [k])[0]) }));
      }
      rows.replaceChildren(...r.entries.map((e) => {
        const k = AUDIT_KINDS[e.kind] || [e.kind, "warn", "•"];
        const tr = el("tr");
        tr.append(el("td", { text: fmtWhen(e.ts) }), el("td", { text: e.user }), el("td", { text: t(ROLE_NAMES[e.role] || e.role || "?") }));
        tr.append(el("td", {}, el("span", { class: `audit-kind ${k[1]}` }, el("span", { class: "ico", "aria-hidden": "true", text: k[2] }), t(k[0]))));
        tr.append(el("td", { class: "audit-detail", text: [e.target, e.detail].filter(Boolean).join(" · ") }), el("td", { text: e.ip }));
        return tr;
      }));
      info.textContent = r.count ? N("{n} entry", "{n} entries", r.count) : t("Nothing in the log matches.");
    } catch (e) {
      rows.replaceChildren();
      info.textContent = e.message;
    }
  }
  $("#auditForm").addEventListener("submit", (e) => { e.preventDefault(); loadAudit(); });

  // ------------------------------------------------------------ who is signed in
  async function loadMe() {
    try {
      const me = await api("/api/me");
      const name = me.user || "admin";
      ME.user = name; ME.role = me.role || "admin";
      document.documentElement.dataset.role = ME.role;       // CSS hides every [data-admin] part from a user
      if (ME.role !== "admin") {
        // the audit log is for admins: out of the view list, the number keys and the search (the server refuses it too)
        TABS.splice(TABS.indexOf("audit"), 1);
        if (state.tab === "audit") showTab("overview");
      }
      loadVideos();                                           // delete buttons depend on who is signed in
      $("#userName").textContent = `${name} (${t(ROLE_NAMES[ME.role] || ME.role)})`;
      $("#userAvatar").textContent = name.slice(0, 1).toUpperCase();
      if (!me.login) {
        $("#userText").textContent = "Login is switched off in config.yaml, so anyone who can open this page can see your cameras.";
        $("#logoutBtn").hidden = true;
      } else if (me.default_password) {
        $("#userText").textContent = "You are still on the starting password. Set your own WISEWATCH_PASSWORD in the .env file, then start WiseWatch again.";
        $("#userText").classList.add("warn");
        $("#userBtn").classList.add("warn");
        if (!sessionStorage.getItem("ww-pw-told")) {
          sessionStorage.setItem("ww-pw-told", "1");
          toast("You are on the starting password", "Change WISEWATCH_PASSWORD in the .env file before anyone else can reach this page.", { sev: "amber", ms: 9000 });
        }
      } else {
        $("#userText").textContent = ME.role === "admin"
          ? t("To change a login, edit the .env file (WISEWATCH_PASSWORD_HASH, WISEWATCH_SUPERVISOR_PASSWORD, WISEWATCH_OPERATOR_PASSWORD) and start WiseWatch again.")
          : ME.role === "supervisor"
            ? t("You can use every view and manage everybody's watches and videos. The audit log and sample data are for admins.")
            : t("You can search, set watches, add videos and see every camera. Settings, sample data and the access log are for admins.");
      }
    } catch (e) { /* the 401 path already sends you to the login page */ }
  }

  // ------------------------------------------------------------ command palette (Ctrl K)
  const pal = $("#palette"), palInput = $("#palInput"), palList = $("#palList");
  const ICON = {
    overview: '<path d="M4 5h7v7H4zM13 5h7v4h-7zM13 11h7v8h-7zM4 14h7v5H4z"/>',
    search: '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>',
    unusual: '<path d="M12 4 21 19H3z"/><path d="M12 10v4M12 16.5v.5"/>',
    watch: '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 20.5a2 2 0 0 0 4 0"/>',
    report: '<path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/>',
    follow: '<circle cx="6" cy="18" r="2"/><circle cx="18" cy="6" r="2"/><path d="M8 18h5a3 3 0 0 0 0-6h-2a3 3 0 0 1 0-6h5"/>',
    videos: '<rect x="3" y="6" width="13" height="12" rx="2"/><path d="m16 10 5-3v10l-5-3"/>',
    camera: '<rect x="3" y="6" width="13" height="12" rx="2"/><circle cx="9.5" cy="12" r="2.5"/><path d="m16 10 5-3v10l-5-3"/>',
    out: '<path d="M14 4h4a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-4"/><path d="M10 16l-4-4 4-4M6 12h10"/>',
    run: '<path d="M7 5v14l11-7z"/>',
    saved: '<path d="M6 4h12v16l-6-4.5L6 20V4Z"/>',
    alerts: '<path d="M12 3 2.8 19.5h18.4L12 3Z"/><path d="M12 10v4.5M12 17.2v.1"/>',
    colours: '<circle cx="9" cy="12" r="6"/><circle cx="15" cy="12" r="6"/>',
    audit: '<path d="M12 3 4.5 6v5.5c0 4.4 3.1 8.2 7.5 9.5 4.4-1.3 7.5-5.1 7.5-9.5V6L12 3Z"/><path d="m9 12 2.2 2.2L15.5 10"/>',
  };
  const VIEW_HINT = { overview: "Cameras and today", search: "Find anything", unusual: "Falls, running, bags", watch: "Rules that ping you", report: "Last 24 hours", follow: "One person's path", videos: "Upload and search", saved: "Moments you kept", alerts: "Drawn zones, evidence, PDF", audit: "Who did what, and when" };
  let palItems = [], palSel = 0;
  function palChoices(q) {
    const tx = q.trim(), lo = tx.toLowerCase();
    const out = [];
    if (tx) {
      out.push({ group: "Do", icon: "search", label: t("Search footage for “{q}”", { q: tx }), hint: "Enter", run: () => { showTab("search"); $("#q").value = tx; runSearch(tx); } });
      out.push({ group: "Do", icon: "watch", label: t("Start a watch for “{q}”", { q: tx }), hint: t("Live Watch"), run: () => { showTab("watch"); $("#w").value = tx; previewWatch(tx); $("#w").focus(); } });
    }
    const views = TABS.map((v, i) => ({ group: "Go to", icon: v, label: t(TAB_NAMES[v]), hint: t(VIEW_HINT[v]), key: String(i + 1), run: () => showTab(v) }));
    const cams = Object.values(state.cams).map((c) => ({ group: "Cameras", icon: "camera", label: t("Open {name}", { name: t(c.name) }), hint: t(c.is_file ? "Sample video" : "Live"), run: () => openCam(c.id) }));
    const acts = [
      ...(ME.role === "admin" || ME.role === "supervisor" ? [{ group: "Actions", icon: "run", label: t("Run the night report now"), hint: t("Night Report"), run: () => { showTab("report"); $("#runReport").click(); } }] : []),
      { group: "Actions", icon: "overview", label: t("Wall mode"), hint: t("Only the cameras, full screen"), run: () => wallMode(true) },
      ...window.WWPalette.names.map((p) => ({ group: "Colours", icon: "colours", label: t("{name} colours", { name: t(p[0].toUpperCase() + p.slice(1)) }), hint: "", run: () => A.setPalette(p) })),
      { group: "Actions", icon: "out", label: t("Sign out"), hint: t("Back to the login page"), run: () => { location.href = "/logout"; } },
    ];
    const match = (c) => !lo || c.label.toLowerCase().includes(lo) || (c.hint || "").toLowerCase().includes(lo);
    return out.concat(views.filter(match), cams.filter(match), acts.filter(match));
  }
  function palRender() {
    palItems = palChoices(palInput.value);
    palSel = Math.min(palSel, Math.max(0, palItems.length - 1));
    const kids = [];
    let group = "";
    palItems.forEach((c, i) => {
      if (c.group !== group) { group = c.group; kids.push(el("li", { class: "pal-group", role: "presentation", text: group })); }
      const li = el("li", { class: "pal-item", role: "option", id: `pal-${i}`, "aria-selected": i === palSel ? "true" : "false" });
      li.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true">${ICON[c.icon] || ICON.search}</svg>`;
      li.append(el("b", { text: c.label }), c.key ? el("kbd", { class: "pal-hint", text: c.key }) : el("span", { class: "pal-hint", text: c.hint || "" }));
      li.addEventListener("mousemove", () => { if (palSel !== i) { palSel = i; palMark(); } });
      li.addEventListener("click", () => palRun(i));
      kids.push(li);
    });
    if (!palItems.length) kids.push(el("li", { class: "empty", text: "Nothing matches. Press Enter on a search instead." }));
    palList.replaceChildren(...kids);
    palMark();
  }
  function palMark() {
    palList.querySelectorAll(".pal-item").forEach((li) => li.setAttribute("aria-selected", li.id === `pal-${palSel}` ? "true" : "false"));
    const cur = document.getElementById(`pal-${palSel}`);
    if (cur) { palInput.setAttribute("aria-activedescendant", cur.id); cur.scrollIntoView({ block: "nearest" }); }
  }
  function palRun(i) { const c = palItems[i]; if (!c) return; pal.close(); c.run(); }
  function openPalette(prefill = "") {
    closeDrawer();
    palInput.value = prefill; palSel = 0; palRender();
    if (!pal.open) pal.showModal();
    palInput.focus();
  }
  for (const id of ["#cmdBtn", "#homeSearch"]) $(id).addEventListener("click", () => openPalette());
  palInput.addEventListener("input", () => { palSel = 0; palRender(); });
  palInput.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { palSel = (palSel + 1) % Math.max(1, palItems.length); palMark(); e.preventDefault(); }
    else if (e.key === "ArrowUp") { palSel = (palSel - 1 + palItems.length) % Math.max(1, palItems.length); palMark(); e.preventDefault(); }
    else if (e.key === "Enter") { e.preventDefault(); palRun(palSel); }
  });
  pal.addEventListener("click", (e) => { if (e.target === pal) pal.close(); });

  // Keyboard: Ctrl+K or / opens the palette, 1 to 9 switch views, when you are not typing.
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); pal.open ? pal.close() : openPalette(); return; }
    const typing = e.target.closest && e.target.closest("input, textarea, select, [contenteditable]");
    if (typing || e.ctrlKey || e.metaKey || e.altKey || document.querySelector("dialog[open]")) return;
    if (e.key === "/") { e.preventDefault(); openPalette(); return; }
    const n = e.key === "0" ? 10 : Number(e.key);
    if (n >= 1 && n <= TABS.length) { showTab(TABS[n - 1]); }
  });

  async function refreshAll() {
    state.reportLoaded = false;
    await loadStatus();
    loadOverview();
    runSearch($("#q").value);
    if (state.tab === "report") loadReport();
    if (state.tab === "follow") { state.followPick = null; loadPeople(); }
    if (state.tab === "watch") { loadWatches(); loadAlerts(); }
  }
  $("#demoRebuild").addEventListener("click", async () => {
    try { const r = await api("/api/demo/rebuild", { method: "POST" }); toast(t("Sample week rebuilt"), t("{n} sightings added.", { n: fmtNum(r.events) }), { ms: 3500 }); refreshAll(); }
    catch (e) { toast("Could not rebuild the sample week", e.message, { error: true }); }
  });
  $("#demoClear").addEventListener("click", async () => {
    try { await api("/api/demo", { method: "DELETE" }); toast("Sample history cleared", "Only real camera sightings are shown now.", { ms: 3500 }); refreshAll(); }
    catch (e) { toast("Could not clear the sample history", e.message, { error: true }); }
  });

  // ------------------------------------------------------------ start
  async function start() {
    showTab(location.hash.slice(1) || "overview", false);
    loadMe();
    await loadStatus();
    if (!$("#cams").children.length) renderCams();
    loadOverview();
    loadFeed();
    runSearch("");
    connect();
    setInterval(loadStatus, 5000);
    setInterval(loadOverview, 30000);
  }
  // shared with stage.js, motion.js, saved.js and r3.js
  window.WW = { showTab, evTitle, actLabel, snapUrl, api, el, toast, eventCard, openEvent, fmtWhen, t, N };
  start();
})();
