import { artworkSrc, bridge } from "../bridge";
import type { LocalTrack, LyricLine, PlaybackState } from "../types";
import { esc, fmtDur, motionAllowed, parseLrc, toast, withViewTransition } from "../util";

export interface PlayerCallbacks {
  getTracks: () => LocalTrack[];
  isReducedMotion: () => boolean;
  onShareTrack: (trackId: string, label: string) => void;
}

export class PlayerUI {
  private cb: PlayerCallbacks;
  private state: PlaybackState = {
    trackId: null,
    playing: false,
    positionMs: 0,
    durationMs: 0,
    queueIndex: -1,
    queueSize: 0,
    shuffle: false,
    repeatMode: 0,
  };
  private currentTrack: LocalTrack | null = null;
  private lyrics: LyricLine[] = [];
  private seeking = false;
  private sheetOpen = false;
  private lastSharedCover: Element | null = null;
  private lastSharedTitle: Element | null = null;

  constructor(cb: PlayerCallbacks) {
    this.cb = cb;
    this.bind();
  }

  public isOpen(): boolean {
    return this.sheetOpen;
  }

  public async playQueue(tracks: LocalTrack[], startIndex: number, sourceEl: HTMLElement | null): Promise<void> {
    if (!tracks.length) return;
    const item = tracks[startIndex] || tracks[0];
    await bridge.playQueue(tracks.map((t) => t.id), startIndex, true);
    this.state.trackId = item.id;
    this.state.playing = true;
    this.setCurrentTrack(item);
    this.openSheet(sourceEl);
  }

  public applyState(next: PlaybackState): void {
    const trackChanged = next.trackId !== this.state.trackId;
    this.state = next;

    if (!next.trackId) {
      this.currentTrack = null;
      document.getElementById("mini-player")?.classList.add("hidden");
      return;
    }

    document.getElementById("mini-player")?.classList.remove("hidden");

    if (trackChanged || !this.currentTrack) {
      const found = this.cb.getTracks().find((t) => t.id === next.trackId) || null;
      this.setCurrentTrack(found);
    }

    this.renderPlayIcons(next.playing);
    this.renderProgress(next.positionMs, next.durationMs || (this.currentTrack?.duration_s || 0) * 1000);
    document.getElementById("now-shuffle")?.classList.toggle("is-on", next.shuffle);
    document.getElementById("now-repeat")?.classList.toggle("is-on", next.repeatMode > 0);
  }

  private setCurrentTrack(track: LocalTrack | null): void {
    this.currentTrack = track;
    const title = track?.title || "—";
    const sub = track ? [track.artist, track.album].filter(Boolean).join(" · ") || "Sin metadatos" : "—";
    const art = artworkSrc(track);

    const miniTitle = document.getElementById("mini-title");
    const miniSub = document.getElementById("mini-sub");
    const miniCover = document.getElementById("mini-cover");
    if (miniTitle) miniTitle.textContent = title;
    if (miniSub) miniSub.textContent = track?.artist || sub;
    if (miniCover) {
      miniCover.innerHTML = art ? `<img class="cover-img" src="${esc(art)}" alt="" />` : `<span class="cover-ph">♪</span>`;
    }

    const nowTitle = document.getElementById("now-title");
    const nowSub = document.getElementById("now-sub");
    const nowCover = document.getElementById("now-cover");
    const nowAmbient = document.getElementById("now-ambient") as HTMLElement | null;
    if (nowTitle) nowTitle.textContent = title;
    if (nowSub) nowSub.textContent = sub;
    if (nowCover) {
      nowCover.innerHTML = art ? `<img class="cover-img" src="${esc(art)}" alt="" />` : `<span class="cover-ph">♪</span>`;
    }
    if (nowAmbient) {
      nowAmbient.style.backgroundImage = art ? `url("${art}")` : "none";
      nowAmbient.style.opacity = art ? "0.28" : "0";
    }

    this.loadLyrics(track);
  }

