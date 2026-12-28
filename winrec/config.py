from dataclasses import dataclass
from pathlib import Path
import os


@dataclass
class Config:
    out_dir: Path = Path("./captures")
    mode: str = "continuo"          # "continuo" | "puntual"
    audio_format: str = "opus"      # "opus" (~190 kbps) | "flac" | "mp3"
    enrich: bool = True
    download_artwork: bool = True
    download_lyrics: bool = True
    embed_tags: bool = True
    replaygain: bool = True
    generate_playlists: bool = True
    prebuffer_s: float = 1.2        # buffer circular contra latencia de SMTC
    auto_start_recording: bool = False
    start_with_windows: bool = False
    reduced_motion: bool = False    # desactiva animaciones en la UI web
    dedupe: str = "smart"           # "smart" | "skip" | "off"
    skip_ads: bool = True
    separate_incomplete: bool = True
    organize_library: bool = False
    start_in_tray: bool = False
    trim_silence: bool = True
    silence_threshold_db: float = -45.0
    split_on_seek: bool = True
    seek_threshold_s: float = 2.5
    device: str | None = None       # índice o subcadena de nombre loopback
    app_filter: str | None = None   # subcadena de app_id SMTC (p. ej. "Spotify")
    isolate_app: bool = True        # aislar audio del proceso (Windows 11 Process Loopback)
    sample_rate: int | None = None  # None → del dispositivo
    channels: int | None = None     # None → del dispositivo
    frames_per_buffer: int = 1024
    itunes_min_interval_s: float = 3.1        # ~20 req/min
    deezer_min_interval_s: float = 0.4        # Deezer permite ~50 req/5s
    musicbrainz_min_interval_s: float = 1.1   # MusicBrainz pide <= 1 req/s
    min_segment_s: float = 0.5                # descarta cortes fantasma (< 0.5 s)
    max_segment_s: float = 3600.0             # safety: cierra a la hora

    def ensure_dirs(self):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        (self.out_dir / ".winrec").mkdir(exist_ok=True)


def default_config() -> Config:
    out = os.environ.get("WINREC_OUT")
    c = Config()
    if out:
        c.out_dir = Path(out)
    return c
