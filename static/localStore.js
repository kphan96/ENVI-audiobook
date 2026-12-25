/** Browser IndexedDB backup for EN-VI Audiobook library and generated audio. */
(() => {
  const DB_NAME = "envi-audiobook";
  const DB_VERSION = 2;
  const STORE = "books";
  const AUDIO_STORE = "audio";
  const AUDIO_CACHE_VERSION = "v5";

  function openDb() {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE)) {
          const store = db.createObjectStore(STORE, { keyPath: "id" });
          store.createIndex("updatedAt", "updatedAt", { unique: false });
        }
        if (!db.objectStoreNames.contains(AUDIO_STORE)) {
          const audio = db.createObjectStore(AUDIO_STORE, { keyPath: "id" });
          audio.createIndex("bookId", "bookId", { unique: false });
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

  async function withNamedStore(storeName, mode, fn) {
    const db = await openDb();
    try {
      const tx = db.transaction(storeName, mode);
      const store = tx.objectStore(storeName);
      const result = await fn(store);
      await txDone(tx);
      return result;
    } finally {
      db.close();
    }
  }

  async function withStore(mode, fn) {
    return withNamedStore(STORE, mode, fn);
  }

  function reqToPromise(req) {
    return new Promise((resolve, reject) => {
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error("IndexedDB request failed"));
    });
  }

  function speedKey(speed) {
    const n = Number(speed);
    if (!Number.isFinite(n)) return "1";
    return String(n);
  }

  function chunkAudioId(bookId, voice, speed, chunkIndex) {
    return `${bookId}::${AUDIO_CACHE_VERSION}::${voice}::${speedKey(speed)}::${chunkIndex}`;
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

  async function deleteBookAudio(bookId) {
    if (!bookId) return;
    await withNamedStore(AUDIO_STORE, "readwrite", (store) => {
      return new Promise((resolve, reject) => {
        const idx = store.index("bookId");
        const req = idx.openCursor(IDBKeyRange.only(bookId));
        req.onsuccess = () => {
          const cursor = req.result;
          if (!cursor) {
            resolve();
            return;
          }
          cursor.delete();
          cursor.continue();
        };
        req.onerror = () => reject(req.error || new Error("IndexedDB audio delete failed"));
      });
    });
  }

  async function deleteLocalBook(id) {
    await withStore("readwrite", (store) => reqToPromise(store.delete(id)));
    try {
      await deleteBookAudio(id);
    } catch (_) {
      /* audio store may be empty on older browsers mid-upgrade */
    }
  }

  async function clearLocalBooks() {
    await withStore("readwrite", (store) => reqToPromise(store.clear()));
    try {
      await withNamedStore(AUDIO_STORE, "readwrite", (store) => reqToPromise(store.clear()));
    } catch (_) {
      /* ignore */
    }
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

  async function saveChunkAudio(bookId, voice, speed, chunkIndex, blob) {
    if (!bookId || chunkIndex == null || !blob || !blob.size) {
      throw new Error("Chunk audio save requires a book, index, and audio blob");
    }
    const row = {
      id: chunkAudioId(bookId, voice, speed, chunkIndex),
      bookId,
      voice,
      speed: Number(speed) || 1,
      chunkIndex,
      cacheVersion: AUDIO_CACHE_VERSION,
      blob,
      bytes: blob.size,
      savedAt: new Date().toISOString(),
    };
    await withNamedStore(AUDIO_STORE, "readwrite", (store) => reqToPromise(store.put(row)));
    return row;
  }

  async function getChunkAudio(bookId, voice, speed, chunkIndex) {
    if (!bookId || chunkIndex == null) return null;
    const row = await withNamedStore(AUDIO_STORE, "readonly", (store) =>
      reqToPromise(store.get(chunkAudioId(bookId, voice, speed, chunkIndex)))
    );
    if (!row?.blob || !row.blob.size) return null;
    return row;
  }

  async function hasChunkAudio(bookId, voice, speed, chunkIndex) {
    if (!bookId || chunkIndex == null) return false;
    const id = chunkAudioId(bookId, voice, speed, chunkIndex);
    const found = await withNamedStore(AUDIO_STORE, "readonly", (store) =>
      reqToPromise(store.getKey(id))
    );
    return found != null;
  }

  async function listSavedChunkIndexes(bookId, voice, speed) {
    if (!bookId) return [];
    const rows = await withNamedStore(AUDIO_STORE, "readonly", (store) => {
      const idx = store.index("bookId");
      return reqToPromise(idx.getAll(IDBKeyRange.only(bookId)));
    });
    const wantSpeed = speedKey(speed);
    return (rows || [])
      .filter(
        (row) =>
          row &&
          row.cacheVersion === AUDIO_CACHE_VERSION &&
          row.voice === voice &&
          speedKey(row.speed) === wantSpeed &&
          row.blob &&
          row.blob.size
      )
      .map((row) => row.chunkIndex)
      .sort((a, b) => a - b);
  }

  window.EnviLocalStore = {
    saveLocalBook,
    listLocalBooks,
    getLocalBook,
    deleteLocalBook,
    clearLocalBooks,
    updateLocalProgress,
    saveChunkAudio,
    getChunkAudio,
    hasChunkAudio,
    listSavedChunkIndexes,
    deleteBookAudio,
    chunkAudioId,
  };
})();
