"use strict";
/* WiseWatch Cloud dashboard. No framework and no build step.
   Everything is put on the page as text (never as HTML), so nothing a camera or a person typed can run as code. */

const $ = (id) => document.getElementById(id);
const KINDS = { watch: "Watch match", running: "Running", fall: "Possible fall", left_behind: "Bag left behind", loitering: "Loitering", crowd: "Sudden crowd" };
const ROLES = { owner: "Owner: everything", manager: "Manager: sees everything, marks alerts as seen", viewer: "Viewer: can only look" };
let me = null, timer = null, drawing = 0;

/* ---------- small helpers ---------- */
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat().filter((x) => x !== null && x !== undefined && x !== false));
  return el;
}

class ApiError extends Error { constructor(status, text) { super(text); this.status = status; } }

async function api(path, method = "GET", body) {
  let r;
  try {
    r = await fetch("/api" + path, {
      method, headers: { "X-WiseWatch": "1", ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch { throw new ApiError(0, "No connection. Check your internet."); }
  const data = await r.json().catch(() => null);
  if (!r.ok) throw new ApiError(r.status, (data && typeof data.detail === "string" && data.detail) || "Something went wrong. Try again.");
  if (!data) throw new ApiError(502, "The server gave an unexpected answer.");
  return data;
}

function toast(text) {
  $("toast").textContent = text;
  clearTimeout(toast.t);
  toast.t = setTimeout(() => { $("toast").textContent = ""; }, 5000);
}

function failed(e) {
  if (e.status === 401 && me) { me = null; route(); toast("Please sign in again."); return; }
  if (!(e instanceof ApiError)) console.error(e);
  toast(e.message);
}

/* a button that cannot be pressed twice while it works */
function action(label, fn, cls = "") {
  const b = h("button", { type: "button", class: "btn " + cls }, label);
  b.addEventListener("click", async () => {
    b.disabled = true;
    try { await fn(); } catch (e) { failed(e); } finally { b.disabled = false; }
  });
  return b;
}

function form(fields, button, submit) {
  const msg = h("p", { class: "error", role: "alert" });
  const send = h("button", { class: "btn primary" }, button);
  const f = h("form", {}, fields, msg, send);
  f.addEventListener("submit", async (e) => {
    e.preventDefault();
    msg.textContent = "";
    send.disabled = true;
    try { await submit(Object.fromEntries(new FormData(f)), f); }
    catch (err) { if (err.status === 401 && me) failed(err); else msg.textContent = err.message; }
    finally { send.disabled = false; }
  });
  return f;
}

const field = (label, props, hint) => h("label", {}, h("span", {}, label), h("input", { required: true, ...props }), hint && h("small", {}, hint));
const select = (label, name, options, value = "") => h("label", {}, h("span", {}, label),
  h("select", { name }, Object.entries(options).map(([v, t]) => h("option", { value: v, selected: v === value }, t))));

const full = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const clock = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
function when(iso) {
  if (!iso) return "never";
  const d = new Date(iso), s = (Date.now() - d) / 1000;
  const near = s < 0 || s > 86400 ? full.format(d) : s < 60 ? "just now" : s < 3600 ? `${Math.floor(s / 60)} min ago` : `${Math.floor(s / 3600)} h ago`;
  return h("time", { datetime: iso, title: full.format(d) }, near);
}
const state = (ok, yes = "Online", no = "Offline") => h("span", { class: "state " + (ok ? "ok" : "bad") }, ok ? yes : no);
/* on a phone the headings are gone, so every cell carries its own */
const named = (heads, rows) => { for (const r of rows) [...r.cells].forEach((c, i) => { if (i && heads[i]) c.dataset.label = heads[i]; }); return rows; };
const table = (heads, rows, empty) => rows.length
  ? h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, heads.map((t) => h("th", { scope: "col" }, t)))), h("tbody", {}, named(heads, rows))))
  : h("p", { class: "empty" }, empty);
