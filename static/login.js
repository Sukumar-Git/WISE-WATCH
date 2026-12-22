(() => {
  "use strict";
  const t = window.I18N.t;
  const $ = (s) => document.querySelector(s);
  const form = $("#loginForm"), msg = $("#loginMsg"), btn = $("#signIn");
  const qs = new URLSearchParams(location.search);
  const next = qs.get("next") || "/";
  $("#next").value = next;

  function say(text, kind) {
    msg.textContent = text;
    msg.className = "login-msg" + (kind ? " " + kind : "");
    msg.hidden = !text;
  }
  if (qs.get("error") === "wait") say(t("Too many tries. Wait a minute, then try again."));
  else if (qs.get("error")) say(t("That username or password is not right."));
  else if (qs.get("out")) say(t("You are signed out."), "ok");

  // the liquid wall: over the left for signing in, over the right for help
  const card = $("#lq"), lq = window.WWLiquid.mount(card), panes = { in: $("#paneIn"), help: $("#paneHelp") };
  function turn(to, focus) {
    for (const k in panes) panes[k].inert = k !== to;
    lq.side(to);
    if (focus) focus.focus({ preventScroll: true });
  }
  turn("in", $("#username"));
  $("#toHelp").addEventListener("click", () => turn("help", $("#toLogin")));
  $("#toLogin").addEventListener("click", () => turn("in", $("#username")));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && card.dataset.side === "help") turn("in", $("#toHelp")); });
  for (const box of [$("#username"), $("#password")]) {
    const wave = () => { const a = card.getBoundingClientRect(), b = box.getBoundingClientRect(); lq.splash(card.classList.contains("narrow") ? 0.4 : (b.top + b.height / 2 - a.top) / a.height, 0.32); };
    box.addEventListener("focus", () => { lq.look(box); wave(); });
    box.addEventListener("input", wave);
  }

  // walks in the background, and the kind of thing you can ask, typed out
  const flow = window.WWFlow.mount($("#heroBg")), typed = $("#typed"), asks = window.I18N.examples("search");
  const calm = document.documentElement.dataset.motion === "reduce" || matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (calm) typed.textContent = asks[0];
  else (async () => {
    const nap = (ms) => new Promise((r) => setTimeout(r, ms));
    for (let i = 0; ; i = (i + 1) % asks.length) {
      const letters = [...asks[i]];
      for (let k = 1; k <= letters.length; k++) { typed.textContent = letters.slice(0, k).join(""); await nap(42 + Math.random() * 45); }
      await nap(1900);
      for (let k = letters.length; k >= 0; k -= 2) { typed.textContent = letters.slice(0, k).join(""); await nap(16); }
      await nap(350);
    }
  })();

  // show or hide the password
  const reveal = $("#reveal"), pw = $("#password");
  reveal.addEventListener("click", () => {
    const show = pw.type === "password";
    pw.type = show ? "text" : "password";
    lq.shut(!show);
    reveal.setAttribute("aria-pressed", String(show));
    reveal.setAttribute("aria-label", t(show ? "Hide the password" : "Show the password"));
    pw.focus();
  });
  // the lenses do not look while a password is typed
  pw.addEventListener("focus", () => lq.shut(pw.type === "password"));
  pw.addEventListener("blur", () => lq.shut(false));
  // a gentle warning when Caps Lock is on
  const caps = $("#caps");
  pw.addEventListener("keyup", (e) => { if (e.getModifierState) caps.hidden = !e.getModifierState("CapsLock"); });
  pw.addEventListener("blur", () => { caps.hidden = true; });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const username = $("#username").value.trim(), password = pw.value;
    form.querySelectorAll(".field").forEach((f) => f.classList.remove("bad"));
    if (!username || !password) {
      say(t(!username ? "Type your username." : "Type your password."));
      (!username ? $("#username") : pw).closest(".field").classList.add("bad");
      (!username ? $("#username") : pw).focus();
      return;
    }
    btn.disabled = true; btn.classList.add("busy"); say("");
    try {
      const res = await fetch("/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password, remember: $("#remember").checked, next }),
        credentials: "same-origin",
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.ok) {
        btn.classList.remove("busy"); btn.classList.add("done");
        $(".btn-label", btn).textContent = t("Opening your cameras");
        lq.shut(false); lq.side("flood"); flow.rush(); document.body.classList.add("going");
        setTimeout(() => { location.href = data.next || "/"; }, calm ? 200 : 760);
        return;
      }
      say(window.I18N.server(data.detail) || t("That did not work. Try again."));
      form.classList.remove("shake"); void form.offsetWidth; form.classList.add("shake"); lq.splash(0.3, 2.4); lq.splash(0.7, -2);
      pw.select();
    } catch (err) {
      say(t("WiseWatch is not answering. Is the start window still open?"));
    }
    btn.disabled = false; btn.classList.remove("busy");
  });
})();