  private async loadLyrics(track: LocalTrack | null): Promise<void> {
    this.lyrics = [];
    const linesEl = document.getElementById("now-lyrics-lines");
    const emptyEl = document.getElementById("now-lyrics-empty");
    if (linesEl) linesEl.innerHTML = "";
    emptyEl?.classList.remove("hidden");

    if (!track || !track.has_lyrics) return;
    const raw = await bridge.getLyrics(track.id);
    if (!raw || this.currentTrack?.id !== track.id) return;
    const parsed = parseLrc(raw);
    if (!parsed.length) return;
    this.lyrics = parsed;
    emptyEl?.classList.add("hidden");
    if (linesEl) {
      linesEl.innerHTML = parsed
        .map((l, i) => `<div class="lyric-line" data-lidx="${i}" data-time="${l.time.toFixed(3)}">${esc(l.text)}</div>`)
        .join("");
    }
  }

  private renderPlayIcons(playing: boolean): void {
    document.getElementById("mini-icon-play")?.classList.toggle("hidden", playing);
    document.getElementById("mini-icon-pause")?.classList.toggle("hidden", !playing);
    document.getElementById("now-icon-play")?.classList.toggle("hidden", playing);
    document.getElementById("now-icon-pause")?.classList.toggle("hidden", !playing);
  }

  private renderProgress(posMs: number, durMs: number): void {
    const safeDur = Math.max(0, durMs || 0);
    const ratio = safeDur > 0 ? Math.min(1, Math.max(0, posMs / safeDur)) : 0;
    const miniFill = document.getElementById("mini-progress-fill") as HTMLElement | null;
    if (miniFill) miniFill.style.transform = `scaleX(${ratio.toFixed(4)})`;

    if (!this.seeking) {
      const seek = document.getElementById("now-seek") as HTMLInputElement | null;
      if (seek) seek.value = String(Math.round(ratio * 1000));
      const curEl = document.getElementById("now-cur");
      if (curEl) curEl.textContent = fmtDur(posMs / 1000);
    }
    const durEl = document.getElementById("now-dur");
    if (durEl) durEl.textContent = fmtDur(safeDur / 1000);

    if (this.sheetOpen && this.lyrics.length) {
      const curS = posMs / 1000 + 0.15;
      let activeIdx = -1;
      for (let i = 0; i < this.lyrics.length; i++) {
        if (this.lyrics[i].time <= curS) activeIdx = i;
        else break;
      }
      const nodes = document.querySelectorAll<HTMLElement>("#now-lyrics-lines .lyric-line");
      nodes.forEach((el, i) => {
        const on = i === activeIdx;
        if (on && !el.classList.contains("is-active")) {
          el.scrollIntoView({ block: "nearest", behavior: motionAllowed(this.cb.isReducedMotion()) ? "smooth" : "auto" });
        }
        el.classList.toggle("is-active", on);
      });
    }
  }

  private clearShared(): void {
    this.lastSharedCover?.classList.remove("is-shared-cover");
    this.lastSharedTitle?.classList.remove("is-shared-title");
    document.getElementById("now-cover")?.classList.remove("is-shared-cover");
    document.getElementById("now-title")?.classList.remove("is-shared-title");
    this.lastSharedCover = null;
    this.lastSharedTitle = null;
  }

  public openSheet(sourceEl: HTMLElement | null = null): void {
    if (!this.currentTrack) return;
    this.clearShared();
    const srcCov = sourceEl?.querySelector(".cover-frame") || null;
    const srcTit = sourceEl?.querySelector(".track-row-title") || null;
    srcCov?.classList.add("is-shared-cover");
    srcTit?.classList.add("is-shared-title");
    this.lastSharedCover = srcCov;
    this.lastSharedTitle = srcTit;

    const vt = withViewTransition(() => {
      srcCov?.classList.remove("is-shared-cover");
      srcTit?.classList.remove("is-shared-title");
      document.getElementById("now-cover")?.classList.add("is-shared-cover");
      document.getElementById("now-title")?.classList.add("is-shared-title");
      document.getElementById("now-overlay")?.classList.remove("hidden");
      document.getElementById("app-shell")?.classList.add("is-blurred");
      this.sheetOpen = true;
    }, this.cb.isReducedMotion());

    if (vt && vt.finished) {
      vt.finished.finally(() => this.clearShared());
    } else {
      this.clearShared();
    }
  }

