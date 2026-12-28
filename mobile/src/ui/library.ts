import { artworkSrc } from "../bridge";
import type { LocalTrack } from "../types";
import { confirmModal, esc, fmtDur, fmtSize, withViewTransition } from "../util";

export type GroupBy = "tracks" | "artists" | "albums";

interface ActiveGroup {
  type: "artist" | "album";
  key: string;
}

interface ArtistGroup {
  key: string;
  name: string;
  tracks: LocalTrack[];
  albumCount: number;
  trackCount: number;
  totalDuration: number;
  totalBytes: number;
  artwork_url: string | null;
}

interface AlbumGroup {
  key: string;
  artistKey: string;
  artist: string;
  title: string;
  year: number | null;
  genre: string;
  artwork_url: string | null;
  tracks: LocalTrack[];
  totalDuration: number;
  totalBytes: number;
}

function normKey(val: string | null | undefined, fallback: string): { key: string; label: string } {
  const s = (val || "").trim();
  return { key: (s || fallback).toLowerCase(), label: s || fallback };
}

export function groupByArtist(items: LocalTrack[]): ArtistGroup[] {
  const map = new Map<string, ArtistGroup & { albumSet: Set<string> }>();
  for (const it of items) {
    const { key, label } = normKey(it.artist, "Artista desconocido");
    let g = map.get(key);
    if (!g) {
      g = { key, name: label, tracks: [], albumSet: new Set(), albumCount: 0, trackCount: 0, totalDuration: 0, totalBytes: 0, artwork_url: null };
      map.set(key, g);
    }
    g.tracks.push(it);
    g.albumSet.add(normKey(it.album, "Singles").key);
    g.totalDuration += Number(it.duration_s) || 0;
    g.totalBytes += Number(it.size_bytes) || 0;
    const art = artworkSrc(it);
    if (!g.artwork_url && art) g.artwork_url = art;
  }
  const out = Array.from(map.values()).map(({ albumSet, ...rest }) => ({
    ...rest,
    albumCount: albumSet.size,
    trackCount: rest.tracks.length,
  }));
  out.sort((a, b) => a.name.localeCompare(b.name, "es", { sensitivity: "base" }));
  return out;
}

export function groupByAlbum(items: LocalTrack[]): AlbumGroup[] {
  const map = new Map<string, AlbumGroup>();
  for (const it of items) {
    const art = normKey(it.artist, "Artista desconocido");
    const alb = normKey(it.album, "Singles");
    const key = `${art.key}::${alb.key}`;
    let g = map.get(key);
    if (!g) {
      g = {
        key,
        artistKey: art.key,
        artist: art.label,
        title: alb.label,
        year: null,
        genre: "",
        artwork_url: null,
        tracks: [],
        totalDuration: 0,
        totalBytes: 0,
      };
      map.set(key, g);
    }
    g.tracks.push(it);
    if (g.year == null && it.year) g.year = it.year;
    if (!g.genre && it.genre) g.genre = it.genre;
    const artUrl = artworkSrc(it);
    if (!g.artwork_url && artUrl) g.artwork_url = artUrl;
    g.totalDuration += Number(it.duration_s) || 0;
    g.totalBytes += Number(it.size_bytes) || 0;
  }
  const out = Array.from(map.values());
  out.sort((a, b) => {
    const ya = Number(a.year) || 0;
    const yb = Number(b.year) || 0;
    if (ya !== yb) return yb - ya;
    return a.title.localeCompare(b.title, "es", { sensitivity: "base" });
  });
  return out;
}

function coverMarkup(url: string | null, sizeStyle = ""): string {
  if (url) return `<img class="cover-img" src="${esc(url)}" alt="" />`;
  return `<span class="cover-ph"${sizeStyle ? ` style="${sizeStyle}"` : ""}>♪</span>`;
}

export interface LibraryViewCallbacks {
  getTracks: () => LocalTrack[];
  isReducedMotion: () => boolean;
  onPlayQueue: (tracks: LocalTrack[], startIndex: number, sourceEl: HTMLElement | null) => void;
  onShareTracks: (trackIds: string[], label: string) => void;
  onDeleteTrack: (id: string) => Promise<void>;
  onGoSync: () => void;
}

