import logging
import threading
import psutil
import pyaudiowpatch as pyaudio

log = logging.getLogger("winrec.capture")

_SKIP_PROC_MARKERS = ("launcher", "crash", "updater", "helper")


def find_app_pid(app_name: str) -> tuple[int, str]:
    """Encuentra el PID raíz del árbol de procesos para una aplicación (ej. 'Spotify', 'chrome')."""
    raw = (app_name or "").strip()
    if not raw:
        raise RuntimeError("No se ha indicado el nombre de la aplicación a aislar.")
    # soportar AUMID de Microsoft Store tipo 'SpotifyAB.SpotifyMusic_...!Spotify'
    if "!" in raw:
        raw = raw.split("!", 1)[1]
    needle = raw.lower().removesuffix(".exe")

    matches: list[dict] = []
    for proc in psutil.process_iter(["pid", "ppid", "name", "create_time"]):
        try:
            name = (proc.info["name"] or "").strip()
            stem = name.lower().removesuffix(".exe")
            if needle in stem:
                matches.append(proc.info)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not matches:
        raise RuntimeError(
            f"No se encontró ningún proceso abierto para '{app_name}'. Ábrela antes de iniciar la grabación."
        )

    # descartar launchers/helpers si hay procesos principales reales
    filtered = [
        m for m in matches if not any(tok in (m["name"] or "").lower() for tok in _SKIP_PROC_MARKERS)
    ]
    if filtered:
        matches = filtered

    pid_set = {m["pid"] for m in matches}
    children_map: dict[int, list[int]] = {m["pid"]: [] for m in matches}
    for m in matches:
        ppid = m.get("ppid")
        if ppid in children_map and ppid != m["pid"]:
            children_map[ppid].append(m["pid"])

    def _descendant_count(pid: int) -> int:
        seen: set[int] = set()
        stack = list(children_map.get(pid, []))
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(children_map.get(cur, []))
        return len(seen)

    roots = [m for m in matches if m.get("ppid") not in pid_set]
    candidates = roots or matches
    best = max(
        candidates,
        key=lambda m: (_descendant_count(m["pid"]), -(m.get("create_time") or 0.0)),
    )
    return int(best["pid"]), str(best["name"])


def _default_loopback_index(pa) -> int | None:
    if hasattr(pa, "get_default_wasapi_loopback"):
        try:
            return int(pa.get_default_wasapi_loopback()["index"])
        except Exception:
            pass
    try:
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        default_out = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        target = default_out["name"]
        for i in range(pa.get_device_count()):
            d = pa.get_device_info_by_index(i)
            if d.get("isLoopbackDevice") and d["name"].startswith(target):
                return int(d["index"])
    except Exception:
        pass
    return None


def list_loopback_devices() -> list[dict]:
    """Devuelve los dispositivos loopback WASAPI disponibles en el sistema."""
    pa = pyaudio.PyAudio()
    try:
        default_idx = _default_loopback_index(pa)
        out = []
        for i in range(pa.get_device_count()):
            d = pa.get_device_info_by_index(i)
            if d.get("isLoopbackDevice"):
                idx = int(d["index"])
                out.append(
                    {
                        "index": idx,
                        "name": d["name"],
                        "samplerate": int(d["defaultSampleRate"]),
                        "channels": int(d.get("maxInputChannels") or 2),
                        "is_default": idx == default_idx,
                    }
                )
        return out
    finally:
        pa.terminate()


