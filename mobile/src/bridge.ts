import { Capacitor, registerPlugin, type PluginListenerHandle } from "@capacitor/core";
import type {
  LocalTrack,
  PlaybackState,
  RemoteManifest,
  RemoteTrack,
  ShareServerStatus,
  SyncProgressEvent,
} from "./types";

interface SpotifreeNativePlugin {
  getLibrary(): Promise<{ tracks: LocalTrack[] }>;
  deleteTrack(opts: { id: string }): Promise<{ ok: boolean }>;
  getLyrics(opts: { id: string }): Promise<{ synced: string | null }>;
  scanQr(): Promise<{ raw: string | null }>;
  fetchManifest(opts: { url: string; token: string }): Promise<RemoteManifest>;
  syncTracks(opts: { url: string; token: string; tracks: RemoteTrack[] }): Promise<{ downloaded: number; failed: number }>;
  cancelSync(): Promise<{ ok: boolean }>;
  startShare(opts: { trackIds: string[]; senderName: string; ip?: string | null }): Promise<ShareServerStatus>;
  stopShare(): Promise<ShareServerStatus>;
  getShareStatus(): Promise<ShareServerStatus>;
  playQueue(opts: { trackIds: string[]; startIndex: number; autoPlay: boolean }): Promise<{ ok: boolean }>;
  togglePlay(): Promise<{ ok: boolean }>;
  pause(): Promise<{ ok: boolean }>;
  next(): Promise<{ ok: boolean }>;
  prev(): Promise<{ ok: boolean }>;
  seekTo(opts: { positionMs: number }): Promise<{ ok: boolean }>;
  setShuffle(opts: { enabled: boolean }): Promise<{ ok: boolean }>;
  setRepeat(opts: { mode: number }): Promise<{ ok: boolean }>;
  getPlaybackState(): Promise<PlaybackState>;
  addListener(event: "playbackState", cb: (state: PlaybackState) => void): Promise<PluginListenerHandle>;
  addListener(event: "syncProgress", cb: (ev: SyncProgressEvent) => void): Promise<PluginListenerHandle>;
  addListener(event: "shareProgress", cb: (st: ShareServerStatus) => void): Promise<PluginListenerHandle>;
}

const native = registerPlugin<SpotifreeNativePlugin>("Spotifree");

export const isNativeAndroid = Capacitor.isNativePlatform();

export function artworkSrc(track: LocalTrack | null | undefined): string | null {
  if (!track || !track.has_artwork || !track.artwork_path) return null;
  if (track.artwork_path.startsWith("http") || track.artwork_path.startsWith("data:")) return track.artwork_path;
  return isNativeAndroid ? Capacitor.convertFileSrc(track.artwork_path) : track.artwork_path;
}

// --- Fallback para vista previa en navegador de escritorio ---
const mockState: {
  tracks: LocalTrack[];
  playback: PlaybackState;
  share: ShareServerStatus;
} = {
  tracks: [],
  playback: {
    trackId: null,
    playing: false,
    positionMs: 0,
    durationMs: 0,
    queueIndex: -1,
    queueSize: 0,
    shuffle: false,
    repeatMode: 0,
  },
  share: {
    active: false,
    totalTracks: 0,
    totalBytes: 0,
    manifestRequests: 0,
    audioSent: 0,
    bytesSent: 0,
  },
};