export class LibraryView {
  private container: HTMLElement;
  private cb: LibraryViewCallbacks;
  private groupBy: GroupBy = "tracks";
  private query = "";
  private activeGroup: ActiveGroup | null = null;
  private queueMap = new Map<string, { item: LocalTrack; list: LocalTrack[]; index: number }>();
  private heroQueue: LocalTrack[] = [];
  private heroLabel = "";
  private lastSharedCover: Element | null = null;
  private lastSharedTitle: Element | null = null;

  constructor(container: HTMLElement, cb: LibraryViewCallbacks) {
    this.container = container;
    this.cb = cb;
    this.mountShell();
    this.bind();
    this.render();
  }

  public hasActiveGroup(): boolean {
    return this.activeGroup !== null;
  }

  public exitGroup(): void {
    if (!this.activeGroup) return;
    this.clearSharedGroup();
    withViewTransition(() => {
      this.activeGroup = null;
      this.renderBody();
      const ws = document.getElementById("workspace");
      if (ws) ws.scrollTop = 0;
    }, this.cb.isReducedMotion());
  }

  public refresh(): void {
    this.render();
  }

  private mountShell(): void {
    this.container.innerHTML = `
      <div class="search-box">
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" />
        </svg>
        <input id="mob-lib-search" type="search" placeholder="Buscar canción, artista o álbum…" autocomplete="off" />
      </div>
      <div class="lib-controls">
        <div class="segmented" role="tablist" aria-label="Agrupar biblioteca">
          <button class="seg-btn is-active" type="button" data-lib-group="tracks" role="tab" aria-selected="true">Canciones</button>
          <button class="seg-btn" type="button" data-lib-group="artists" role="tab" aria-selected="false">Artistas</button>
          <button class="seg-btn" type="button" data-lib-group="albums" role="tab" aria-selected="false">Álbumes</button>
        </div>
        <span class="stats-label" id="mob-lib-stats">0 pistas</span>
      </div>
      <div id="mob-lib-body"></div>
    `;
  }

  private filtered(applyQuery = true): LocalTrack[] {
    const q = applyQuery ? this.query.trim().toLowerCase() : "";
    return this.cb.getTracks().filter((it) => {
      if (!q) return true;
      return `${it.artist} ${it.title} ${it.album} ${it.genre || ""}`.toLowerCase().includes(q);
    });
  }

  private clearSharedGroup(): void {
    this.lastSharedCover?.classList.remove("is-shared-group-cover");
    this.lastSharedTitle?.classList.remove("is-shared-group-title");
    this.container.querySelector(".group-hero-cover")?.classList.remove("is-shared-group-cover");
    this.container.querySelector(".group-hero-title")?.classList.remove("is-shared-group-title");
    this.lastSharedCover = null;
    this.lastSharedTitle = null;
  }

  private enterGroup(type: "artist" | "album", key: string, sourceEl: HTMLElement | null): void {
    this.clearSharedGroup();
    const srcCov = sourceEl?.querySelector(".cover-frame") || null;
    const srcTit = sourceEl?.querySelector(".group-card-title") || null;
    srcCov?.classList.add("is-shared-group-cover");
    srcTit?.classList.add("is-shared-group-title");
    this.lastSharedCover = srcCov;
    this.lastSharedTitle = srcTit;

    const vt = withViewTransition(() => {
      srcCov?.classList.remove("is-shared-group-cover");
      srcTit?.classList.remove("is-shared-group-title");
      this.activeGroup = { type, key };
      this.renderBody();
      this.container.querySelector(".group-hero-cover")?.classList.add("is-shared-group-cover");
      this.container.querySelector(".group-hero-title")?.classList.add("is-shared-group-title");
      const ws = document.getElementById("workspace");
      if (ws) ws.scrollTop = 0;
    }, this.cb.isReducedMotion());

    if (vt && vt.finished) {
      vt.finished.finally(() => this.clearSharedGroup());
    } else {
      this.clearSharedGroup();
    }
  }

  public render(): void {
    this.renderBody();
  }

