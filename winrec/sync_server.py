"""Servidor LAN temporal para sincronizar Spotifree PC ↔ móvil mediante QR (`spotifree-sync` v1)."""

from __future__ import annotations

import hmac
import io
import json
import logging
import mimetypes
import re
import secrets
import socket
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import psutil

from .library import scan_library

log = logging.getLogger("winrec.sync")

PROTOCOL_VERSION = 1
PREFERRED_PORT = 48765

_MIME_MAP = {
    ".opus": "audio/ogg; codecs=opus",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".lrc": "text/plain; charset=utf-8",
    ".json": "application/json; charset=utf-8",
}

_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
_VIRTUAL_IFACE_HINTS = (
    "vethernet",
    "wsl",
    "docker",
    "virtualbox",
    "vmware",
    "tailscale",
    "zerotier",
    "hyper-v",
    "loopback",
    "bluetooth",
)


def _norm_text(s: str | None) -> str:
    if not s:
        return ""
    nfd = unicodedata.normalize("NFD", str(s))
    no_marks = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    low = no_marks.lower()
    cleaned = re.sub(r"[^a-z0-9 ]+", " ", low)
    return re.sub(r"\s+", " ", cleaned).strip()


def track_fingerprint(artist: str | None, title: str | None) -> str:
    return f"{_norm_text(artist)}::{_norm_text(title)}"


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _MIME_MAP:
        return _MIME_MAP[ext]
    mime, _ = mimetypes.guess_type(str(path))
    return mime or "application/octet-stream"


def get_lan_ips() -> list[dict]:
    """Devuelve IPs IPv4 utilizables en LAN ordenadas con la primaria primero."""
    primary_ip: str | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("1.1.1.1", 80))
            cand = sock.getsockname()[0]
            if cand and not cand.startswith("127.") and not cand.startswith("169.254."):
                primary_ip = cand
        finally:
            sock.close()
    except OSError:
        pass

    found: list[dict] = []
    seen: set[str] = set()
    try:
        addrs = psutil.net_if_addrs()
    except Exception:
        addrs = {}

    for iface, entries in addrs.items():
        low_name = iface.lower()
        is_virtual = any(h in low_name for h in _VIRTUAL_IFACE_HINTS)
        for entry in entries:
            if entry.family != socket.AF_INET:
                continue
            ip = entry.address
            if not ip or ip.startswith("127.") or ip.startswith("169.254.") or ip in seen:
                continue
            seen.add(ip)
            found.append(
                {
                    "ip": ip,
                    "iface": iface,
                    "primary": ip == primary_ip,
                    "_virtual": is_virtual,
                }
            )

    if primary_ip and primary_ip not in seen:
        found.append({"ip": primary_ip, "iface": "default", "primary": True, "_virtual": False})

    found.sort(key=lambda d: (0 if d["primary"] else 1, 1 if d["_virtual"] else 0, d["ip"]))
    if found and not any(d["primary"] for d in found):
        found[0]["primary"] = True
    return [{"ip": d["ip"], "iface": d["iface"], "primary": d["primary"]} for d in found]


