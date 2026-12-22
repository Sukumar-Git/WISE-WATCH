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

  $("#username").focus();

  // show or hide the password
  const reveal = $("#reveal"), pw = $("#password");
  reveal.addEventListener("click", () => {
    const show = pw.type === "password";
    pw.type = show ? "text" : "password";
    reveal.setAttribute("aria-pressed", String(show));
    reveal.setAttribute("aria-label", t(show ? "Hide the password" : "Show the password"));
    pw.focus();
  });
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
        setTimeout(() => { location.href = data.next || "/"; }, 350);
        return;
      }
      say(window.I18N.server(data.detail) || t("That did not work. Try again."));
      form.classList.remove("shake"); void form.offsetWidth; form.classList.add("shake");
      pw.select();
    } catch (err) {
      say(t("WiseWatch is not answering. Is the start window still open?"));
    }
    btn.disabled = false; btn.classList.remove("busy");
  });
})();