const row = (...cells) => h("tr", {}, cells.map((c) => h("td", {}, c)));

/* a secret that is shown once */
function secret(title, help, lines) {
  const d = h("dialog", { "aria-label": title }, h("h2", {}, title), h("p", {}, help), h("pre", {}, lines),
    h("div", { class: "actions" },
      action("Copy", async () => {
        try { await navigator.clipboard.writeText(lines); toast("Copied"); }
        catch { toast("Could not copy. Select the text and copy it yourself."); }
      }, "primary"),
      h("button", { type: "button", class: "btn", onclick: () => d.close() }, "Done")));
  d.addEventListener("close", () => d.remove());
  document.body.append(d);
  d.showModal();
}

/* ---------- signed out ---------- */
/* the liquid card is made once and kept: only what is on its open side changes */
const lens = (cls, x, y, px, py) => h("div", { class: "lens " + cls, "data-x": x, "data-y": y, "data-px": px, "data-py": py, "aria-hidden": "true" }, h("span", {}, h("b")));
let shell = null, liquid = null;

function card(...kids) {
  if (!shell) {
    const NS = "http://www.w3.org/2000/svg", wall = document.createElementNS(NS, "svg");
    wall.setAttribute("class", "lq-wall");
    wall.setAttribute("preserveAspectRatio", "none");
    wall.setAttribute("aria-hidden", "true");
    wall.append(document.createElementNS(NS, "path"));
    shell = h("div", { class: "lq" }, wall,
      lens("lens-far", 0.045, 1, -0.2, 0.2), lens("lens-big", 0.435, 0.755, 0.8, 0.262), lens("lens-low", 0.965, 0.985, 0.97, 1),
      h("div", { class: "lq-words lq-hello" },
        h("div", { class: "brand" }, h("img", { src: "/mark.png", alt: "", width: 36, height: 19 }), h("span", {}, "WiseWatch")),
        h("p", { class: "login-line" }, "Every site you watch, on one page"),
        h("p", { class: "login-sub" }, "Alerts come here. Video never leaves the site.")),
      h("div", { class: "lq-words lq-lost", "aria-hidden": "true" }, h("p", { class: "login-line" }, "A new link gets you back in")),
      h("section", { class: "lq-open lq-in" }, h("div", { class: "login-box" })),
      h("section", { class: "lq-open lq-help" }, h("div", { class: "login-box" }, h("h2", {}, "Forgot your password?"),
        h("p", {}, "Ask your company's owner for a new link. It lets you choose a new password."),
        h("button", { type: "button", class: "btn primary", onclick: () => turn("in", ".lq-link") }, "Back to sign in"))));
    // the cameras look away while a password is typed
    shell.addEventListener("focusin", (e) => liquid && liquid.shut(e.target.type === "password"));
    shell.addEventListener("focusout", () => liquid && liquid.shut(false));
  }
  shell.querySelector(".lq-in .login-box").replaceChildren(...kids);
  return shell;
}

/* show the card, or turn it to its other side; focus: what to focus there */
function turn(side, focus) {
  liquid = liquid || WWLiquid.mount(shell);
  shell.querySelector(".lq-in").inert = side !== "in";
  shell.querySelector(".lq-help").inert = side !== "help";
  liquid.side(side);
  if (focus) shell.querySelector(focus).focus({ preventScroll: true });
}

function showCard(page) {
  document.body.className = "login-page";
  delete document.body.dataset.view;
  $("top").hidden = true;
  $("view").replaceChildren(page);
  turn("in");
}

function loginView() {
  return card(h("h1", {}, "Sign in"), form([
    field("Email", { name: "email", type: "email", autocomplete: "username" }),
    field("Password", { name: "password", type: "password", autocomplete: "current-password", maxlength: 200 }),
    h("label", { class: "check" }, h("input", { type: "checkbox", name: "remember" }), h("span", {}, "Keep me signed in for 30 days")),
  ], "Sign in", async (v) => {
    await api("/login", "POST", { email: v.email, password: v.password, remember: v.remember === "on" });
    await start();
  }), h("button", { type: "button", class: "lq-link", onclick: () => turn("help", ".lq-help .btn") }, "Forgot your password?"));
}