def make_qr_svg(uri: str) -> str:
    import segno

    qr = segno.make(uri, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", xmldecl=False, omitsize=True, border=2, dark="#0B0D0D", light="#FFFFFF")
    return buf.getvalue().decode("utf-8")


def _default_sender_name() -> str:
    host = socket.gethostname() or "PC"
    return f"PC ({host})"


class SyncShareServer:
    """Servidor HTTP temporal en 0.0.0.0 para el protocolo `spotifree-sync` v1."""

    def __init__(self):
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._token: str | None = None
        self._uri: str | None = None
        self._qr_svg: str | None = None
        self._ip: str | None = None
        self._ips: list[dict] = []
        self._port: int | None = None
        self._sender_name: str = _default_sender_name()
        self._scope: str = "complete"
        self._snapshot: dict[str, dict] = {}
        self._manifest: dict | None = None
        self._manifest_requests = 0
        self._audio_sent = 0
        self._bytes_sent = 0
        self._last_track_title: str | None = None
        self._on_progress = None

    def _emit_progress(self):
        cb = self._on_progress
        if cb is not None:
            try:
                cb(self.status())
            except Exception:
                log.debug("error en callback de progreso sync", exc_info=True)

    def _make_handler(self):
        srv_ref = self

        class SyncHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):  # noqa: A002
                return

            def _add_cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "X-Spotifree-Token, Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")

            def _check_auth(self, qs: dict) -> bool:
                with srv_ref._lock:
                    expected = srv_ref._token
                if not expected:
                    return False
                provided = (qs.get("token") or [""])[0] or (self.headers.get("X-Spotifree-Token") or "")
                if not provided:
                    return False
                return hmac.compare_digest(provided, expected)

            def _send_bytes(self, data: bytes, content_type: str, status: int = 200):
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self._add_cors()
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return

            def _send_json(self, payload: dict, status: int = 200):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self._send_bytes(body, "application/json; charset=utf-8", status)

            def _send_file(self, path: Path, count_audio: bool = False, track_title: str | None = None):
                if not path.exists() or not path.is_file():
                    self._send_json({"error": "not_found"}, 404)
                    return
                size = path.stat().st_size
                mime = _guess_mime(path)
                range_hdr = self.headers.get("Range")
                start = 0
                end = size - 1
                is_range = False
                if range_hdr:
                    m = _RANGE_RE.match(range_hdr.strip())
                    if m:
                        s_raw, e_raw = m.group(1), m.group(2)
                        start = int(s_raw) if s_raw else 0
                        end = int(e_raw) if e_raw else size - 1
                        if start >= size or end < start:
                            try:
                                self.send_response(416)
                                self.send_header("Content-Range", f"bytes */{size}")
                                self._add_cors()
                                self.end_headers()
                            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                                pass
                            return
                        end = min(end, size - 1)
                        is_range = True

                length = end - start + 1
                sent = 0
                completed = False
                try:
                    self.send_response(206 if is_range else 200)
                    self.send_header("Content-Type", mime)
                    self.send_header("Accept-Ranges", "bytes")
                    if is_range:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.send_header("Content-Length", str(length))
                    self.send_header("Cache-Control", "no-store")
                    self._add_cors()
                    self.end_headers()
                    with open(path, "rb") as f:
                        f.seek(start)
                        rem = length
                        while rem > 0:
                            chunk = f.read(min(65536, rem))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            sent += len(chunk)
                            rem -= len(chunk)
                    completed = sent == length
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return

                if count_audio and completed and not is_range:
                    with srv_ref._lock:
                        srv_ref._audio_sent += 1
                        srv_ref._bytes_sent += sent
                        if track_title:
                            srv_ref._last_track_title = track_title
                    srv_ref._emit_progress()
                elif count_audio and sent > 0 and is_range:
                    with srv_ref._lock:
                        srv_ref._bytes_sent += sent
                        if track_title:
                            srv_ref._last_track_title = track_title

            def do_OPTIONS(self):  # noqa: N802
                try:
                    self.send_response(204)
                    self._add_cors()
                    self.end_headers()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass

            def do_GET(self):  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path
                qs = parse_qs(parsed.query)

                if not path.startswith("/sync/"):
                    return self._send_json({"error": "not_found"}, 404)
                if not self._check_auth(qs):
                    return self._send_json({"error": "unauthorized"}, 401)

                if path == "/sync/manifest":
                    with srv_ref._lock:
                        manifest = srv_ref._manifest
                        if manifest is None:
                            return self._send_json({"error": "inactive"}, 404)
                        srv_ref._manifest_requests += 1
                    srv_ref._emit_progress()
                    return self._send_json(manifest, 200)

                parts = path.strip("/").split("/")
                if len(parts) == 3 and parts[0] == "sync":
                    kind, track_id = parts[1], unquote(parts[2])
                    with srv_ref._lock:
                        item = srv_ref._snapshot.get(track_id)
                    if item is None:
                        return self._send_json({"error": "track_not_found"}, 404)
                    if kind == "audio":
                        return self._send_file(item["audio_path"], count_audio=True, track_title=item.get("title"))
                    if kind == "artwork":
                        art = item.get("artwork_path")
                        if not art:
                            return self._send_json({"error": "no_artwork"}, 404)
                        return self._send_file(art)
                    if kind == "lyrics":
                        lrc = item.get("lrc_path")
                        if not lrc:
                            return self._send_json({"error": "no_lyrics"}, 404)
                        return self._send_file(lrc)

                return self._send_json({"error": "not_found"}, 404)

        return SyncHandler

    def _build_snapshot(self, out_dir: Path, scope: str, track_ids: list[str] | None, sender_name: str):
        base = Path(out_dir)
        all_items = scan_library(base)
        selected: list[dict] = []
        id_set = set(track_ids or [])

        for item in all_items:
            audio_path = item.get("audio_path")
            if not audio_path or not audio_path.exists():
                continue
            is_inc = bool(item.get("in_incomplete_dir") or item.get("complete") is False)
            if scope == "complete":
                if is_inc:
                    continue
            elif scope == "custom":
                rel = None
                jp = item.get("json_path")
                if jp is not None:
                    try:
                        rel = jp.resolve().relative_to(base.resolve()).as_posix()
                    except Exception:
                        rel = None
                if item["id"] not in id_set and (rel is None or rel not in id_set):
                    continue
            # scope == "all" keeps everything
            selected.append(item)

        snap: dict[str, dict] = {}
        manifest_tracks: list[dict] = []
        total_bytes = 0
        for item in selected:
            audio_path: Path = item["audio_path"]
            art_path: Path | None = item.get("artwork_path")
            lrc_path: Path | None = item.get("lrc_path")
            size_bytes = int(item.get("size_bytes") or audio_path.stat().st_size)
            total_bytes += size_bytes
            snap[item["id"]] = item
            manifest_tracks.append(
                {
                    "id": item["id"],
                    "fingerprint": track_fingerprint(item.get("artist"), item.get("title")),
                    "title": item.get("title") or item["id"],
                    "artist": item.get("artist") or "",
                    "album": item.get("album") or "",
                    "year": item.get("year"),
                    "genre": item.get("genre") or "",
                    "duration_s": float(item.get("duration_s") or 0.0),
                    "format": (item.get("format") or audio_path.suffix.lstrip(".")).lower(),
                    "audio_ext": audio_path.suffix.lower() or ".opus",
                    "size_bytes": size_bytes,
                    "complete": item.get("complete"),
                    "has_artwork": bool(art_path and art_path.exists()),
                    "artwork_ext": art_path.suffix.lower() if art_path and art_path.exists() else None,
                    "has_lyrics": bool(lrc_path and lrc_path.exists()),
                }
            )

        manifest = {
            "protocol": PROTOCOL_VERSION,
            "sender_name": sender_name,
            "sender_type": "pc",
            "total_tracks": len(manifest_tracks),
            "total_bytes": total_bytes,
            "tracks": manifest_tracks,
        }
        return snap, manifest

    def start(
        self,
        out_dir: Path,
        scope: str = "complete",
        track_ids: list[str] | None = None,
        ip_override: str | None = None,
        sender_name: str | None = None,
        on_progress=None,
    ) -> dict:
        self.stop()

        norm_scope = scope if scope in ("complete", "all", "custom") else "complete"
        name = (sender_name or "").strip() or _default_sender_name()
        ips = get_lan_ips()
        chosen_ip = (ip_override or "").strip()
        valid_ips = {d["ip"] for d in ips}
        if not chosen_ip or (valid_ips and chosen_ip not in valid_ips):
            chosen_ip = ips[0]["ip"] if ips else "127.0.0.1"

        snap, manifest = self._build_snapshot(out_dir, norm_scope, track_ids, name)
        token = secrets.token_urlsafe(18)  # 24 chars

        handler = self._make_handler()
        server: ThreadingHTTPServer | None = None
        for cand_port in (PREFERRED_PORT, 0):
            try:
                server = ThreadingHTTPServer(("0.0.0.0", cand_port), handler)
                break
            except OSError:
                continue
        if server is None:
            raise RuntimeError("No se pudo abrir un puerto LAN para sincronizar")

        server.daemon_threads = True
        port = server.server_address[1]
        base_url = f"http://{chosen_ip}:{port}"
        uri = f"spotifree://sync?v={PROTOCOL_VERSION}&url={quote(base_url, safe='')}&token={token}&name={quote(name, safe='')}"
        qr_svg = make_qr_svg(uri)

        with self._lock:
            self._server = server
            self._token = token
            self._uri = uri
            self._qr_svg = qr_svg
            self._ip = chosen_ip
            self._ips = ips
            self._port = port
            self._sender_name = name
            self._scope = norm_scope
            self._snapshot = snap
            self._manifest = manifest
            self._manifest_requests = 0
            self._audio_sent = 0
            self._bytes_sent = 0
            self._last_track_title = None
            self._on_progress = on_progress

        thread = threading.Thread(target=server.serve_forever, name="spotifree-sync", daemon=True)
        self._thread = thread
        thread.start()
        log.info("SyncShareServer activo en %s (%d pistas)", base_url, manifest["total_tracks"])
        st = self.status()
        self._emit_progress()
        return st

    def stop(self) -> dict:
        with self._lock:
            server = self._server
            thread = self._thread
            self._server = None
            self._thread = None
            self._token = None
            self._uri = None
            self._qr_svg = None
            self._snapshot = {}
            self._manifest = None
            self._manifest_requests = 0
            self._audio_sent = 0
            self._bytes_sent = 0
            self._last_track_title = None
            cb = self._on_progress
            self._on_progress = None

        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        if thread is not None:
            thread.join(timeout=2)

        st = self.status()
        if cb is not None:
            try:
                cb(st)
            except Exception:
                pass
        return st

    def status(self) -> dict:
        with self._lock:
            active = self._server is not None and self._manifest is not None
            total_tracks = int(self._manifest["total_tracks"]) if self._manifest else 0
            total_bytes = int(self._manifest["total_bytes"]) if self._manifest else 0
            return {
                "active": active,
                "uri": self._uri,
                "qr_svg": self._qr_svg,
                "ip": self._ip,
                "ips": list(self._ips) if self._ips else get_lan_ips(),
                "port": self._port,
                "token": self._token,
                "sender_name": self._sender_name,
                "scope": self._scope,
                "total_tracks": total_tracks,
                "total_bytes": total_bytes,
                "manifest_requests": self._manifest_requests,
                "audio_sent": self._audio_sent,
                "bytes_sent": self._bytes_sent,
                "last_track_title": self._last_track_title,
            }