export const bridge = {
  async getLibrary(): Promise<LocalTrack[]> {
    if (!isNativeAndroid) return mockState.tracks;
    const res = await native.getLibrary();
    return res.tracks || [];
  },

  async deleteTrack(id: string): Promise<boolean> {
    if (!isNativeAndroid) {
      mockState.tracks = mockState.tracks.filter((t) => t.id !== id);
      return true;
    }
    const res = await native.deleteTrack({ id });
    return Boolean(res.ok);
  },

  async getLyrics(id: string): Promise<string | null> {
    if (!isNativeAndroid) return null;
    const res = await native.getLyrics({ id });
    return res.synced || null;
  },

  async scanQr(): Promise<string | null> {
    if (!isNativeAndroid) return null;
    const res = await native.scanQr();
    return res.raw || null;
  },

  async fetchManifest(url: string, token: string): Promise<RemoteManifest> {
    if (!isNativeAndroid) {
      const r = await fetch(`${url.replace(/\/+$/, "")}/sync/manifest?token=${encodeURIComponent(token)}`);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      return r.json();
    }
    return native.fetchManifest({ url, token });
  },

  async syncTracks(url: string, token: string, tracks: RemoteTrack[]): Promise<{ downloaded: number; failed: number }> {
    if (!isNativeAndroid) {
      return { downloaded: 0, failed: tracks.length };
    }
    return native.syncTracks({ url, token, tracks });
  },

  async cancelSync(): Promise<void> {
    if (!isNativeAndroid) return;
    await native.cancelSync();
  },

  async startShare(trackIds: string[], senderName: string, ip?: string | null): Promise<ShareServerStatus> {
    if (!isNativeAndroid) {
      const totalBytes = mockState.tracks
        .filter((t) => trackIds.includes(t.id))
        .reduce((a, b) => a + b.size_bytes, 0);
      mockState.share = {
        active: true,
        uri: `spotifree://sync?v=1&url=${encodeURIComponent("http://192.168.1.50:48766")}&token=preview-demo-token&name=${encodeURIComponent(senderName)}`,
        ip: "192.168.1.50",
        ips: [{ ip: "192.168.1.50", iface: "wlan0", primary: true }],
        port: 48766,
        token: "preview-demo-token",
        senderName,
        totalTracks: trackIds.length,
        totalBytes,
        manifestRequests: 0,
        audioSent: 0,
        bytesSent: 0,
      };
      return mockState.share;
    }
    return native.startShare({ trackIds, senderName, ip: ip || null });
  },

  async stopShare(): Promise<ShareServerStatus> {
    if (!isNativeAndroid) {
      mockState.share = { ...mockState.share, active: false, uri: null };
      return mockState.share;
    }
    return native.stopShare();
  },

  async getShareStatus(): Promise<ShareServerStatus> {
    if (!isNativeAndroid) return mockState.share;
    return native.getShareStatus();
  },

  async playQueue(trackIds: string[], startIndex: number, autoPlay = true): Promise<void> {
    if (!isNativeAndroid) return;
    await native.playQueue({ trackIds, startIndex, autoPlay });
  },

  async togglePlay(): Promise<void> {
    if (!isNativeAndroid) return;
    await native.togglePlay();
  },

  async pause(): Promise<void> {
    if (!isNativeAndroid) return;
    await native.pause();
  },

  async next(): Promise<void> {
    if (!isNativeAndroid) return;
    await native.next();
  },

  async prev(): Promise<void> {
    if (!isNativeAndroid) return;
    await native.prev();
  },

  async seekTo(positionMs: number): Promise<void> {
    if (!isNativeAndroid) return;
    await native.seekTo({ positionMs: Math.max(0, Math.round(positionMs)) });
  },

  async setShuffle(enabled: boolean): Promise<void> {
    if (!isNativeAndroid) return;
    await native.setShuffle({ enabled });
  },

  async setRepeat(mode: number): Promise<void> {
    if (!isNativeAndroid) return;
    await native.setRepeat({ mode });
  },

  async getPlaybackState(): Promise<PlaybackState> {
    if (!isNativeAndroid) return mockState.playback;
    return native.getPlaybackState();
  },

  async onPlaybackState(cb: (state: PlaybackState) => void): Promise<PluginListenerHandle | null> {
    if (!isNativeAndroid) return null;
    return native.addListener("playbackState", cb);
  },

  async onSyncProgress(cb: (ev: SyncProgressEvent) => void): Promise<PluginListenerHandle | null> {
    if (!isNativeAndroid) return null;
    return native.addListener("syncProgress", cb);
  },

  async onShareProgress(cb: (st: ShareServerStatus) => void): Promise<PluginListenerHandle | null> {
    if (!isNativeAndroid) return null;
    return native.addListener("shareProgress", cb);
  },
};
