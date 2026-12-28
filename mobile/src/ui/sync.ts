import { bridge } from "../bridge";
import { renderQrSvg } from "../qr";
import type { LocalTrack, RemoteManifest, RemoteTrack, ShareServerStatus, SyncProgressEvent } from "../types";
import { esc, fingerprint, fmtDur, fmtSize, parseSyncUri, toast } from "../util";
import { groupByAlbum, groupByArtist } from "./library";

const DEVICE_NAME_KEY = "spotifree_device_name";

export interface SyncViewCallbacks {
  getTracks: () => LocalTrack[];
  onLibraryUpdated: () => Promise<void>;
}

export class SyncView {
  private container: HTMLElement;
  private cb: SyncViewCallbacks;
  private url = "";
  private token = "";
  private manifest: RemoteManifest | null = null;
  private selectedIds = new Set<string>();
  private syncing = false;
  private progress: SyncProgressEvent | null = null;

  constructor(container: HTMLElement, cb: SyncViewCallbacks) {
    this.container = container;
    this.cb = cb;
    this.render();
  }

  public onSyncProgress(ev: SyncProgressEvent): void {
    this.progress = ev;
    if (ev.phase === "done" || ev.phase === "cancelled") {
      this.syncing = false;
      this.cb.onLibraryUpdated();
      if (ev.phase === "done") {
        toast(`Descargadas ${ev.downloaded ?? 0} pista(s)${ev.failed ? ` (${ev.failed} fallaron)` : ""}`, "ok");
      } else {
        toast("Sincronización cancelada");
      }
    }
    this.renderProgressOnly();
  }

  private isAlreadyLocal(rt: RemoteTrack): boolean {
    const locals = this.cb.getTracks();
    const fp = rt.fingerprint || fingerprint(rt.artist, rt.title);
    return locals.some((l) => l.id === rt.id || (fp !== "::" && l.fingerprint === fp));
  }

  private async handleScanned(raw: string): Promise<void> {
    const parsed = parseSyncUri(raw);
    if (!parsed) {
      toast("Ese código no parece de Spotifree", "err");
      return;
    }
    this.url = parsed.url;
    this.token = parsed.token;
    try {
      toast("Conectando…");
      const m = await bridge.fetchManifest(parsed.url, parsed.token);
      this.manifest = m;
      this.selectedIds = new Set(m.tracks.filter((t) => !this.isAlreadyLocal(t)).map((t) => t.id));
      this.progress = null;
      this.render();
      toast(`Conectado a ${m.sender_name}`, "ok");
    } catch (err) {
      toast(`No se pudo conectar: ${(err as Error).message}`, "err");
    }
  }

  private renderProgressOnly(): void {
    const wrap = this.container.querySelector("#sync-progress-wrap");
    if (!wrap) return;
    if (!this.progress || (!this.syncing && this.progress.phase !== "done")) {
      wrap.innerHTML = "";
      return;
    }
    const p = this.progress;
    const ratio = p.total > 0 ? Math.min(1, p.index / p.total) : 0;
    const label =
      p.phase === "done"
        ? `¡Listo! ${p.downloaded ?? 0} descargada(s)${p.failed ? ` · ${p.failed} error(es)` : ""}`
        : `Descargando ${p.index}/${p.total} — ${p.artist ? `${p.artist} · ` : ""}${p.title || ""}`;
    wrap.innerHTML = `
      <div class="progress-card">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <strong style="font-size:13px">${esc(label)}</strong>
          ${this.syncing ? `<button class="soft-btn" type="button" data-cancel-sync="true" style="min-height:32px;padding:4px 10px">Cancelar</button>` : ""}
        </div>
        <div class="progress-track">
          <div class="progress-fill" style="transform:scaleX(${ratio.toFixed(4)})"></div>
        </div>
      </div>
    `;
    wrap.querySelector("[data-cancel-sync]")?.addEventListener("click", () => bridge.cancelSync());
  }

