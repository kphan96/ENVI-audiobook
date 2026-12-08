/** Browser IndexedDB backup for EN-VI Audiobook library. */
(() => {
  const DB_NAME = "envi-audiobook";
  const DB_VERSION = 1;
  const STORE = "books";

  function openDb() {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE)) {
          const store = db.createObjectStore(STORE, { keyPath: "id" });
          store.createIndex("updatedAt", "updatedAt", { unique: false });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error("IndexedDB open failed"));
    });
  }

  function txDone(tx) {
    return new Promise((resolve, reject) => {
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error || new Error("IndexedDB transaction failed"));
      tx.onabort = () => reject(tx.error || new Error("IndexedDB transaction aborted"));
    });
  }

  async function withStore(mode, fn) {
    const db = await openDb();
    try {
      const tx = db.transaction(STORE, mode);
      const store = tx.objectStore(STORE);
      const result = await fn(store);
      await txDone(tx);
      return result;
    } finally {
      db.close();
    }
  }

  function reqToPromise(req) {
    return new Promise((resolve, reject) => {
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error("IndexedDB request failed"));
    });
  }

  async function saveLocalBook(record) {
    if (!record?.id) throw new Error("Local book id required");
    const row = {
      ...record,
      updatedAt: record.updatedAt || new Date().toISOString(),
    };
    await withStore("readwrite", (store) => reqToPromise(store.put(row)));
    return row;
  }

  async function listLocalBooks() {
    const rows = await withStore("readonly", (store) => reqToPromise(store.getAll()));
    return (rows || [])
      .map((r) => ({
        id: r.id,
        title: r.title,
        source_name: r.sourceName || r.source_name,
        language: r.language,
        voice: r.voice,
        speed: r.speed,
        chunk_count: r.chunkCount ?? r.chunks?.length ?? 0,
        page_count: r.pageCount || 1,
        status: "ready",
        error: null,
        updated_at: r.updatedAt,
        progress: r.progress || {
          chunk_index: 0,
          offset_seconds: 0,
          voice: r.voice,
          speed: r.speed,
        },
        localOnly: true,
      }))
      .sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
  }

  async function getLocalBook(id) {
    return withStore("readonly", (store) => reqToPromise(store.get(id)));
  }

  async function deleteLocalBook(id) {
    await withStore("readwrite", (store) => reqToPromise(store.delete(id)));
  }

  async function clearLocalBooks() {
    await withStore("readwrite", (store) => reqToPromise(store.clear()));
  }

  async function updateLocalProgress(id, progress) {
    const existing = await getLocalBook(id);
    if (!existing) return null;
    existing.progress = {
      ...(existing.progress || {}),
      ...progress,
    };
    existing.updatedAt = new Date().toISOString();
    if (progress?.voice) existing.voice = progress.voice;
    if (progress?.speed != null) existing.speed = progress.speed;
    await saveLocalBook(existing);
    return existing;
  }

  window.EnviLocalStore = {
    saveLocalBook,
    listLocalBooks,
    getLocalBook,
    deleteLocalBook,
    clearLocalBooks,
    updateLocalProgress,
  };
})();