  private renderBody(): void {
    const body = this.container.querySelector("#mob-lib-body") as HTMLElement;
    const stats = this.container.querySelector("#mob-lib-stats") as HTMLElement;
    this.queueMap.clear();
    this.heroQueue = [];

    const allNoQuery = this.filtered(false);
    if (!allNoQuery.length) {
      stats.textContent = "0 pistas";
      this.activeGroup = null;
      body.innerHTML = `
        <div class="card-panel empty-state">
          <p>Tu biblioteca móvil está vacía</p>
          <span>Escanea el QR de tu Spotifree en el PC o del móvil de un amigo para descargar música sin cables.</span>
          <div style="margin-top:16px">
            <button class="primary-btn" type="button" data-go-sync="true">Ir a Sincronizar</button>
          </div>
        </div>
      `;
      return;
    }

    if (this.activeGroup) {
      this.renderDrilldown(body, stats);
      return;
    }

    const items = this.filtered(true);
    const totalBytes = items.reduce((a, b) => a + (b.size_bytes || 0), 0);

    if (!items.length) {
      stats.textContent = "0 pistas";
      body.innerHTML = `<div class="empty-state"><p>Sin resultados</p><span>Prueba a limpiar el buscador.</span></div>`;
      return;
    }

    if (this.groupBy === "artists") {
      const artists = groupByArtist(items);
      stats.textContent = `${artists.length} artista${artists.length === 1 ? "" : "s"} · ${fmtSize(totalBytes)}`;
      body.innerHTML = `<div class="group-grid">${artists
        .map(
          (g) => `
          <button class="artist-card" type="button" data-open-artist="${esc(g.key)}">
            <div class="cover-frame artist-cover">${coverMarkup(g.artwork_url, "font-size:30px")}</div>
            <div class="group-card-title">${esc(g.name)}</div>
            <div class="group-card-sub">${g.albumCount} álbum${g.albumCount === 1 ? "" : "es"} · ${g.trackCount} pista${g.trackCount === 1 ? "" : "s"}</div>
          </button>`
        )
        .join("")}</div>`;
      return;
    }

    if (this.groupBy === "albums") {
      const albums = groupByAlbum(items);
      stats.textContent = `${albums.length} álbum${albums.length === 1 ? "" : "es"} · ${fmtSize(totalBytes)}`;
      body.innerHTML = `<div class="group-grid">${albums
        .map(
          (g) => `
          <button class="album-card" type="button" data-open-album="${esc(g.key)}">
            <div class="cover-frame album-cover">${coverMarkup(g.artwork_url, "font-size:30px")}</div>
            <div class="group-card-title">${esc(g.title)}</div>
            <div class="group-card-sub">${esc(g.artist)}${g.year ? ` · ${g.year}` : ""}</div>
          </button>`
        )
        .join("")}</div>`;
      return;
    }

    stats.textContent = `${items.length} pista${items.length === 1 ? "" : "s"} · ${fmtSize(totalBytes)}`;
    body.innerHTML = `<div class="track-list">${items
      .map((it, idx) => {
        const key = `t:${idx}`;
        this.queueMap.set(key, { item: it, list: items, index: idx });
        return `
          <div class="track-row" role="button" tabindex="0" data-play-key="${esc(key)}">
            <div class="cover-frame track-row-cover">${coverMarkup(artworkSrc(it))}</div>
            <div class="track-row-info">
              <div class="track-row-title">${esc(it.title)}</div>
              <div class="track-row-sub">${esc(it.artist)}${it.album ? ` · ${esc(it.album)}` : ""}</div>
            </div>
            <div class="track-row-right">
              <span class="track-dur">${fmtDur(it.duration_s)}</span>
              <div style="display:flex;gap:4px;align-items:center">
                ${it.has_lyrics ? `<span class="badge ok">LRC</span>` : ""}
                <button class="track-more" type="button" data-del-id="${esc(it.id)}" aria-label="Borrar ${esc(it.title)}">
                  <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 6h18M8 6V4h8v2m-9 0 1 14h8l1-14"/></svg>
                </button>
              </div>
            </div>
          </div>`;
      })
      .join("")}</div>`;
  }