async function inviteView(token) {
  let who;
  try { who = await api("/invite/check", "POST", { token }); }
  catch (e) {
    return card(h("h1", {}, "This link does not work"), h("p", {}, e.message), h("a", { class: "btn", href: "#overview" }, "Go to sign in"));
  }
  return card(h("h1", {}, `Welcome, ${who.name}`), h("p", {}, `Choose a password for ${who.email} at ${who.company}.`), form([
    h("input", { type: "email", name: "email", value: who.email, autocomplete: "username", hidden: true, readonly: true }),
    field("New password", { name: "password", type: "password", autocomplete: "new-password", minlength: 10, maxlength: 200 }, "At least 10 characters"),
  ], "Save and sign in", async (v) => {
    await api("/invite/accept", "POST", { token, password: v.password });
    history.replaceState(null, "", "#overview");       // the link is used up: do not keep it in the address bar
    await start();
  }));
}

/* ---------- overview ---------- */
function chart(hours) {
  const top = Math.max(1, ...hours.map((x) => x.sightings));
  const label = (x) => `${clock.format(new Date(x.hour))}: ${x.sightings.toLocaleString()} sightings`;
  const tip = h("p", { class: "tip muted", "aria-hidden": "true" }, "Point at a bar to see its number");
  const bars = hours.map((x) => {
    const bar = h("i");
    bar.style.height = `${(x.sightings / top) * 100}%`;
    return h("div", { class: "slot", onpointerenter: () => { tip.textContent = label(x); } }, bar);
  });
  return h("section", { class: "card" }, h("h2", {}, "Sightings in the last 24 hours"),
    h("div", { class: "plot" }, h("span", { class: "max" }, top.toLocaleString()), h("div", { class: "bars", role: "img", "aria-label": "Bar chart of sightings per hour. The table below has the same numbers." }, bars)),
    h("div", { class: "axis" }, [0, 8, 16, 23].filter((i) => hours[i]).map((i) => h("span", {}, clock.format(new Date(hours[i].hour))))),
    tip,
    h("details", {}, h("summary", {}, "Show as a table"),
      table(["Hour from", "Sightings"], hours.map((x) => row(full.format(new Date(x.hour)), x.sightings.toLocaleString())), "")));
}

/* one sentence that says if anything needs you, then the numbers behind it */
const hero = (first, second, ...kids) => h("section", { class: "hero" }, h("h1", {}, h("span", {}, first), " ", h("span", {}, second)), kids);
const count = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

async function overview() {
  const o = await api("/overview");
  if (!o.sites.length) {
    return [hero("Welcome.", "Connect your first site.",
      h("p", {}, "A site is one place with a WiseWatch computer, such as a shop or a campus gate. "
        + (me.role === "owner" ? "Add it here, and you get a key to paste into that computer." : "Ask an owner of your company to add one.")),
      me.role === "owner" && h("a", { class: "btn", href: "#sites" }, "Add a site"))];
  }
  const figure = (n, label, href) => h("a", { href }, h("strong", {}, n), label);
  const up = o.sites.filter((s) => s.online), down = o.sites.length - up.length;
  const working = up.reduce((n, s) => n + s.cameras_online, 0), cameras = o.sites.reduce((n, s) => n + s.cameras, 0);
  const offline = `${count(down, "site is", "sites are")} offline.`;
  const [first, second] = o.open_alerts ? [count(o.open_alerts, "alert", "alerts"), down ? `not seen yet. ${offline}` : "nobody has seen yet."]
    : down ? [offline, "No alerts are waiting."] : ["All quiet.", "Every site is reporting."];
  return [hero(first, second,
    o.open_alerts > 0 && h("a", { class: "btn", href: "#alerts" }, "See the alerts"),
    h("div", { class: "figures" }, figure(o.alerts_last_day.toLocaleString(), "alerts in 24 hours", "#alerts"),
      figure(`${up.length} of ${o.sites.length}`, "sites online", "#sites"), figure(`${working} of ${cameras}`, "cameras working", "#sites"))),
    h("section", { class: "card" }, h("h2", {}, "Sites"), table(["Site", "Status", "Cameras working", "Unseen alerts", "Last report"],
      o.sites.map((s) => row(h("b", {}, s.name), state(s.online), `${s.online ? s.cameras_online : 0} of ${s.cameras}`, s.open_alerts.toLocaleString(), when(s.last_seen_at))), "")),
    chart(o.hours)];
}

