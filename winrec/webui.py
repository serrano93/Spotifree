import json
import logging
import mimetypes
import os
import queue
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from . import __version__
from .capture import list_loopback_devices
from .config import Config, default_config
from .library import export_clean_music, find_existing_track, remove_track_files, scan_library
from .maintenance import run_maintenance
from .session import RecorderSession
from .settings import is_startup_enabled, load_settings, save_settings, set_startup_enabled
from .sync_server import SyncShareServer
from .util import setup_logging

log = logging.getLogger("winrec.webui")

_WEB_DIR = Path(__file__).resolve().parent / "web"
_ICON_PATH = Path(__file__).resolve().parent.parent / "assets" / "spotifree.ico"

_MIME_MAP = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".opus": "audio/ogg; codecs=opus",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".lrc": "text/plain; charset=utf-8",
    ".json": "application/json; charset=utf-8",
}

_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")

_EDITABLE_BOOLS = (
    "isolate_app",
    "enrich",
    "download_artwork",
    "download_lyrics",
    "embed_tags",
    "replaygain",
    "trim_silence",
    "split_on_seek",
    "skip_ads",
    "separate_incomplete",
    "organize_library",
    "generate_playlists",
    "auto_start_recording",
    "start_with_windows",
    "reduced_motion",
)


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _MIME_MAP:
        return _MIME_MAP[ext]
    mime, _ = mimetypes.guess_type(str(path))
    return mime or "application/octet-stream"