  public closeSheet(): void {
    if (!this.sheetOpen) return;
    withViewTransition(() => {
      document.getElementById("now-overlay")?.classList.add("hidden");
      document.getElementById("app-shell")?.classList.remove("is-blurred");
      this.sheetOpen = false;
      this.clearShared();
    }, this.cb.isReducedMotion());
  }

  private bind(): void {
    document.getElementById("mini-open")?.addEventListener("click", () => {
      this.openSheet(document.getElementById("mini-player"));
    });
    document.getElementById("mini-toggle")?.addEventListener("click", () => bridge.togglePlay());
    document.getElementById("mini-next")?.addEventListener("click", () => bridge.next());

    document.getElementById("now-close")?.addEventListener("click", () => this.closeSheet());
    document.getElementById("now-toggle")?.addEventListener("click", () => bridge.togglePlay());
    document.getElementById("now-prev")?.addEventListener("click", () => bridge.prev());
    document.getElementById("now-next")?.addEventListener("click", () => bridge.next());
    document.getElementById("now-shuffle")?.addEventListener("click", () => {
      const next = !this.state.shuffle;
      bridge.setShuffle(next);
      toast(next ? "Aleatorio activado" : "Aleatorio desactivado");
    });
    document.getElementById("now-repeat")?.addEventListener("click", () => {
      const next = (this.state.repeatMode + 1) % 3;
      bridge.setRepeat(next);
      const labels = ["Repetir: No", "Repetir: Toda la cola", "Repetir: Esta pista"];
      toast(labels[next] || "Repetir");
    });
    document.getElementById("now-share")?.addEventListener("click", () => {
      if (!this.currentTrack) return;
      this.closeSheet();
      this.cb.onShareTrack(this.currentTrack.id, this.currentTrack.title);
    });

    document.getElementById("now-lyrics-lines")?.addEventListener("click", (e) => {
      const line = (e.target as HTMLElement).closest<HTMLElement>("[data-time]");
      if (!line) return;
      const t = Number(line.dataset.time);
      if (Number.isFinite(t) && t >= 0) {
        const ms = Math.round(t * 1000);
        this.state.positionMs = ms;
        this.renderProgress(ms, this.state.durationMs || (this.currentTrack?.duration_s || 0) * 1000);
        bridge.seekTo(ms);
      }
    });

    const seek = document.getElementById("now-seek") as HTMLInputElement | null;
    const stopSeeking = () => { this.seeking = false; };
    seek?.addEventListener("pointerdown", () => { this.seeking = true; });
    seek?.addEventListener("touchstart", () => { this.seeking = true; }, { passive: true });
    seek?.addEventListener("input", () => {
      this.seeking = true;
      const dur = this.state.durationMs || (this.currentTrack?.duration_s || 0) * 1000;
      const ms = (Number(seek.value) / 1000) * dur;
      const curEl = document.getElementById("now-cur");
      if (curEl) curEl.textContent = fmtDur(ms / 1000);
    });
    seek?.addEventListener("change", async () => {
      const dur = this.state.durationMs || (this.currentTrack?.duration_s || 0) * 1000;
      const ms = Math.round((Number(seek.value) / 1000) * dur);
      this.state.positionMs = ms;
      this.renderProgress(ms, dur);
      try {
        await bridge.seekTo(ms);
      } finally {
        stopSeeking();
      }
    });
    seek?.addEventListener("pointercancel", stopSeeking);
    seek?.addEventListener("blur", stopSeeking);
  }
}
