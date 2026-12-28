import asyncio
import logging
import time
from dataclasses import dataclass, field

try:
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as SessionManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
    )
except ImportError:
    from winsdk.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as SessionManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
    )

log = logging.getLogger("winrec.smtc")


def _timedelta_to_seconds(val) -> float | None:
    if val is None:
        return None
    if hasattr(val, "total_seconds"):
        return float(val.total_seconds())
    duration = getattr(val, "duration", None)
    if duration is not None:
        return float(duration) / 10_000_000.0
    return None


_AD_TITLES = {"advertisement", "anuncio", "publicidad", "spotify"}
_AD_ARTISTS = {"advertisement", "anuncio", "publicidad", "spotify"}


@dataclass
class TrackInfo:
    title: str | None
    artist: str | None
    album: str | None
    app_id: str | None
    duration_s: float | None = field(default=None, compare=False)
    position_s: float | None = field(default=None, compare=False)


def is_ad_track(info: TrackInfo) -> bool:
    """Detecta anuncios típicos de Spotify en SMTC."""
    t = (info.title or "").strip().lower()
    a = (info.artist or "").strip().lower()
    if t in _AD_TITLES and (not a or a in _AD_ARTISTS):
        return True
    if a in ("advertisement", "anuncio", "publicidad"):
        return True
    return False