/* ---------- alerts ---------- */
const filters = { site: "", kind: "", open_only: "true" };

async function alertsView() {
  const { sites } = await api("/sites");
  const heads = ["Type", "What and where", "When", "Status"], list = h("div", { class: "list" });
  const mayAck = me.role !== "viewer";
  const query = (before) => new URLSearchParams(Object.entries({ ...filters, before: before || "" }).filter(([, v]) => v));

  function line(a) {
    const seen = h("td");
    const show = () => seen.replaceChildren(a.acknowledged_at
      ? h("span", { class: "muted" }, `Seen by ${a.acknowledged_by}, `, when(a.acknowledged_at))
      : mayAck ? action("Mark as seen", async () => { Object.assign(a, await api(`/alerts/${a.id}/ack`, "POST")); show(); })
        : h("span", { class: "muted" }, "Not seen yet"));
    show();
    const r = row(h("span", { class: "kind " + a.kind }, KINDS[a.kind] || a.kind),
      [h("b", {}, a.title), h("br"), h("span", { class: "muted" }, [a.site, a.camera_name, a.zone].filter(Boolean).join(" · "))], when(a.happened_at));
    r.append(seen);
    return r;
  }
  async function load() {
    const mine = load.n = (load.n || 0) + 1;       // a slow old answer must not replace a newer one
    const page = await api("/alerts?" + query());
    if (mine !== load.n) return;
    const t = table(heads, page.alerts.map(line),
      filters.open_only ? "Nothing waiting. Every alert has been seen." : "No alerts match.");
    list.replaceChildren(t);
    let last = page.alerts.at(-1), more = page.more;
    if (more) {
      const b = action("Show older alerts", async () => {
        const next = await api("/alerts?" + query(last.id));
        if (mine !== load.n) return;
        t.querySelector("tbody").append(...named(heads, next.alerts.map(line)));
        last = next.alerts.at(-1) || last;
        if (!next.more) b.remove();
      });
      list.append(b);
    }
  }
  const pick = (label, name, options) => {
    const s = select(label, name, options, filters[name]);
    s.querySelector("select").addEventListener("change", (e) => { filters[name] = e.target.value; load().catch(failed); });
    return s;
  };
  if (filters.site && !sites.some((s) => s.id === filters.site)) filters.site = "";
  await load();
  return [h("div", { class: "head" }, h("h1", {}, "Alerts"), action("Refresh", load)),
    h("div", { class: "filters" }, pick("Show", "open_only", { true: "Not seen yet", "": "All" }),
      pick("Site", "site", { "": "All sites", ...Object.fromEntries(sites.map((s) => [s.id, s.name])) }), pick("Type", "kind", { "": "All types", ...KINDS })),
    list];
}

/* ---------- sites ---------- */
function showKey(s) {
  secret(`Key for ${s.name}`, "Paste these two lines into the .env file of the WiseWatch computer at this site, then restart it. The key is shown only once.",
    `WISEWATCH_CLOUD_URL=${s.url || location.origin}\nWISEWATCH_CLOUD_KEY=${s.key}`);
}