  private renderDrilldown(body: HTMLElement, stats: HTMLElement): void {
    const ag = this.activeGroup!;
    const allNoQuery = this.filtered(false);
    const matching = this.filtered(true);

    if (ag.type === "artist") {
      const artistAll = allNoQuery.filter((it) => normKey(it.artist, "Artista desconocido").key === ag.key);
      if (!artistAll.length) {
        this.activeGroup = null;
        this.renderBody();
        return;
      }
      const artistMatched = matching.filter((it) => normKey(it.artist, "Artista desconocido").key === ag.key);
      const info = groupByArtist(artistAll)[0];
      const albums = groupByAlbum(artistMatched);
      const ordered = albums.flatMap((a) => a.tracks);
      this.heroQueue = ordered;
      this.heroLabel = info.name;
      stats.textContent = `${artistMatched.length} pista${artistMatched.length === 1 ? "" : "s"} · ${fmtSize(info.totalBytes)}`;

      const sections = albums.length
        ? albums
            .map((alb, aIdx) => {
              const rows = alb.tracks
                .map((it, idx) => {
                  const key = `a${aIdx}:${idx}`;
                  this.queueMap.set(key, { item: it, list: alb.tracks, index: idx });
                  return `
                    <button class="album-track-row" type="button" data-play-key="${esc(key)}">
                      <span class="album-track-num">${idx + 1}</span>
                      <div class="track-row-info">
                        <div class="track-row-title">${esc(it.title)}</div>
                        <div class="track-row-sub">${it.has_lyrics ? "LRC · " : ""}${esc(it.format.toUpperCase())}</div>
                      </div>
                      <span class="track-dur">${fmtDur(it.duration_s)}</span>
                    </button>`;
                })
                .join("");
              return `
                <section class="album-section">
                  <div class="album-section-head">
                    <div class="cover-frame album-section-cover">${coverMarkup(alb.artwork_url, "font-size:16px")}</div>
                    <div class="album-section-meta">
                      <h3 class="album-section-title">${esc(alb.title)}</h3>
                      <div class="album-section-sub">${esc([alb.year, `${alb.tracks.length} pista${alb.tracks.length === 1 ? "" : "s"}`].filter(Boolean).join(" · "))}</div>
                    </div>
                  </div>
                  ${rows}
                </section>`;
            })
            .join("")
        : `<div class="empty-state"><p>Sin coincidencias</p><span>Borra el buscador para ver todo el artista.</span></div>`;

      body.innerHTML = `
        <div class="group-hero">
          <div class="group-hero-top">
            <button class="back-btn" type="button" data-group-back="true">← Artistas</button>
            <span class="eyebrow">Artista</span>
          </div>
          <div class="group-hero-main">
            <div class="cover-frame group-hero-cover is-circular">${coverMarkup(info.artwork_url, "font-size:32px")}</div>
            <div class="group-hero-info">
              <h2 class="group-hero-title">${esc(info.name)}</h2>
              <p class="group-hero-sub">${info.albumCount} álbum${info.albumCount === 1 ? "" : "es"} · ${info.trackCount} pista${info.trackCount === 1 ? "" : "s"} · ${fmtDur(info.totalDuration)}</p>
            </div>
          </div>
          <div class="group-hero-actions">
            <button class="primary-btn" type="button" data-play-hero="true"${ordered.length ? "" : " disabled"}>Reproducir todo</button>
            <button class="soft-btn accent-outline" type="button" data-share-hero="true"${ordered.length ? "" : " disabled"}>Compartir QR</button>
          </div>
        </div>
        ${sections}
      `;
      return;
    }

    const albumAll = allNoQuery.filter((it) => `${normKey(it.artist, "Artista desconocido").key}::${normKey(it.album, "Singles").key}` === ag.key);
    if (!albumAll.length) {
      this.activeGroup = null;
      this.renderBody();
      return;
    }
    const albumMatched = matching.filter((it) => `${normKey(it.artist, "Artista desconocido").key}::${normKey(it.album, "Singles").key}` === ag.key);
    const info = groupByAlbum(albumAll)[0];
    this.heroQueue = albumMatched;
    this.heroLabel = info.title;
    stats.textContent = `${albumMatched.length} pista${albumMatched.length === 1 ? "" : "s"} · ${fmtSize(info.totalBytes)}`;

    const rows = albumMatched.length
      ? albumMatched
          .map((it, idx) => {
            const key = `alb:${idx}`;
            this.queueMap.set(key, { item: it, list: albumMatched, index: idx });
            return `
              <button class="album-track-row" type="button" data-play-key="${esc(key)}">
                <span class="album-track-num">${idx + 1}</span>
                <div class="track-row-info">
                  <div class="track-row-title">${esc(it.title)}</div>
                  <div class="track-row-sub">${it.has_lyrics ? "LRC · " : ""}${esc(it.format.toUpperCase())}</div>
                </div>
                <span class="track-dur">${fmtDur(it.duration_s)}</span>
              </button>`;
          })
          .join("")
      : `<div class="empty-state"><p>Sin coincidencias</p><span>Borra el buscador para ver todo el álbum.</span></div>`;

    body.innerHTML = `
      <div class="group-hero">
        <div class="group-hero-top">
          <button class="back-btn" type="button" data-group-back="true">← Álbumes</button>
          <span class="eyebrow">Álbum</span>
        </div>
        <div class="group-hero-main">
          <div class="cover-frame group-hero-cover">${coverMarkup(info.artwork_url, "font-size:32px")}</div>
          <div class="group-hero-info">
            <h2 class="group-hero-title">${esc(info.title)}</h2>
            <p class="group-hero-sub">${esc([info.artist, info.year, `${info.tracks.length} pista${info.tracks.length === 1 ? "" : "s"}`].filter(Boolean).join(" · "))}</p>
          </div>
        </div>
        <div class="group-hero-actions">
          <button class="primary-btn" type="button" data-play-hero="true"${albumMatched.length ? "" : " disabled"}>Reproducir todo</button>
          <button class="soft-btn accent-outline" type="button" data-share-hero="true"${albumMatched.length ? "" : " disabled"}>Compartir QR</button>
        </div>
      </div>
      <section class="album-section">${rows}</section>
    `;
  }

