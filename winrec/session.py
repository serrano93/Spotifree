import asyncio
import logging
import queue
import threading
import time

import numpy as np

from .capture import LoopbackCapture, ProcessLoopbackCapture
from .config import Config
from .enrich import Enricher
from .segmenter import Segmenter
from .smtc import SmtcListener
from .writer import SegmentWriter

log = logging.getLogger("winrec.session")


class RecorderSession:
    """Orquesta captura WASAPI (por proceso aislado con reenganche o endpoint),
    listener SMTC, segmentador, writer y enricher. Compartido por CLI y UI."""

    def __init__(
        self,
        cfg: Config,
        on_event=None,
        on_segment_open=None,
        on_segment_close=None,
        on_segment_saved=None,
        on_segment_discarded=None,
        on_segment_error=None,
        on_enriched=None,
        on_level=None,
        on_capture_status=None,
    ):
        self.cfg = cfg
        self._on_event = on_event
        self._on_segment_open = on_segment_open
        self._on_segment_close = on_segment_close
        self._on_segment_saved = on_segment_saved
        self._on_segment_discarded = on_segment_discarded
        self._on_segment_error = on_segment_error
        self._on_enriched = on_enriched
        self._on_level = on_level
        self._on_capture_status = on_capture_status

        self._smtc_q: queue.Queue = queue.Queue()
        self._stop_flag = threading.Event()
        self._shutdown_once = threading.Event()
        self._running = False
        self._is_isolated = False

        self._cap: LoopbackCapture | ProcessLoopbackCapture | None = None
        self._writer: SegmentWriter | None = None
        self._enricher: Enricher | None = None
        self._segmenter: Segmenter | None = None
        self._listener: SmtcListener | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._smtc_thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def is_isolated(self) -> bool:
        return self._is_isolated

    @property
    def device_name(self) -> str:
        return self._cap.device_name if self._cap is not None else ""

    @property
    def samplerate(self) -> int:
        return self._cap.samplerate if self._cap is not None else 0

    @property
    def channels(self) -> int:
        return self._cap.channels if self._cap is not None else 0

    def start(self):
        if self._running:
            return
        self.cfg.ensure_dirs()
        self._stop_flag.clear()
        self._shutdown_once.clear()

        capture_holder: dict = {}
        last_level_ts = 0.0

        def on_frames(data, n):
            nonlocal last_level_ts
            w = capture_holder.get("writer")
            if w is not None:
                w.push_frames(data, n)
            if self._on_level is not None and data:
                now = time.monotonic()
                if now - last_level_ts >= 0.1:
                    last_level_ts = now
                    try:
                        arr = np.frombuffer(data, dtype=np.float32)
                        peak = float(np.max(np.abs(arr))) if arr.size else 0.0
                        self._on_level(min(1.0, peak))
                    except Exception:
                        pass

        use_isolated = bool(self.cfg.app_filter and self.cfg.isolate_app and not self.cfg.device)
        if use_isolated:
            self._cap = ProcessLoopbackCapture(
                app_name=self.cfg.app_filter or "",
                on_frames=on_frames,
                sample_rate=self.cfg.sample_rate or 48000,
                channels=self.cfg.channels or 2,
                on_status=self._on_capture_status,
            )
            self._is_isolated = True
        else:
            self._cap = LoopbackCapture(
                on_frames=on_frames,
                frames_per_buffer=self.cfg.frames_per_buffer,
                sample_rate=self.cfg.sample_rate,
                channels=self.cfg.channels,
                device=self.cfg.device,
            )
            self._is_isolated = False

        self._enricher = (
            Enricher(
                out_dir=self.cfg.out_dir,
                min_interval_s=self.cfg.itunes_min_interval_s,
                deezer_min_interval_s=self.cfg.deezer_min_interval_s,
                musicbrainz_min_interval_s=self.cfg.musicbrainz_min_interval_s,
                download_artwork=self.cfg.download_artwork,
                download_lyrics=self.cfg.download_lyrics,
                embed_tags_enabled=self.cfg.embed_tags,
                organize_library=self.cfg.organize_library,
                separate_incomplete=self.cfg.separate_incomplete,
                generate_playlists=self.cfg.generate_playlists,
                on_enriched=self._on_enriched,
            )
            if self.cfg.enrich
            else None
        )

        def on_sidecar_written(seg):
            if self._on_segment_saved is not None:
                try:
                    self._on_segment_saved(seg)
                except Exception:
                    log.exception("error en callback on_segment_saved")
            if self._enricher is not None and seg.source:
                self._enricher.enqueue(
                    seg.id,
                    seg.source.get("title") or "",
                    seg.source.get("artist") or "",
                    json_path=seg.json_path,
                )

        self._writer = SegmentWriter(
            out_dir=self.cfg.out_dir,
            samplerate=self._cap.samplerate,
            channels=self._cap.channels,
            device_name=self._cap.device_name,
            audio_format=self.cfg.audio_format,
            on_sidecar_written=on_sidecar_written,
            trim_silence_enabled=self.cfg.trim_silence,
            silence_threshold_db=self.cfg.silence_threshold_db,
            min_segment_s=self.cfg.min_segment_s,
            on_segment_discarded=self._on_segment_discarded,
            on_segment_error=self._on_segment_error,
            embed_tags_enabled=self.cfg.embed_tags,
            replaygain_enabled=self.cfg.replaygain,
            dedupe_mode=self.cfg.dedupe,
            separate_incomplete=self.cfg.separate_incomplete,
            organize_library=self.cfg.organize_library,
            prebuffer_s=self.cfg.prebuffer_s,
            generate_playlists=self.cfg.generate_playlists,
        )
        capture_holder["writer"] = self._writer

        def on_open(seg):
            if self._writer is not None:
                self._writer.open_segment(seg)
            if self._on_segment_open is not None:
                try:
                    self._on_segment_open(seg)
                except Exception:
                    log.exception("error en callback on_segment_open")

        def on_close(seg):
            if self._writer is not None:
                self._writer.close_segment(seg)
            if self._on_segment_close is not None:
                try:
                    self._on_segment_close(seg)
                except Exception:
                    log.exception("error en callback on_segment_close")

        self._segmenter = Segmenter(
            on_open=on_open,
            on_close=on_close,
            out_dir=self.cfg.out_dir,
            max_segment_s=self.cfg.max_segment_s,
            split_on_seek=self.cfg.split_on_seek,
        )

        def pump():
            while True:
                ev = self._smtc_q.get()
                if ev is None:
                    return
                try:
                    if self._segmenter is not None:
                        self._segmenter.on_event(ev)
                    if self._on_event is not None:
                        self._on_event(ev)
                except Exception:
                    log.exception("segmenter.on_event")

        threading.Thread(target=pump, name="pump", daemon=True).start()

        def ticker():
            while not self._stop_flag.wait(5.0):
                if self._segmenter is not None:
                    self._segmenter.on_event(("tick",))

        threading.Thread(target=ticker, name="ticker", daemon=True).start()

        self._listener = SmtcListener(
            on_event=self._smtc_q.put,
            app_filter=self.cfg.app_filter,
            seek_threshold_s=self.cfg.seek_threshold_s,
            skip_ads=self.cfg.skip_ads,
        )
        self._loop = asyncio.new_event_loop()

        def run_smtc():
            assert self._loop is not None and self._listener is not None
            asyncio.set_event_loop(self._loop)
            try:
                self._loop.run_until_complete(self._listener.start())
            except Exception:
                log.exception("smtc loop")
            finally:
                self._loop.close()

        self._smtc_thread = threading.Thread(target=run_smtc, name="smtc", daemon=True)
        self._smtc_thread.start()

        self._cap.start()
        self._running = True
        log.info("winrec en marcha (%s)", self._cap.device_name)

    def wait(self):
        while not self._stop_flag.is_set():
            time.sleep(0.5)

    def stop(self):
        if self._shutdown_once.is_set():
            return
        self._shutdown_once.set()
        self._stop_flag.set()
        self._running = False

        if self._segmenter is not None:
            try:
                self._segmenter.on_event(("shutdown",))
            except Exception:
                log.exception("shutdown event")

        time.sleep(0.3)

        if self._cap is not None:
            try:
                self._cap.stop()
            except Exception:
                log.exception("cap.stop")
            self._cap = None

        self._smtc_q.put(None)

        if self._loop is not None and self._listener is not None:
            try:
                if not self._loop.is_closed():
                    self._loop.call_soon_threadsafe(self._listener.request_stop)
            except RuntimeError:
                pass
        if self._smtc_thread is not None:
            self._smtc_thread.join(timeout=3)
            self._smtc_thread = None

        if self._writer is not None:
            self._writer.stop()
            self._writer = None
        if self._enricher is not None:
            self._enricher.stop()
            self._enricher = None

        log.info("sesión detenida")
