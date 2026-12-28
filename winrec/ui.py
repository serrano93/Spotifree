import logging

from .config import Config
from .ui_tk import WinrecApp, make_tray_icon

log = logging.getLogger("winrec.ui")

__all__ = ["WinrecApp", "make_tray_icon", "run_ui", "main"]


def run_ui(cfg: Config | None = None, legacy: bool = False):
    if legacy:
        from .ui_tk import run_ui as run_tk

        run_tk(cfg)
        return
    try:
        from .webui import run_webui

        run_webui(cfg)
    except Exception as exc:
        log.warning("WebView2 no disponible (%s); usando interfaz clásica Tkinter", exc)
        from .ui_tk import run_ui as run_tk

        run_tk(cfg)


def main():
    run_ui()


if __name__ == "__main__":
    main()