class SmtcListener:
    """Escucha SMTC y emite eventos normalizados a on_event:
       ("play",), ("pause",), ("track_change", TrackInfo),
       ("seek", {"from_s": float, "to_s": float})
    """

    def __init__(
        self,
        on_event,
        app_filter: str | None = None,
        seek_threshold_s: float = 2.5,
        poll_interval_s: float = 1.0,
        skip_ads: bool = True,
    ):
        self._on_event = on_event
        self._app_filter = (app_filter or "").strip() or None
        self._seek_threshold_s = seek_threshold_s
        self._poll_interval_s = poll_interval_s
        self._skip_ads = skip_ads
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._mgr = None
        self._session = None
        self._attach_gen = 0
        self._session_changed_token = None
        self._sessions_changed_token = None
        self._props_token = None
        self._playback_token = None
        self._timeline_token = None
        self._last: TrackInfo | None = None
        self._last_status = None
        self._last_pos_s: float | None = None
        self._last_pos_mono: float | None = None
        self._pending_zero_seek: asyncio.TimerHandle | None = None

    async def start(self):
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        self._mgr = await SessionManager.request_async()
        self._session_changed_token = self._mgr.add_current_session_changed(
            self._on_session_changed
        )
        if hasattr(self._mgr, "add_sessions_changed"):
            try:
                self._sessions_changed_token = self._mgr.add_sessions_changed(
                    self._on_session_changed
                )
            except Exception:
                log.debug("no se pudo registrar sessions_changed", exc_info=True)

        session = self._select_session(self._mgr)
        if session is not None:
            await self._attach(session)
        log.info(
            "SMTC listener iniciado%s",
            f" (filtro app: {self._app_filter})" if self._app_filter else "",
        )
        poll_task = asyncio.create_task(self._poll_loop())
        try:
            await self._stop.wait()
        finally:
            poll_task.cancel()
            try:
                await poll_task
            except asyncio.CancelledError:
                pass
            self._detach_session()
            if self._mgr is not None and self._session_changed_token is not None:
                try:
                    self._mgr.remove_current_session_changed(self._session_changed_token)
                except Exception:
                    log.debug("error al desregistrar current_session_changed", exc_info=True)
                self._session_changed_token = None
            if (
                self._mgr is not None
                and self._sessions_changed_token is not None
                and hasattr(self._mgr, "remove_sessions_changed")
            ):
                try:
                    self._mgr.remove_sessions_changed(self._sessions_changed_token)
                except Exception:
                    log.debug("error al desregistrar sessions_changed", exc_info=True)
                self._sessions_changed_token = None

    async def _poll_loop(self):
        """Sondeo de seguridad por si Windows/Spotify omite algún evento WinRT."""
        assert self._stop is not None
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll_interval_s)
                return
            except asyncio.TimeoutError:
                pass
            try:
                if self._mgr is None:
                    continue
                selected = self._select_session(self._mgr)
                if self._session is None and selected is not None:
                    await self._attach(selected)
                elif self._session is not None and selected is None:
                    self._detach_session()
                    self._last = None
                    self._last_status = None
                    self._on_event(("pause",))
                elif self._session is not None and selected is not None:
                    cur_app = getattr(self._session, "source_app_user_model_id", None)
                    sel_app = getattr(selected, "source_app_user_model_id", None)
                    if cur_app != sel_app:
                        await self._handle_session_changed(self._mgr)
                    else:
                        gen = self._attach_gen
                        self._emit_playback(selected, gen=gen)
                        await self._emit_props(selected, gen=gen)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.debug("error en poll SMTC", exc_info=True)

    def request_stop(self):
        if self._stop is not None:
            self._stop.set()

    async def stop(self):
        self.request_stop()

    def _is_current_session(self, session, gen: int | None = None) -> bool:
        if gen is not None and gen != self._attach_gen:
            return False
        if self._session is None or session is None:
            return False
        # En PyWinRT cada callback envuelve la misma sesión COM en un objeto Python distinto
        # (s1 is s2 es False, pero s1 == s2 es True).
        try:
            if session == self._session:
                return True
        except Exception:
            pass
        cur_app = getattr(self._session, "source_app_user_model_id", None)
        sel_app = getattr(session, "source_app_user_model_id", None)
        return bool(cur_app and sel_app and cur_app == sel_app)

    def _matches_filter(self, session) -> bool:
        if not self._app_filter:
            return True
        app_id = getattr(session, "source_app_user_model_id", "") or ""
        return self._app_filter.lower() in app_id.lower()

    def _select_session(self, mgr):
        current = mgr.get_current_session()
        if current is not None and self._matches_filter(current):
            return current
        if self._app_filter and hasattr(mgr, "get_sessions"):
            try:
                for s in mgr.get_sessions():
                    if self._matches_filter(s):
                        return s
            except Exception:
                log.debug("error al listar sesiones SMTC", exc_info=True)
            return None
        return current

    def _schedule_coro(self, coro_factory):
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def _spawn():
            if not loop.is_closed():
                loop.create_task(coro_factory())

        try:
            loop.call_soon_threadsafe(_spawn)
        except RuntimeError:
            log.debug("event loop cerrado al despachar callback SMTC")

    def _schedule_fn(self, fn, *args):
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:
            log.debug("event loop cerrado al despachar callback SMTC")

    def _cancel_pending_seek(self):
        handle = self._pending_zero_seek
        if handle is not None:
            handle.cancel()
            self._pending_zero_seek = None

    def _detach_session(self):
        self._attach_gen += 1
        self._cancel_pending_seek()
        session = self._session
        if session is None:
            return
        if self._props_token is not None:
            try:
                session.remove_media_properties_changed(self._props_token)
            except Exception:
                log.debug("error al desregistrar media_properties_changed", exc_info=True)
            self._props_token = None
        if self._playback_token is not None:
            try:
                session.remove_playback_info_changed(self._playback_token)
            except Exception:
                log.debug("error al desregistrar playback_info_changed", exc_info=True)
            self._playback_token = None
        if self._timeline_token is not None and hasattr(session, "remove_timeline_properties_changed"):
            try:
                session.remove_timeline_properties_changed(self._timeline_token)
            except Exception:
                log.debug("error al desregistrar timeline_properties_changed", exc_info=True)
            self._timeline_token = None
        self._session = None
        self._last_pos_s = None
        self._last_pos_mono = None

    def _on_session_changed(self, mgr, _args):
        self._schedule_coro(lambda: self._handle_session_changed(mgr))

    async def _handle_session_changed(self, mgr):
        try:
            session = self._select_session(mgr)
            # si hay filtro de app y seguimos en la misma app, no reenganchar ni cortar
            if (
                self._app_filter
                and self._session is not None
                and session is not None
                and getattr(self._session, "source_app_user_model_id", None)
                == getattr(session, "source_app_user_model_id", None)
            ):
                return
            self._detach_session()
            self._last = None
            self._last_status = None
            if session is not None:
                await self._attach(session)
            else:
                self._on_event(("pause",))
        except Exception:
            log.exception("current_session_changed")

    async def _attach(self, session):
        self._detach_session()
        self._session = session
        gen = self._attach_gen

        def _on_props(s, _args):
            self._schedule_coro(lambda: self._emit_props(s, gen=gen))

        def _on_playback(s, _args):
            self._schedule_fn(self._emit_playback, s, gen)

        def _on_timeline(s, _args):
            self._schedule_fn(self._emit_timeline, s, gen)

        self._props_token = session.add_media_properties_changed(_on_props)
        self._playback_token = session.add_playback_info_changed(_on_playback)
        if hasattr(session, "add_timeline_properties_changed"):
            try:
                self._timeline_token = session.add_timeline_properties_changed(_on_timeline)
            except Exception:
                log.debug("no se pudo registrar timeline_properties_changed", exc_info=True)
        # emitir estado de reproducción antes que propiedades para que
        # el segmentador sepa si debe abrir segmento en el track_change inicial
        try:
            self._emit_playback(session, gen=gen)
            await self._emit_props(session, gen=gen)
            self._seed_timeline(session)
        except Exception:
            log.exception("attach")

    def _seed_timeline(self, session):
        if not hasattr(session, "get_timeline_properties"):
            return
        try:
            pos_s = _timedelta_to_seconds(session.get_timeline_properties().position)
            if pos_s is not None:
                self._last_pos_s = pos_s
                self._last_pos_mono = (
                    time.monotonic() if self._last_status == PlaybackStatus.PLAYING else None
                )
        except Exception:
            log.debug("error al leer timeline inicial", exc_info=True)

    async def _emit_props(self, session, gen: int | None = None):
        if not self._is_current_session(session, gen=gen):
            return
        try:
            props = await session.try_get_media_properties_async()
            if props is None:
                return
            title = (props.title or "").strip() or None
            artist = (props.artist or "").strip() or None
            album = (props.album_title or "").strip() or None
            # ignorar propiedades transitorias vacías al cambiar de pista
            if not title and not artist:
                return
            duration_s = None
            position_s = None
            if hasattr(session, "get_timeline_properties"):
                try:
                    tl = session.get_timeline_properties()
                    end_s = _timedelta_to_seconds(getattr(tl, "end_time", None))
                    start_s = _timedelta_to_seconds(getattr(tl, "start_time", None)) or 0.0
                    pos_s = _timedelta_to_seconds(getattr(tl, "position", None))
                    if end_s is not None and end_s > start_s:
                        duration_s = round(end_s - start_s, 3)
                    if pos_s is not None and pos_s >= 0:
                        position_s = round(pos_s, 3)
                except Exception:
                    pass
            info = TrackInfo(
                title=title,
                artist=artist,
                album=album,
                app_id=session.source_app_user_model_id,
                duration_s=duration_s,
                position_s=position_s,
            )
            if info != self._last:
                self._cancel_pending_seek()
                self._last = info
                # reiniciar baseline de timeline al cambiar de pista para evitar falsos seeks
                self._last_pos_s = None
                self._last_pos_mono = None
                if self._skip_ads and is_ad_track(info):
                    log.info("anuncio detectado (omitido): %s (%s)", title or "?", info.app_id)
                    self._on_event(("ad", info))
                    return
                log.info("pista detectada: %s — %s (%s)", artist or "?", title or "?", info.app_id)
                self._on_event(("track_change", info))
        except Exception:
            log.exception("emit_props")

    def _emit_playback(self, session, gen: int | None = None):
        if not self._is_current_session(session, gen=gen):
            return
        try:
            info = session.get_playback_info()
            status = info.playback_status
            if status == self._last_status:
                return
            self._last_status = status
            if status == PlaybackStatus.PLAYING:
                log.info("reproducción: PLAYING")
                self._seed_timeline(session)
                self._on_event(("play",))
            elif status in (
                PlaybackStatus.PAUSED,
                PlaybackStatus.STOPPED,
                PlaybackStatus.CLOSED,
            ):
                log.info("reproducción: %s", status.name if hasattr(status, "name") else status)
                self._cancel_pending_seek()
                self._last_pos_mono = None
                self._on_event(("pause",))
        except Exception:
            log.exception("emit_playback")

    def _emit_timeline(self, session, gen: int | None = None):
        if not self._is_current_session(session, gen=gen):
            return
        if not hasattr(session, "get_timeline_properties"):
            return
        try:
            pos_s = _timedelta_to_seconds(session.get_timeline_properties().position)
            if pos_s is None:
                return
            now = time.monotonic()
            if (
                self._last_status == PlaybackStatus.PLAYING
                and self._last_pos_s is not None
                and self._last_pos_mono is not None
            ):
                expected = self._last_pos_s + (now - self._last_pos_mono)
                if abs(pos_s - expected) >= self._seek_threshold_s:
                    from_s = round(self._last_pos_s, 2)
                    to_s = round(pos_s, 2)
                    # Spotify resetea position a 0.0 s ~40 ms antes de cambiar de pista.
                    # Diferimos 250 ms para no emitir un falso seek cuando llega track_change.
                    if pos_s <= 0.5 and self._last_pos_s >= 5.0 and self._loop is not None and not self._loop.is_closed():
                        self._cancel_pending_seek()
                        track_snap = self._last
                        gen_snap = self._attach_gen

                        def _fire_zero_seek():
                            self._pending_zero_seek = None
                            if (
                                self._attach_gen == gen_snap
                                and self._last == track_snap
                                and self._last_status == PlaybackStatus.PLAYING
                            ):
                                log.info("seek detectado: %.1fs → %.1fs", from_s, to_s)
                                self._on_event(("seek", {"from_s": from_s, "to_s": to_s}))

                        self._pending_zero_seek = self._loop.call_later(0.25, _fire_zero_seek)
                    else:
                        self._cancel_pending_seek()
                        log.info("seek detectado: %.1fs → %.1fs", self._last_pos_s, pos_s)
                        self._on_event(("seek", {"from_s": from_s, "to_s": to_s}))
            self._last_pos_s = pos_s
            self._last_pos_mono = now if self._last_status == PlaybackStatus.PLAYING else None
        except Exception:
            log.exception("emit_timeline")
