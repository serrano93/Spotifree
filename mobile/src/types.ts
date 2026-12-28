export interface LocalTrack {
  id: string;
  fingerprint: string;
  title: string;
  artist: string;
  album: string;
  year?: number | null;
  genre?: string;
  duration_s: number;
  format: string;
  audio_ext: string;
  size_bytes: number;
  complete?: boolean | null;
  has_artwork: boolean;
  artwork_path?: string | null;
  has_lyrics: boolean;
  audio_path: string;
  added_at?: number;
}

export interface RemoteTrack {
  id: string;
  fingerprint: string;
  title: string;
  artist: string;
  album: string;
  year?: number | null;
  genre?: string;
  duration_s: number;
  format: string;
  audio_ext: string;
  size_bytes: number;
  complete?: boolean | null;
  has_artwork: boolean;
  artwork_ext?: string | null;
  has_lyrics: boolean;
}

export interface RemoteManifest {
  protocol: number;
  sender_name: string;
  sender_type: string;
  total_tracks: number;
  total_bytes: number;
  tracks: RemoteTrack[];
}

export interface PlaybackState {
  trackId: string | null;
  playing: boolean;
  positionMs: number;
  durationMs: number;
  queueIndex: number;
  queueSize: number;
  shuffle: boolean;
  repeatMode: number; // 0 = off, 1 = all, 2 = one
}

export interface SyncProgressEvent {
  phase: "start" | "track_start" | "track_done" | "track_error" | "done" | "cancelled";
  index: number;
  total: number;
  trackId?: string;
  title?: string;
  artist?: string;
  bytesDone?: number;
  bytesTotal?: number;
  error?: string;
  downloaded?: number;
  failed?: number;
}

export interface LanIpInfo {
  ip: string;
  iface: string;
  primary: boolean;
}

export interface ShareServerStatus {
  active: boolean;
  uri?: string | null;
  ip?: string | null;
  ips?: LanIpInfo[];
  port?: number | null;
  token?: string | null;
  senderName?: string;
  totalTracks: number;
  totalBytes: number;
  manifestRequests: number;
  audioSent: number;
  bytesSent: number;
  lastTrackTitle?: string | null;
}

export interface ParsedSyncUri {
  url: string;
  token: string;
  name?: string;
}

export interface LyricLine {
  time: number;
  text: string;
}