def _file_url(base_dir: Path, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        rel = path.resolve().relative_to(base_dir.resolve()).as_posix()
        return f"/api/file?rel={quote(rel, safe='')}"
    except Exception:
        return None


def _rel_posix(base_dir: Path, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.resolve().relative_to(base_dir.resolve()).as_posix()
    except Exception:
        return None


class SpotifreeController:
    """Controlador thread-safe compartido entre el servidor local HTTP/SSE y la bandeja."""

    def __init__(self, cfg: Config | None = None, persist_settings: bool = True):
        self._persist = persist_settings
        self.cfg = cfg if cfg is not None else (load_settings(default_config()) if persist_settings else default_config())
        self._lock = threading.Lock()
        self._sse_clients: list[queue.Queue] = []

        self._session: RecorderSession | None = None
        self._state = "stopped"  # stopped | waiting | recording | ad
        self._source_label = ""
        self._is_isolated = False
        self._active_seg_id: str | None = None
        self._active_started_at: float | None = None  # epoch seconds para cronómetro JS
        self._track: dict | None = None
        self._session_tracks: list[dict] = []
        self._session_by_id: dict[str, dict] = {}
        self._maint_running = False
        self._export_running = False
        self._sync = SyncShareServer()

        self.on_state_change = None  # hook para actualizar icono de bandeja
        self.pick_folder_fn = None   # hook hacia pywebview FileDialog.FOLDER
        self.hide_window_fn = None   # hook hacia pywebview window.hide()

    # --- SSE broadcast -----------------------------------------------------
    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=128)
        with self._lock:
            self._sse_clients.append(q)
        return q

    def unsubscribe(self, q: queue.Queue):
        with self._lock:
            if q in self._sse_clients:
                self._sse_clients.remove(q)

    def broadcast(self, event: str, data: dict):
        with self._lock:
            clients = list(self._sse_clients)
        msg = (event, data)
        for q in clients:
            try:
                q.put_nowait(msg)
            except queue.Full:
                if event == "level":
                    continue
                try:
                    q.get_nowait()
                    q.put_nowait(msg)
                except Exception:
                    pass

    # --- Serialización -----------------------------------------------------
    def config_dict(self) -> dict:
        return {
            "out_dir": str(Path(self.cfg.out_dir).resolve()),
            "audio_format": self.cfg.audio_format,
            "app_filter": self.cfg.app_filter or "Spotify",
            "isolate_app": bool(self.cfg.isolate_app),
            "device": self.cfg.device,
            "dedupe": self.cfg.dedupe,
            "enrich": bool(self.cfg.enrich),
            "download_artwork": bool(self.cfg.download_artwork),
            "download_lyrics": bool(self.cfg.download_lyrics),
            "embed_tags": bool(self.cfg.embed_tags),
            "replaygain": bool(self.cfg.replaygain),
            "trim_silence": bool(self.cfg.trim_silence),
            "silence_threshold_db": float(self.cfg.silence_threshold_db),
            "split_on_seek": bool(self.cfg.split_on_seek),
            "skip_ads": bool(self.cfg.skip_ads),
            "separate_incomplete": bool(self.cfg.separate_incomplete),
            "organize_library": bool(self.cfg.organize_library),
            "generate_playlists": bool(self.cfg.generate_playlists),
            "prebuffer_s": float(self.cfg.prebuffer_s),
            "auto_start_recording": bool(self.cfg.auto_start_recording),
            "start_with_windows": is_startup_enabled() if self._persist else bool(self.cfg.start_with_windows),
            "reduced_motion": bool(self.cfg.reduced_motion),
        }

    def get_library(self) -> list[dict]:
        base = Path(self.cfg.out_dir)
        out = []
        for item in scan_library(base):
            rel_json = _rel_posix(base, item["json_path"])
            out.append(
                {
                    "id": item["id"],
                    "rel": rel_json,
                    "title": item["title"],
                    "artist": item["artist"],
                    "album": item["album"],
                    "genre": item["genre"],
                    "year": item["year"],
                    "duration_s": item["duration_s"],
                    "size_bytes": item["size_bytes"],
                    "format": item["format"],
                    "complete": item["complete"],
                    "in_incomplete_dir": item["in_incomplete_dir"],
                    "started_at": item["started_at"],
                    "has_artwork": item["has_artwork"],
                    "has_lyrics": item["has_lyrics"],
                    "provider": item["provider"],
                    "audio_url": _file_url(base, item["audio_path"]),
                    "artwork_url": _file_url(base, item["artwork_path"]),
                    "lrc_rel": _rel_posix(base, item["lrc_path"]),
                    "audio_rel": _rel_posix(base, item["audio_path"]),
                }
            )
        return out

    def count_flac(self) -> int:
        base = Path(self.cfg.out_dir)
        if not base.exists():
            return 0
        return sum(
            1
            for p in base.rglob("*.flac")
            if ".winrec" not in {part.lower() for part in p.relative_to(base).parts[:-1]}
        )

    def get_devices(self) -> list[dict]:
        try:
            return list_loopback_devices()
        except Exception:
            return []

    def snapshot(self) -> dict:
        with self._lock:
            state = self._state
            source_label = self._source_label
            is_isolated = self._is_isolated
            active_started = self._active_started_at
            track = dict(self._track) if self._track else None
            session_tracks = [dict(x) for x in self._session_tracks]
        return {
            "version": __version__,
            "state": state,
            "running": self.is_running,
            "source_label": source_label,
            "is_isolated": is_isolated,
            "active_started_at": active_started,
            "track": track,
            "session_tracks": session_tracks,
            "config": self.config_dict(),
            "devices": self.get_devices(),
            "library": self.get_library(),
            "flac_count": self.count_flac(),
        }

    @property
    def is_running(self) -> bool:
        return self._session is not None and self._session.is_running

    def _set_state(self, state: str, tooltip: str | None = None):
        with self._lock:
            self._state = state
            active_started = self._active_started_at if state == "recording" else None
            source_label = self._source_label
        self.broadcast(
            "state",
            {
                "state": state,
                "running": self.is_running,
                "active_started_at": active_started,
                "source_label": source_label,
                "is_isolated": self._is_isolated,
            },
        )
        if self.on_state_change is not None:
            try:
                self.on_state_change(state, tooltip or f"Spotifree — {state}")
            except Exception:
                pass

    # --- Sesión de grabación -----------------------------------------------
    def start_session(self):
        if self.is_running:
            return
        if self._persist:
            try:
                save_settings(self.cfg)
            except Exception:
                pass

        session = RecorderSession(
            self.cfg,
            on_event=self._on_smtc_event,
            on_segment_open=self._on_seg_open,
            on_segment_close=self._on_seg_close,
            on_segment_saved=self._on_seg_saved,
            on_segment_discarded=self._on_seg_discarded,
            on_segment_error=self._on_seg_error,
            on_enriched=self._on_enriched,
            on_level=lambda peak: self.broadcast("level", {"peak": round(float(peak), 4)}),
            on_capture_status=self._on_capture_status,
        )
        session.start()
        with self._lock:
            self._session = session
            self._is_isolated = session.is_isolated
            prefix = "Aislado: " if session.is_isolated else "Dispositivo: "
            self._source_label = f"{prefix}{session.device_name}"
        self._set_state("waiting", "Spotifree — En pausa")

    def stop_session(self):
        with self._lock:
            session = self._session
            self._session = None
            self._active_seg_id = None
            self._active_started_at = None
            self._source_label = ""
        if session is not None:
            session.stop()
        self._set_state("stopped", "Spotifree — Detenido")

    def _on_capture_status(self, msg: str):
        prefix = "Aislado: " if self._is_isolated else ""
        with self._lock:
            self._source_label = f"{prefix}{msg}"
        self.broadcast("capture_status", {"source_label": self._source_label})

    def _on_smtc_event(self, ev):
        kind = ev[0]
        if kind == "track_change":
            info = ev[1]
            existing = find_existing_track(Path(self.cfg.out_dir), info.artist, info.title)
            base = Path(self.cfg.out_dir)
            art_url = _file_url(base, existing.get("artwork_path")) if existing else None
            track = {
                "title": info.title or "Sin título",
                "artist": info.artist or "",
                "album": info.album or "",
                "app_id": info.app_id or "",
                "artwork_url": art_url,
                "is_ad": False,
            }
            with self._lock:
                self._track = track
            self.broadcast("track", track)
        elif kind == "ad":
            track = {
                "title": "Anuncio detectado (omitido)",
                "artist": "Esperando a la siguiente canción…",
                "album": "",
                "app_id": "",
                "artwork_url": None,
                "is_ad": True,
            }
            with self._lock:
                self._track = track
            self.broadcast("track", track)
            if self.is_running:
                self._set_state("ad", "Spotifree — Anuncio omitido")
        elif kind == "pause" and self.is_running:
            with self._lock:
                self._active_started_at = None
            self._set_state("waiting", "Spotifree — En pausa")

    def _on_seg_open(self, seg):
        now_epoch = time.time()
        entry = {
            "id": seg.id,
            "title": (seg.source or {}).get("title") or seg.id,
            "artist": (seg.source or {}).get("artist") or "",
            "album": (seg.source or {}).get("album") or "",
            "duration_s": 0.0,
            "status": "recording",
            "complete": None,
            "provider": "",
            "extras": [],
            "rel": None,
            "audio_url": None,
            "artwork_url": None,
        }
        with self._lock:
            self._active_seg_id = seg.id
            self._active_started_at = now_epoch
            self._session_by_id[seg.id] = entry
            self._session_tracks.insert(0, entry)
        self.broadcast("segment_open", dict(entry))
        self._set_state("recording", f"Spotifree — Grabando: {entry['artist']} — {entry['title']}")

    def _on_seg_close(self, seg):
        dur = max(0.0, (seg.ended_mono or seg.started_mono) - seg.started_mono)
        with self._lock:
            if self._active_seg_id == seg.id:
                self._active_seg_id = None
                self._active_started_at = None
            entry = self._session_by_id.get(seg.id)
            if entry is not None:
                entry["duration_s"] = round(dur, 1)
                entry["status"] = seg.end_reason or "processing"
                payload = dict(entry)
            else:
                payload = {"id": seg.id, "duration_s": round(dur, 1), "status": seg.end_reason or "processing"}
        self.broadcast("segment_close", payload)
        if self.is_running:
            self._set_state("waiting", "Spotifree — En pausa")

    def _on_seg_saved(self, seg):
        base = Path(self.cfg.out_dir)
        doc = {}
        if seg.json_path and seg.json_path.exists():
            try:
                doc = json.loads(seg.json_path.read_text(encoding="utf-8"))
            except Exception:
                doc = {}
        cap = doc.get("capture") or {}
        with self._lock:
            entry = self._session_by_id.get(seg.id)
            if entry is not None:
                if cap.get("duration_s") is not None:
                    entry["duration_s"] = float(cap["duration_s"])
                entry["complete"] = cap.get("complete")
                if cap.get("complete") is True:
                    entry["status"] = "complete"
                elif cap.get("complete") is False:
                    entry["status"] = "incomplete"
                else:
                    entry["status"] = "saved"
                entry["rel"] = _rel_posix(base, seg.json_path)
                entry["audio_url"] = _file_url(base, seg.audio_path)
                payload = dict(entry)
            else:
                payload = {"id": seg.id}
        self.broadcast("segment_saved", payload)
        self.broadcast("library_changed", {"flac_count": self.count_flac()})

    def _on_seg_discarded(self, seg, reason: str = "too_short"):
        with self._lock:
            if self._active_seg_id == seg.id:
                self._active_seg_id = None
                self._active_started_at = None
            entry = self._session_by_id.get(seg.id)
            if reason == "duplicate" and entry is not None:
                entry["status"] = "duplicate"
            elif entry is not None:
                self._session_by_id.pop(seg.id, None)
                self._session_tracks = [e for e in self._session_tracks if e["id"] != seg.id]
        self.broadcast("segment_discarded", {"id": seg.id, "reason": reason})
        if self.is_running:
            self._set_state("waiting", "Spotifree — En pausa")

    def _on_seg_error(self, seg, message: str):
        with self._lock:
            if self._active_seg_id == seg.id:
                self._active_seg_id = None
                self._active_started_at = None
            entry = self._session_by_id.get(seg.id)
            title = (seg.source or {}).get("title") or seg.id
            if entry is not None:
                entry["status"] = "error"
                entry["error"] = message
                title = entry.get("title") or title
        self.broadcast("segment_error", {"id": seg.id, "error": message})
        self.broadcast("error", {"message": f"Error guardando «{title}»: {message}"})

    def _on_enriched(self, seg_id: str, enriched: dict):
        base = Path(self.cfg.out_dir)
        # localizar archivo actualizado en biblioteca (puede haberse movido a Artista/Álbum/)
        art_url = None
        rel_json = None
        audio_url = None
        for item in scan_library(base):
            if item["id"] == seg_id:
                art_url = _file_url(base, item["artwork_path"])
                rel_json = _rel_posix(base, item["json_path"])
                audio_url = _file_url(base, item["audio_path"])
                break

        extras = []
        if enriched.get("artwork_file"):
            extras.append("img")
        if enriched.get("lyrics_file"):
            extras.append("lrc")
        if self.cfg.embed_tags:
            extras.append("tags")

        with self._lock:
            entry = self._session_by_id.get(seg_id)
            if entry is not None:
                entry["provider"] = enriched.get("provider", "ok")
                entry["extras"] = extras
                if enriched.get("title"):
                    entry["title"] = enriched["title"]
                if enriched.get("artist"):
                    entry["artist"] = enriched["artist"]
                if enriched.get("album"):
                    entry["album"] = enriched["album"]
                if art_url:
                    entry["artwork_url"] = art_url
                if rel_json:
                    entry["rel"] = rel_json
                if audio_url:
                    entry["audio_url"] = audio_url
                payload = dict(entry)
            else:
                payload = {"id": seg_id, "provider": enriched.get("provider", "ok"), "extras": extras, "artwork_url": art_url}
            if self._track and art_url and (self._track.get("title") or "").lower() == (enriched.get("title") or "").lower():
                self._track["artwork_url"] = art_url
                track_update = dict(self._track)
            else:
                track_update = None

        self.broadcast("enriched", payload)
        if track_update is not None:
            self.broadcast("track", track_update)
        self.broadcast("library_changed", {"flac_count": self.count_flac()})

    # --- Ajustes y acciones ------------------------------------------------
    def update_settings(self, patch: dict) -> dict:
        if "out_dir" in patch and patch["out_dir"]:
            self.cfg.out_dir = Path(str(patch["out_dir"]))
        if "audio_format" in patch and patch["audio_format"] in ("opus", "flac", "mp3"):
            self.cfg.audio_format = patch["audio_format"]
        if "app_filter" in patch:
            self.cfg.app_filter = (str(patch["app_filter"]) or "").strip() or None
        if "device" in patch:
            val = patch["device"]
            self.cfg.device = str(val).strip() if val not in (None, "", "default") else None
        if "dedupe" in patch and patch["dedupe"] in ("smart", "skip", "off"):
            self.cfg.dedupe = patch["dedupe"]
        if "prebuffer_s" in patch:
            try:
                self.cfg.prebuffer_s = max(0.0, min(5.0, float(patch["prebuffer_s"])))
            except (TypeError, ValueError):
                pass
        if "silence_threshold_db" in patch:
            try:
                self.cfg.silence_threshold_db = float(patch["silence_threshold_db"])
            except (TypeError, ValueError):
                pass
        for key in _EDITABLE_BOOLS:
            if key in patch:
                setattr(self.cfg, key, bool(patch[key]))

        if "start_with_windows" in patch and self._persist:
            set_startup_enabled(bool(patch["start_with_windows"]))

        if self._persist:
            try:
                save_settings(self.cfg)
            except Exception:
                pass
        cfg_out = self.config_dict()
        self.broadcast("config", cfg_out)
        if "out_dir" in patch:
            self.broadcast("library_changed", {"flac_count": self.count_flac()})
        return cfg_out

    def safe_resolve(self, rel: str) -> Path | None:
        if not rel:
            return None
        base = Path(self.cfg.out_dir).resolve()
        try:
            target = (base / rel).resolve()
            if not target.is_relative_to(base):
                return None
            return target
        except Exception:
            return None

    def delete_track(self, rel: str) -> bool:
        jp = self.safe_resolve(rel)
        if jp is None or not jp.exists() or jp.suffix.lower() != ".json":
            return False
        doc = json.loads(jp.read_text(encoding="utf-8"))
        enr = doc.get("enriched") or {}
        audio_name = doc.get("file")
        art_name = enr.get("artwork_file")
        lrc_name = enr.get("lyrics_file")
        entry = {
            "json_path": jp,
            "audio_path": jp.parent / audio_name if audio_name else None,
            "artwork_path": jp.parent / art_name if art_name else None,
            "lrc_path": jp.parent / lrc_name if lrc_name else (jp.with_suffix(".lrc") if jp.with_suffix(".lrc").exists() else None),
        }
        remove_track_files(entry)
        self.broadcast("library_changed", {"flac_count": self.count_flac()})
        return True

    def reveal_track(self, rel: str) -> bool:
        target = self.safe_resolve(rel)
        if target is None or not target.exists():
            return self.open_folder()
        try:
            subprocess.Popen(["explorer", "/select,", str(target)])
            return True
        except Exception:
            return self.open_folder()

    def open_folder(self) -> bool:
        base = Path(self.cfg.out_dir).resolve()
        base.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(base))
            return True
        except Exception:
            return False

    def read_lyrics(self, rel: str) -> dict:
        target = self.safe_resolve(rel)
        if target is None or not target.exists():
            return {"synced": None, "plain": None}
        if target.suffix.lower() == ".lrc":
            return {"synced": target.read_text(encoding="utf-8"), "plain": None}
        if target.suffix.lower() == ".json":
            doc = json.loads(target.read_text(encoding="utf-8"))
            enr = doc.get("enriched") or {}
            lrc_name = enr.get("lyrics_file")
            lrc_cand = target.parent / lrc_name if lrc_name else target.with_suffix(".lrc")
            if lrc_cand.exists():
                return {"synced": lrc_cand.read_text(encoding="utf-8"), "plain": None}
        return {"synced": None, "plain": None}

    def start_maintenance(self, convert_to: str | None = None) -> bool:
        if self._maint_running:
            return False
        self._maint_running = True

        def _worker():
            try:
                stats = run_maintenance(
                    Path(self.cfg.out_dir),
                    convert_to=convert_to,
                    re_enrich=bool(self.cfg.enrich),
                    embed_tags_flag=bool(self.cfg.embed_tags),
                    replaygain_flag=bool(self.cfg.replaygain),
                    organize=bool(self.cfg.organize_library),
                    separate_incomplete=bool(self.cfg.separate_incomplete),
                    download_artwork=bool(self.cfg.download_artwork),
                    download_lyrics=bool(self.cfg.download_lyrics),
                    itunes_min_interval_s=self.cfg.itunes_min_interval_s,
                    deezer_min_interval_s=self.cfg.deezer_min_interval_s,
                    musicbrainz_min_interval_s=self.cfg.musicbrainz_min_interval_s,
                    on_progress=lambda i, n, label: self.broadcast(
                        "maint_progress", {"index": i, "total": n, "label": label}
                    ),
                )
                self.broadcast("maint_done", stats)
                self.broadcast("library_changed", {"flac_count": self.count_flac()})
            except Exception as exc:
                self.broadcast("error", {"message": f"Error en repaso: {exc}"})
            finally:
                self._maint_running = False

        threading.Thread(target=_worker, name="webui-maint", daemon=True).start()
        return True

    def start_export(self, dest: str) -> bool:
        if self._export_running or not dest:
            return False
        self._export_running = True

        def _worker():
            try:
                stats = export_clean_music(
                    Path(self.cfg.out_dir),
                    Path(dest),
                    include_incomplete=False,
                    include_lrc=True,
                    organize=True,
                )
                self.broadcast("export_done", {"dest": dest, **stats})
            except Exception as exc:
                self.broadcast("error", {"message": f"Error al exportar: {exc}"})
            finally:
                self._export_running = False

        threading.Thread(target=_worker, name="webui-export", daemon=True).start()
        return True

    def sync_status(self) -> dict:
        return self._sync.status()

    def start_sync_share(self, body: dict | None = None) -> dict:
        body = body or {}
        scope = str(body.get("scope") or "complete")
        track_ids = body.get("track_ids")
        if not isinstance(track_ids, list):
            track_ids = None
        ip_override = body.get("ip") or None
        sender_name = body.get("sender_name") or None
        st = self._sync.start(
            Path(self.cfg.out_dir),
            scope=scope,
            track_ids=track_ids,
            ip_override=ip_override,
            sender_name=sender_name,
            on_progress=lambda s: self.broadcast("sync_status", s),
        )
        return st

    def stop_sync_share(self) -> dict:
        st = self._sync.stop()
        self.broadcast("sync_status", st)
        return st


