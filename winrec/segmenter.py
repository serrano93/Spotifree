import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from .smtc import TrackInfo
from .util import slug, unique_id, utc_iso

log = logging.getLogger("winrec.segmenter")


class State(Enum):
    IDLE = "idle"
    RECORDING = "recording"


@dataclass
class Segment:
    id: str
    started_at: str
    started_mono: float
    source: dict
    end_reason: str | None = None
    ended_at: str | None = None
    ended_mono: float | None = None
    expected_duration_s: float | None = None
    started_pos_s: float | None = None
    json_path: Path | None = None
    audio_path: Path | None = None
    seeks: list[dict] = field(default_factory=list)


class Segmenter:
    """Máquina de estados portable.
       Reglas v0.2:
         - track_change: cierra segmento activo (si lo hay) y abre uno nuevo solo si está reproduciendo.
         - pause: cierra segmento activo.
         - play: abre segmento si hay track y estamos IDLE.
         - seek: si split_on_seek=True cierra con end_reason="seek" y reabre; si False lo registra en seg.seeks.
         - safety: si un segmento supera max_segment_s, se cierra y se reabre.
    """

    def __init__(
        self,
        on_open,
        on_close,
        out_dir,
        max_segment_s: float = 3600.0,
        split_on_seek: bool = True,
    ):
        self._lock = threading.Lock()
        self._state = State.IDLE
        self._playing = False
        self._in_ad = False
        self._current: Segment | None = None
        self._track: TrackInfo | None = None
        self._on_open = on_open
        self._on_close = on_close
        self._out_dir = out_dir
        self._max_s = max_segment_s
        self._split_on_seek = split_on_seek
        self._used_ids: set[str] = set()

    def on_event(self, ev):
        kind = ev[0]
        with self._lock:
            if kind == "track_change":
                self._in_ad = False
                self._track = ev[1]
                if self._state is State.RECORDING:
                    self._close("track_change")
                if self._playing:
                    self._open()
            elif kind == "ad":
                self._in_ad = True
                if self._state is State.RECORDING:
                    self._close("ad")
            elif kind == "play":
                self._playing = True
                if self._state is State.IDLE and self._track is not None and not self._in_ad:
                    self._open()
            elif kind == "pause":
                self._playing = False
                if self._state is State.RECORDING:
                    self._close("pause")
            elif kind == "seek":
                if self._state is State.RECORDING and self._current is not None:
                    payload = ev[1] if len(ev) > 1 and isinstance(ev[1], dict) else {}
                    seek_entry = {
                        "at_s": round(time.monotonic() - self._current.started_mono, 2),
                        **payload,
                    }
                    self._current.seeks.append(seek_entry)
                    if self._split_on_seek:
                        self._close("seek")
                        if self._playing:
                            self._open()
            elif kind == "tick":
                self._maybe_rotate()
            elif kind == "shutdown":
                self._playing = False
                if self._state is State.RECORDING:
                    self._close("shutdown")

    def _maybe_rotate(self):
        if self._state is not State.RECORDING or self._current is None:
            return
        if time.monotonic() - self._current.started_mono >= self._max_s:
            self._close("max_duration")
            self._open()

    def _open(self):
        if self._track is None:
            return
        now = datetime.now(timezone.utc)
        base = f"{now.strftime('%Y-%m-%dT%H-%M-%S')}_{slug(self._track.artist or '')}_{slug(self._track.title or '')}"
        base = base.strip("_") or now.strftime("%Y-%m-%dT%H-%M-%S")
        seg_id = unique_id(base, self._out_dir, extra_used=self._used_ids)
        self._used_ids.add(seg_id)
        seg = Segment(
            id=seg_id,
            started_at=utc_iso(now),
            started_mono=time.monotonic(),
            source={
                "app_id": self._track.app_id,
                "title": self._track.title,
                "artist": self._track.artist,
                "album": self._track.album,
            },
            expected_duration_s=self._track.duration_s,
            started_pos_s=self._track.position_s,
        )
        self._current = seg
        self._state = State.RECORDING
        log.info("abre segmento %s", seg.id)
        self._on_open(seg)

    def _close(self, reason: str):
        if self._current is None:
            return
        seg = self._current
        seg.end_reason = reason
        seg.ended_mono = time.monotonic()
        seg.ended_at = utc_iso()
        self._current = None
        self._state = State.IDLE
        log.info(
            "cierra segmento %s (%s, %.1fs)",
            seg.id,
            reason,
            seg.ended_mono - seg.started_mono,
        )
        self._on_close(seg)