  public render(): void {
    const m = this.manifest;
    let bodyHtml = "";

    if (m) {
      const newCount = m.tracks.filter((t) => !this.isAlreadyLocal(t)).length;
      const selBytes = m.tracks.filter((t) => this.selectedIds.has(t.id)).reduce((a, b) => a + (b.size_bytes || 0), 0);

      bodyHtml = `
        <div class="card-panel">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px">
            <div>
              <span class="eyebrow">Conectado a</span>
              <h3 style="margin:2px 0 0;font-size:16px">${esc(m.sender_name)}</h3>
            </div>
            <span class="chip is-green">${m.tracks.length} pistas</span>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">
            <button class="soft-btn" type="button" data-sel="new">Solo nuevas (${newCount})</button>
            <button class="soft-btn" type="button" data-sel="all">Todas (${m.tracks.length})</button>
            <button class="soft-btn" type="button" data-sel="none">Ninguna</button>
          </div>
          <div class="check-list">
            ${m.tracks
              .map((t) => {
                const exists = this.isAlreadyLocal(t);
                const checked = this.selectedIds.has(t.id) ? "checked" : "";
                return `
                  <label class="check-row">
                    <input type="checkbox" data-rem-id="${esc(t.id)}" ${checked} />
                    <div class="check-meta">
                      <div class="check-title">${esc(t.title)}</div>
                      <div class="check-sub">${esc([t.artist, t.album, fmtDur(t.duration_s), fmtSize(t.size_bytes)].filter(Boolean).join(" · "))}</div>
                    </div>
                    <span class="badge ${exists ? "" : "ok"}">${exists ? "Ya la tienes" : "Nueva"}</span>
                  </label>`;
              })
              .join("")}
          </div>
          <button class="primary-btn is-full" type="button" data-do-sync="true"${this.selectedIds.size && !this.syncing ? "" : " disabled"}>
            Descargar ${this.selectedIds.size} pista${this.selectedIds.size === 1 ? "" : "s"} (${fmtSize(selBytes)})
          </button>
          <div id="sync-progress-wrap"></div>
        </div>
      `;
    }

    this.container.innerHTML = `
      <div class="card-panel">
        <span class="eyebrow">Wi-Fi local · Sin nube</span>
        <h2 class="section-title">Recibir música</h2>
        <p class="section-desc">Escanea el QR de Spotifree en tu PC o en el móvil de un amigo conectado al mismo Wi-Fi (o zona Wi-Fi).</p>
        <button class="primary-btn is-full" type="button" id="btn-scan-qr">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3h-3zm4 4h3v3h-3zm0-4h3v2m-4 2v3"/></svg>
          <span>Escanear QR (PC o amigo)</span>
        </button>

        <div class="manual-box">
          <input class="field-input" id="sync-manual-uri" type="text" placeholder="O pega aquí el enlace spotifree://sync?…" />
          <button class="soft-btn" type="button" id="btn-manual-connect">Conectar con enlace</button>
        </div>
      </div>
      ${bodyHtml}
    `;

    this.renderProgressOnly();

    this.container.querySelector("#btn-scan-qr")?.addEventListener("click", async () => {
      try {
        const raw = await bridge.scanQr();
        if (raw) await this.handleScanned(raw);
      } catch (err) {
        toast(`Escáner no disponible: ${(err as Error).message}`, "err");
      }
    });

    this.container.querySelector("#btn-manual-connect")?.addEventListener("click", async () => {
      const inp = this.container.querySelector("#sync-manual-uri") as HTMLInputElement;
      await this.handleScanned(inp.value);
    });

    this.container.querySelectorAll<HTMLButtonElement>("[data-sel]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!this.manifest) return;
        const mode = btn.dataset.sel;
        if (mode === "new") this.selectedIds = new Set(this.manifest.tracks.filter((t) => !this.isAlreadyLocal(t)).map((t) => t.id));
        if (mode === "all") this.selectedIds = new Set(this.manifest.tracks.map((t) => t.id));
        if (mode === "none") this.selectedIds.clear();
        this.render();
      });
    });

    this.container.querySelectorAll<HTMLInputElement>("[data-rem-id]").forEach((cb) => {
      cb.addEventListener("change", () => {
        const id = cb.dataset.remId || "";
        if (cb.checked) this.selectedIds.add(id);
        else this.selectedIds.delete(id);
        this.render();
      });
    });

    this.container.querySelector("[data-do-sync]")?.addEventListener("click", async () => {
      if (!this.manifest || !this.selectedIds.size || this.syncing) return;
      const tracks = this.manifest.tracks.filter((t) => this.selectedIds.has(t.id));
      this.syncing = true;
      this.progress = { phase: "start", index: 0, total: tracks.length };
      this.render();
      try {
        await bridge.syncTracks(this.url, this.token, tracks);
      } catch (err) {
        this.syncing = false;
        toast(`Error al descargar: ${(err as Error).message}`, "err");
        this.render();
      }
    });
  }
}