def _make_handler(ctrl: SpotifreeController):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):  # noqa: A002
            return

        def _send_json(self, payload: dict | list, status: int = 200):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def _send_static(self, file_path: Path):
            if not file_path.exists() or not file_path.is_file():
                self.send_error(404)
                return
            data = file_path.read_bytes()
            try:
                self.send_response(200)
                self.send_header("Content-Type", _guess_mime(file_path))
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return

        def _send_media(self, file_path: Path):
            size = file_path.stat().st_size
            mime = _guess_mime(file_path)
            range_hdr = self.headers.get("Range")
            if range_hdr:
                m = _RANGE_RE.match(range_hdr.strip())
                if m:
                    s_raw, e_raw = m.group(1), m.group(2)
                    start = int(s_raw) if s_raw else 0
                    end = int(e_raw) if e_raw else size - 1
                    if start >= size or end < start:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.end_headers()
                        return
                    end = min(end, size - 1)
                    length = end - start + 1
                    try:
                        self.send_response(206)
                        self.send_header("Content-Type", mime)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                        self.send_header("Content-Length", str(length))
                        self.send_header("Cache-Control", "no-cache")
                        self.end_headers()
                        with open(file_path, "rb") as f:
                            f.seek(start)
                            rem = length
                            while rem > 0:
                                chunk = f.read(min(65536, rem))
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                                rem -= len(chunk)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        return
                    return

            try:
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                with open(file_path, "rb") as f:
                    while True:
                        chunk = f.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return

        def _send_sse(self):
            q = ctrl.subscribe()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                init = json.dumps({"ok": True}, ensure_ascii=False)
                self.wfile.write(f"event: connected\ndata: {init}\n\n".encode("utf-8"))
                self.wfile.flush()
                while True:
                    try:
                        event, data = q.get(timeout=15.0)
                        payload = json.dumps(data, ensure_ascii=False)
                        self.wfile.write(f"event: {event}\ndata: {payload}\n\n".encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                ctrl.unsubscribe(q)

        def do_GET(self):  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                return self._send_static(_WEB_DIR / "index.html")
            if path == "/styles.css":
                return self._send_static(_WEB_DIR / "styles.css")
            if path == "/app.js":
                return self._send_static(_WEB_DIR / "app.js")
            if path == "/icon.ico":
                return self._send_static(_ICON_PATH)
            if path == "/api/state":
                return self._send_json(ctrl.snapshot())
            if path == "/api/devices":
                return self._send_json(ctrl.get_devices())
            if path == "/api/library":
                return self._send_json({"items": ctrl.get_library(), "flac_count": ctrl.count_flac()})
            if path == "/api/events":
                return self._send_sse()
            if path == "/api/file":
                rel = (qs.get("rel") or [""])[0]
                target = ctrl.safe_resolve(rel)
                if target is None or not target.exists() or not target.is_file():
                    self.send_error(403 if rel and target is None else 404)
                    return
                return self._send_media(target)
            if path == "/api/lyrics":
                rel = (qs.get("rel") or [""])[0]
                return self._send_json(ctrl.read_lyrics(rel))
            if path == "/api/sync/status":
                return self._send_json(ctrl.sync_status())
            self.send_error(404)

        def do_POST(self):  # noqa: N802
            path = urlparse(self.path).path
            try:
                body = self._read_json()
            except Exception:
                return self._send_json({"ok": False, "error": "JSON inválido"}, status=400)

            try:
                if path == "/api/session/start":
                    if body:
                        ctrl.update_settings(body)
                    ctrl.start_session()
                    return self._send_json({"ok": True, "state": ctrl.snapshot()})
                if path == "/api/session/stop":
                    ctrl.stop_session()
                    return self._send_json({"ok": True, "state": ctrl.snapshot()})
                if path == "/api/settings":
                    cfg_out = ctrl.update_settings(body)
                    return self._send_json({"ok": True, "config": cfg_out})
                if path == "/api/library/delete":
                    ok = ctrl.delete_track(body.get("rel") or "")
                    return self._send_json({"ok": ok}, status=200 if ok else 404)
                if path == "/api/library/reveal":
                    ok = ctrl.reveal_track(body.get("rel") or "")
                    return self._send_json({"ok": ok})
                if path == "/api/folder/open":
                    return self._send_json({"ok": ctrl.open_folder()})
                if path == "/api/folder/pick":
                    if ctrl.pick_folder_fn is None:
                        return self._send_json({"ok": False, "path": None})
                    picked = ctrl.pick_folder_fn(body.get("title") or "Elige una carpeta")
                    return self._send_json({"ok": bool(picked), "path": picked})
                if path == "/api/maintenance":
                    ok = ctrl.start_maintenance(convert_to=body.get("convert_to"))
                    return self._send_json({"ok": ok})
                if path == "/api/export":
                    dest = body.get("dest")
                    if not dest and ctrl.pick_folder_fn is not None:
                        dest = ctrl.pick_folder_fn("Elige la carpeta destino para la música limpia")
                    if not dest:
                        return self._send_json({"ok": False, "cancelled": True})
                    ok = ctrl.start_export(dest)
                    return self._send_json({"ok": ok, "dest": dest})
                if path == "/api/window/tray":
                    if ctrl.hide_window_fn is not None:
                        ctrl.hide_window_fn()
                        return self._send_json({"ok": True})
                    return self._send_json({"ok": False})
                if path == "/api/sync/start":
                    st = ctrl.start_sync_share(body)
                    return self._send_json({"ok": True, **st})
                if path == "/api/sync/stop":
                    st = ctrl.stop_sync_share()
                    return self._send_json({"ok": True, **st})
                self.send_error(404)
            except Exception as exc:
                log.exception("error en POST %s", path)
                return self._send_json({"ok": False, "error": str(exc)}, status=500)

    return Handler


class LocalWebServer:
    def __init__(self, ctrl: SpotifreeController, host: str = "127.0.0.1", port: int = 0):
        self.ctrl = ctrl
        self.server = ThreadingHTTPServer((host, port), _make_handler(ctrl))
        self.server.daemon_threads = True
        self.host, self.port = self.server.server_address
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    def start(self):
        self._thread = threading.Thread(target=self.server.serve_forever, name="webui-http", daemon=True)
        self._thread.start()
        log.info("Spotifree WebUI escuchando en %s", self.url)

    def stop(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None


def run_webui(cfg: Config | None = None):
    import webview
    from .ui_tk import make_tray_icon

    setup_logging(False)
    ctrl = SpotifreeController(cfg=cfg, persist_settings=True)
    srv = LocalWebServer(ctrl)
    srv.start()

    tray_icon_holder: dict = {"icon": None, "state": "stopped", "quitting": False}

    window = webview.create_window(
        "Spotifree",
        srv.url,
        width=1120,
        height=760,
        min_size=(860, 620),
        background_color="#0C0E0E",
        hidden=bool(ctrl.cfg.start_in_tray),
    )

    def _pick_folder(title: str) -> str | None:
        try:
            res = window.create_file_dialog(
                webview.FileDialog.FOLDER,
                directory=str(Path(ctrl.cfg.out_dir).resolve()),
            )
            if res and len(res) > 0:
                return str(res[0])
        except Exception:
            log.debug("error en selector de carpeta", exc_info=True)
        return None

    def _hide_to_tray():
        try:
            window.hide()
        except Exception:
            pass

    def _show_window():
        try:
            window.show()
            window.restore()
        except Exception:
            pass

    def _toggle_recording():
        if ctrl.is_running:
            threading.Thread(target=ctrl.stop_session, daemon=True).start()
        else:
            threading.Thread(target=ctrl.start_session, daemon=True).start()

    def _quit_all():
        tray_icon_holder["quitting"] = True
        try:
            window.destroy()
        except Exception:
            pass

    ctrl.pick_folder_fn = _pick_folder
    ctrl.hide_window_fn = _hide_to_tray

    def _update_tray(state: str, tooltip: str):
        icon = tray_icon_holder.get("icon")
        if icon is None:
            return
        try:
            tray_state = "recording" if state == "recording" else ("waiting" if state in ("waiting", "ad") else "stopped")
            if tray_state != tray_icon_holder["state"]:
                tray_icon_holder["state"] = tray_state
                icon.icon = make_tray_icon(tray_state)
            icon.title = tooltip
        except Exception:
            pass

    ctrl.on_state_change = _update_tray

    try:
        import pystray

        menu = pystray.Menu(
            pystray.MenuItem("Mostrar Spotifree", _show_window, default=True),
            pystray.MenuItem("Iniciar / Detener grabación", _toggle_recording),
            pystray.MenuItem("Abrir carpeta", lambda: ctrl.open_folder()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Salir", _quit_all),
        )
        tray = pystray.Icon("spotifree", make_tray_icon("stopped"), "Spotifree — Detenido", menu=menu)
        tray_icon_holder["icon"] = tray
        threading.Thread(target=tray.run, name="tray", daemon=True).start()
    except Exception:
        log.debug("bandeja del sistema no disponible", exc_info=True)

    def _on_closed():
        ctrl.stop_sync_share()
        ctrl.stop_session()
        icon = tray_icon_holder.get("icon")
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        srv.stop()

    window.events.closed += _on_closed

    def _after_start():
        if ctrl.cfg.auto_start_recording:
            time.sleep(0.5)
            try:
                ctrl.start_session()
            except Exception as exc:
                ctrl.broadcast("error", {"message": str(exc)})

    ico_arg = str(_ICON_PATH) if _ICON_PATH.exists() else None
    webview.start(_after_start, gui="edgechromium", icon=ico_arg)


def main():
    run_webui()


if __name__ == "__main__":
    main()
