(() => {
  "use strict";

  const state = {
    view: "live",
    filter: "all",
    query: "",
    status: "stopped",
    running: false,
    activeStartedAt: null,
    config: {},
    devices: [],
    sessionTracks: [],
    library: [],
    flacCount: 0,
    track: null,
    detailItem: null,
    lyrics: [],
    level: 0,
    peakHold: 0,
    peakHoldAt: 0,
    reducedMotion: false,
    lastSharedCover: null,
    lastSharedTitle: null,
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function esc(str) {
    const d = document.createElement("div");
    d.textContent = str == null ? "" : String(str);
    return d.innerHTML;
  }

  function fmtDur(sec) {
    const s = Math.max(0, Math.round(Number(sec) || 0));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }

  function fmtSize(bytes) {
    const n = Number(bytes) || 0;
    if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1).replace(".", ",")} MB`;
    if (n >= 1024) return `${Math.round(n / 1024)} KB`;
    return `${n} B`;
  }

  function motionAllowed() {
    if (state.reducedMotion) return false;
    return !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function withViewTransition(fn) {
    if (typeof document.startViewTransition === "function" && motionAllowed()) {
      return document.startViewTransition(fn);
    }
    fn();
    return null;
  }

  function toast(msg, kind = "info") {
    const stack = $("#toast-stack");
    const el = document.createElement("div");
    el.className = `toast ${kind === "ok" ? "is-ok" : kind === "err" ? "is-err" : ""}`;
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.transition = "opacity 200ms ease, transform 200ms ease";
      el.style.opacity = "0";
      el.style.transform = "translateY(-6px)";
      setTimeout(() => el.remove(), 220);
    }, 3200);
  }

  function confirmModal(title, body, okLabel = "Aceptar") {
    return new Promise((resolve) => {
      const dlg = $("#confirm-dialog");
      $("#confirm-title").textContent = title;
      $("#confirm-body").textContent = body;
      $("#confirm-ok").textContent = okLabel;
      const done = (val) => {
        dlg.close();
        $("#confirm-ok").removeEventListener("click", onOk);
        $("#confirm-cancel").removeEventListener("click", onCancel);
        dlg.removeEventListener("cancel", onCancel);
        resolve(val);
      };
      const onOk = () => done(true);
      const onCancel = () => done(false);
      $("#confirm-ok").addEventListener("click", onOk);
      $("#confirm-cancel").addEventListener("click", onCancel);
      dlg.addEventListener("cancel", onCancel);
      dlg.showModal();
    });
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  // --- Motion toggle ---
  function applyMotionPreference(reduced) {
    state.reducedMotion = Boolean(reduced);
    document.documentElement.dataset.motion = state.reducedMotion ? "reduced" : "full";
    $("#motion-label").textContent = state.reducedMotion ? "Motion: No" : "Motion: Sí";
    if (state.reducedMotion) resetDockTransforms();
  }

  // --- Render Status & Hero ---
  function renderStatus() {
    const pill = $("#status-pill");
    pill.dataset.state = state.status;
    const labels = {
      stopped: "Detenido",
      waiting: "En pausa",
      recording: "Grabando",
      ad: "Anuncio omitido",
    };
    $("#status-label").textContent = labels[state.status] || "Detenido";
    const toggle = $("#btn-toggle");
    toggle.dataset.running = String(state.running);
    $("#toggle-label").textContent = state.running ? "Detener grabación" : "Iniciar grabación";
    if (state.status !== "recording") $("#status-timer").textContent = "";
  }

  function renderHeroTrack() {
    const t = state.track;
    const cover = $("#hero-cover");
    const ph = $("#hero-cover-placeholder");
    const ambient = $("#hero-ambient");
    if (!t) {
      $("#hero-title").textContent = "Sin pista activa";
      $("#hero-sub").textContent = state.running
        ? "Escuchando. Dale al play en Spotify para empezar a capturar."
        : "Pulsa «Iniciar grabación» y dale al play en Spotify para aislar y guardar cada canción.";
      cover.classList.add("hidden");
      ph.classList.remove("hidden");
      ambient.style.backgroundImage = "none";
      ambient.style.opacity = "0";
      return;
    }
    $("#hero-title").textContent = t.title || "Sin título";
    const subParts = [t.artist, t.album].filter(Boolean);
    $("#hero-sub").textContent = subParts.join(" · ") || (t.is_ad ? "" : t.app_id || "Sesión SMTC activa");
    if (t.artwork_url) {
      cover.src = t.artwork_url;
      cover.classList.remove("hidden");
      ph.classList.add("hidden");
      ambient.style.backgroundImage = `url("${t.artwork_url}")`;
      ambient.style.opacity = "0.24";
    } else {
      cover.classList.add("hidden");
      ph.classList.remove("hidden");
      ambient.style.backgroundImage = "none";
      ambient.style.opacity = "0";
    }
  }

  function renderProfileChips() {
    const c = state.config || {};
    const chips = [
      { text: `${(c.audio_format || "opus").toUpperCase()}`, cls: "is-green" },
      { text: c.isolate_app ? `Aislado: ${c.app_filter || "Spotify"}` : "Endpoint completo", cls: c.isolate_app ? "is-green" : "" },
      { text: `Dedupe: ${c.dedupe || "smart"}` },
      { text: `Pre-buffer: ${c.prebuffer_s ?? 1.2} s` },
    ];
    if (c.download_lyrics) chips.push({ text: "Letras .lrc" });
    if (c.replaygain) chips.push({ text: "ReplayGain" });
    if (c.organize_library) chips.push({ text: "Artista/Álbum" });
    $("#profile-chips").innerHTML = chips
      .map((ch) => `<span class="chip ${ch.cls || ""}">${esc(ch.text)}</span>`)
      .join("");
  }

  function badgeForStatus(status, complete) {
    if (status === "recording") return `<span class="badge rec">Grabando</span>`;
    if (status === "duplicate") return `<span class="badge warn">Duplicado</span>`;
    if (status === "incomplete" || complete === false) return `<span class="badge warn">Incompleta</span>`;
    if (status === "complete" || complete === true) return `<span class="badge ok">✓ Completa</span>`;
    if (status === "saved") return `<span class="badge ok">Guardada</span>`;
    if (status === "ad") return `<span class="badge warn">Anuncio</span>`;
    if (status) return `<span class="badge">${esc(status)}</span>`;
    return "";
  }

  function renderSessionList() {
    const wrap = $("#session-list");
    const list = state.sessionTracks || [];
    $("#session-count").textContent = `${list.length} pista${list.length === 1 ? "" : "s"}`;
    if (!list.length) {
      wrap.innerHTML = `
        <div class="empty-state">
          <p>Todavía no has capturado ninguna pista en esta sesión.</p>
          <span class="empty-hint">Cada canción aparecerá aquí con su estado, duración y metadatos en tiempo real.</span>
        </div>`;
      return;
    }
    wrap.innerHTML = list
      .map((it) => {
        const cov = it.artwork_url
          ? `<img class="cover-img" src="${esc(it.artwork_url)}" alt="" />`
          : `<div class="cover-placeholder" style="font-size:16px">♪</div>`;
        const extra = [it.provider, ...(it.extras || [])].filter(Boolean).join(" · ");
        return `
          <button class="track-row" type="button" data-session-id="${esc(it.id)}">
            <div class="cover-frame row-cover">${cov}</div>
            <div class="row-info">
              <div class="row-title">${esc(it.title)}</div>
              <div class="row-sub">${esc([it.artist, extra].filter(Boolean).join(" · ") || "—")}</div>
            </div>
            <div class="row-badges">${badgeForStatus(it.status, it.complete)}</div>
            <div class="row-dur">${it.status === "recording" ? "…" : fmtDur(it.duration_s)}</div>
          </button>`;
      })
      .join("");
  }

  function filteredLibrary() {
    const q = state.query.trim().toLowerCase();
    return (state.library || []).filter((it) => {
      const isInc = Boolean(it.in_incomplete_dir || it.complete === false);
      if (state.filter === "complete" && isInc) return false;
      if (state.filter === "incomplete" && !isInc) return false;
      if (q) {
        const hay = `${it.artist} ${it.title} ${it.album} ${it.genre}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function renderLibrary() {
    const items = filteredLibrary();
    const totalBytes = items.reduce((a, b) => a + (b.size_bytes || 0), 0);
    $("#lib-stats").textContent = `${items.length} pista${items.length === 1 ? "" : "s"} · ${fmtSize(totalBytes)}`;
    const grid = $("#lib-grid");
    if (!items.length) {
      grid.innerHTML = `
        <div class="empty-state" style="grid-column:1/-1">
          <p>No hay pistas que coincidan con este filtro.</p>
          <span class="empty-hint">Prueba a limpiar la búsqueda o graba algo nuevo desde «En directo».</span>
        </div>`;
      return;
    }
    grid.innerHTML = items
      .map((it) => {
        const cov = it.artwork_url
          ? `<img class="cover-img" src="${esc(it.artwork_url)}" alt="" />`
          : `<div class="cover-placeholder">♪</div>`;
        const isInc = Boolean(it.in_incomplete_dir || it.complete === false);
        const badges = [];
        if (isInc) badges.push(`<span class="badge warn">Incompleta</span>`);
        else if (it.complete === true) badges.push(`<span class="badge ok">✓</span>`);
        if (it.has_lyrics) badges.push(`<span class="badge">LRC</span>`);
        if (it.format) badges.push(`<span class="badge">${esc(it.format.toUpperCase())}</span>`);
        return `
          <button class="lib-card" type="button" data-lib-rel="${esc(it.rel)}">
            <div class="cover-frame lib-cover">${cov}</div>
            <div class="lib-card-title">${esc(it.title)}</div>
            <div class="lib-card-sub">${esc(it.artist)}${it.album ? ` · ${esc(it.album)}` : ""}</div>
            <div class="lib-card-foot">
              <span class="row-badges">${badges.join("")}</span>
              <span class="lib-card-dur">${fmtDur(it.duration_s)}</span>
            </div>
          </button>`;
      })
      .join("");
  }

  function renderDevices() {
    const sel = $("#set-device");
    const cur = state.config.device || "";
    const opts = [`<option value="">Por defecto del sistema</option>`];
    for (const d of state.devices || []) {
      const def = d.is_default ? " [default]" : "";
      opts.push(`<option value="${esc(String(d.index))}">[${d.index}] ${esc(d.name)}${def}</option>`);
    }
    sel.innerHTML = opts.join("");
    sel.value = cur ? String(cur) : "";
    syncDeviceDisabled();
  }

  function syncDeviceDisabled() {
    const isolate = $("#set-isolate").checked;
    const app = $("#set-app").value.trim();
    const disabled = isolate && Boolean(app);
    $("#set-device").disabled = disabled;
    $("#btn-refresh-devices").disabled = disabled;
  }

  function renderSettings() {
    const c = state.config || {};
    $("#set-app").value = c.app_filter || "Spotify";
    $("#set-isolate").checked = Boolean(c.isolate_app);
    $("#set-out-dir").value = c.out_dir || "";
    $("#set-format").value = c.audio_format || "opus";
    $("#set-dedupe").value = c.dedupe || "smart";
    $("#set-prebuffer").value = c.prebuffer_s ?? 1.2;
    $("#set-trim").checked = Boolean(c.trim_silence);
    $("#set-seek-split").checked = Boolean(c.split_on_seek);
    $("#set-skip-ads").checked = Boolean(c.skip_ads);
    $("#set-sep-inc").checked = Boolean(c.separate_incomplete);
    $("#set-organize").checked = Boolean(c.organize_library);
    $("#set-enrich").checked = Boolean(c.enrich);
    $("#set-artwork").checked = Boolean(c.download_artwork);
    $("#set-lyrics").checked = Boolean(c.download_lyrics);
    $("#set-tags").checked = Boolean(c.embed_tags);
    $("#set-replaygain").checked = Boolean(c.replaygain);
    $("#set-playlists").checked = Boolean(c.generate_playlists);
    $("#set-auto-rec").checked = Boolean(c.auto_start_recording);
    $("#set-startup").checked = Boolean(c.start_with_windows);
    $("#set-reduced-motion").checked = Boolean(c.reduced_motion);
    applyMotionPreference(Boolean(c.reduced_motion));
    renderDevices();
    renderProfileChips();
  }

  // --- Navigation (Crossfade) ---
  function switchView(name) {
    if (name === state.view) return;
    withViewTransition(() => {
      state.view = name;
      $$(".view").forEach((v) => v.classList.toggle("is-active", v.dataset.view === name));
      $$(".dock-item[data-nav]").forEach((b) => b.classList.toggle("is-active", b.dataset.nav === name));
      $("#workspace").scrollTop = 0;
    });
  }

  // --- Detail Overlay + Player + Shared Element + Blur ---
  function parseLrc(text) {
    if (!text) return [];
    const lines = [];
    const re = /\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\](.*)/;
    for (const raw of text.split(/\r?\n/)) {
      const m = raw.match(re);
      if (!m) continue;
      const min = Number(m[1]);
      const sec = Number(m[2]);
      const msRaw = m[3] || "0";
      const frac = Number(msRaw) / Math.pow(10, msRaw.length);
      const txt = m[4].trim();
      if (txt) lines.push({ time: min * 60 + sec + frac, text: txt });
    }
    lines.sort((a, b) => a.time - b.time);
    return lines;
  }

  function clearSharedClasses() {
    if (state.lastSharedCover) state.lastSharedCover.classList.remove("is-shared-cover");
    if (state.lastSharedTitle) state.lastSharedTitle.classList.remove("is-shared-title");
    $("#detail-cover-wrap").classList.remove("is-shared-cover");
    $("#detail-title").classList.remove("is-shared-title");
    state.lastSharedCover = null;
    state.lastSharedTitle = null;
  }

  async function openDetail(item, sourceEl) {
    if (!item) return;
    clearSharedClasses();
    const srcCover = sourceEl ? sourceEl.querySelector(".cover-frame") : null;
    const srcTitle = sourceEl ? sourceEl.querySelector(".lib-card-title, .row-title") : null;
    if (srcCover) srcCover.classList.add("is-shared-cover");
    if (srcTitle) srcTitle.classList.add("is-shared-title");
    state.lastSharedCover = srcCover;
    state.lastSharedTitle = srcTitle;

    const applyOpen = () => {
      if (srcCover) srcCover.classList.remove("is-shared-cover");
      if (srcTitle) srcTitle.classList.remove("is-shared-title");
      $("#detail-cover-wrap").classList.add("is-shared-cover");
      $("#detail-title").classList.add("is-shared-title");

      state.detailItem = item;
      $("#detail-title").textContent = item.title || "Sin título";
      $("#detail-sub").textContent = [item.artist, item.album].filter(Boolean).join(" · ") || "—";
      $("#detail-eyebrow").textContent = item.in_incomplete_dir || item.complete === false ? "Pista incompleta" : "Pista guardada";

      const dc = $("#detail-cover");
      const dph = $("#detail-cover-placeholder");
      if (item.artwork_url) {
        dc.src = item.artwork_url;
        dc.classList.remove("hidden");
        dph.classList.add("hidden");
      } else {
        dc.classList.add("hidden");
        dph.classList.remove("hidden");
      }

      const chips = [];
      if (item.format) chips.push(`<span class="chip is-green">${esc(item.format.toUpperCase())}</span>`);
      if (item.year) chips.push(`<span class="chip">${esc(item.year)}</span>`);
      if (item.genre) chips.push(`<span class="chip">${esc(item.genre)}</span>`);
      if (item.size_bytes) chips.push(`<span class="chip">${fmtSize(item.size_bytes)}</span>`);
      if (item.provider) chips.push(`<span class="chip">${esc(item.provider)}</span>`);
      $("#detail-chips").innerHTML = chips.join("");

      const audio = $("#detail-audio");
      audio.pause();
      if (item.audio_url) {
        audio.src = item.audio_url;
        audio.load();
      } else {
        audio.removeAttribute("src");
      }
      $("#player-seek").value = "0";
      $("#player-cur").textContent = "00:00";
      $("#player-dur").textContent = fmtDur(item.duration_s);
      updatePlayIcons(false);

      $("#detail-overlay").classList.remove("hidden");
      $("#app-shell").classList.add("is-blurred");
    };

    const vt = withViewTransition(applyOpen);
    if (vt && vt.finished) {
      vt.finished.finally(() => {
        $("#detail-cover-wrap").classList.remove("is-shared-cover");
        $("#detail-title").classList.remove("is-shared-title");
      });
    } else {
      $("#detail-cover-wrap").classList.remove("is-shared-cover");
      $("#detail-title").classList.remove("is-shared-title");
    }

    // Cargar letras .lrc si hay
    state.lyrics = [];
    $("#lyrics-lines").innerHTML = "";
    $("#lyrics-empty").classList.remove("hidden");
    const relForLyrics = item.lrc_rel || item.rel;
    if (relForLyrics) {
      try {
        const res = await api(`/api/lyrics?rel=${encodeURIComponent(relForLyrics)}`);
        if (res.synced && state.detailItem && state.detailItem.id === item.id) {
          state.lyrics = parseLrc(res.synced);
          if (state.lyrics.length) {
            $("#lyrics-empty").classList.add("hidden");
            $("#lyrics-lines").innerHTML = state.lyrics
              .map((l, i) => `<div class="lyric-line" data-idx="${i}">${esc(l.text)}</div>`)
              .join("");
          }
        }
      } catch {}
    }
  }

  function closeDetail() {
    const audio = $("#detail-audio");
    audio.pause();
    withViewTransition(() => {
      $("#detail-overlay").classList.add("hidden");
      $("#app-shell").classList.remove("is-blurred");
      state.detailItem = null;
      clearSharedClasses();
    });
  }

  function updatePlayIcons(playing) {
    $("#icon-play").classList.toggle("hidden", playing);
    $("#icon-pause").classList.toggle("hidden", !playing);
  }

  // --- Dock Magnification (Gaussian + desplazamiento repelente sin solapamiento) ---
  const dock = $("#dock");
  const dockItems = $$(".dock-item");
  const dockTargets = dockItems.map(() => 0);
  const dockCurrent = dockItems.map(() => 0);
  let dockRaf = 0;
  let hoveredIdx = -1;

  function setHoveredDock(idx) {
    if (idx === hoveredIdx) return;
    if (hoveredIdx >= 0 && dockItems[hoveredIdx]) {
      dockItems[hoveredIdx].classList.remove("is-hovered");
    }
    hoveredIdx = idx;
    if (hoveredIdx >= 0 && dockItems[hoveredIdx]) {
      dockItems[hoveredIdx].classList.add("is-hovered");
    }
  }

  function resetDockTransforms() {
    dockTargets.fill(0);
    dockCurrent.fill(0);
    setHoveredDock(-1);
    dockItems.forEach((el) => (el.style.transform = ""));
  }

  function stepDock() {
    let active = false;
    const extras = new Array(dockItems.length);
    const padFactor = 1.25; // espacio extra al expandirse los vecinos
    let totalExtra = 0;
    for (let i = 0; i < dockItems.length; i++) {
      dockCurrent[i] += (dockTargets[i] - dockCurrent[i]) * 0.24;
      if (Math.abs(dockTargets[i] - dockCurrent[i]) > 0.002) active = true;
      else dockCurrent[i] = dockTargets[i];
      const baseW = dockItems[i].offsetWidth || 48;
      const ex = baseW * 0.34 * dockCurrent[i] * padFactor;
      extras[i] = ex;
      totalExtra += ex;
    }

    let acc = 0;
    for (let i = 0; i < dockItems.length; i++) {
      const v = dockCurrent[i];
      const shiftX = acc + extras[i] / 2 - totalExtra / 2;
      acc += extras[i];
      if (v > 0.001 || Math.abs(shiftX) > 0.1) {
        const scale = 1 + 0.34 * v;
        const liftY = -8 * v;
        dockItems[i].style.transform = `translate3d(${shiftX.toFixed(2)}px, ${liftY.toFixed(2)}px, 0) scale(${scale.toFixed(3)})`;
      } else {
        dockItems[i].style.transform = "";
      }
    }
    dockRaf = active ? requestAnimationFrame(stepDock) : 0;
  }

  if (window.matchMedia("(hover: hover) and (pointer: fine)").matches) {
    dock.addEventListener("pointermove", (e) => {
      const dockLeft = dock.getBoundingClientRect().left;
      let bestIdx = -1;
      let bestDist = Infinity;
      const sigma = 64;

      dockItems.forEach((el, i) => {
        // offsetLeft / offsetWidth ignoran transforms -> sin jitter ni saltos
        const cx = dockLeft + el.offsetLeft + el.offsetWidth / 2;
        const dist = Math.abs(e.clientX - cx);
        if (dist < bestDist) {
          bestDist = dist;
          bestIdx = i;
        }
        dockTargets[i] = motionAllowed() ? Math.exp(-(dist * dist) / (2 * sigma * sigma)) : 0;
      });

      setHoveredDock(bestDist < 38 ? bestIdx : -1);
      if (motionAllowed() && !dockRaf) dockRaf = requestAnimationFrame(stepDock);
    });
    dock.addEventListener("pointerleave", () => {
      setHoveredDock(-1);
      dockTargets.fill(0);
      if (!dockRaf) dockRaf = requestAnimationFrame(stepDock);
    });
  }

  // --- VU Meter & Timer loop ---
  function tickVisuals() {
    const now = performance.now();
    state.level *= 0.86;
    if (state.level < 0.004) state.level = 0;
    if (state.level >= state.peakHold) {
      state.peakHold = state.level;
      state.peakHoldAt = now;
    } else if (now - state.peakHoldAt > 750) {
      state.peakHold *= 0.92;
    }
    $("#vu-fill").style.transform = `scaleX(${Math.min(1, state.level).toFixed(4)})`;
    const peakEl = $("#vu-peak");
    const trackW = peakEl.parentElement.clientWidth || 1;
    peakEl.style.opacity = state.peakHold > 0.02 ? "1" : "0";
    peakEl.style.transform = `translateX(${Math.min(trackW - 3, trackW * state.peakHold).toFixed(1)}px)`;

    if (state.status === "recording" && state.activeStartedAt) {
      const elapsed = Date.now() / 1000 - state.activeStartedAt;
      $("#status-timer").textContent = fmtDur(elapsed);
    }
    requestAnimationFrame(tickVisuals);
  }

  // --- Actions ---
  async function saveSetting(patch, silent = true) {
    try {
      const res = await api("/api/settings", { method: "POST", body: JSON.stringify(patch) });
      state.config = res.config;
      renderProfileChips();
      if (!silent) toast("Ajuste guardado", "ok");
    } catch (err) {
      toast(`Error guardando ajuste: ${err.message}`, "err");
    }
  }

  async function refreshLibrary() {
    try {
      const res = await api("/api/library");
      state.library = res.items || [];
      state.flacCount = res.flac_count || 0;
      renderLibrary();
    } catch {}
  }

  async function runMaintenanceAction() {
    let convertTo = null;
    if (state.flacCount > 0) {
      const yes = await confirmModal(
        "Convertir FLAC antiguos",
        `Hay ${state.flacCount} archivo(s) .flac en tu biblioteca. ¿Quieres convertirlos también a Opus (~190 kbps)?`,
        "Convertir a Opus"
      );
      if (yes) convertTo = "opus";
    }
    const res = await api("/api/maintenance", { method: "POST", body: JSON.stringify({ convert_to: convertTo }) });
    if (res.ok) toast("Repasando biblioteca…");
    else toast("Ya hay un repaso en curso");
  }

  async function runExportAction() {
    toast("Elige la carpeta destino…");
    const res = await api("/api/export", { method: "POST", body: JSON.stringify({}) });
    if (res.cancelled) return;
    if (res.ok) toast(`Exportando música limpia a ${res.dest}…`);
    else toast("Ya hay una exportación en curso");
  }

  // --- SSE ---
  function connectEvents() {
    const es = new EventSource("/api/events");
    es.addEventListener("state", (e) => {
      const d = JSON.parse(e.data);
      state.status = d.state;
      state.running = d.running;
      state.activeStartedAt = d.active_started_at;
      if (d.source_label !== undefined) $("#source-badge").textContent = d.source_label || "";
      renderStatus();
    });
    es.addEventListener("capture_status", (e) => {
      const d = JSON.parse(e.data);
      $("#source-badge").textContent = d.source_label || "";
    });
    es.addEventListener("track", (e) => {
      state.track = JSON.parse(e.data);
      renderHeroTrack();
    });
    es.addEventListener("level", (e) => {
      const d = JSON.parse(e.data);
      if (d.peak > state.level) state.level = d.peak;
    });
    es.addEventListener("segment_open", (e) => {
      const seg = JSON.parse(e.data);
      state.sessionTracks = [seg, ...state.sessionTracks.filter((x) => x.id !== seg.id)];
      renderSessionList();
    });
    es.addEventListener("segment_close", (e) => {
      const seg = JSON.parse(e.data);
      const found = state.sessionTracks.find((x) => x.id === seg.id);
      if (found) Object.assign(found, seg);
      renderSessionList();
    });
    es.addEventListener("segment_saved", (e) => {
      const seg = JSON.parse(e.data);
      const found = state.sessionTracks.find((x) => x.id === seg.id);
      if (found) Object.assign(found, seg);
      renderSessionList();
      refreshLibrary();
    });
    es.addEventListener("segment_discarded", (e) => {
      const d = JSON.parse(e.data);
      if (d.reason === "duplicate") {
        const found = state.sessionTracks.find((x) => x.id === d.id);
        if (found) found.status = "duplicate";
        toast("Duplicado omitido (ya existe completa)");
      } else {
        state.sessionTracks = state.sessionTracks.filter((x) => x.id !== d.id);
      }
      renderSessionList();
    });
    es.addEventListener("enriched", (e) => {
      const d = JSON.parse(e.data);
      const found = state.sessionTracks.find((x) => x.id === d.id);
      if (found) Object.assign(found, d);
      renderSessionList();
      refreshLibrary();
    });
    es.addEventListener("config", (e) => {
      state.config = JSON.parse(e.data);
      renderProfileChips();
    });
    es.addEventListener("library_changed", () => refreshLibrary());
    es.addEventListener("maint_done", (e) => {
      const s = JSON.parse(e.data);
      toast(`Repaso listo: ${s.enriched} enriq. · ${s.converted} conv. · ${s.tagged} tags · ${s.errors} err.`, "ok");
      refreshLibrary();
    });
    es.addEventListener("export_done", (e) => {
      const s = JSON.parse(e.data);
      toast(`Exportadas ${s.copied} pistas (+ ${s.lrc_copied} letras) a ${s.dest}`, "ok");
    });
    es.addEventListener("error", (e) => {
      if (e.data) {
        try { toast(JSON.parse(e.data).message || "Error", "err"); } catch {}
      }
    });
  }

  // --- Wire Events ---
  function bindUI() {
    $("#btn-toggle").addEventListener("click", async () => {
      try {
        if (state.running) {
          await api("/api/session/stop", { method: "POST" });
        } else {
          await api("/api/session/start", { method: "POST" });
        }
      } catch (err) {
        toast(`No se pudo cambiar el estado: ${err.message}`, "err");
      }
    });

    $("#btn-motion").addEventListener("click", () => {
      const next = !state.reducedMotion;
      applyMotionPreference(next);
      $("#set-reduced-motion").checked = next;
      saveSetting({ reduced_motion: next }, true);
      toast(next ? "Animaciones reducidas" : "Animaciones activadas");
    });

    // Dock
    $$(".dock-item[data-nav]").forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.nav)));
    dock.addEventListener("click", (e) => {
      const act = e.target.closest("[data-action]");
      if (!act) return;
      if (act.dataset.action === "folder") api("/api/folder/open", { method: "POST" });
      if (act.dataset.action === "export") runExportAction();
      if (act.dataset.action === "tray") api("/api/window/tray", { method: "POST" });
    });

    // Library controls
    $("#lib-search").addEventListener("input", (e) => {
      state.query = e.target.value;
      renderLibrary();
    });
    $$(".seg-btn").forEach((btn) =>
      btn.addEventListener("click", () => {
        if (btn.dataset.filter === state.filter) return;
        withViewTransition(() => {
          state.filter = btn.dataset.filter;
          $$(".seg-btn").forEach((b) => {
            const on = b.dataset.filter === state.filter;
            b.classList.toggle("is-active", on);
            b.setAttribute("aria-selected", String(on));
          });
          renderLibrary();
        });
      })
    );
    $("#btn-maint").addEventListener("click", runMaintenanceAction);
    $("#btn-export").addEventListener("click", runExportAction);

    // Click rows/cards → Detail (Shared element)
    $("#session-list").addEventListener("click", (e) => {
      const row = e.target.closest("[data-session-id]");
      if (!row) return;
      const seg = state.sessionTracks.find((x) => x.id === row.dataset.sessionId);
      if (seg && seg.audio_url) {
        const libMatch = state.library.find((l) => l.id === seg.id) || seg;
        openDetail(libMatch, row);
      }
    });
    $("#lib-grid").addEventListener("click", (e) => {
      const card = e.target.closest("[data-lib-rel]");
      if (!card) return;
      const item = state.library.find((x) => x.rel === card.dataset.libRel);
      if (item) openDetail(item, card);
    });

    // Detail & Player
    $("#detail-close").addEventListener("click", closeDetail);
    $("#detail-overlay").addEventListener("click", (e) => {
      if (e.target.id === "detail-overlay") closeDetail();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !$("#detail-overlay").classList.contains("hidden")) closeDetail();
    });
    $("#detail-reveal").addEventListener("click", () => {
      if (!state.detailItem) return;
      api("/api/library/reveal", { method: "POST", body: JSON.stringify({ rel: state.detailItem.audio_rel || state.detailItem.rel }) });
    });
    $("#detail-delete").addEventListener("click", async () => {
      if (!state.detailItem || !state.detailItem.rel) return;
      const ok = await confirmModal(
        "Borrar pista",
        `¿Eliminar «${state.detailItem.artist} — ${state.detailItem.title}» (audio, JSON, portada y .lrc)?`,
        "Borrar"
      );
      if (!ok) return;
      try {
        await api("/api/library/delete", { method: "POST", body: JSON.stringify({ rel: state.detailItem.rel }) });
        closeDetail();
        refreshLibrary();
        toast("Pista eliminada", "ok");
      } catch (err) {
        toast(`No se pudo borrar: ${err.message}`, "err");
      }
    });

    const audio = $("#detail-audio");
    $("#player-toggle").addEventListener("click", () => {
      if (audio.paused) audio.play().catch(() => {});
      else audio.pause();
    });
    audio.addEventListener("play", () => updatePlayIcons(true));
    audio.addEventListener("pause", () => updatePlayIcons(false));
    audio.addEventListener("ended", () => updatePlayIcons(false));
    audio.addEventListener("loadedmetadata", () => {
      if (isFinite(audio.duration)) $("#player-dur").textContent = fmtDur(audio.duration);
    });
    audio.addEventListener("timeupdate", () => {
      if (isFinite(audio.duration) && audio.duration > 0) {
        $("#player-seek").value = String((audio.currentTime / audio.duration) * 100);
      }
      $("#player-cur").textContent = fmtDur(audio.currentTime);
      if (state.lyrics.length) {
        let activeIdx = -1;
        for (let i = 0; i < state.lyrics.length; i++) {
          if (state.lyrics[i].time <= audio.currentTime + 0.15) activeIdx = i;
          else break;
        }
        $$(".lyric-line").forEach((el, i) => {
          const on = i === activeIdx;
          if (on && !el.classList.contains("is-active")) {
            el.scrollIntoView({ block: "nearest", behavior: motionAllowed() ? "smooth" : "auto" });
          }
          el.classList.toggle("is-active", on);
        });
      }
    });
    $("#player-seek").addEventListener("input", (e) => {
      if (isFinite(audio.duration) && audio.duration > 0) {
        audio.currentTime = (Number(e.target.value) / 100) * audio.duration;
      }
    });
    $("#player-vol").addEventListener("input", (e) => {
      audio.volume = Number(e.target.value);
    });

    // Settings bindings
    $("#btn-refresh-devices").addEventListener("click", async () => {
      state.devices = await api("/api/devices");
      renderDevices();
      toast("Dispositivos actualizados");
    });
    $("#btn-pick-dir").addEventListener("click", async () => {
      const res = await api("/api/folder/pick", { method: "POST", body: JSON.stringify({}) });
      if (res.ok && res.path) {
        $("#set-out-dir").value = res.path;
        await saveSetting({ out_dir: res.path }, false);
        refreshLibrary();
      }
    });
    $("#btn-open-dir").addEventListener("click", () => api("/api/folder/open", { method: "POST" }));

    const boolMap = {
      "set-isolate": "isolate_app",
      "set-trim": "trim_silence",
      "set-seek-split": "split_on_seek",
      "set-skip-ads": "skip_ads",
      "set-sep-inc": "separate_incomplete",
      "set-organize": "organize_library",
      "set-enrich": "enrich",
      "set-artwork": "download_artwork",
      "set-lyrics": "download_lyrics",
      "set-tags": "embed_tags",
      "set-replaygain": "replaygain",
      "set-playlists": "generate_playlists",
      "set-auto-rec": "auto_start_recording",
      "set-startup": "start_with_windows",
      "set-reduced-motion": "reduced_motion",
    };
    Object.entries(boolMap).forEach(([id, key]) => {
      $(`#${id}`).addEventListener("change", (e) => {
        if (key === "isolate_app") syncDeviceDisabled();
        if (key === "reduced_motion") applyMotionPreference(e.target.checked);
        saveSetting({ [key]: e.target.checked }, false);
      });
    });
    $("#set-app").addEventListener("change", (e) => {
      syncDeviceDisabled();
      saveSetting({ app_filter: e.target.value.trim() }, false);
    });
    $("#set-device").addEventListener("change", (e) => saveSetting({ device: e.target.value || null }, false));
    $("#set-format").addEventListener("change", (e) => saveSetting({ audio_format: e.target.value }, false));
    $("#set-dedupe").addEventListener("change", (e) => saveSetting({ dedupe: e.target.value }, false));
    $("#set-prebuffer").addEventListener("change", (e) => saveSetting({ prebuffer_s: Number(e.target.value) }, false));
  }

  async function init() {
    bindUI();
    try {
      const snap = await api("/api/state");
      $("#app-version").textContent = `v${snap.version}`;
      state.status = snap.state;
      state.running = snap.running;
      state.activeStartedAt = snap.active_started_at;
      state.config = snap.config || {};
      state.devices = snap.devices || [];
      state.sessionTracks = snap.session_tracks || [];
      state.library = snap.library || [];
      state.flacCount = snap.flac_count || 0;
      state.track = snap.track;
      $("#source-badge").textContent = snap.source_label || "";

      renderSettings();
      renderStatus();
      renderHeroTrack();
      renderSessionList();
      renderLibrary();
    } catch (err) {
      toast(`Error cargando estado: ${err.message}`, "err");
    }
    connectEvents();
    requestAnimationFrame(tickVisuals);
  }

  init();
})();
