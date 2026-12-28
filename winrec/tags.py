import base64
import logging
from pathlib import Path

from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TXXX, USLT
from mutagen.mp3 import MP3
from mutagen.oggopus import OggOpus

log = logging.getLogger("winrec.tags")


def _detect_mime(artwork_path: Path, data: bytes) -> str:
    if data.startswith(b"\x89PNG") or artwork_path.suffix.lower() == ".png":
        return "image/png"
    return "image/jpeg"


def _make_flac_picture(artwork_path: Path) -> Picture:
    data = artwork_path.read_bytes()
    pic = Picture()
    pic.type = 3  # Cover (front)
    pic.mime = _detect_mime(artwork_path, data)
    pic.desc = "Cover"
    pic.data = data
    return pic


def embed_tags(
    audio_path: Path,
    metadata: dict,
    artwork_path: Path | None = None,
    replaygain: dict | None = None,
) -> bool:
    """Incrusta etiquetas, carátula y ReplayGain dentro de un archivo .opus, .flac o .mp3."""
    audio_path = Path(audio_path)
    if not audio_path.exists():
        return False

    ext = audio_path.suffix.lower()
    title = (metadata.get("title") or "").strip() or None
    artist = (metadata.get("artist") or "").strip() or None
    album = (metadata.get("album") or "").strip() or None
    year = metadata.get("year")
    year_str = str(year).strip() if year is not None and str(year).strip() else None
    genre = (metadata.get("genre") or "").strip() or None
    lyrics = (metadata.get("lyrics") or "").strip() or None

    art_ok = artwork_path is not None and Path(artwork_path).exists()
    art_path = Path(artwork_path) if art_ok else None

    rg_gain = replaygain.get("track_gain_db") if isinstance(replaygain, dict) else None
    rg_peak = replaygain.get("track_peak") if isinstance(replaygain, dict) else None

    try:
        if ext == ".opus":
            audio = OggOpus(str(audio_path))
            if title:
                audio["TITLE"] = [title]
            if artist:
                audio["ARTIST"] = [artist]
            if album:
                audio["ALBUM"] = [album]
            if year_str:
                audio["DATE"] = [year_str]
            if genre:
                audio["GENRE"] = [genre]
            if lyrics:
                audio["LYRICS"] = [lyrics]
            if rg_gain is not None:
                # RFC 7845: R128_TRACK_GAIN en Q7.8 relativo a -23 LUFS (-18 dB ReplayGain => -5 dB)
                q78 = int(round((float(rg_gain) - 5.0) * 256.0))
                audio["R128_TRACK_GAIN"] = [str(q78)]
                audio["REPLAYGAIN_TRACK_GAIN"] = [f"{float(rg_gain):+.2f} dB"]
            if rg_peak is not None:
                audio["REPLAYGAIN_TRACK_PEAK"] = [f"{float(rg_peak):.6f}"]
            if art_path is not None:
                pic = _make_flac_picture(art_path)
                audio["METADATA_BLOCK_PICTURE"] = [base64.b64encode(pic.write()).decode("ascii")]
            audio.save()
            return True

        if ext == ".flac":
            audio = FLAC(str(audio_path))
            if title:
                audio["TITLE"] = [title]
            if artist:
                audio["ARTIST"] = [artist]
            if album:
                audio["ALBUM"] = [album]
            if year_str:
                audio["DATE"] = [year_str]
            if genre:
                audio["GENRE"] = [genre]
            if lyrics:
                audio["LYRICS"] = [lyrics]
            if rg_gain is not None:
                audio["REPLAYGAIN_TRACK_GAIN"] = [f"{float(rg_gain):+.2f} dB"]
            if rg_peak is not None:
                audio["REPLAYGAIN_TRACK_PEAK"] = [f"{float(rg_peak):.6f}"]
            if art_path is not None:
                pic = _make_flac_picture(art_path)
                audio.clear_pictures()
                audio.add_picture(pic)
            audio.save()
            return True

        if ext == ".mp3":
            audio = MP3(str(audio_path), ID3=ID3)
            if audio.tags is None:
                audio.add_tags()
            tags = audio.tags
            if title:
                tags.setall("TIT2", [TIT2(encoding=3, text=[title])])
            if artist:
                tags.setall("TPE1", [TPE1(encoding=3, text=[artist])])
            if album:
                tags.setall("TALB", [TALB(encoding=3, text=[album])])
            if year_str:
                tags.setall("TDRC", [TDRC(encoding=3, text=[year_str])])
            if genre:
                tags.setall("TCON", [TCON(encoding=3, text=[genre])])
            if lyrics:
                tags.delall("USLT")
                tags.add(USLT(encoding=3, lang="und", desc="", text=lyrics))
            if rg_gain is not None:
                tags.delall("TXXX:REPLAYGAIN_TRACK_GAIN")
                tags.add(TXXX(encoding=3, desc="REPLAYGAIN_TRACK_GAIN", text=[f"{float(rg_gain):+.2f} dB"]))
            if rg_peak is not None:
                tags.delall("TXXX:REPLAYGAIN_TRACK_PEAK")
                tags.add(TXXX(encoding=3, desc="REPLAYGAIN_TRACK_PEAK", text=[f"{float(rg_peak):.6f}"]))
            if art_path is not None:
                data = art_path.read_bytes()
                mime = _detect_mime(art_path, data)
                tags.setall("APIC", [APIC(encoding=3, mime=mime, type=3, desc="Cover", data=data)])
            audio.save()
            return True

        log.debug("formato no soportado para tags: %s", audio_path)
        return False
    except Exception:
        log.exception("error incrustando etiquetas en %s", audio_path)
        return False


