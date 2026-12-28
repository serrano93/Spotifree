import collections
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

from .library import (
    append_to_playlist,
    decide_duplicate,
    evaluate_completeness,
    find_existing_track,
    relocate_track,
    remove_track_files,
)
from .segmenter import Segment
from .tags import embed_tags
from .trim import FORMAT_SPECS, export_audio, find_silence_bounds, measure_replaygain, slice_prebuffer

log = logging.getLogger("winrec.writer")


class SegmentWriter:
    """Hilo que consume frames PCM (float32 interleaved) y los escribe en un temporal
    sin pérdida (.winrec/<id>.capture.flac). Al cerrar el segmento descarta fantasmas
    (< min_segment_s), evalúa completitud, deduplica, detecta silencios, mide
    ReplayGain, exporta una sola vez al formato final (opus, flac o mp3), incrusta
    etiquetas, escribe el sidecar JSON y reubica si procede."""

    def __init__(
        self,
        out_dir: Path,
        samplerate: int,
        channels: int,
        device_name: str,
        audio_format: str = "opus",
        on_sidecar_written=None,
        trim_silence_enabled: bool = True,
        silence_threshold_db: float = -45.0,
        min_segment_s: float = 0.5,
        on_segment_discarded=None,
        on_segment_error=None,
        embed_tags_enabled: bool = True,
        replaygain_enabled: bool = True,
        dedupe_mode: str = "smart",
        separate_incomplete: bool = True,
        organize_library: bool = False,
        prebuffer_s: float = 1.2,
        generate_playlists: bool = True,
    ):
        fmt = audio_format.lower()
        if fmt not in FORMAT_SPECS:
            raise ValueError(f"Formato no soportado: {audio_format}")

        self._out_dir = out_dir
        self._tmp_dir = out_dir / ".winrec"
        self._rate = samplerate
        self._channels = channels
        self._device = device_name
        self._format = fmt
        self._on_sidecar_written = on_sidecar_written
        self._on_segment_discarded = on_segment_discarded
        self._on_segment_error = on_segment_error
        self._trim_enabled = trim_silence_enabled
        self._silence_db = silence_threshold_db
        self._min_segment_s = min_segment_s
        self._embed_tags_enabled = embed_tags_enabled
        self._replaygain_enabled = replaygain_enabled
        self._dedupe_mode = (dedupe_mode or "off").lower()
        self._separate_incomplete = separate_incomplete
        self._organize_library = organize_library
        self._prebuffer_s = max(0.0, float(prebuffer_s))
        self._generate_playlists = generate_playlists
        self._ring: collections.deque[bytes] = collections.deque()
        self._ring_bytes = 0
        self._ring_max_bytes = int(self._rate * self._channels * 4 * self._prebuffer_s)
        self._last_close_mono = 0.0
        self._q: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._file = None
        self._seg: Segment | None = None
        self._path: Path | None = None
        self._finalizer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="finalize")
        self._thread = threading.Thread(target=self._run, name="writer", daemon=True)
        self._thread.start()

    # --- API pública -----------------------------------------------------
    def push_frames(self, data: bytes, frame_count: int):
        self._q.put_nowait((data, frame_count))

    def open_segment(self, seg: Segment):
        self._q.put(("open", seg))

    def close_segment(self, seg: Segment):
        self._q.put(("close", seg))

    def stop(self):
        self._q.put(("stop", None))
        self._thread.join(timeout=10)
        self._finalizer.shutdown(wait=True)

    # --- bucle interno ---------------------------------------------------
    def _run(self):
        frame_bytes = self._channels * 4
        while True:
            item = self._q.get()
            try:
                if isinstance(item, tuple) and item[0] == "stop":
                    self._close_active()
                    if self._path is not None and self._path.exists():
                        try:
                            self._path.unlink()
                        except OSError:
                            pass
                        self._path = None
                    return
                if isinstance(item, tuple) and item[0] == "open":
                    was_recording = self._file is not None
                    self._close_active()  # por seguridad
                    if was_recording:
                        self._last_close_mono = time.monotonic()
                    self._do_open(item[1])
                    continue
                if isinstance(item, tuple) and item[0] == "close":
                    seg = item[1]
                    self._close_active()
                    self._last_close_mono = time.monotonic()
                    self._path = None
                    self._finalizer.submit(self._finalize_segment_safe, seg)
                    continue
                # frames PCM float32 interleaved
                data, _n = item
                if not data:
                    continue
                usable = (len(data) // frame_bytes) * frame_bytes
                if usable <= 0:
                    continue
                aligned = data[:usable] if usable != len(data) else data
                if self._ring_max_bytes > 0:
                    self._ring.append(aligned)
                    self._ring_bytes += len(aligned)
                    while self._ring_bytes > self._ring_max_bytes and len(self._ring) > 1:
                        old = self._ring.popleft()
                        self._ring_bytes -= len(old)
                with self._lock:
                    if self._file is not None:
                        arr = np.frombuffer(aligned, dtype=np.float32)
                        if arr.size:
                            arr = arr.reshape(-1, self._channels)
                            try:
                                self._file.write(arr)
                            except Exception:
                                log.exception("error escribiendo frames en %s", self._path)
            except Exception:
                log.exception("error en hilo writer (se continúa ejecutando)")

    def _capture_path(self, seg: Segment) -> Path:
        return self._tmp_dir / f"{seg.id}.capture.flac"

    def _do_open(self, seg: Segment):
        self._tmp_dir.mkdir(parents=True, exist_ok=True)
        path = self._capture_path(seg)
        try:
            self._file = sf.SoundFile(
                str(path),
                mode="w",
                samplerate=self._rate,
                channels=self._channels,
                format="FLAC",
                subtype="PCM_16",
            )
            self._seg = seg
            self._path = path
            if self._prebuffer_s > 0 and self._ring:
                from_idle = (time.monotonic() - self._last_close_mono) > 0.5
                lead = slice_prebuffer(
                    b"".join(self._ring),
                    self._rate,
                    self._channels,
                    from_idle=from_idle,
                    max_s=self._prebuffer_s,
                )
                if lead:
                    lead_arr = np.frombuffer(lead, dtype=np.float32).reshape(-1, self._channels)
                    self._file.write(lead_arr)
        except Exception:
            log.exception("no se pudo abrir temporal %s", path)
            self._file = None
            self._seg = None
            self._path = None

    def _inspect_flac_duration(self, flac_path: Path) -> float | None:
        if not flac_path.exists():
            return None
        try:
            if flac_path.stat().st_size == 0:
                return 0.0
            info = sf.info(str(flac_path))
            if info.samplerate <= 0 or info.frames <= 0:
                return 0.0
            return info.frames / info.samplerate
        except (sf.LibsndfileError, OSError):
            return None

    def _close_active(self):
        with self._lock:
            if self._file is not None:
                try:
                    self._file.flush()
                    self._file.close()
                except Exception:
                    log.exception("cerrando flac temporal")
                self._file = None

    def _emit_discarded(self, seg: Segment, reason: str):
        if self._on_segment_discarded is None:
            return
        try:
            self._on_segment_discarded(seg, reason)
        except TypeError:
            try:
                self._on_segment_discarded(seg)
            except Exception:
                log.exception("error en on_segment_discarded para %s", seg.id)
        except Exception:
            log.exception("error en on_segment_discarded para %s", seg.id)

    def _emit_error(self, seg: Segment, message: str):
        if self._on_segment_error is None:
            return
        try:
            self._on_segment_error(seg, message)
        except Exception:
            log.exception("error en on_segment_error para %s", seg.id)

    def _cleanup_temp(self, path: Path):
        if path.exists():
            try:
                path.unlink()
            except OSError:
                log.debug("no se pudo borrar temporal %s", path, exc_info=True)

    def _finalize_segment_safe(self, seg: Segment):
        try:
            self._finalize_segment(seg)
        except Exception as exc:
            log.exception("error finalizando segmento %s", seg.id)
            self._emit_error(seg, str(exc))

    def _finalize_segment(self, seg: Segment):
        capture_path = self._capture_path(seg)
        valid_duration = self._inspect_flac_duration(capture_path)
        if valid_duration is None or valid_duration < self._min_segment_s:
            self._cleanup_temp(capture_path)
            log.info(
                "segmento descartado %s (%.2fs < %.2fs o vacío)",
                seg.id,
                valid_duration or 0.0,
                self._min_segment_s,
            )
            self._emit_discarded(seg, "too_short")
            return

        bounds = None
        if self._trim_enabled:
            try:
                bounds = find_silence_bounds(capture_path, threshold_db=self._silence_db)
            except Exception:
                log.exception("error detectando silencio en %s", capture_path)

        trimmed = bool(bounds and bounds.get("trimmed"))
        start_frame = bounds["start"] if trimmed else 0
        end_frame = bounds["end"] if trimmed else None
        final_dur = float(bounds["duration_s"]) if trimmed and bounds else valid_duration

        complete = evaluate_completeness(
            final_dur,
            seg.expected_duration_s,
            seg.started_pos_s,
            seg.end_reason,
        )

        # Deduplicación inteligente (solo comparamos si la pista no es claramente un fragmento)
        existing_to_replace = None
        if self._dedupe_mode != "off" and complete is not False:
            artist = (seg.source or {}).get("artist")
            title = (seg.source or {}).get("title")
            existing = find_existing_track(self._out_dir, artist, title)
            action = decide_duplicate(self._dedupe_mode, existing, final_dur, complete)
            if action == "skip":
                self._cleanup_temp(capture_path)
                log.info("duplicado omitido: %s — %s", artist or "?", title or "?")
                self._emit_discarded(seg, "duplicate")
                return
            if action == "replace":
                existing_to_replace = existing

        # ReplayGain (en streaming sobre el temporal sin pérdida)
        replaygain = None
        if self._replaygain_enabled:
            replaygain = measure_replaygain(capture_path, start_frame=start_frame, end_frame=end_frame)

        final_path = self._out_dir / f"{seg.id}.{self._format}"
        export_info: dict = {}

        try:
            if self._format == "flac" and not trimmed:
                os.replace(capture_path, final_path)
                size_bytes = final_path.stat().st_size
                bitrate_kbps = round((size_bytes * 8) / (valid_duration * 1000)) if valid_duration > 0 else 0
                export_info = {
                    "duration_s": round(valid_duration, 3),
                    "bitrate_kbps": bitrate_kbps,
                    "samplerate": self._rate,
                }
            else:
                export_info = export_audio(
                    capture_path,
                    final_path,
                    audio_format=self._format,
                    start_frame=start_frame,
                    end_frame=end_frame,
                )
                self._cleanup_temp(capture_path)
                if trimmed and bounds is not None:
                    log.info(
                        "exportado %s: -%.2fs inicio, -%.2fs final → %.2fs (~%d kbps)",
                        final_path.name,
                        bounds["trimmed_start_s"],
                        bounds["trimmed_end_s"],
                        export_info["duration_s"],
                        export_info["bitrate_kbps"],
                    )
                else:
                    log.info(
                        "exportado %s: %.2fs (~%d kbps)",
                        final_path.name,
                        export_info["duration_s"],
                        export_info["bitrate_kbps"],
                    )
        except Exception as exc:
            log.exception("error exportando %s a %s", seg.id, self._format)
            self._emit_error(seg, f"Error exportando a {self._format}: {exc}")
            return

        if existing_to_replace is not None:
            log.info("duplicado anterior reemplazado por versión mejor: %s", final_path.name)
            remove_track_files(existing_to_replace)

        # Tags iniciales (sin carátula aún; enrich.py actualizará si encuentra más datos/portada)
        if self._embed_tags_enabled:
            embed_tags(final_path, seg.source or {}, artwork_path=None, replaygain=replaygain)

        json_path = self._write_sidecar(
            seg,
            trim_result=bounds,
            export_info=export_info,
            complete=complete,
            replaygain=replaygain,
        )

        if self._organize_library or (self._separate_incomplete and complete is False):
            try:
                json_path = relocate_track(
                    self._out_dir,
                    json_path,
                    organize_library=self._organize_library,
                    separate_incomplete=self._separate_incomplete,
                )
            except Exception:
                log.exception("error reubicando %s", json_path)

        seg.json_path = json_path
        try:
            doc = json.loads(json_path.read_text(encoding="utf-8"))
            seg.audio_path = json_path.parent / doc["file"]
        except Exception:
            seg.audio_path = final_path

        if self._generate_playlists and complete is not False and seg.audio_path is not None:
            try:
                day_pl = self._out_dir / "playlists" / f"{datetime.now().strftime('%Y-%m-%d')}.m3u8"
                src = seg.source or {}
                append_to_playlist(day_pl, seg.audio_path, src.get("title"), src.get("artist"), final_dur)
            except Exception:
                log.debug("error actualizando playlist diaria", exc_info=True)

        if self._on_sidecar_written is not None:
            try:
                self._on_sidecar_written(seg)
            except Exception:
                log.exception("error en on_sidecar_written para %s", seg.id)

    def _write_sidecar(
        self,
        seg: Segment,
        trim_result: dict | None = None,
        export_info: dict | None = None,
        complete: bool | None = None,
        replaygain: dict | None = None,
    ) -> Path:
        duration_s = round((seg.ended_mono or 0) - seg.started_mono, 3)
        if export_info and export_info.get("duration_s") is not None:
            duration_s = export_info["duration_s"]
        capture_info: dict = {
            "started_at": seg.started_at,
            "ended_at": seg.ended_at,
            "duration_s": duration_s,
            "format": self._format,
            "end_reason": seg.end_reason,
            "device": self._device,
        }
        if export_info and export_info.get("bitrate_kbps") is not None:
            capture_info["bitrate_kbps"] = export_info["bitrate_kbps"]
        if seg.expected_duration_s is not None:
            capture_info["expected_duration_s"] = seg.expected_duration_s
        if seg.started_pos_s is not None:
            capture_info["started_pos_s"] = seg.started_pos_s
        if complete is not None:
            capture_info["complete"] = complete
        if replaygain is not None:
            capture_info["replaygain"] = replaygain
        if trim_result and trim_result.get("trimmed"):
            capture_info["trimmed_start_s"] = trim_result["trimmed_start_s"]
            capture_info["trimmed_end_s"] = trim_result["trimmed_end_s"]
        if seg.seeks:
            capture_info["seeks"] = seg.seeks

        doc = {
            "schema_version": 1,
            "id": seg.id,
            "file": f"{seg.id}.{self._format}",
            "capture": capture_info,
            "source": seg.source,
            "enriched": None,
        }
        path = self._out_dir / f"{seg.id}.json"
        tmp = path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return path
