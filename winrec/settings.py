import json
import logging
import os
import sys
from pathlib import Path

from .config import Config, default_config

log = logging.getLogger("winrec.settings")

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APP_NAME = "Spotifree"

_PERSISTED_FIELDS = (
    "out_dir",
    "audio_format",
    "app_filter",
    "isolate_app",
    "device",
    "enrich",
    "download_artwork",
    "download_lyrics",
    "embed_tags",
    "replaygain",
    "trim_silence",
    "silence_threshold_db",
    "split_on_seek",
    "dedupe",
    "skip_ads",
    "separate_incomplete",
    "organize_library",
    "generate_playlists",
    "prebuffer_s",
    "auto_start_recording",
    "start_with_windows",
    "reduced_motion",
)


def settings_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / _APP_NAME / "settings.json"
    return Path.home() / ".spotifree" / "settings.json"


def load_settings(base: Config | None = None, path: Path | None = None) -> Config:
    """Carga preferencias guardadas desde ``settings.json`` sin fallar si falta o está corrupto."""
    cfg = base if base is not None else default_config()
    p = Path(path) if path is not None else settings_path()
    if not p.exists():
        return cfg
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return cfg
    except Exception as exc:
        log.warning("no se pudieron leer preferencias en %s (%s)", p, exc)
        return cfg

    for key in _PERSISTED_FIELDS:
        if key not in data:
            continue
        val = data[key]
        if key == "out_dir":
            if val:
                cfg.out_dir = Path(str(val))
        else:
            setattr(cfg, key, val)
    return cfg


def save_settings(cfg: Config, path: Path | None = None) -> Path:
    """Guarda preferencias de forma atómica en ``settings.json``."""
    p = Path(path) if path is not None else settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    payload: dict = {}
    for key in _PERSISTED_FIELDS:
        val = getattr(cfg, key, None)
        if key == "out_dir" and val is not None:
            payload[key] = str(Path(val).resolve())
        else:
            payload[key] = val

    tmp = p.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    return p


def _startup_command() -> str:
    py_exe = Path(sys.executable)
    pythonw = py_exe.with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else py_exe
    return f'"{exe}" -m winrec --tray'


def is_startup_enabled() -> bool:
    """Devuelve True si Spotifree está registrado en el inicio de Windows del usuario."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, _APP_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except Exception:
        log.debug("error leyendo clave Run de Windows", exc_info=True)
        return False


def set_startup_enabled(enabled: bool) -> bool:
    """Activa o desactiva el arranque automático de Spotifree en bandeja al iniciar sesión."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, _APP_NAME, 0, winreg.REG_SZ, _startup_command())
            else:
                try:
                    winreg.DeleteValue(key, _APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        log.exception("error actualizando arranque automático en Windows")
        return False