def read_tags(audio_path: Path) -> dict:
    """Lee etiquetas básicas, ReplayGain y si tiene carátula incrustada."""
    audio_path = Path(audio_path)
    ext = audio_path.suffix.lower()
    if ext == ".opus":
        audio = OggOpus(str(audio_path))
        return {
            "title": (audio.get("TITLE") or [None])[0],
            "artist": (audio.get("ARTIST") or [None])[0],
            "album": (audio.get("ALBUM") or [None])[0],
            "year": (audio.get("DATE") or [None])[0],
            "genre": (audio.get("GENRE") or [None])[0],
            "replaygain_track_gain": (audio.get("REPLAYGAIN_TRACK_GAIN") or [None])[0],
            "r128_track_gain": (audio.get("R128_TRACK_GAIN") or [None])[0],
            "has_artwork": bool(audio.get("METADATA_BLOCK_PICTURE")),
            "has_lyrics": bool(audio.get("LYRICS")),
        }
    if ext == ".flac":
        audio = FLAC(str(audio_path))
        return {
            "title": (audio.get("TITLE") or [None])[0],
            "artist": (audio.get("ARTIST") or [None])[0],
            "album": (audio.get("ALBUM") or [None])[0],
            "year": (audio.get("DATE") or [None])[0],
            "genre": (audio.get("GENRE") or [None])[0],
            "replaygain_track_gain": (audio.get("REPLAYGAIN_TRACK_GAIN") or [None])[0],
            "has_artwork": bool(audio.pictures),
            "has_lyrics": bool(audio.get("LYRICS")),
        }
    if ext == ".mp3":
        audio = MP3(str(audio_path), ID3=ID3)
        tags = audio.tags or {}

        def _first(key):
            frame = tags.get(key)
            return str(frame.text[0]) if frame and getattr(frame, "text", None) else None

        rg = tags.get("TXXX:REPLAYGAIN_TRACK_GAIN")
        return {
            "title": _first("TIT2"),
            "artist": _first("TPE1"),
            "album": _first("TALB"),
            "year": _first("TDRC"),
            "genre": _first("TCON"),
            "replaygain_track_gain": str(rg.text[0]) if rg and rg.text else None,
            "has_artwork": any(k.startswith("APIC") for k in tags.keys()),
            "has_lyrics": any(k.startswith("USLT") for k in tags.keys()),
        }
    return {}