async function sitesView() {
  const { sites } = await api("/sites"), boss = me.role === "owner";
  return [h("h1", {}, "Sites"),
    boss && h("section", { class: "card" }, h("h2", {}, "Add a site"), form([field("Name", { name: "name", maxlength: 80, placeholder: "MG Road shop" })], "Add site",
      async (v) => { const s = await api("/sites", "POST", v); await draw(); showKey(s); })),
    sites.length ? sites.map((s) => h("section", { class: "card" },
      h("div", { class: "head" }, h("h2", {}, s.name), state(s.online)),
      h("p", { class: "muted" }, "Last report: ", when(s.last_seen_at)),
      s.cameras.length ? h("ul", { class: "cams" }, s.cameras.map((c) => h("li", {}, c.name, " ", state(c.online, "Working", "Not working")))) : null,
      boss && h("div", { class: "actions" },
        action("New key", async () => {
          if (confirm(`Make a new key for ${s.name}? The old key stops working at once.`)) showKey(await api(`/sites/${s.id}/key`, "POST"));
        }),
        action("Delete", async () => {
          if (confirm(`Delete ${s.name} and all of its alerts? This cannot be undone.`)) { await api(`/sites/${s.id}`, "DELETE"); await draw(); }
        }, "danger")))) : h("p", { class: "empty" }, "No sites yet.")];
}

/* ---------- team ---------- */
const showLink = (who, token) => secret(`Link for ${who}`, "Send this link to them. They choose their own password. It works once, for 7 days.", `${location.origin}/#invite=${token}`);

async function teamView() {
  const { team } = await api("/team");
  return [h("h1", {}, "Team"),
    h("section", { class: "card" }, h("h2", {}, "Add a person"), form([field("Name", { name: "name", maxlength: 80 }), field("Email", { name: "email", type: "email" }), select("Role", "role", ROLES, "viewer")],
      "Make an invite link", async (v) => { const r = await api("/team", "POST", v); await draw(); showLink(v.name, r.token); })),
    h("section", { class: "card" }, table(["Person", "Role", "Last sign-in", ""], team.map((p) => {
      const role = h("select", { "aria-label": `Role of ${p.name}` }, Object.keys(ROLES).map((r) => h("option", { value: r, selected: r === p.role }, r[0].toUpperCase() + r.slice(1))));
      role.addEventListener("change", async () => {
        try { await api(`/team/${p.id}`, "PATCH", { role: role.value }); toast("Saved"); if (p.id === me.id) await start(); else p.role = role.value; }
        catch (e) { role.value = p.role; failed(e); }
      });
      return row([h("b", {}, p.name), h("br"), h("span", { class: "muted" }, p.email)], role, p.invited ? "Invited" : when(p.last_login_at),
        h("div", { class: "actions" }, action("New link", async () => showLink(p.name, (await api(`/team/${p.id}/link`, "POST")).token)),
          action("Remove", async () => {
            if (!confirm(`Remove ${p.name}? They are signed out at once.`)) return;
            await api(`/team/${p.id}`, "DELETE");
            await (p.id === me.id ? start() : draw());
          }, "danger")));
    }), "")),
  ];
}

async function activityView() {
  const { activity } = await api("/activity");
  return [h("h1", {}, "Activity"), h("section", { class: "card" }, table(["When", "Who", "What"], activity.map((a) => row(when(a.at), a.who, a.what)), "Nothing yet."))];
}

function accountView() {
  return [h("h1", {}, "Account"),
    h("section", { class: "card" }, h("p", {}, h("b", {}, me.name), h("br"), me.email, h("br"), `${me.role[0].toUpperCase() + me.role.slice(1)} at ${me.company}`),
      action("Sign out", async () => { await api("/logout", "POST"); me = null; route(); })),
    h("section", { class: "card" }, h("h2", {}, "Change password"), form([
      h("input", { type: "email", value: me.email, autocomplete: "username", hidden: true, readonly: true }),
      field("Current password", { name: "current", type: "password", autocomplete: "current-password", maxlength: 200 }),
      field("New password", { name: "password", type: "password", autocomplete: "new-password", minlength: 10, maxlength: 200 }, "At least 10 characters. Your other devices are signed out."),
    ], "Change password", async (v, f) => { await api("/password", "POST", v); f.reset(); toast("Password changed"); }))];
}