  private bind(): void {
    const search = this.container.querySelector("#mob-lib-search") as HTMLInputElement;
    search.addEventListener("input", () => {
      this.query = search.value;
      this.renderBody();
    });

    this.container.querySelectorAll<HTMLButtonElement>("[data-lib-group]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const next = (btn.dataset.libGroup || "tracks") as GroupBy;
        if (next === this.groupBy && !this.activeGroup) return;
        this.clearSharedGroup();
        withViewTransition(() => {
          this.groupBy = next;
          this.activeGroup = null;
          this.container.querySelectorAll<HTMLButtonElement>("[data-lib-group]").forEach((b) => {
            const on = b.dataset.libGroup === next;
            b.classList.toggle("is-active", on);
            b.setAttribute("aria-selected", String(on));
          });
          this.renderBody();
        }, this.cb.isReducedMotion());
      });
    });

    this.container.addEventListener("click", async (e) => {
      const target = e.target as HTMLElement;
      const goSync = target.closest("[data-go-sync]");
      if (goSync) {
        this.cb.onGoSync();
        return;
      }

      const delBtn = target.closest<HTMLElement>("[data-del-id]");
      if (delBtn) {
        e.stopPropagation();
        const id = delBtn.dataset.delId || "";
        const track = this.cb.getTracks().find((t) => t.id === id);
        if (!track) return;
        const ok = await confirmModal(
          "Borrar del móvil",
          `¿Eliminar «${track.artist ? `${track.artist} — ` : ""}${track.title}» de este dispositivo?`,
          "Borrar"
        );
        if (ok) await this.cb.onDeleteTrack(id);
        return;
      }

      const backBtn = target.closest("[data-group-back]");
      if (backBtn) {
        this.exitGroup();
        return;
      }

      const playHero = target.closest("[data-play-hero]");
      if (playHero && this.heroQueue.length) {
        this.cb.onPlayQueue(this.heroQueue, 0, null);
        return;
      }

      const shareHero = target.closest("[data-share-hero]");
      if (shareHero && this.heroQueue.length) {
        this.cb.onShareTracks(this.heroQueue.map((t) => t.id), this.heroLabel);
        return;
      }

      const artistCard = target.closest<HTMLElement>("[data-open-artist]");
      if (artistCard) {
        this.enterGroup("artist", artistCard.dataset.openArtist || "", artistCard);
        return;
      }

      const albumCard = target.closest<HTMLElement>("[data-open-album]");
      if (albumCard) {
        this.enterGroup("album", albumCard.dataset.openAlbum || "", albumCard);
        return;
      }

      const playRow = target.closest<HTMLElement>("[data-play-key]");
      if (playRow) {
        const entry = this.queueMap.get(playRow.dataset.playKey || "");
        if (entry) {
          this.cb.onPlayQueue(entry.list, entry.index, playRow);
        }
      }
    });
  }
}
