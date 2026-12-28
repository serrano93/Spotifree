import argparse
import asyncio
import logging
import queue
import signal
import sys
import threading
from pathlib import Path

from .capture import list_loopback_devices
from .config import default_config
from .library import export_clean_music
from .maintenance import run_maintenance
from .session import RecorderSession
from .settings import load_settings
from .smtc import SmtcListener
from .util import setup_logging

log = logging.getLogger("winrec")


def main():
    ap = argparse.ArgumentParser(prog="spotifree", description="Spotifree — Captura audio loopback + metadatos SMTC")
    ap.add_argument("--out", default=None, help="carpeta de salida (default ./captures)")
    ap.add_argument("--mode", choices=["continuo", "puntual"], default="continuo")
    ap.add_argument(
        "--format",
        choices=["opus", "flac", "mp3"],
        default="opus",
        help="formato de salida: opus (~190 kbps, recomendado), flac o mp3",
    )
    ap.add_argument("--device", default=None, help="índice o parte del nombre del dispositivo loopback")
    ap.add_argument("--list-devices", action="store_true", help="lista los dispositivos loopback WASAPI y sale")
    ap.add_argument(
        "--app",
        default=None,
        help="filtra SMTC por app_id (ej. Spotify, chrome); sin --device aísla solo el audio de esa app",
    )
    ap.add_argument(
        "--no-isolate-app",
        action="store_true",
        help="captura el dispositivo de salida completo aunque se indique --app",
    )
    ap.add_argument(
        "--dedupe",
        choices=["smart", "skip", "off"],
        default="smart",
        help="control de duplicados: smart (reemplaza si mejora), skip u off",
    )
    ap.add_argument("--no-skip-ads", action="store_true", help="no filtra anuncios de Spotify")
    ap.add_argument("--no-enrich", action="store_true", help="desactiva enriquecimiento iTunes/Deezer/MusicBrainz")
    ap.add_argument("--no-artwork", action="store_true", help="no descarga la carátula local")
    ap.add_argument("--no-lyrics", action="store_true", help="no descarga ni incrusta letras (LRCLIB)")
    ap.add_argument("--prebuffer", type=float, default=None, help="segundos de pre-buffer circular (default 1.2)")
    ap.add_argument("--no-playlists", action="store_true", help="no genera playlists .m3u8 automáticas")
    ap.add_argument("--no-tags", action="store_true", help="no incrusta etiquetas ni portada en el archivo")
    ap.add_argument("--no-replaygain", action="store_true", help="no calcula ni escribe etiquetas ReplayGain")
    ap.add_argument("--no-trim", action="store_true", help="no recorta silencios al cerrar el segmento")
    ap.add_argument("--silence-db", type=float, default=-45.0, help="umbral de silencio en dBFS (default -45)")
    ap.add_argument("--no-split-on-seek", action="store_true", help="no corta la pista al detectar seek (solo lo registra)")
    ap.add_argument("--no-separate-incomplete", action="store_true", help="no mueve pistas incompletas a incompletas/")
    ap.add_argument("--library", action="store_true", help="organiza como Artista/Álbum/Título.<ext>")
    ap.add_argument("--itunes-interval", type=float, default=3.1)
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--probe", action="store_true", help="solo prueba: muestra eventos SMTC y sale")
    ap.add_argument("--ui", action="store_true", help="abre la interfaz gráfica moderna (WebView2)")
    ap.add_argument("--legacy-ui", action="store_true", help="abre la interfaz clásica Tkinter")
    ap.add_argument("--tray", action="store_true", help="abre la interfaz minimizada en la bandeja del sistema")
    ap.add_argument("--fix", action="store_true", help="mantenimiento por lotes: re-enriquece, etiqueta y convierte")
    ap.add_argument(
        "--convert",
        choices=["opus", "flac", "mp3"],
        default=None,
        help="usado con --fix: convierte grabaciones existentes a este formato",
    )
    ap.add_argument(
        "--export",
        default=None,
        help="exporta solo música limpia (.opus/.flac/.mp3 + .lrc + Todas.m3u8) a la carpeta indicada",
    )
    args = ap.parse_args()

    setup_logging(args.verbose)

    if args.list_devices:
        devices = list_loopback_devices()
        if not devices:
            print("No se encontraron dispositivos loopback WASAPI.")
            return
        for d in devices:
            tag = " [default]" if d["is_default"] else ""
            print(f"[{d['index']}] {d['name']} ({d['samplerate']} Hz, {d['channels']} ch){tag}")
        return

    cfg = load_settings(default_config())
    if args.out:
        cfg.out_dir = Path(args.out)
    cfg.mode = args.mode
    if args.format != "opus" or "--format" in sys.argv:
        cfg.audio_format = args.format
    if args.device is not None:
        cfg.device = args.device
    if args.app is not None:
        cfg.app_filter = args.app
    if args.no_isolate_app:
        cfg.isolate_app = False
    if args.dedupe != "smart" or "--dedupe" in sys.argv:
        cfg.dedupe = args.dedupe
    if args.no_skip_ads:
        cfg.skip_ads = False
    if args.no_enrich:
        cfg.enrich = False
    if args.no_artwork:
        cfg.download_artwork = False
    if args.no_lyrics:
        cfg.download_lyrics = False
    if args.prebuffer is not None:
        cfg.prebuffer_s = max(0.0, args.prebuffer)
    if args.no_playlists:
        cfg.generate_playlists = False
    if args.no_tags:
        cfg.embed_tags = False
    if args.no_replaygain:
        cfg.replaygain = False
    if args.no_trim:
        cfg.trim_silence = False
    if args.silence_db != -45.0 or "--silence-db" in sys.argv:
        cfg.silence_threshold_db = args.silence_db
    if args.no_split_on_seek:
        cfg.split_on_seek = False
    if args.no_separate_incomplete:
        cfg.separate_incomplete = False
    if args.library:
        cfg.organize_library = True
    if args.tray:
        cfg.start_in_tray = True
    cfg.itunes_min_interval_s = args.itunes_interval

    if args.export:
        stats = export_clean_music(
            cfg.out_dir,
            Path(args.export),
            include_incomplete=False,
            include_lrc=True,
            organize=True,
        )
        print(
            f"Exportación lista en {args.export}: {stats['copied']} copiadas | "
            f"{stats['skipped']} omitidas | {stats['lrc_copied']} letras | {stats['errors']} errores"
        )
        return

    if args.fix:
        stats = run_maintenance(
            cfg.out_dir,
            convert_to=args.convert,
            re_enrich=cfg.enrich,
            embed_tags_flag=cfg.embed_tags,
            replaygain_flag=cfg.replaygain,
            organize=cfg.organize_library,
            separate_incomplete=cfg.separate_incomplete,
            download_artwork=cfg.download_artwork,
            download_lyrics=cfg.download_lyrics,
            itunes_min_interval_s=cfg.itunes_min_interval_s,
            deezer_min_interval_s=cfg.deezer_min_interval_s,
            musicbrainz_min_interval_s=cfg.musicbrainz_min_interval_s,
            on_progress=lambda i, n, label: print(f"[{i}/{n}] {label}", flush=True),
        )
        print(
            f"Listo: {stats['scanned']} revisadas | {stats['enriched']} enriquecidas | "
            f"{stats['converted']} convertidas | {stats['tagged']} etiquetadas | "
            f"{stats['moved']} movidas | {stats['errors']} errores"
        )
        return

    if args.ui or args.tray or args.legacy_ui:
        from .ui import run_ui

        run_ui(cfg, legacy=args.legacy_ui)
        return

    # modo probe: solo mostrar eventos y salir con Ctrl+C
    if args.probe:
        smtc_q: queue.Queue = queue.Queue()
        listener = SmtcListener(
            on_event=smtc_q.put,
            app_filter=cfg.app_filter,
            seek_threshold_s=cfg.seek_threshold_s,
            skip_ads=cfg.skip_ads,
        )

        def printer():
            while True:
                ev = smtc_q.get()
                if ev is None:
                    return
                print(f"[smtc] {ev}", flush=True)

        threading.Thread(target=printer, daemon=True).start()
        try:
            asyncio.run(listener.start())
        except KeyboardInterrupt:
            print("bye")
        finally:
            smtc_q.put(None)
        return

    session = RecorderSession(cfg)
    try:
        session.start()
    except Exception as exc:
        log.error("no se pudo iniciar winrec: %s", exc)
        sys.exit(1)

    log.info("winrec en marcha — Ctrl+C para parar")

    def shutdown(*_):
        session.stop()
        log.info("bye")
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    try:
        session.wait()
    except KeyboardInterrupt:
        shutdown()


if __name__ == "__main__":
    main()