export class ShareView {
  private container: HTMLElement;
  private getTracks: () => LocalTrack[];
  private scope: "all" | "artist" | "album" | "custom" = "all";
  private selectedGroupKey = "";
  private selectedIds = new Set<string>();
  private status: ShareServerStatus = {
    active: false,
    totalTracks: 0,
    totalBytes: 0,
    manifestRequests: 0,
    audioSent: 0,
    bytesSent: 0,
  };
  private qrSvg = "";
  private deviceName = localStorage.getItem(DEVICE_NAME_KEY) || "Mi Spotifree";

  constructor(container: HTMLElement, getTracks: () => LocalTrack[]) {
    this.container = container;
    this.getTracks = getTracks;
    this.render();
  }

  public async sharePreset(trackIds: string[], label: string): Promise<void> {
    this.scope = "custom";
    this.selectedIds = new Set(trackIds);
    await this.startShare();
    toast(`Compartiendo «${label}» por QR`, "ok");
  }

  public async onShareProgress(st: ShareServerStatus): Promise<void> {
    const uriChanged = st.uri !== this.status.uri;
    this.status = st;
    if (st.active && st.uri && uriChanged) {
      this.qrSvg = await renderQrSvg(st.uri);
    }
    this.render();
  }

  public refresh(): void {
    this.render();
  }

  private resolvedTrackIds(): string[] {
    const all = this.getTracks();
    if (this.scope === "all") return all.map((t) => t.id);
    if (this.scope === "artist") {
      const g = groupByArtist(all).find((x) => x.key === this.selectedGroupKey) || groupByArtist(all)[0];
      return g ? g.tracks.map((t) => t.id) : [];
    }
    if (this.scope === "album") {
      const g = groupByAlbum(all).find((x) => x.key === this.selectedGroupKey) || groupByAlbum(all)[0];
      return g ? g.tracks.map((t) => t.id) : [];
    }
    return all.filter((t) => this.selectedIds.has(t.id)).map((t) => t.id);
  }

  private async startShare(): Promise<void> {
    const ids = this.resolvedTrackIds();
    if (!ids.length) {
      toast("Elige al menos una pista para compartir", "err");
      return;
    }
    try {
      const st = await bridge.startShare(ids, this.deviceName.trim() || "Mi Spotifree");
      this.status = st;
      this.qrSvg = st.uri ? await renderQrSvg(st.uri) : "";
      this.render();
    } catch (err) {
      toast(`No se pudo iniciar el QR: ${(err as Error).message}`, "err");
    }
  }

  private async stopShare(): Promise<void> {
    const st = await bridge.stopShare();
    this.status = st;
    this.qrSvg = "";
    this.render();
  }

