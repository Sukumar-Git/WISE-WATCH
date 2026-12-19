// R3 evidence: SHA-256 of exported clips (SubtleCrypto) and the incident report PDF (jsPDF).
// Everything happens in this browser. Nothing here makes a network request except loading the jsPDF
// script that WiseWatch itself serves from /static/vendor/jspdf/.

const hex = buf => [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");

/** SHA-256 of a Blob/File/Uint8Array/ArrayBuffer, as 64 hex characters. */
export async function sha256(data) {
  const bytes = data instanceof ArrayBuffer ? data : data instanceof Uint8Array ? data : await data.arrayBuffer();
  return hex(await crypto.subtle.digest("SHA-256", bytes));
}

export const shortHash = h => (h ? `${h.slice(0, 12)}…${h.slice(-8)}` : "-");

let jspdfPromise = null;
export function loadJsPDF() {
  if (globalThis.jspdf?.jsPDF) return Promise.resolve(globalThis.jspdf.jsPDF);
  if (!jspdfPromise) {
    jspdfPromise = new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = "/static/vendor/jspdf/jspdf.umd.min.js";
      s.onload = () => (globalThis.jspdf?.jsPDF ? resolve(globalThis.jspdf.jsPDF) : reject(new Error("jsPDF did not load")));
      s.onerror = () => { jspdfPromise = null; reject(new Error("Could not load jsPDF")); };
      document.head.append(s);
    });
  }
  return jspdfPromise;
}

const two = n => String(n).padStart(2, "0");
export const stamp = ms => { const d = new Date(ms); return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}.${String(d.getMilliseconds()).padStart(3, "0")}`; };
export const fileStamp = ms => stamp(ms).replace(/[-: ]/g, "").replace(".", "_");

/**
 * Evidence manifest: plain JSON that lists every incident with the hashes of its clip and frames.
 * Downloaded next to the PDF so anyone can re-check a clip later.
 */
export function buildManifest({ source, zone, rules, incidents, generatedMs = Date.now() }) {
  return {
    tool: "WiseWatch R3", generatedAt: new Date(generatedMs).toISOString(), hashAlgorithm: "SHA-256",
    source, zone, rules,
    incidents: incidents.map(i => ({
      id: i.id, time: new Date(i.wallMs).toISOString(), rule: i.ruleName, object: `${i.clsName} #${i.track}`,
      confidence: Number(i.conf.toFixed(3)),
      clip: i.clip ? { file: i.clip.name, bytes: i.clip.blob.size, mime: i.clip.blob.type, sha256: i.clip.sha256, seconds: i.clip.seconds } : null,
      frames: i.frames.map(f => ({ label: f.label, time: new Date(f.wallMs).toISOString(), sha256: f.sha256 })),
    })),
  };
}

/**
 * Builds the incident report. incidents: [{ id, wallMs, clsName, track, conf, ruleName, trigger, stayed, frames:[{label, wallMs, bytes(Uint8Array jpeg), w, h}], clip }]
 * Returns { blob, name }.
 */
