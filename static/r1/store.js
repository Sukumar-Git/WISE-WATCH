// Local storage for WiseWatch, all inside this browser (IndexedDB). Nothing is uploaded.
//   indexes : detection index per video, keyed by a fingerprint of the file + model settings
//   videos  : optional copy of each video (so the timeline comes back after a reload)
//   state   : zones, start times and the list of open recordings

const DB_NAME = "wisewatch";
const DB_VERSION = 1;
let dbPromise = null;

export function openDB(idb = globalThis.indexedDB) {
  if (dbPromise) return dbPromise;
  dbPromise = new Promise((resolve, reject) => {
    const req = idb.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains("indexes")) db.createObjectStore("indexes", { keyPath: "key" });
      if (!db.objectStoreNames.contains("videos")) db.createObjectStore("videos", { keyPath: "key" });
      if (!db.objectStoreNames.contains("state")) db.createObjectStore("state", { keyPath: "id" });
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
  return dbPromise;
}

export function _resetForTests() { dbPromise = null; }

function tx(store, mode, fn) {
  return openDB().then(db => new Promise((resolve, reject) => {
    const t = db.transaction(store, mode);
    const s = t.objectStore(store);
    let out;
    Promise.resolve(fn(s)).then(r => { out = r; });
    t.oncomplete = () => resolve(out instanceof IDBRequest ? out.result : out);
    t.onerror = () => reject(t.error);
    t.onabort = () => reject(t.error);
  }));
}

const req2p = r => new Promise((res, rej) => { r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });

export const getIndex = key => openDB().then(db => req2p(db.transaction("indexes").objectStore("indexes").get(key)));
export const putIndex = index => tx("indexes", "readwrite", s => { s.put(index); });
export const countIndexes = () => openDB().then(db => req2p(db.transaction("indexes").objectStore("indexes").count()));
export const getVideo = key => openDB().then(db => req2p(db.transaction("videos").objectStore("videos").get(key)));
export const putVideo = rec => tx("videos", "readwrite", s => { s.put(rec); });
export const getState = () => openDB().then(db => req2p(db.transaction("state").objectStore("state").get("main")));
export const putState = state => tx("state", "readwrite", s => { s.put({ id: "main", ...state }); });

// Fingerprint: name, size, date and the bytes at the start and the end of the file.
export async function fingerprint(file, settings) {
  const MB = 1 << 20;
  const head = await file.slice(0, MB).arrayBuffer();
  const tail = await file.slice(Math.max(0, file.size - MB)).arrayBuffer();
  const meta = new TextEncoder().encode(`${file.name}|${file.size}|${file.lastModified || 0}|${settings}`);
  const all = new Uint8Array(meta.length + head.byteLength + tail.byteLength);
  all.set(meta, 0); all.set(new Uint8Array(head), meta.length); all.set(new Uint8Array(tail), meta.length + head.byteLength);
  const hash = await crypto.subtle.digest("SHA-256", all);
  return [...new Uint8Array(hash)].slice(0, 16).map(b => b.toString(16).padStart(2, "0")).join("");
}
