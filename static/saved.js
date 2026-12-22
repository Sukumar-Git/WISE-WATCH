/* WiseWatch saved moments: keep a sighting with a note. The server keeps it past the clean-up of old footage. */
(() => {
  "use strict";
  const { api, el, toast, openEvent, evTitle, snapUrl, fmtWhen, t } = window.WW;
  const $ = (s) => document.querySelector(s), list = $("#savedList");
  const put = (id, note) => api(`/api/saved/${id}`, { method: "PUT", body: { note } });
  const failed = (e) => toast("Could not save it", e.message, { error: true });
  function noteBox(ev, id) {
    const box = el("textarea", { id, class: "note-box", rows: "2", maxlength: "1000", placeholder: "What happened, and who was told?", "aria-label": "Note" });
    box.value = ev.note || ""; box.disabled = ev.mine === false;
    box.addEventListener("change", () => put(ev.id, box.value).catch(failed));
    return box;
  }
  async function load() {
    try {
      const evs = await api("/api/saved");
      list.replaceChildren(...evs.map((ev) => {
        const li = el("li", { class: "saved" },
          el("button", { class: "saved-pic", type: "button", "aria-label": evTitle(ev), onclick: () => openEvent(ev) }, el("img", { src: snapUrl(ev.snapshot || ""), alt: "", loading: "lazy" })),
          el("div", { class: "saved-text" },
            el("strong", { text: evTitle(ev) }), el("span", { class: "muted", text: [ev.camera_name, ev.zone].filter(Boolean).map((s) => t(s)).join(" · ") + " · " + fmtWhen(ev.ts) }),
            noteBox(ev),
            el("div", { class: "saved-foot" }, el("span", { class: "muted", text: t("Saved by {name}, {when}", { name: ev.who || "?", when: fmtWhen(ev.saved_ts) }) }),
              ev.mine === false ? null : el("button", { class: "btn btn-sm", type: "button", onclick: async () => { try { await api(`/api/saved/${ev.id}`, { method: "DELETE" }); load(); } catch (e) { failed(e); } } }, "Remove from saved"))));
        return li;
      }));
      if (!evs.length) list.append(el("li", { class: "empty", text: "Nothing saved yet. Open any sighting and press “Save this moment”." }));
    } catch (e) { list.replaceChildren(el("li", { class: "empty", text: e.message })); }
  }
  document.addEventListener("ww-saved", load);
  // in the window of a sighting: one button, then a place for the note
  document.addEventListener("ww-open", async ({ detail: ev }) => {
    if (!ev.id) return;
    const spot = el("div", { class: "save-spot" });
    $("#evActions").prepend(spot);
    const kept = (row) => spot.replaceChildren(noteBox(row, "saveNote"));
    const btn = el("button", { class: "btn btn-primary", id: "saveBtn", type: "button", onclick: async () => {
      btn.disabled = true;
      try { await put(ev.id, ""); kept({ ...ev, note: "" }); $("#saveNote").focus(); } catch (e) { btn.disabled = false; failed(e); }
    } }, "Save this moment");
    spot.append(btn);
    try { const row = (await api("/api/saved")).find((r) => r.id === ev.id); if (row && spot.isConnected && spot.contains(btn)) kept(row); } catch (e) { /* the button still works */ }
  });
  if (document.body.dataset.view === "saved") load();
})();
