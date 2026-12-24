(() => {
  const $ = (id) => document.getElementById(id);

  const els = {
    viewHome: $("viewHome"),
    viewPlayer: $("viewPlayer"),
    file: $("file"),
    drop: $("drop"),
    language: $("language"),
    speed: $("speed"),
    voice: $("voice"),
    clearLibBtn: $("clearLibBtn"),
    uploadStatus: $("uploadStatus"),
    library: $("library"),
    nowReading: $("nowReading"),
    barFill: $("barFill"),
    pageLabel: $("pageLabel"),
    pagePrevBtn: $("pagePrevBtn"),
    pageNextBtn: $("pageNextBtn"),
    playPageBtn: $("playPageBtn"),
    bookTitle: $("bookTitle"),
    audio: $("audio"),
    backBtn: $("backBtn"),
    continueBtn: $("continueBtn"),
    playerStatus: $("playerStatus"),
    appVersion: $("appVersion"),
  };

  const state = {
    voices: { en: [], vi: [] },
    book: null,
    chunkCount: 0,
    chunkIndex: 0,
    pageCount: 1,
    page: 1,
    pages: [],
    pageChunks: [],
    pageText: "",
    playing: false,
    advancing: false,
    saveTimer: null,
    prefetching: new Set(),
    seekingPage: false,
    prepareForegroundAbort: null,
    prepareBackgroundAbort: null,
    preparedChunkKeys: new Set(),
    ignorePause: false,
    audioReady: false,
    uploading: false,
    openingBook: false,
    pageLoadToken: 0,
    primedNext: null, // { index, url }
    primingNext: false,
    pageAudioReady: false,
    pageSpeech: false,
    pageSpeechPart: 0,
    pageSpeechParts: 0,
    pageSpeechUrls: new Map(),
    pageHoldTimer: null,
    pageHoldDelay: 420,
    pageNavToken: 0,
    localBook: null,
    audioObjectUrls: new Map(),
    activeAudioUrl: null,
    audioSaveWarned: false,
    savedAudioCount: 0,
    localAudioFillToken: 0,
    audioWorkerRunning: false,
    playbackAudioWait: false,
    chunkAudioJobs: new Map(),
    readyAudioUrls: new Map(),
  };

  const PLAYBACK_LOOKAHEAD = 8;
  const UPCOMING_MEMORY = 4;

  const SPEED_OPTIONS = ["0.75", "0.9", "1.0", "1.1", "1.25", "1.5"];
  const MAX_UPLOAD_BYTES = 80 * 1024 * 1024; // keep in sync with app/main.py
  const localStore = window.EnviLocalStore || null;

  function formatBytes(n) {
    if (!Number.isFinite(n) || n <= 0) return "0 B";
    const mb = n / (1024 * 1024);
    if (mb >= 1) return `${mb.toFixed(mb >= 10 ? 0 : 1)} MB`;
    return `${Math.round(n / 1024)} KB`;
  }

  function setStatus(el, msg, isError = false) {
    if (!el) return;
    el.textContent = msg || "";
    el.classList.toggle("error", !!isError);
  }

  async function persistBookToLocal(bookId, fileBlob = null) {
    if (!localStore || !bookId) return;
    try {
      const exported = await api(`/api/books/${bookId}/export`);
      const book = exported.book || {};
      const existing = await localStore.getLocalBook(bookId);
      const record = {
        id: bookId,
        title: book.title,
        sourceName: book.source_name,
        language: book.language,
        voice: book.voice,
        speed: book.speed,
        pageCount: book.page_count || 1,
        chunkCount: book.chunk_count || (exported.chunks || []).length,
        chunks: exported.chunks || [],
        pages: exported.pages || [],
        progress: exported.progress || book.progress || {
          chunk_index: 0,
          offset_seconds: 0,
          voice: book.voice,
          speed: book.speed,
        },
        fileBlob: fileBlob || existing?.fileBlob || null,
        fileName: fileBlob?.name || existing?.fileName || book.source_name,
        fileType: fileBlob?.type || existing?.fileType || "",
        updatedAt: new Date().toISOString(),
      };
      await localStore.saveLocalBook(record);
    } catch (err) {
      console.warn("Local book save failed", err);
    }
  }

  async function ensureBookOnServer(bookId) {
    try {
      return await api(`/api/books/${bookId}`, {}, { restore: false });
    } catch (err) {
      if (!localStore) throw err;
      const local = await localStore.getLocalBook(bookId);
      if (!local?.chunks?.length) throw err;
      setStatus(els.uploadStatus, `Restoring “${local.title}” to server…`);
      const imported = await api("/api/books/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id: local.id,
          title: local.title,
          source_name: local.sourceName || local.fileName || "local-book",
          language: local.language || "en",
          voice: local.voice,
          speed: local.speed ?? 1,
          page_count: local.pageCount || 1,
          chunks: local.chunks,
          pages: local.pages || [],
          progress: local.progress || {
            chunk_index: 0,
            offset_seconds: 0,
            voice: local.voice,
            speed: local.speed ?? 1,
          },
        }),
      });
      return imported.book;
    }
  }

  function abortPrepare(arg = false) {
    const opts =
      typeof arg === "object" && arg != null
        ? arg
        : { clearStatus: !!arg, foregroundOnly: false };
    const { clearStatus = false, foregroundOnly = false } = opts;
    if (state.prepareForegroundAbort) {
      state.prepareForegroundAbort.aborted = true;
      state.prepareForegroundAbort = null;
    }
    if (!foregroundOnly && state.prepareBackgroundAbort) {
      state.prepareBackgroundAbort.aborted = true;
      state.prepareBackgroundAbort = null;
    }
    if (clearStatus) {
      setStatus(els.uploadStatus, "");
    }
  }

  function chunkAudioKey(index) {
    return `${index}:${els.voice.value}:${currentSpeed()}`;
  }

  function savedAudioMapKey(bookId, voice, speed, index) {
    return `${bookId}::${voice}::${speed}::${index}`;
  }

  function revokeSavedAudioUrls() {
    for (const url of state.audioObjectUrls.values()) {
      try {
        URL.revokeObjectURL(url);
      } catch (_) {
        /* ignore */
      }
    }
    state.audioObjectUrls.clear();
    state.readyAudioUrls.clear();
    state.activeAudioUrl = null;
  }

  function objectUrlForBlob(bookId, voice, speed, index, blob) {
    const key = savedAudioMapKey(bookId, voice, speed, index);
    const existing = state.audioObjectUrls.get(key);
    if (existing) return existing;
    const url = URL.createObjectURL(blob);
    state.audioObjectUrls.set(key, url);
    return url;
  }

  async function rememberLocalBook() {
    if (!localStore || !state.book?.id) {
      state.localBook = null;
      return null;
    }
    try {
      state.localBook = await localStore.getLocalBook(state.book.id);
    } catch (err) {
      console.warn("Local book read failed", err);
      state.localBook = null;
    }
    return state.localBook;
  }

  function chunkOpeningOnPage(chunkText, pageText) {
    const page = String(pageText || "").replace(/\s+/g, " ").trim().toLowerCase();
    const chunk = String(chunkText || "").replace(/\s+/g, " ").trim().toLowerCase();
    if (page.length < 12 || chunk.length < 12) return false;
    const opening = chunk.slice(0, Math.min(48, chunk.length));
    return page.includes(opening);
  }

  function localChunksForPage(local, page, pageText) {
    const tagged = (local.chunks || [])
      .filter((c) => Number(c.page || 1) === Number(page))
      .sort((a, b) => a.index - b.index);
    if (tagged.length || !String(pageText || "").trim()) return tagged;
    return (local.chunks || [])
      .filter((c) => chunkOpeningOnPage(c.text, pageText))
      .sort((a, b) => a.index - b.index);
  }

  function localPagePayload(page) {
    const local = state.localBook;
    if (!local) return null;
    const pageRow = (local.pages || []).find((p) => Number(p.page) === Number(page));
    const pageTextHint = pageRow?.text || "";
    const chunks = localChunksForPage(local, page, pageTextHint);
    const pageText =
      pageRow?.text ||
      (chunks.length ? chunks.map((c) => c.text || "").join("\n\n") : "");
    if (!chunks.length && !String(pageText || "").trim()) {
      return {
        book_id: local.id,
        page,
        text: "",
        chunks: [],
        first_chunk: null,
        empty: true,
        page_speech: false,
        speech_parts: [],
      };
    }
    const pageSpeech = !chunks.length && Boolean(String(pageText || "").trim());
    return {
      book_id: local.id,
      page,
      text: pageText,
      chunks: chunks.map((c) => ({
        index: c.index,
        text: c.text,
        preview: String(c.text || "").slice(0, 120),
      })),
      first_chunk: chunks[0]?.index ?? null,
      empty: !String(pageText || "").trim(),
      page_speech: pageSpeech,
      speech_parts: pageSpeech ? [{ part: 0, text: pageText, preview: String(pageText).slice(0, 120) }] : [],
    };
  }

  function localChunkMeta(index) {
    const chunk = (state.localBook?.chunks || []).find((c) => c.index === index);
    if (!chunk) return null;
    return {
      index: chunk.index,
      text: chunk.text,
      page: chunk.page || 1,
    };
  }

  async function hydrateLocalAudioReady() {
    state.savedAudioCount = 0;
    if (!localStore || !state.book?.id) return 0;
    try {
      const indexes = await localStore.listSavedChunkIndexes(
        state.book.id,
        els.voice.value,
        currentSpeed()
      );
      for (const index of indexes) {
        markChunkAudioReady(index);
      }
      state.savedAudioCount = indexes.length;
      return indexes.length;
    } catch (err) {
      console.warn("Local audio index read failed", err);
      return 0;
    }
  }

  async function chunkSavedLocally(index) {
    if (!localStore || !state.book?.id) return false;
    try {
      const saved = await localStore.hasChunkAudio(
        state.book.id,
        els.voice.value,
        currentSpeed(),
        index
      );
      if (saved) {
        markChunkAudioReady(index);
        return true;
      }
    } catch (err) {
      console.warn("Local audio lookup failed", err);
    }
    return false;
  }

  async function chunkAudioAvailable(index) {
    if (await chunkSavedLocally(index)) return true;
    return isChunkAudioReady(index);
  }

  async function saveChunkAudioBlob(index, blob, voice = els.voice.value, speed = currentSpeed()) {
    if (!localStore || !state.book?.id || !blob?.size) return false;
    try {
      await localStore.saveChunkAudio(state.book.id, voice, speed, index, blob);
      markChunkAudioReady(index);
      return true;
    } catch (err) {
      if (!state.audioSaveWarned) {
        state.audioSaveWarned = true;
        console.warn("Could not save audio in this browser", err);
      }
      return false;
    }
  }

  function serverChunkAudioUrl(index, voice = els.voice.value, speed = currentSpeed()) {
    return `/api/books/${state.book.id}/chunks/${index}/audio?voice=${encodeURIComponent(
      voice
    )}&speed=${encodeURIComponent(speed)}`;
  }

  async function fetchAndSaveChunkAudio(index, { voice = null, speed = null } = {}) {
    const useVoice = voice || els.voice.value;
    const useSpeed = speed == null ? currentSpeed() : speed;
    if (localStore && state.book?.id) {
      try {
        const saved = await localStore.getChunkAudio(
          state.book.id,
          useVoice,
          useSpeed,
          index
        );
        if (saved?.blob?.size) {
          markChunkAudioReady(index);
          return saved.blob;
        }
      } catch (err) {
        console.warn("Local audio read failed", err);
      }
    }
    let res = await fetch(serverChunkAudioUrl(index, useVoice, useSpeed));
    if (res.status === 404 && state.book?.id) {
      await restoreCurrentBook();
      res = await fetch(serverChunkAudioUrl(index, useVoice, useSpeed));
    }
    if (!res.ok) {
      throw new Error(`Audio download failed (${res.status})`);
    }
    const blob = await res.blob();
    if (!blob.size) throw new Error("Audio download was empty");
    await saveChunkAudioBlob(index, blob, useVoice, useSpeed);
    return blob;
  }

  function rememberReadyAudioUrl(index, url) {
    if (!url) return;
    state.readyAudioUrls.set(chunkAudioKey(index), url);
    markChunkAudioReady(index);
  }

  function readyAudioUrl(index) {
    return state.readyAudioUrls.get(chunkAudioKey(index)) || null;
  }

  function requestServerPrefetch(start, count = PLAYBACK_LOOKAHEAD) {
    if (!state.book || start == null || start >= state.chunkCount) return;
    api(`/api/books/${state.book.id}/prefetch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        voice: els.voice.value,
        speed: currentSpeed(),
        start: Math.max(0, start),
        count,
      }),
    }).catch((err) => {
      console.warn("Upcoming audio prefetch failed", err);
    });
  }

  function warmUpcomingChunks(fromIndex, count = UPCOMING_MEMORY) {
    if (!state.book) return;
    const token = state.localAudioFillToken;
    const jobs = [];
    for (let i = 0; i < count; i += 1) {
      const index = fromIndex + i;
      if (index < 0 || index >= state.chunkCount) break;
      if (readyAudioUrl(index)) continue;
      jobs.push(
        resolveChunkAudioUrl(index).catch((err) => {
          console.warn(`Warming chunk ${index} failed`, err);
        })
      );
    }
    if (!jobs.length) return;
    Promise.all(jobs).then(() => {
      if (token !== state.localAudioFillToken) return;
    });
  }

  function markChunkAudioReady(index) {
    state.preparedChunkKeys.add(chunkAudioKey(index));
  }

  function isChunkAudioReady(index) {
    return state.preparedChunkKeys.has(chunkAudioKey(index));
  }

  function clearPreparedChunkKeys() {
    state.preparedChunkKeys.clear();
  }

  function showHome() {
    abortPrepare(true);
    els.viewHome.classList.remove("hidden");
    els.viewPlayer.classList.add("hidden");
  }

  function showPlayer() {
    els.viewHome.classList.add("hidden");
    els.viewPlayer.classList.remove("hidden");
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function normalizeSpeed(value) {
    const n = typeof value === "number" ? value : parseFloat(value);
    if (!Number.isFinite(n) || n <= 0) return 1.0;
    let best = 1.0;
    let bestDist = Infinity;
    for (const opt of SPEED_OPTIONS) {
      const v = parseFloat(opt);
      const dist = Math.abs(v - n);
      if (dist < bestDist) {
        best = v;
        bestDist = dist;
      }
    }
    return best;
  }

  function speedOptionValue(value) {
    const n = normalizeSpeed(value);
    return SPEED_OPTIONS.find((opt) => parseFloat(opt) === n) || "1.0";
  }

  function currentSpeed() {
    return normalizeSpeed(els.speed.value || "1.0");
  }

  function setSpeedControl(value) {
    els.speed.value = speedOptionValue(value);
  }

  function isBookMissingError(err) {
    return /book not found/i.test(String(err?.message || err || ""));
  }

  let bookRestorePromise = null;

  async function restoreCurrentBook() {
    if (!state.book?.id) throw new Error("Book not found");
    if (!bookRestorePromise) {
      bookRestorePromise = (async () => {
        const book = await ensureBookOnServer(state.book.id);
        state.book = { ...(state.book || {}), ...book, id: state.book.id };
        state.chunkCount = book.chunk_count || state.chunkCount;
        await rememberLocalBook();
        const pageData = await api(`/api/books/${state.book.id}/pages`, {}, { restore: false });
        state.pages = pageData.pages || state.pages;
        state.pageCount = pageData.page_count || state.pageCount;
        return book;
      })().finally(() => {
        bookRestorePromise = null;
      });
    }
    return bookRestorePromise;
  }

  function isTransientTtsError(err) {
    const msg = String(err?.message || err || "");
    return /TTS failed|1006|No audio was received|closed the connection|Speech service|Speech synthesis failed/i.test(
      msg
    );
  }

  function friendlyAudioError(err) {
    const msg = String(err?.message || err || "");
    if (isTransientTtsError(err) || /github\.com\/rany2\/edge-tts/i.test(msg)) {
      return "Speech service did not return audio. Press Play to try again.";
    }
    return msg || "Could not prepare this page’s audio.";
  }

  async function api(path, options = {}, { restore = true } = {}) {
    const res = await fetch(path, options);
    let data = null;
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) {
      data = await res.json();
    } else if (!res.ok) {
      data = { detail: await res.text() };
    }
    if (!res.ok) {
      const detail = data?.detail || res.statusText;
      const message = typeof detail === "string" ? detail : JSON.stringify(detail);
      const missingCurrentBook =
        restore &&
        state.book?.id &&
        String(path).startsWith(`/api/books/${state.book.id}`) &&
        /book not found/i.test(message);
      if (missingCurrentBook) {
        await restoreCurrentBook();
        return api(path, options, { restore: false });
      }
      throw new Error(message);
    }
    return data;
  }

  async function apiAudio(path, options = {}) {
    let lastErr = null;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        return await api(path, options);
      } catch (err) {
        lastErr = err;
        if (!isTransientTtsError(err) || attempt === 2) break;
        setStatus(els.playerStatus, "Speech service busy — trying again…");
        await sleep(1000 * (attempt + 1));
      }
    }
    throw new Error(friendlyAudioError(lastErr));
  }

  function fillVoices(lang, { preferDefault = false } = {}) {
    const current = els.voice.value;
    els.voice.innerHTML = "";

    const groups = [
      { key: "en", label: "English", voices: state.voices.en || [] },
      { key: "vi", label: "Vietnamese", voices: state.voices.vi || [] },
    ];

    for (const group of groups) {
      if (!group.voices.length) continue;
      const header = document.createElement("optgroup");
      header.label = group.label;
      for (const v of group.voices) {
        const opt = document.createElement("option");
        opt.value = v.id;
        opt.textContent = v.name;
        header.appendChild(opt);
      }
      els.voice.appendChild(header);
    }

    const defaults = {
      en: state.voices.en?.[0]?.id,
      vi: state.voices.vi?.[0]?.id,
    };

    if (preferDefault && lang && defaults[lang]) {
      els.voice.value = defaults[lang];
    } else if ([...els.voice.options].some((o) => o.value === current)) {
      els.voice.value = current;
    } else if (lang === "vi" && defaults.vi) {
      els.voice.value = defaults.vi;
    } else if (defaults.en) {
      els.voice.value = defaults.en;
    }
  }

  async function loadVoices() {
    const data = await api("/api/voices");
    state.voices = data.voices;
    state.voiceDefaults = data.defaults || {};
    fillVoices(els.language.value === "auto" ? null : els.language.value);
    const lang = els.language.value === "vi" ? "vi" : "en";
    if (data.defaults?.[lang]) els.voice.value = data.defaults[lang];
  }

  async function loadVersion() {
    if (!els.appVersion) return;
    try {
      const data = await api("/api/health");
      const version = data?.version ? String(data.version) : "";
      els.appVersion.textContent = version ? `v${version}` : "";
    } catch {
      els.appVersion.textContent = "";
    }
  }

  function escapeHtml(s) {
    return String(s)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function resetPlayer() {
    state.book = null;
    state.localBook = null;
    revokeSavedAudioUrls();
    state.chunkCount = 0;
    state.chunkIndex = 0;
    state.pageCount = 1;
    state.page = 1;
    state.pages = [];
    state.pageChunks = [];
    revokePrimedNext();
    els.nowReading.textContent = "No book loaded yet.";
    els.pageLabel.textContent = "Page 0/0";
    els.bookTitle.textContent = "—";
    els.barFill.style.width = "0%";
    els.audio.removeAttribute("src");
    els.audio.load();
    setupPageControls(1, 1);
    enablePlayer(false);
    setStatus(els.playerStatus, "");
    showHome();
  }

  function renderLibrary(books) {
    els.library.innerHTML = "";
    if (!books.length) {
      const li = document.createElement("li");
      li.className = "empty";
      li.innerHTML = "<div>No books yet — drop or choose a file</div>";
      els.library.appendChild(li);
      return;
    }
    for (const b of books) {
      const li = document.createElement("li");
      if (state.book?.id === b.id) li.classList.add("active");
      const status = b.status || "ready";
      if (status === "processing") li.classList.add("processing");
      if (status === "error") li.classList.add("error");

      const info = document.createElement("div");
      info.className = "book-info";
      const pageHint =
        status === "processing"
          ? "Extracting…"
          : status === "error"
            ? "Failed"
            : b.page_count
              ? `${b.page_count} pages`
              : `${b.chunk_count} sections`;
      const statusHint =
        status === "error" && b.error
          ? ` · ${escapeHtml(b.error)}`
          : status === "processing"
            ? " · please wait"
            : "";
      const where = b.localOnly ? " · saved on this device" : "";
      info.innerHTML = `<strong>${escapeHtml(b.title)}</strong><div class="meta">${escapeHtml(
        (b.language || "").toUpperCase()
      )} · ${pageHint}${statusHint}${where}</div>`;

      const actions = document.createElement("div");
      actions.className = "lib-actions";

      const play = document.createElement("button");
      play.type = "button";
      play.className = "play-book";
      play.textContent = status === "processing" ? "Wait" : "Play";
      play.disabled = status !== "ready";
      play.addEventListener("click", (e) => {
        e.stopPropagation();
        if (status !== "ready") return;
        openBookForPlay(b.id).catch((err) =>
          setStatus(els.uploadStatus, err.message, true)
        );
      });

      const del = document.createElement("button");
      del.type = "button";
      del.className = "delete-book";
      del.textContent = "Delete";
      del.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteBook(b.id, b.title).catch((err) =>
          setStatus(els.uploadStatus, err.message, true)
        );
      });

      actions.appendChild(play);
      actions.appendChild(del);
      li.appendChild(info);
      li.appendChild(actions);
      els.library.appendChild(li);
    }
  }

  async function deleteBook(bookId, title) {
    if (!confirm(`Delete “${title}” from the library?\n\nThis cannot be undone.`)) return;
    try {
      await api(`/api/books/${bookId}`, { method: "DELETE" });
    } catch (_) {
      /* server may already have lost the book */
    }
    if (localStore) {
      try {
        await localStore.deleteLocalBook(bookId);
      } catch (_) {
        /* ignore */
      }
    }
    if (state.book?.id === bookId) revokeSavedAudioUrls();
    if (state.book?.id === bookId) resetPlayer();
    setStatus(els.uploadStatus, `Deleted “${title}”.`);
    await refreshLibrary();
  }

  async function clearLibrary() {
    if (
      !confirm(
        "Clear the entire library?\n\nThis removes books from the server and from this browser."
      )
    ) {
      return;
    }
    let deleted = 0;
    try {
      const data = await api("/api/books", { method: "DELETE" });
      deleted = data.deleted || 0;
    } catch (_) {
      /* ignore server clear failures */
    }
    if (localStore) {
      const localBooks = await localStore.listLocalBooks();
      deleted = Math.max(deleted, localBooks.length);
      await localStore.clearLocalBooks();
    }
    resetPlayer();
    setStatus(els.uploadStatus, `Library cleared (${deleted} book(s) removed).`);
    await refreshLibrary();
  }

  async function refreshLibrary() {
    let localBooks = [];
    if (localStore) {
      try {
        localBooks = await localStore.listLocalBooks();
      } catch (err) {
        console.warn("Local library read failed", err);
      }
    }
    let serverBooks = [];
    try {
      const data = await api("/api/books");
      serverBooks = data.books || [];
    } catch (err) {
      console.warn("Server library read failed", err);
    }
    const byId = new Map();
    for (const b of localBooks) {
      byId.set(b.id, { ...b, localOnly: true });
    }
    for (const b of serverBooks) {
      const prev = byId.get(b.id);
      byId.set(b.id, {
        ...b,
        localOnly: false,
        // Prefer newer progress from local if present
        progress: prev?.progress?.updated_at && !b.progress?.updated_at
          ? prev.progress
          : b.progress || prev?.progress,
      });
    }
    const merged = [...byId.values()].sort((a, b) =>
      String(b.updated_at || b.progress?.updated_at || "").localeCompare(
        String(a.updated_at || a.progress?.updated_at || "")
      )
    );
    renderLibrary(merged);
  }

  function setupPageControls(pageCount, page) {
    state.pageCount = Math.max(1, pageCount || 1);
    state.page = Math.min(Math.max(1, page || 1), state.pageCount);
    els.pageLabel.textContent = `Page ${state.page}/${state.pageCount}`;
    updatePageNavEnabled();
  }

  function pageInfo(page) {
    return state.pages.find((p) => p.page === page) || null;
  }

  function updatePageNavEnabled() {
    const bookOn = !!state.book && state.audioReady;
    const canNav = bookOn && !state.playing;
    if (els.pagePrevBtn) {
      els.pagePrevBtn.disabled = !canNav || state.page <= 1;
    }
    if (els.pageNextBtn) {
      els.pageNextBtn.disabled = !canNav || state.page >= state.pageCount;
    }
    // Play stays available when the page has text, so a failed prepare can be retried.
    if (els.playPageBtn) {
      if (state.playing) {
        els.playPageBtn.disabled = false;
      } else {
        const canRetry = Boolean((state.pageText || "").trim());
        els.playPageBtn.disabled = !bookOn || (!state.pageAudioReady && !canRetry);
      }
    }
    if (els.continueBtn) {
      els.continueBtn.disabled = !bookOn || state.playing;
    }
  }

  function updateProgressUI() {
    const totalPages = state.pageCount || 0;
    const page = state.page || 1;
    els.pageLabel.textContent = totalPages ? `Page ${page}/${totalPages}` : "Page 0/0";
    els.bookTitle.textContent = state.book?.title || "—";

    const info = pageInfo(page);
    const first = info?.first_chunk;
    const last = info?.last_chunk;
    if (state.pageSpeech && state.pageSpeechParts > 0) {
      const frac =
        state.pageSpeechPart +
        (els.audio.duration ? els.audio.currentTime / els.audio.duration : 0);
      const pct = (frac / state.pageSpeechParts) * 100;
      els.barFill.style.width = `${Math.min(100, Math.max(0, pct))}%`;
    } else if (first != null && last != null && last >= first) {
      const local = state.chunkIndex - first + 1;
      const total = last - first + 1;
      const frac =
        local - 1 + (els.audio.duration ? els.audio.currentTime / els.audio.duration : 0);
      const pct = (frac / total) * 100;
      els.barFill.style.width = `${Math.min(100, Math.max(0, pct))}%`;
    } else {
      els.barFill.style.width = "0%";
    }
    updatePageNavEnabled();
  }

  function enablePlayer(on) {
    state.audioReady = !!on;
    if (!on) {
      state.pageAudioReady = false;
      setPlayStopUi(false);
    }
    updatePageNavEnabled();
  }

  function setPlayStopUi(playing) {
    state.playing = !!playing;
    if (playing) {
      els.playPageBtn.textContent = "Stop";
      els.playPageBtn.classList.remove("accent");
      els.playPageBtn.classList.add("stop");
      stopPageHold();
    } else {
      els.playPageBtn.textContent = "Play";
      els.playPageBtn.classList.remove("stop");
      els.playPageBtn.classList.add("accent");
    }
    updatePageNavEnabled();
  }

  function stopPlayback() {
    state.ignorePause = true;
    try {
      els.audio.pause();
    } catch (_) {
      /* ignore */
    }
    setPlayStopUi(false);
    // Current page was audibly playing, so Play can start it from the beginning.
    if (state.book && state.audioReady) {
      state.pageAudioReady = true;
    }
    setTimeout(() => {
      state.ignorePause = false;
    }, 200);
    scheduleSave();
    updatePageNavEnabled();
  }

  async function readyCurrentPageAudio({ quiet = false } = {}) {
    const page = state.page || 1;
    const token = ++state.pageNavToken;
    const ok = await preparePageAudio(page, { token, quiet });
    return ok && token === state.pageNavToken;
  }

  function stopPageHold() {
    if (state.pageHoldTimer) {
      clearTimeout(state.pageHoldTimer);
      state.pageHoldTimer = null;
    }
    state.pageHoldDelay = 420;
  }

  function readyWindowEnd(fromIndex) {
    const page = state.pages.find(
      (p) =>
        p.first_chunk != null &&
        fromIndex >= p.first_chunk &&
        fromIndex <= (p.last_chunk ?? p.first_chunk)
    );
    if (page?.last_chunk != null) {
      return Math.min(page.last_chunk + 1, state.chunkCount);
    }
    return Math.min(fromIndex + 6, state.chunkCount);
  }

  function splitDisplayUnits(pageText) {
    if (window.EnviHighlight?.splitDisplayUnits) {
      return window.EnviHighlight.splitDisplayUnits(pageText);
    }
    return String(pageText || "")
      .split(/\n+/)
      .map((line) => line.trim())
      .filter(Boolean);
  }

  function activeUnitIndexes(units, chunks, activeChunkIndex) {
    if (window.EnviHighlight?.unitsForActiveChunk) {
      return window.EnviHighlight.unitsForActiveChunk(
        units,
        chunks,
        activeChunkIndex
      );
    }
    return [];
  }

  function renderPageText(pageText, chunks, activeChunkIndex) {
    const full = (pageText || "").trim();
    if (!full && !chunks?.length) {
      els.nowReading.textContent = "(This page has no extractable text.)";
      return;
    }

    const units = splitDisplayUnits(full);

    if (units.length) {
      const activeSet = new Set(
        activeChunkIndex == null
          ? []
          : activeUnitIndexes(units, chunks || [], activeChunkIndex)
      );
      const html = units
        .map((unit, i) => {
          const esc = escapeHtml(unit);
          if (activeSet.has(i)) {
            return `<span class="active-chunk">${esc}</span>`;
          }
          return `<span>${esc}</span>`;
        })
        .join("\n\n");
      els.nowReading.innerHTML = html;
      scrollActiveChunkIntoView();
      return;
    }

    // Last resort: chunk list
    if (chunks?.length) {
      els.nowReading.innerHTML = chunks
        .map((c) => {
          const text = escapeHtml(c.text || c.preview || "");
          if (c.index === activeChunkIndex) {
            return `<span class="active-chunk">${text}</span>`;
          }
          return `<span>${text}</span>`;
        })
        .join("\n\n");
      scrollActiveChunkIntoView();
      return;
    }

    els.nowReading.textContent = full;
  }

  function scrollActiveChunkIntoView() {
    const pane = els.nowReading;
    const activeEl = pane?.querySelector(".active-chunk");
    if (!pane || !activeEl) return;
    const paneRect = pane.getBoundingClientRect();
    const rect = activeEl.getBoundingClientRect();
    const margin = 16;
    const visible =
      rect.top >= paneRect.top + margin && rect.bottom <= paneRect.bottom - margin;
    if (visible) return;
    const delta =
      rect.top - paneRect.top - pane.clientHeight / 2 + rect.height / 2;
    pane.scrollTo({
      top: Math.max(0, pane.scrollTop + delta),
      behavior: "smooth",
    });
  }

  async function loadPageView(page, { activeChunk = null } = {}) {
    if (!state.book) return null;
    let data = null;
    try {
      data = await api(`/api/books/${state.book.id}/pages/${page}`);
    } catch (err) {
      data = localPagePayload(page);
      if (!data) throw err;
    }
    state.page = page;
    state.pageChunks = data.chunks || [];
    state.pageText = data.text || "";
    state.pageSpeech = Boolean(data.page_speech) && data.first_chunk == null;
    state.pageSpeechParts = state.pageSpeech
      ? Math.max(1, (data.speech_parts || []).length)
      : 0;
    if (!state.pageSpeech) state.pageSpeechPart = 0;
    if (data.empty) {
      els.nowReading.textContent = "(This page has no extractable text.)";
    } else {
      renderPageText(state.pageText, state.pageChunks, activeChunk);
    }
    updateProgressUI();
    return data;
  }

  async function loadBookData(bookId) {
    const book = await api(`/api/books/${bookId}`);
    const pageData = await api(`/api/books/${bookId}/pages`);
    clearPreparedChunkKeys();
    revokePrimedNext();
    state.book = book;
    state.chunkCount = book.chunk_count;
    state.chunkIndex = book.progress?.chunk_index || 0;
    state.pages = pageData.pages || [];
    state.pageCount = pageData.page_count || book.page_count || 1;
    state.page =
      book.progress?.page ||
      state.pages.find((p) => {
        return (
          p.first_chunk != null &&
          state.chunkIndex >= p.first_chunk &&
          state.chunkIndex <= p.last_chunk
        );
      })?.page ||
      1;

    const bookLang = book.language === "vi" ? "vi" : "en";
    els.language.value = bookLang;
    fillVoices(bookLang, { preferDefault: true });
    const savedVoice = book.progress?.voice || book.voice;
    const voiceMatchesLang =
      savedVoice &&
      ((bookLang === "vi" && savedVoice.toLowerCase().startsWith("vi-")) ||
        (bookLang === "en" && savedVoice.toLowerCase().startsWith("en-")));
    if (
      voiceMatchesLang &&
      [...els.voice.options].some((o) => o.value === savedVoice)
    ) {
      els.voice.value = savedVoice;
    } else if (state.voiceDefaults?.[bookLang]) {
      els.voice.value = state.voiceDefaults[bookLang];
    }
    if (book.progress?.speed != null || book.speed != null) {
      setSpeedControl(book.progress?.speed ?? book.speed);
    } else {
      setSpeedControl(1.0);
    }

    setupPageControls(state.pageCount, state.page);
    enablePlayer(false);
    await rememberLocalBook();
    await hydrateLocalAudioReady();
    await loadPageView(state.page, { activeChunk: state.chunkIndex });
    await refreshLibrary();
    return book;
  }

  async function openBookForPlay(bookId) {
    if (state.openingBook || state.uploading) return;
    state.openingBook = true;
    // Stop any leftover full-book prepare so Play is responsive again
    abortPrepare(true);
    showHome();
    setStatus(els.uploadStatus, "Opening book…");
    try {
      let book = await ensureBookOnServer(bookId);
      if ((book.status || "ready") === "processing") {
        setStatus(els.uploadStatus, `Extracting “${book.title}”…`);
        book = await waitForBookReady(bookId, book.title);
      }
      if (book.status === "error") {
        throw new Error(book.error || "This book failed during text extraction.");
      }
      if ((book.chunk_count || 0) <= 0) {
        throw new Error("No text was extracted from this book.");
      }
      book = await loadBookData(bookId);
      persistBookToLocal(bookId)
        .then(() => rememberLocalBook())
        .catch(() => {});
      showPlayer();
      enablePlayer(true);
      state.pageAudioReady = false;
      updatePageNavEnabled();
      const ready = await readyCurrentPageAudio();
      if (!ready) {
        setStatus(
          els.playerStatus,
          "Speech service did not return audio. Press Play to try again.",
          true
        );
      }
      setStatus(els.uploadStatus, `Ready — “${book.title}”`);
    } catch (err) {
      setStatus(els.uploadStatus, err.message, true);
      throw err;
    } finally {
      state.openingBook = false;
    }
  }

  function scheduleSave() {
    clearTimeout(state.saveTimer);
    state.saveTimer = setTimeout(saveProgress, 400);
  }

  async function saveProgress() {
    if (!state.book) return;
    const payload = {
      chunk_index: state.chunkIndex,
      offset_seconds: els.audio.currentTime || 0,
      voice: els.voice.value,
      speed: currentSpeed(),
      page: state.page,
    };
    try {
      await api(`/api/books/${state.book.id}/progress`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (state.book.progress) {
        state.book.progress.chunk_index = payload.chunk_index;
        state.book.progress.offset_seconds = payload.offset_seconds;
        state.book.progress.page = payload.page;
        state.book.progress.voice = payload.voice;
        state.book.progress.speed = payload.speed;
      }
    } catch (err) {
      console.warn("Progress save failed", err);
    }
    if (localStore) {
      localStore.updateLocalProgress(state.book.id, payload).catch(() => {});
    }
  }

  async function prepareBookAudio({
    start = 0,
    statusEl = els.uploadStatus,
    label = "Preparing audio",
    stopAfter = null,
    background = false,
  } = {}) {
    if (!state.book) return { done: true, next_index: 0, total: 0 };
    const abortSlot = background ? "prepareBackgroundAbort" : "prepareForegroundAbort";
    if (state[abortSlot]) {
      state[abortSlot].aborted = true;
    }
    const token = { aborted: false };
    state[abortSlot] = token;

    let index = Math.max(0, start);
    let last = null;
    while (!token.aborted && index < state.chunkCount) {
      if (stopAfter != null && index >= stopAfter) break;
      if (await chunkSavedLocally(index)) {
        index += 1;
        last = {
          done: index >= state.chunkCount,
          next_index: index,
          total: state.chunkCount,
        };
        continue;
      }
      if (statusEl) {
        const endHint = stopAfter != null ? Math.min(stopAfter, state.chunkCount) : state.chunkCount;
        setStatus(
          statusEl,
          `${label}… ${Math.min(index + 1, endHint)} / ${endHint}`
        );
      }
      last = await api(`/api/books/${state.book.id}/prepare`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          voice: els.voice.value,
          speed: currentSpeed(),
          start: index,
          limit: 6,
        }),
      });
      if (last?.start != null && last?.end != null) {
        for (let i = last.start; i < last.end; i += 1) {
          markChunkAudioReady(i);
        }
        await persistPreparedRange(last.start, last.end, token);
      }
      if (token.aborted) break;
      index = last.next_index;
      if (last.done) break;
    }
    if (state[abortSlot] === token) {
      state[abortSlot] = null;
    }
    return last || { done: index >= state.chunkCount, next_index: index, total: state.chunkCount };
  }

  async function persistPreparedRange(start, end, token = null) {
    if (!state.book) return;
    for (let i = start; i < end; i += 1) {
      if (token?.aborted) return;
      try {
        await fetchAndSaveChunkAudio(i);
      } catch (err) {
        console.warn(`Saving chunk ${i} audio failed`, err);
      }
    }
    await refreshSavedAudioCount();
  }

  async function refreshSavedAudioCount() {
    if (!localStore || !state.book?.id) return;
    try {
      const indexes = await localStore.listSavedChunkIndexes(
        state.book.id,
        els.voice.value,
        currentSpeed()
      );
      state.savedAudioCount = indexes.length;
    } catch (_) {
      /* ignore */
    }
  }

  async function chunkReadyForPlayback(index) {
    if (readyAudioUrl(index)) return true;
    return chunkSavedLocally(index);
  }

  async function nextChunkToSave() {
    if (!state.book) return null;
    const anchor = Math.max(0, state.chunkIndex || 0);
    const windowEnd = Math.min(state.chunkCount, anchor + PLAYBACK_LOOKAHEAD);
    for (let i = anchor; i < windowEnd; i += 1) {
      if (!(await chunkReadyForPlayback(i))) return i;
    }
    // While listening, stay on the upcoming window so later clips cannot
    // occupy the speech engine before the next section is ready.
    if (state.playing) return null;
    for (let i = windowEnd; i < state.chunkCount; i += 1) {
      if (!(await chunkSavedLocally(i))) return i;
    }
    for (let i = 0; i < anchor; i += 1) {
      if (!(await chunkSavedLocally(i))) return i;
    }
    return null;
  }

  function startAudioWorker() {
    if (!state.book || state.audioWorkerRunning) return;
    state.audioWorkerRunning = true;
    const bookId = state.book.id;
    const voice = els.voice.value;
    const speed = currentSpeed();
    const token = state.localAudioFillToken;
    (async () => {
      try {
        while (
          state.book?.id === bookId &&
          token === state.localAudioFillToken &&
          els.voice.value === voice &&
          currentSpeed() === speed
        ) {
          if (state.playbackAudioWait) {
            await sleep(40);
            continue;
          }
          const index = await nextChunkToSave();
          if (index == null) break;
          if (state.playbackAudioWait) continue;
          try {
            await resolveChunkAudioUrl(index);
          } catch (err) {
            console.warn(`Background audio save failed for chunk ${index}`, err);
            await sleep(600);
          }
          // If this clip is still missing, avoid a tight retry loop.
          if (!(await chunkReadyForPlayback(index))) {
            await sleep(400);
          }
        }
      } finally {
        if (token === state.localAudioFillToken) {
          state.audioWorkerRunning = false;
        }
      }
    })();
  }

  function startBackgroundPrepare(fromIndex) {
    if (!state.book) return;
    if (fromIndex != null) {
      state.chunkIndex = Math.max(state.chunkIndex || 0, 0);
    }
    startAudioWorker();
  }

  function prebufferUpcoming(fromIndex, count) {
    requestServerPrefetch(fromIndex, Math.max(count, PLAYBACK_LOOKAHEAD));
    warmUpcomingChunks(fromIndex, count);
  }

  function revokePrimedNext() {
    // Primed clips reuse cached object URLs, so only drop the pointer.
    state.primedNext = null;
    state.primingNext = false;
  }

  function waitAudioCanPlay(audioEl) {
    if (audioEl.readyState >= 3 /* HAVE_FUTURE_DATA */) {
      return Promise.resolve();
    }
    return new Promise((resolve, reject) => {
      const onReady = () => {
        cleanup();
        resolve();
      };
      const onErr = () => {
        cleanup();
        reject(new Error("Audio failed to load"));
      };
      const cleanup = () => {
        audioEl.removeEventListener("canplay", onReady);
        audioEl.removeEventListener("error", onErr);
      };
      audioEl.addEventListener("canplay", onReady);
      audioEl.addEventListener("error", onErr);
    });
  }

  async function resolveChunkAudioUrl(index) {
    const cached = readyAudioUrl(index);
    if (cached) return cached;
    const key = chunkAudioKey(index);
    if (state.chunkAudioJobs.has(key)) {
      return state.chunkAudioJobs.get(key);
    }
    const job = resolveChunkAudioUrlUncached(index)
      .then((url) => {
        rememberReadyAudioUrl(index, url);
        return url;
      })
      .finally(() => {
        if (state.chunkAudioJobs.get(key) === job) {
          state.chunkAudioJobs.delete(key);
        }
      });
    state.chunkAudioJobs.set(key, job);
    return job;
  }

  async function resolveChunkAudioUrlUncached(index) {
    const preferredVoice = els.voice.value;
    const speed = currentSpeed();
    if (localStore && state.book?.id) {
      try {
        const saved = await localStore.getChunkAudio(
          state.book.id,
          preferredVoice,
          speed,
          index
        );
        if (saved?.blob?.size) {
          markChunkAudioReady(index);
          return objectUrlForBlob(
            state.book.id,
            preferredVoice,
            speed,
            index,
            saved.blob
          );
        }
      } catch (err) {
        console.warn("Local audio read failed", err);
      }
    }

    const generated = await apiAudio(`/api/books/${state.book.id}/chunks/${index}/audio`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ voice: preferredVoice, speed }),
    });
    markChunkAudioReady(index);
    const voice = generated?.voice || preferredVoice;
    const blob = await fetchAndSaveChunkAudio(index, { voice, speed });
    return objectUrlForBlob(state.book.id, voice, speed, index, blob);
  }

  async function primeNextChunk(index) {
    if (!state.book || index < 0 || index >= state.chunkCount) return;
    if (state.primedNext?.index === index && state.primedNext.url) return;
    if (state.primingNext) return;
    state.primingNext = true;
    try {
      const url = await resolveChunkAudioUrl(index);
      state.primedNext = { index, url, objectUrl: url };
    } catch (_) {
      /* best-effort priming */
    } finally {
      state.primingNext = false;
    }
  }

  async function ensureAudio(index, { play = false, offset = 0 } = {}) {
    if (!state.book) return;
    setSpeedControl(currentSpeed());

    const prepareTimer = setTimeout(() => {
      setStatus(els.playerStatus, "Preparing audio…");
    }, 350);

    const primed =
      state.primedNext?.index === index && state.primedNext.objectUrl
        ? state.primedNext
        : null;
    const warmed = readyAudioUrl(index);

    let url;
    state.playbackAudioWait = true;
    try {
      url = primed?.objectUrl || warmed || (await resolveChunkAudioUrl(index));
    } finally {
      state.playbackAudioWait = false;
      clearTimeout(prepareTimer);
    }
    rememberReadyAudioUrl(index, url);

    state.chunkIndex = index;
    state.ignorePause = true;
    // Start audio buffering immediately; keep the highlight in lockstep.
    if (
      state.activeAudioUrl &&
      state.activeAudioUrl !== url &&
      ![...state.audioObjectUrls.values()].includes(state.activeAudioUrl)
    ) {
      try {
        URL.revokeObjectURL(state.activeAudioUrl);
      } catch (_) {
        /* ignore */
      }
    }
    state.activeAudioUrl = url;
    els.audio.src = url;
    els.audio.load();
    const canPlay = waitAudioCanPlay(els.audio);

    const localChunk = (state.pageChunks || []).find((c) => c.index === index);
    if (localChunk && state.pageText) {
      renderPageText(state.pageText, state.pageChunks, index);
    }

    const viewPromise = api(`/api/books/${state.book.id}/chunks/${index}`)
      .catch((err) => {
        const localMeta = localChunkMeta(index);
        if (localMeta) return localMeta;
        throw err;
      })
      .then((chunkMeta) => {
        const page = chunkMeta.page || state.page || 1;
        if (page === state.page && localChunk && state.pageText) {
          renderPageText(state.pageText, state.pageChunks, index);
          return null;
        }
        return loadPageView(page, { activeChunk: index });
      })
      .catch((err) => console.warn("Page view update failed", err));

    await canPlay;

    // Crossing onto another page: wait until that page is on screen before speaking.
    if (!localChunk) {
      await viewPromise;
    }

    if (offset > 0 && Number.isFinite(offset)) {
      try {
        els.audio.currentTime = offset;
      } catch (_) {
        /* ignore */
      }
    }

    if (play) {
      try {
        await els.audio.play();
        setPlayStopUi(true);
      } catch (err) {
        setPlayStopUi(false);
        throw new Error(
          `Playback blocked or failed: ${err?.message || err}. Press Play again.`
        );
      } finally {
        setTimeout(() => {
          state.ignorePause = false;
        }, 250);
      }
      setStatus(els.playerStatus, `Playing page ${state.page} of ${state.pageCount}`);
    } else {
      state.ignorePause = false;
      setPlayStopUi(false);
      setStatus(els.playerStatus, `Page ${state.page} ready`);
    }

    if (primed?.index === index) {
      state.primedNext = null;
    }
    viewPromise.finally(() => {
      /* page label may update slightly after audio starts */
      if (play) {
        setStatus(els.playerStatus, `Playing page ${state.page} of ${state.pageCount}`);
      }
    });

    requestServerPrefetch(index + 1, PLAYBACK_LOOKAHEAD);
    warmUpcomingChunks(index + 1, UPCOMING_MEMORY);
    primeNextChunk(index + 1);
    startAudioWorker();
    scheduleSave();
  }

  async function playNextChunk() {
    if (!state.book || state.advancing) return;
    state.advancing = true;
    state.ignorePause = true;
    try {
      saveProgress().catch(() => {});
      let next = state.chunkIndex + 1;
      while (next < state.chunkCount) {
        try {
          await ensureAudio(next, { play: true, offset: 0 });
          return;
        } catch (err) {
          console.warn(`Chunk ${next} failed, trying next`, err);
          setStatus(els.playerStatus, `Section ${next + 1} failed, continuing…`, true);
          next += 1;
          revokePrimedNext();
        }
      }
      setStatus(els.playerStatus, "Finished the book.");
      setPlayStopUi(false);
      await saveProgress();
    } finally {
      state.advancing = false;
      state.ignorePause = false;
    }
  }

  async function prefetch(index) {
    if (!state.book || index < 0 || index >= state.chunkCount) return;
    const key = `${index}:${els.voice.value}:${els.speed.value}`;
    if (state.prefetching.has(key)) return;
    if (await chunkSavedLocally(index)) return;
    state.prefetching.add(key);
    try {
      const result = await api(`/api/books/${state.book.id}/prepare`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          voice: els.voice.value,
          speed: currentSpeed(),
          start: index,
          limit: 1,
        }),
      });
      if (result && result.start != null && result.end != null) {
        for (let i = result.start; i < result.end; i += 1) {
          markChunkAudioReady(i);
        }
        persistPreparedRange(result.start, result.end).catch(() => {});
      } else {
        markChunkAudioReady(index);
        fetchAndSaveChunkAudio(index).catch(() => {});
      }
    } catch (_) {
      /* prefetch best-effort */
    } finally {
      state.prefetching.delete(key);
    }
  }

  function prefetchAhead(startIndex, count) {
    for (let i = 0; i < count; i += 1) {
      prefetch(startIndex + i);
    }
  }

  function pageSpeechKey(page, part) {
    return `${state.book?.id || ""}:${page}:${part}:${els.voice.value}:${currentSpeed()}`;
  }

  function clearPageSpeechUrls() {
    for (const url of state.pageSpeechUrls.values()) {
      try {
        URL.revokeObjectURL(url);
      } catch (_) {
        /* ignore */
      }
    }
    state.pageSpeechUrls.clear();
  }

  async function resolvePageSpeechUrl(page, part) {
    const key = pageSpeechKey(page, part);
    const cached = state.pageSpeechUrls.get(key);
    if (cached) return cached;
    const preferredVoice = els.voice.value;
    const speed = currentSpeed();
    const generated = await apiAudio(`/api/books/${state.book.id}/pages/${page}/audio`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ voice: preferredVoice, speed, part }),
    });
    if (generated?.parts) state.pageSpeechParts = generated.parts;
    const voice = generated?.voice || preferredVoice;
    const url =
      generated?.url ||
      `/api/books/${state.book.id}/pages/${page}/audio?part=${part}&voice=${encodeURIComponent(voice)}&speed=${speed}`;
    const res = await fetch(url);
    if (!res.ok) {
      const detail = await res.text();
      throw new Error(friendlyAudioError(detail || res.statusText));
    }
    const blob = await res.blob();
    const objectUrl = URL.createObjectURL(blob);
    state.pageSpeechUrls.set(key, objectUrl);
    return objectUrl;
  }

  async function preparePageSpeech(page, { token = null, quiet = false } = {}) {
    state.pageAudioReady = false;
    state.pageSpeech = true;
    updatePageNavEnabled();
    if (!quiet) {
      setStatus(els.playerStatus, `Preparing page ${page}…`);
    }
    try {
      await resolvePageSpeechUrl(page, 0);
      if (token != null && token !== state.pageNavToken) return false;
      state.pageSpeechPart = 0;
      state.pageAudioReady = true;
      updateProgressUI();
      if (!quiet) {
        setStatus(els.playerStatus, `Page ${page} ready — press Play`);
      }
      if (state.pageSpeechParts > 1) {
        resolvePageSpeechUrl(page, 1).catch(() => {});
      }
      return true;
    } catch (err) {
      if (token != null && token !== state.pageNavToken) return false;
      state.pageAudioReady = false;
      updatePageNavEnabled();
      setStatus(els.playerStatus, friendlyAudioError(err), true);
      return false;
    }
  }

  async function playPageSpeechPart(page, part, { play = true } = {}) {
    const url = await resolvePageSpeechUrl(page, part);
    state.pageSpeech = true;
    state.pageSpeechPart = part;
    state.ignorePause = true;
    state.activeAudioUrl = url;
    els.audio.src = url;
    els.audio.load();
    await waitAudioCanPlay(els.audio);
    if (state.pageText) {
      renderPageText(state.pageText, state.pageChunks, null);
    }
    updateProgressUI();
    if (play) {
      try {
        await els.audio.play();
        setPlayStopUi(true);
      } catch (err) {
        setPlayStopUi(false);
        throw new Error(
          `Playback blocked or failed: ${err?.message || err}. Press Play again.`
        );
      } finally {
        setTimeout(() => {
          state.ignorePause = false;
        }, 250);
      }
      setStatus(els.playerStatus, `Playing page ${state.page} of ${state.pageCount}`);
    } else {
      state.ignorePause = false;
      setPlayStopUi(false);
    }
    if (part + 1 < state.pageSpeechParts) {
      resolvePageSpeechUrl(page, part + 1).catch(() => {});
    }
    scheduleSave();
  }

  async function playNextPageSpeech() {
    if (!state.book || state.advancing) return;
    state.advancing = true;
    state.ignorePause = true;
    try {
      const nextPart = state.pageSpeechPart + 1;
      if (nextPart < state.pageSpeechParts) {
        await playPageSpeechPart(state.page, nextPart, { play: true });
        return;
      }
      if (state.page >= state.pageCount) {
        setStatus(els.playerStatus, "Finished the book.");
        setPlayStopUi(false);
        return;
      }
      const nextPage = state.page + 1;
      setPlayStopUi(false);
      await seekPageOnly(nextPage);
      await playCurrentPage();
    } finally {
      state.advancing = false;
      state.ignorePause = false;
    }
  }

  async function preparePageAudio(page, { token = null, quiet = false } = {}) {
    let data = null;
    if (state.page === page && (state.pageText || state.pageChunks.length)) {
      data = {
        first_chunk: pageInfo(page)?.first_chunk ?? state.pageChunks[0]?.index ?? null,
        page_speech: state.pageSpeech,
        text: state.pageText,
        empty: !(state.pageText || "").trim(),
      };
    } else {
      data = await loadPageView(page);
    }
    if (!data || data.empty) {
      state.pageAudioReady = false;
      updatePageNavEnabled();
      return false;
    }
    const firstIndex =
      data.first_chunk ??
      pageInfo(page)?.first_chunk ??
      state.pageChunks[0]?.index ??
      null;
    if (firstIndex == null) {
      if ((data.text || state.pageText || "").trim()) {
        return preparePageSpeech(page, { token, quiet });
      }
      state.pageAudioReady = false;
      updatePageNavEnabled();
      return false;
    }
    state.pageSpeech = false;
    state.pageAudioReady = false;
    updatePageNavEnabled();
    // Only the first clip must be ready before Play — rest fills in the background.
    if (!quiet) {
      setStatus(els.playerStatus, `Preparing page ${page}…`);
    }
    try {
      state.chunkIndex = firstIndex;
      // Start the next clips immediately. Play only waits for this page's first clip.
      requestServerPrefetch(firstIndex, PLAYBACK_LOOKAHEAD);
      const primedFirst =
        state.primedNext?.index === firstIndex &&
        (state.primedNext.objectUrl || state.primedNext.url);
      const alreadySaved = await chunkAudioAvailable(firstIndex);
      if (primedFirst) {
        /* blob already in memory */
      } else if (alreadySaved) {
        if (state.page === page && state.pageText) {
          renderPageText(state.pageText, state.pageChunks, firstIndex);
        }
        updateProgressUI();
        resolveChunkAudioUrl(firstIndex).catch((err) => {
          console.warn("Page audio URL refresh failed", err);
        });
      } else {
        await resolveChunkAudioUrl(firstIndex);
      }
      if (token != null && token !== state.pageNavToken) return false;
      state.pageAudioReady = true;
      if (state.page === page && state.pageText) {
        renderPageText(state.pageText, state.pageChunks, firstIndex);
      }
      updateProgressUI();
      if (!quiet) {
        setStatus(
          els.playerStatus,
          alreadySaved && state.savedAudioCount
            ? `Page ${page} ready — saved audio on this device`
            : `Page ${page} ready — press Play`
        );
      }
      prebufferUpcoming(firstIndex + 1, UPCOMING_MEMORY);
      startAudioWorker();
      primeNextChunk(firstIndex + 1);
      return true;
    } catch (err) {
      if (token != null && token !== state.pageNavToken) return false;
      state.pageAudioReady = false;
      updatePageNavEnabled();
      setStatus(
        els.playerStatus,
        friendlyAudioError(err) || `Could not prepare page ${page} audio.`,
        true
      );
      return false;
    }
  }

  async function seekPageOnly(page) {
    if (!state.book) return;
    if (state.playing && !state.advancing) {
      setStatus(els.playerStatus, "Stop playback before changing page.", true);
      updatePageNavEnabled();
      return;
    }
    page = Math.min(Math.max(1, Number(page) || 1), state.pageCount);
    const token = ++state.pageLoadToken;
    const navToken = ++state.pageNavToken;
    state.seekingPage = false;
    revokePrimedNext();
    // Keep background TTS running so skipped-to pages are often already cached.
    abortPrepare({ foregroundOnly: true });
    await rememberLocalBook();

    state.page = page;
    state.pageAudioReady = false;
    state.pageSpeech = false;
    state.pageSpeechPart = 0;
    if (pageInfo(page)?.first_chunk != null) {
      state.chunkIndex = pageInfo(page).first_chunk;
      requestServerPrefetch(state.chunkIndex, PLAYBACK_LOOKAHEAD);
    }
    updateProgressUI();
    scheduleSave();

    const data = await loadPageView(page, {
      activeChunk: pageInfo(page)?.first_chunk ?? null,
    });
    if (token !== state.pageLoadToken) return;
    updateProgressUI();

    if (!data || data.empty) {
      setStatus(els.playerStatus, `Page ${page} has no text to read.`, true);
      state.pageAudioReady = false;
      updatePageNavEnabled();
      return;
    }
    if (data.first_chunk == null && !(data.page_speech || (data.text || "").trim())) {
      setStatus(els.playerStatus, `Page ${page} has text, but its audio is not linked yet.`, true);
      state.pageAudioReady = false;
      updatePageNavEnabled();
      return;
    }

    if (data.first_chunk != null) state.chunkIndex = data.first_chunk;
    state.pageAudioReady = false;
    updateProgressUI();
    setStatus(els.playerStatus, `Page ${page}…`);
    // Don't block flipping — prepare this page's first clip in the background.
    preparePageAudio(page, { token: navToken }).catch((err) => {
      if (navToken !== state.pageNavToken) return;
      setStatus(els.playerStatus, friendlyAudioError(err), true);
    });
  }

  async function nudgePage(delta) {
    if (!state.book || !state.audioReady) return;
    if (state.playing) {
      setStatus(els.playerStatus, "Stop playback before changing page.", true);
      return;
    }
    const next = Math.min(Math.max(1, state.page + delta), state.pageCount);
    if (next === state.page) return;
    await seekPageOnly(next);
  }

  function bindHoldPageNav(btn, delta) {
    if (!btn) return;
    const onDown = (e) => {
      if (e.button != null && e.button !== 0) return;
      e.preventDefault();
      if (state.playing) {
        setStatus(els.playerStatus, "Stop playback before changing page.", true);
        return;
      }
      if (btn.disabled) return;
      stopPageHold();
      state.pageHoldDelay = 420;
      nudgePage(delta).catch((err) => setStatus(els.playerStatus, err.message, true));
      const tick = () => {
        if (state.playing || btn.disabled) {
          stopPageHold();
          return;
        }
        state.pageHoldDelay = Math.max(70, Math.round(state.pageHoldDelay * 0.82));
        nudgePage(delta).catch((err) => setStatus(els.playerStatus, err.message, true));
        state.pageHoldTimer = setTimeout(tick, state.pageHoldDelay);
      };
      state.pageHoldTimer = setTimeout(tick, state.pageHoldDelay);
    };
    const onUp = () => {
      stopPageHold();
    };
    btn.addEventListener("pointerdown", onDown);
    btn.addEventListener("pointerup", onUp);
    btn.addEventListener("pointerleave", onUp);
    btn.addEventListener("pointercancel", onUp);
    btn.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  async function playCurrentPage() {
    if (!state.book || !state.audioReady) return;
    const page = state.page || 1;
    if (!state.pageAudioReady) {
      const ready = await readyCurrentPageAudio();
      if (!ready) {
        setStatus(
          els.playerStatus,
          "Speech service did not return audio. Press Play to try again.",
          true
        );
        updatePageNavEnabled();
        return;
      }
    }
    const data = await loadPageView(page);
    if (!data || data.empty) {
      setStatus(els.playerStatus, `Page ${page} has no text to read.`, true);
      return;
    }
    if (data.first_chunk == null) {
      if (!(data.page_speech || (data.text || "").trim())) {
        setStatus(els.playerStatus, `Page ${page} has text, but its audio is not linked yet.`, true);
        return;
      }
      await playPageSpeechPart(page, 0, { play: true });
      return;
    }
    // Always start from the beginning of the currently displayed page.
    state.pageSpeech = false;
    state.chunkIndex = data.first_chunk;
    updatePageNavEnabled();
    await ensureAudio(data.first_chunk, { play: true, offset: 0 });
  }

  async function continueReading() {
    if (!state.book) return;
    const offset = state.book.progress?.offset_seconds || 0;
    const index = state.book.progress?.chunk_index || 0;
    state.chunkIndex = index;
    requestServerPrefetch(index, PLAYBACK_LOOKAHEAD);
    warmUpcomingChunks(index + 1, UPCOMING_MEMORY);
    await ensureAudio(index, { play: true, offset });
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function waitForBookReady(bookId, title) {
    const started = Date.now();
    while (Date.now() - started < 15 * 60 * 1000) {
      const result = await api(`/api/books/${bookId}/process`, {
        method: "POST",
      });
      const status = result.status || result.book?.status || "processing";
      if (status === "ready" && result.book && (result.book.chunk_count || 0) > 0) {
        return result.book;
      }
      if (status === "error") {
        throw new Error(result.message || result.book?.error || "Text extraction failed");
      }
      const done = result.done_pages || 0;
      const total = result.total_pages || "?";
      const secs = Math.round((Date.now() - started) / 1000);
      setStatus(
        els.uploadStatus,
        `Extracting “${title || result.book?.title || "book"}”… ${done}/${total} pages (${secs}s)`
      );
      // Keep library badges in sync while long PDFs extract.
      if (secs === 1 || secs % 8 === 0) {
        refreshLibrary().catch(() => {});
      }
      await sleep(150);
    }
    throw new Error("Timed out while extracting text. Try again, or use a smaller file.");
  }

  async function uploadFile(file) {
    if (!file || state.uploading) return;
    if (file.size > MAX_UPLOAD_BYTES) {
      setStatus(
        els.uploadStatus,
        `File is too large (${formatBytes(file.size)}). Max upload size is ${formatBytes(MAX_UPLOAD_BYTES)}.`,
        true
      );
      els.file.value = "";
      return;
    }
    state.uploading = true;
    enablePlayer(false);
    showHome();
    setStatus(els.uploadStatus, "Uploading file…");

    const fd = new FormData();
    fd.append("file", file);
    fd.append("language", els.language.value);
    fd.append("voice", els.voice.value);
    fd.append("speed", speedOptionValue(currentSpeed()));

    try {
      const data = await api("/api/books/upload", { method: "POST", body: fd });
      const bookId = data.book?.id;
      if (!bookId) throw new Error("Upload did not return a book id");

      setStatus(els.uploadStatus, "Upload received — extracting text…");
      const readyBook = await waitForBookReady(bookId, data.book?.title || file.name);
      if ((readyBook.chunk_count || 0) <= 0) {
        throw new Error("Upload finished but no readable text was extracted.");
      }

      if (readyBook.language === "vi" || readyBook.language === "en") {
        els.language.value = readyBook.language;
        fillVoices(readyBook.language, { preferDefault: true });
        if (readyBook.voice) {
          els.voice.value = readyBook.voice;
        }
      }

      // Keep a copy in this browser (survives Render disk wipes / restarts).
      await persistBookToLocal(bookId, file);
      await loadBookData(readyBook.id);
      await rememberLocalBook();
      await refreshLibrary();
      showPlayer();
      enablePlayer(true);
      state.pageAudioReady = false;
      updatePageNavEnabled();
      try {
        const ready = await readyCurrentPageAudio();
        setStatus(
          els.uploadStatus,
          ready
            ? `Ready — “${readyBook.title}”`
            : `Book loaded, but page audio is not ready yet.`,
          !ready
        );
      } catch (prepErr) {
        console.warn("Opening audio prepare failed", prepErr);
        state.pageAudioReady = false;
        updatePageNavEnabled();
        setStatus(
          els.playerStatus,
          `Book ready, but audio prep failed: ${prepErr.message}.`,
          true
        );
      }
    } catch (err) {
      enablePlayer(false);
      setStatus(els.uploadStatus, err.message, true);
      refreshLibrary().catch(() => {});
    } finally {
      state.uploading = false;
      els.file.value = "";
    }
  }

  // Events
  els.language.addEventListener("change", () => {
    const lang = els.language.value === "auto" ? null : els.language.value;
    fillVoices(lang, { preferDefault: lang === "en" || lang === "vi" });
  });

  els.clearLibBtn.addEventListener("click", () =>
    clearLibrary().catch((e) => setStatus(els.uploadStatus, e.message, true))
  );

  els.backBtn.addEventListener("click", () => {
    stopPlayback();
    showHome();
    setStatus(els.uploadStatus, state.book ? `Library — “${state.book.title}” ready` : "");
    refreshLibrary().catch(console.error);
  });

  els.continueBtn.addEventListener("click", () => {
    if (!state.audioReady) return;
    continueReading().catch((e) => setStatus(els.playerStatus, e.message, true));
  });

  els.playPageBtn.addEventListener("click", () => {
    if (!state.audioReady) return;
    if (state.playing && !els.audio.paused && !els.audio.ended) {
      stopPlayback();
      setStatus(els.playerStatus, "Stopped — you can change pages now.");
      return;
    }
    playCurrentPage().catch((e) => setStatus(els.playerStatus, e.message, true));
  });

  bindHoldPageNav(els.pagePrevBtn, -1);
  bindHoldPageNav(els.pageNextBtn, 1);

  els.audio.addEventListener("timeupdate", () => {
    updateProgressUI();
    scheduleSave();
    const dur = els.audio.duration;
    const t = els.audio.currentTime;
    if (
      state.playing &&
      Number.isFinite(dur) &&
      dur > 0 &&
      dur - t < 1.25 &&
      state.chunkIndex + 1 < state.chunkCount
    ) {
      primeNextChunk(state.chunkIndex + 1);
    }
  });

  els.audio.addEventListener("pause", () => {
    if (state.ignorePause || state.advancing) return;
    if (els.audio.ended) return;
    setPlayStopUi(false);
    scheduleSave();
  });

  els.audio.addEventListener("ended", () => {
    const next = state.pageSpeech ? playNextPageSpeech() : playNextChunk();
    next.catch((e) => {
      setPlayStopUi(false);
      setStatus(els.playerStatus, friendlyAudioError(e), true);
    });
  });

  ["voice", "speed"].forEach((id) => {
    $(id).addEventListener("change", async () => {
      if (!state.book) return;
      stopPlayback();
      await saveProgress();
      revokePrimedNext();
      revokeSavedAudioUrls();
      clearPageSpeechUrls();
      clearPreparedChunkKeys();
      abortPrepare({ clearStatus: false });
      state.localAudioFillToken += 1;
      state.audioWorkerRunning = false;
      await hydrateLocalAudioReady();
      state.pageAudioReady = false;
      updatePageNavEnabled();
      setStatus(els.uploadStatus, "Voice/speed changed — preparing this page…");
      showPlayer();
      const ready = await readyCurrentPageAudio();
      setStatus(
        els.uploadStatus,
        ready
          ? `Voice/speed updated for “${state.book.title}”.`
          : "Could not rebuild this page’s audio.",
        !ready
      );
    });
  });

  ["dragenter", "dragover"].forEach((evt) => {
    els.drop.addEventListener(evt, (e) => {
      e.preventDefault();
      els.drop.classList.add("dragover");
    });
  });
  ["dragleave", "drop"].forEach((evt) => {
    els.drop.addEventListener(evt, (e) => {
      e.preventDefault();
      els.drop.classList.remove("dragover");
    });
  });
  els.drop.addEventListener("drop", (e) => {
    const file = e.dataTransfer?.files?.[0];
    if (file) {
      uploadFile(file).catch((err) => setStatus(els.uploadStatus, err.message, true));
    }
  });
  els.file.addEventListener("change", () => {
    const file = els.file.files?.[0];
    if (file) {
      uploadFile(file).catch((err) => setStatus(els.uploadStatus, err.message, true));
    }
  });

  window.addEventListener("beforeunload", () => {
    if (!state.book) return;
    const payload = JSON.stringify({
      chunk_index: state.chunkIndex,
      offset_seconds: els.audio.currentTime || 0,
      voice: els.voice.value,
      speed: currentSpeed(),
    });
    navigator.sendBeacon?.(
      `/api/books/${state.book.id}/progress`,
      new Blob([payload], { type: "application/json" })
    );
  });

  (async () => {
    try {
      showHome();
      setSpeedControl(els.speed.value || "1.0");
      await Promise.all([loadVersion(), loadVoices(), refreshLibrary()]);
    } catch (err) {
      setStatus(els.uploadStatus, err.message, true);
    }
  })();
})();