export async function buildReport({ incidents, source, zoneText, generatedMs = Date.now() }) {
  const jsPDF = await loadJsPDF();
  const doc = new jsPDF({ unit: "mm", format: "a4", compress: true });
  const W = 210, M = 14, CW = W - 2 * M;
  const ink = [17, 24, 39], muted = [95, 104, 120], accent = [21, 86, 232], red = [185, 28, 28];
  let y = M;

  const text = (s, x, yy, { size = 10, bold = false, color = ink, maxW, mono = false } = {}) => {
    doc.setFont(mono ? "courier" : "helvetica", bold ? "bold" : "normal"); doc.setFontSize(size); doc.setTextColor(...color);
    if (maxW) { const lines = doc.splitTextToSize(String(s), maxW); doc.text(lines, x, yy); return lines.length * size * 0.4; }
    doc.text(String(s), x, yy); return size * 0.4;
  };
  const footer = () => {
    const n = doc.getNumberOfPages();
    for (let p = 1; p <= n; p++) {
      doc.setPage(p); doc.setDrawColor(220, 224, 230); doc.line(M, 285, W - M, 285);
      text("WiseWatch incident report. Made in your browser; no video left this computer.", M, 290, { size: 8, color: muted });
      doc.setFontSize(8); doc.setTextColor(...muted); doc.text(`Page ${p} of ${n}`, W - M, 290, { align: "right" });
    }
  };

  // ---- cover
  doc.setFillColor(...accent); doc.rect(0, 0, W, 30, "F");
  text("WiseWatch", M, 14, { size: 20, bold: true, color: [255, 255, 255] });
  text("Incident report: zone alerts", M, 23, { size: 12, color: [255, 255, 255] });
  y = 42;
  const meta = [
    ["Generated", stamp(generatedMs)],
    ["Source", source],
    ["Zone", zoneText],
    ["Incidents", String(incidents.length)],
    ["First / last alert", incidents.length ? `${stamp(incidents[0].wallMs)}  /  ${stamp(incidents[incidents.length - 1].wallMs)}` : "-"],
  ];
  for (const [k, v] of meta) { text(k, M, y, { size: 10, bold: true, color: muted }); const h = text(v, M + 42, y, { size: 10, maxW: CW - 42 }); y += Math.max(6, h + 2); }
  y += 2;
  text("Each incident below lists the time of the alert, the rule that fired, still frames from the live stream with their own timestamps, and the SHA-256 hash of the exported video clip. To check a clip, hash it again (WiseWatch > Alerts > Check a clip) and compare: if even one byte changed, the hash is different.", M, y, { size: 9, color: muted, maxW: CW });
  y += 18;

  // summary table
  if (incidents.length) {
    text("Summary", M, y, { size: 12, bold: true }); y += 6;
    const cols = [M, M + 10, M + 52, M + 98, M + 140];
    ["#", "Time", "Object", "Rule", "Clip SHA-256"].forEach((h, i) => text(h, cols[i], y, { size: 8.5, bold: true, color: muted }));
    y += 2; doc.setDrawColor(220, 224, 230); doc.line(M, y, W - M, y); y += 4.5;
    for (const [n, i] of incidents.entries()) {
      if (y > 275) { doc.addPage(); y = M + 4; }
      text(String(n + 1), cols[0], y, { size: 8.5 });
      text(stamp(i.wallMs).slice(0, 19), cols[1], y, { size: 8.5 });
      text(`${i.clsName} #${i.track}`, cols[2], y, { size: 8.5 });
      text(i.ruleName, cols[3], y, { size: 8.5, maxW: 40 });
      text(i.clip ? i.clip.sha256.slice(0, 16) + "…" : "no clip", cols[4], y, { size: 8, mono: true, color: i.clip ? ink : muted });
      y += 5.5;
    }
  } else {
    text("No alerts were raised in this session.", M, y, { size: 11, color: muted });
  }

  // ---- one section per incident
  for (const [n, inc] of incidents.entries()) {
    doc.addPage(); y = M;
    doc.setFillColor(...red); doc.rect(M, y - 2, 3, 9, "F");
    text(`Incident ${n + 1}: ${inc.clsName} #${inc.track} ${inc.trigger === "dwell" ? "stayed in the zone" : "entered the zone"}`, M + 6, y + 5, { size: 14, bold: true });
    y += 14;
    const rows = [
      ["Alert time", stamp(inc.wallMs)],
      ["Rule", `${inc.ruleName} (${inc.trigger === "dwell" ? `stayed ${Math.round(inc.stayed)} s or more` : "on entry"})`],
      ["Confidence", `${Math.round(inc.conf * 100)}%`],
      ["Clip", inc.clip ? `${inc.clip.name}  (${(inc.clip.blob.size / 1e6).toFixed(2)} MB, ${inc.clip.seconds.toFixed(1)} s)` : "No clip was recorded"],
    ];
    for (const [k, v] of rows) { text(k, M, y, { size: 9.5, bold: true, color: muted }); const h = text(v, M + 30, y, { size: 9.5, maxW: CW - 30 }); y += Math.max(5.5, h + 1.5); }
    text("SHA-256", M, y, { size: 9.5, bold: true, color: muted });
    text(inc.clip ? inc.clip.sha256 : "-", M + 30, y, { size: 8, mono: true, maxW: CW - 30 });
    y += 10;

    // frames: 2 per row
    const fw = (CW - 6) / 2;
    let col = 0, rowTop = y, rowH = 0;
    for (const f of inc.frames) {
      const fh = fw * (f.h / f.w);
      if (col === 0) { rowTop = y; rowH = fh + 12; if (rowTop + rowH > 282) { doc.addPage(); y = rowTop = M; } }
      const x = M + col * (fw + 6);
      doc.addImage(f.bytes, "JPEG", x, rowTop, fw, fh, undefined, "FAST");
      doc.setDrawColor(200, 205, 214); doc.rect(x, rowTop, fw, fh);
      text(f.label, x, rowTop + fh + 4.5, { size: 9, bold: true });
      text(stamp(f.wallMs), x, rowTop + fh + 8.5, { size: 8.5, color: muted, mono: true });
      if (col === 1) { y = rowTop + rowH + 2; col = 0; } else col = 1;
    }
  }
  footer();
  const blob = doc.output("blob");
  return { blob, name: `wisewatch_incident_report_${fileStamp(generatedMs)}.pdf` };
}