/* ---------- moving around ---------- */
const VIEWS = {
  overview: ["Overview", overview], alerts: ["Alerts", alertsView], sites: ["Sites", sitesView],
  team: ["Team", teamView, true], activity: ["Activity", activityView, true], account: ["Account", accountView],
};
const allowed = () => Object.entries(VIEWS).filter(([, v]) => !v[2] || me.role === "owner");

function show(name, nodes, quiet) {
  const moved = document.body.dataset.view !== name;
  document.body.classList.remove("login-page");
  document.body.dataset.view = name;                   // the overview has the dark stage behind it
  $("view").classList.toggle("enter", !quiet);         // no entrance when the page only refreshes itself
  $("view").replaceChildren(...nodes);
  if (moved) scrollTo(0, 0);
}

function menu(open) {
  $("top").classList.toggle("open", open);
  $("menu").setAttribute("aria-expanded", open);
}

async function draw(quiet = false) {
  const name = allowed().some(([k]) => k === location.hash.slice(1)) ? location.hash.slice(1) : "overview";
  const mine = ++drawing;
  $("top").hidden = false;
  if (!quiet) menu(false);
  $("nav").replaceChildren(...allowed().map(([k, v]) => h("a", { href: "#" + k, "aria-current": k === name && "page" }, v[0])));
  try {
    const nodes = [await VIEWS[name][1]()].flat(2).filter(Boolean);
    if (mine !== drawing) return;                      // the person already went somewhere else
    document.title = `${VIEWS[name][0]} · WiseWatch Cloud`;
    show(name, nodes, quiet);
  } catch (e) {
    if (mine !== drawing) return;
    if (!quiet || e.status === 401) failed(e);
    if (!quiet && me) show("", [h("p", { class: "empty" }, e.message), action("Try again", () => draw())]);
  }
}

async function route() {
  clearInterval(timer);
  document.querySelectorAll("dialog").forEach((d) => d.close());
  const invite = location.hash.match(/^#invite=(.+)$/);
  if (invite || !me) {
    const mine = ++drawing;
    document.title = "WiseWatch Cloud";
    const page = invite ? await inviteView(invite[1]) : loginView();
    if (mine === drawing) showCard(page);
    return;
  }
  await draw();
  // the overview keeps itself fresh while someone is looking at it (and not while they read the table)
  timer = setInterval(() => {
    const on = !["alerts", "sites", "team", "activity", "account"].includes(location.hash.slice(1));
    if (me && on && !document.hidden && !document.querySelector("details[open]")) draw(true);
  }, 30000);
}

async function start() {
  try { me = await api("/me"); }
  catch (e) {
    me = null;
    if (e.status !== 401) {
      showCard(card(h("h1", {}, "Not reachable"), h("p", {}, e.message), action("Try again", start)));
      return;
    }
  }
  await route();
}

addEventListener("hashchange", route);
addEventListener("scroll", () => document.body.classList.toggle("scrolled", scrollY > $("heroBg").offsetHeight - 70), { passive: true });
$("menu").addEventListener("click", () => menu(!$("top").classList.contains("open")));
document.addEventListener("click", (e) => { if (!$("top").contains(e.target)) menu(false); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && $("top").classList.contains("open")) { menu(false); $("menu").focus(); } });
// the dark stage is always as tall as the words on it, however long they get
new ResizeObserver(() => {
  const words = $("view").querySelector(".hero");
  $("heroBg").style.height = words ? `${Math.ceil(words.getBoundingClientRect().bottom + scrollY)}px` : "";
}).observe($("view"));
WWFlow.mount($("heroBg"));
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => document.dispatchEvent(new Event("ww-theme")));
start();