  public render(): void {
    const all = this.getTracks();
    const artists = groupByArtist(all);
    const albums = groupByAlbum(all);
    const chosenIds = this.resolvedTrackIds();

    let scopeDetail = "";
    if (this.scope === "artist") {
      scopeDetail = `<select class="field-select" id="share-group-sel" style="margin-top:10px">
        ${artists.map((a) => `<option value="${esc(a.key)}"${a.key === (this.selectedGroupKey || artists[0]?.key) ? " selected" : ""}>${esc(a.name)} (${a.trackCount})</option>`).join("")}
      </select>`;
    } else if (this.scope === "album") {
      scopeDetail = `<select class="field-select" id="share-group-sel" style="margin-top:10px">
        ${albums.map((a) => `<option value="${esc(a.key)}"${a.key === (this.selectedGroupKey || albums[0]?.key) ? " selected" : ""}>${esc(a.title)} — ${esc(a.artist)} (${a.tracks.length})</option>`).join("")}
      </select>`;
    } else if (this.scope === "custom") {
      scopeDetail = `<div class="check-list">
        ${all
          .map(
            (t) => `
          <label class="check-row">
            <input type="checkbox" data-share-id="${esc(t.id)}"${this.selectedIds.has(t.id) ? " checked" : ""} />
            <div class="check-meta">
              <div class="check-title">${esc(t.title)}</div>
              <div class="check-sub">${esc(t.artist)} · ${fmtSize(t.size_bytes)}</div>
            </div>
          </label>`
          )
          .join("")}
      </div>`;
    }

    let qrSection = "";
    if (this.status.active && this.qrSvg) {
      const msg =
        this.status.audioSent > 0
          ? `Enviadas ${this.status.audioSent}/${this.status.totalTracks} · ${fmtSize(this.status.bytesSent)}`
          : this.status.manifestRequests > 0
          ? "Tu amigo está eligiendo qué descargar…"
          : `Esperando amigo en ${this.status.ip || "Wi-Fi"}:${this.status.port || ""}…`;
      qrSection = `
        <div class="qr-card">
          <div class="qr-box">${this.qrSvg}</div>
          <span class="chip is-green">${esc(msg)}</span>
          <p class="share-tip">Si no estáis en el mismo Wi-Fi, activa tu <strong>Zona Wi-Fi</strong>: no consume datos móviles.</p>
          <button class="danger-btn" type="button" id="btn-stop-share" style="width:100%">Dejar de compartir</button>
        </div>
      `;
    }

    this.container.innerHTML = `
      <div class="card-panel">
        <span class="eyebrow">Móvil ↔ Móvil · QR</span>
        <h2 class="section-title">Compartir con un amigo</h2>
        <p class="section-desc">Elige qué música quieres prestar y muestra el QR. Tu amigo la escaneará desde su Spotifree y se descargará directa.</p>

        <label style="display:block;font-size:12px;color:var(--muted);margin-bottom:4px">Nombre de tu dispositivo</label>
        <input class="field-input" id="share-device-name" type="text" value="${esc(this.deviceName)}" placeholder="Móvil de Javier" style="margin-bottom:12px" />

        <div class="segmented" style="width:100%;display:grid;grid-template-columns:repeat(4,1fr)">
          <button class="seg-btn${this.scope === "all" ? " is-active" : ""}" type="button" data-share-scope="all">Todo</button>
          <button class="seg-btn${this.scope === "artist" ? " is-active" : ""}" type="button" data-share-scope="artist">Artista</button>
          <button class="seg-btn${this.scope === "album" ? " is-active" : ""}" type="button" data-share-scope="album">Álbum</button>
          <button class="seg-btn${this.scope === "custom" ? " is-active" : ""}" type="button" data-share-scope="custom">Elegir</button>
        </div>

        ${scopeDetail}

        <div style="margin-top:14px">
          <button class="primary-btn is-full" type="button" id="btn-start-share"${chosenIds.length ? "" : " disabled"}>
            ${this.status.active ? "Actualizar QR" : "Mostrar QR para amigo"} (${chosenIds.length} pista${chosenIds.length === 1 ? "" : "s"})
          </button>
        </div>

        ${qrSection}
      </div>
    `;

    this.container.querySelector("#share-device-name")?.addEventListener("change", (e) => {
      this.deviceName = (e.target as HTMLInputElement).value.trim() || "Mi Spotifree";
      localStorage.setItem(DEVICE_NAME_KEY, this.deviceName);
    });

    this.container.querySelectorAll<HTMLButtonElement>("[data-share-scope]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.scope = (btn.dataset.shareScope || "all") as typeof this.scope;
        if (this.scope === "artist") this.selectedGroupKey = artists[0]?.key || "";
        if (this.scope === "album") this.selectedGroupKey = albums[0]?.key || "";
        if (this.scope === "custom" && !this.selectedIds.size) this.selectedIds = new Set(all.map((t) => t.id));
        this.render();
      });
    });

    this.container.querySelector("#share-group-sel")?.addEventListener("change", (e) => {
      this.selectedGroupKey = (e.target as HTMLSelectElement).value;
      this.render();
    });

    this.container.querySelectorAll<HTMLInputElement>("[data-share-id]").forEach((cb) => {
      cb.addEventListener("change", () => {
        const id = cb.dataset.shareId || "";
        if (cb.checked) this.selectedIds.add(id);
        else this.selectedIds.delete(id);
        this.render();
      });
    });

    this.container.querySelector("#btn-start-share")?.addEventListener("click", () => this.startShare());
    this.container.querySelector("#btn-stop-share")?.addEventListener("click", () => this.stopShare());
  }
}