class ProcessLoopbackCapture:
    """Captura WASAPI Process Loopback de un único árbol de procesos (Windows 10/11).
    No mezcla sonidos del sistema ni requiere VB-Cable. Incluye reenganche automático
    si la aplicación se cierra y vuelve a abrir o todavía no estaba abierta."""

    def __init__(
        self,
        app_name: str,
        on_frames,
        sample_rate: int = 48000,
        channels: int = 2,
        on_status=None,
        watch_interval_s: float = 2.0,
    ):
        import proctap

        self._app_name = app_name
        self._on_frames = on_frames
        self._on_status = on_status
        self._watch_interval_s = watch_interval_s
        self._rate = int(proctap.STANDARD_SAMPLE_RATE)
        self._channels = int(proctap.STANDARD_CHANNELS)
        self._proctap = proctap
        self._tap = None
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._watch_thread: threading.Thread | None = None

        try:
            self._pid: int | None
            self._pid, self._proc_name = find_app_pid(app_name)
            log.info(
                "process loopback: %s (PID %d, rate=%d, channels=%d)",
                self._proc_name,
                self._pid,
                self._rate,
                self._channels,
            )
        except RuntimeError:
            self._pid = None
            self._proc_name = app_name
            log.info("'%s' no está abierto todavía; esperando para engancharse…", app_name)

    @property
    def pid(self) -> int | None:
        return self._pid

    @property
    def device_name(self) -> str:
        if self._pid is None:
            return f"Esperando a {self._app_name}…"
        return f"{self._proc_name} (PID {self._pid}, proceso aislado)"

    @property
    def samplerate(self) -> int:
        return self._rate

    @property
    def channels(self) -> int:
        return self._channels

    def _notify_status(self, msg: str):
        if self._on_status is not None:
            try:
                self._on_status(msg)
            except Exception:
                log.debug("error en callback on_status", exc_info=True)

    def _pid_alive(self, pid: int | None) -> bool:
        if pid is None:
            return False
        try:
            p = psutil.Process(pid)
            return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False

    def _start_tap(self, pid: int, proc_name: str):
        frame_bytes = self._channels * 4  # float32 interleaved

        def _cb(pcm: bytes, _frames: int):
            try:
                if pcm:
                    self._on_frames(pcm, len(pcm) // frame_bytes)
            except Exception:
                log.exception("error en callback de captura de proceso")

        tap = self._proctap.ProcessAudioCapture(pid=pid, on_data=_cb)
        tap.start()
        with self._lock:
            self._tap = tap
            self._pid = pid
            self._proc_name = proc_name
        log.info("captura aislada iniciada (%s, PID %d)", proc_name, pid)
        self._notify_status(self.device_name)

    def _stop_tap(self):
        with self._lock:
            tap = self._tap
            self._tap = None
        if tap is not None:
            try:
                tap.stop()
                if hasattr(tap, "close"):
                    tap.close()
            except Exception:
                log.debug("error deteniendo tap", exc_info=True)

    def _watch_loop(self):
        waiting_notified = self._pid is None
        while not self._stop_event.wait(self._watch_interval_s):
            if self._pid is not None and self._pid_alive(self._pid):
                waiting_notified = False
                continue
            # el proceso se cerró o todavía no había aparecido
            if self._tap is not None:
                log.info("proceso %s (PID %s) cerrado; esperando reenganche…", self._proc_name, self._pid)
                self._stop_tap()
                self._pid = None
                waiting_notified = False
            if not waiting_notified:
                self._notify_status(f"Esperando a {self._app_name}…")
                waiting_notified = True
            try:
                new_pid, new_name = find_app_pid(self._app_name)
            except RuntimeError:
                continue
            try:
                self._start_tap(new_pid, new_name)
                waiting_notified = False
                log.info("reenganchado a %s (PID %d)", new_name, new_pid)
            except Exception as exc:
                log.warning("no se pudo reenganchar a %s (PID %d): %s", new_name, new_pid, exc)

    def start(self):
        self._stop_event.clear()
        if self._pid is not None:
            try:
                self._start_tap(self._pid, self._proc_name)
            except Exception as exc:
                log.warning("no se pudo iniciar tap en PID %s (%s); reintentando…", self._pid, exc)
                self._pid = None
                self._notify_status(f"Esperando a {self._app_name}…")
        else:
            self._notify_status(f"Esperando a {self._app_name}…")

        self._watch_thread = threading.Thread(target=self._watch_loop, name="proc-watch", daemon=True)
        self._watch_thread.start()

    def stop(self):
        self._stop_event.set()
        if self._watch_thread is not None:
            self._watch_thread.join(timeout=3)
            self._watch_thread = None
        self._stop_tap()
        log.info("captura aislada detenida (%s)", self._proc_name)


class LoopbackCapture:
    """Captura loopback WASAPI del endpoint de reproducción seleccionado."""

    def __init__(
        self,
        on_frames,
        frames_per_buffer: int = 1024,
        sample_rate: int | None = None,
        channels: int | None = None,
        device: str | int | None = None,
    ):
        self._on_frames = on_frames
        self._fpb = frames_per_buffer
        self._pa = pyaudio.PyAudio()
        self._device = self._find_loopback(device)
        self._rate = sample_rate or int(self._device["defaultSampleRate"])
        self._channels = channels or int(self._device.get("maxInputChannels") or 2)
        self._stream = None
        log.info(
            "loopback device: %s (rate=%d, channels=%d)",
            self._device["name"],
            self._rate,
            self._channels,
        )

    def _all_loopbacks(self) -> list[dict]:
        return [
            self._pa.get_device_info_by_index(i)
            for i in range(self._pa.get_device_count())
            if self._pa.get_device_info_by_index(i).get("isLoopbackDevice")
        ]

    def _find_loopback(self, device: str | int | None = None):
        if device is not None and str(device).strip() != "":
            raw = str(device).strip()
            if isinstance(device, int) or raw.isdigit():
                idx = int(raw)
                d = self._pa.get_device_info_by_index(idx)
                if d.get("isLoopbackDevice"):
                    return d
                target = d["name"]
                for lb in self._all_loopbacks():
                    if lb["name"].startswith(target):
                        return lb
                raise RuntimeError(
                    f"El dispositivo [{idx}] '{target}' no es loopback WASAPI ni tiene loopback asociado"
                )

            needle = raw.lower()
            loopbacks = self._all_loopbacks()
            for lb in loopbacks:
                if needle in lb["name"].lower():
                    return lb
            names = ", ".join(f"[{lb['index']}] {lb['name']}" for lb in loopbacks)
            raise RuntimeError(
                f"No se encontró dispositivo loopback que contenga '{raw}'. Disponibles: {names}"
            )

        if hasattr(self._pa, "get_default_wasapi_loopback"):
            try:
                return self._pa.get_default_wasapi_loopback()
            except Exception as exc:
                log.debug("get_default_wasapi_loopback falló (%s); usando búsqueda manual", exc)

        wasapi = self._pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        default_out = self._pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        target = default_out["name"]
        loopbacks = self._all_loopbacks()
        for d in loopbacks:
            if d["name"].startswith(target):
                return d

        if loopbacks:
            log.warning("fallback loopback: %s", loopbacks[0]["name"])
            return loopbacks[0]
        raise RuntimeError("No se encontró dispositivo loopback WASAPI")

    @property
    def device_name(self) -> str:
        return self._device["name"]

    @property
    def samplerate(self) -> int:
        return self._rate

    @property
    def channels(self) -> int:
        return self._channels

    def start(self):
        def _cb(in_data, frame_count, time_info, status):
            try:
                self._on_frames(in_data, frame_count)
            except Exception:
                log.exception("error en callback de captura")
            return (None, pyaudio.paContinue)

        self._stream = self._pa.open(
            format=pyaudio.paFloat32,
            channels=self._channels,
            rate=self._rate,
            input=True,
            input_device_index=self._device["index"],
            frames_per_buffer=self._fpb,
            stream_callback=_cb,
        )
        self._stream.start_stream()
        log.info("captura iniciada")

    def stop(self):
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            finally:
                self._stream = None
        try:
            self._pa.terminate()
        finally:
            log.info("captura detenida")
