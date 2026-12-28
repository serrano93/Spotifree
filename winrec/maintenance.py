import json
import logging
import os
from pathlib import Path

from .enrich import Enricher
from .library import evaluate_completeness, relocate_track
from .tags import embed_tags
from .trim import FORMAT_SPECS, export_audio, measure_replaygain

log = logging.getLogger("winrec.maintenance")


def run_maintenance(
    out_dir: Path,
    convert_to: str | None = None,
    re_enrich: bool = True,
    embed_tags_flag: bool = True,
    replaygain_flag: bool = True,
    organize: bool = False,
    separate_incomplete: bool = False,
    download_artwork: bool = True,
    download_lyrics: bool = True,
    itunes_min_interval_s: float = 3.1,
    deezer_min_interval_s: float = 0.4,
    musicbrainz_min_interval_s: float = 1.1,
    on_progress=None,
) -> dict:
    """Repasa una carpeta de capturas: re-enriquece, convierte formato, mide ReplayGain,
    incrusta etiquetas/carátula y opcionalmente organiza en Artista/Álbum/."""
    out_dir = Path(out_dir)
    if convert_to is not None:
        convert_to = convert_to.lower()
        if convert_to not in FORMAT_SPECS:
            raise ValueError(f"Formato no soportado: {convert_to}")

    stats = {
        "scanned": 0,
        "enriched": 0,
        "converted": 0,
        "tagged": 0,
        "moved": 0,
        "errors": 0,
    }
    if not out_dir.exists():
        return stats

    sidecars = [
        jp
        for jp in sorted(out_dir.rglob("*.json"))
        if ".winrec" not in {p.lower() for p in jp.relative_to(out_dir).parts[:-1]}
    ]

    enricher = None
    if re_enrich:
        enricher = Enricher(
            out_dir=out_dir,
            min_interval_s=itunes_min_interval_s,
            deezer_min_interval_s=deezer_min_interval_s,
            musicbrainz_min_interval_s=musicbrainz_min_interval_s,
            download_artwork=download_artwork,
            download_lyrics=download_lyrics,
            embed_tags_enabled=False,
            organize_library=False,
            separate_incomplete=False,
            generate_playlists=False,
            start_worker=False,
        )

    total = len(sidecars)
    for idx, jp in enumerate(sidecars, start=1):
        stats["scanned"] += 1
        try:
            doc = json.loads(jp.read_text(encoding="utf-8"))
            if "capture" not in doc or "source" not in doc:
                continue
            changed = False
            cap = doc["capture"]
            src = doc["source"]
            enr = doc.get("enriched")
            seg_id = doc.get("id") or jp.stem
            title = (src.get("title") or (enr or {}).get("title") or "").strip()
            artist = (src.get("artist") or (enr or {}).get("artist") or "").strip()

            if on_progress is not None:
                on_progress(idx, total, f"{artist} — {title}".strip(" —") or jp.name)

            # 1) Re-enriquecer si falta enriched, carátula o letra
            need_enrich = enr is None or (
                download_artwork
                and (not enr.get("artwork_file") or not (jp.parent / enr["artwork_file"]).exists())
            )
            lyrics_text = None
            if enricher is not None and need_enrich and (title or artist):
                res = enricher.lookup_sync(title, artist, seg_id, target_dir=jp.parent)
                if res is not None:
                    lyrics_text = res.pop("_lyrics_text", None)
                    doc["enriched"] = res
                    enr = res
                    changed = True
                    stats["enriched"] += 1
            elif lyrics_text is None and enr and enr.get("lyrics_file"):
                lrc_p = jp.parent / enr["lyrics_file"]
                if lrc_p.exists():
                    lyrics_text = lrc_p.read_text(encoding="utf-8")

            # 2) Re-evaluar completitud si tenemos duración esperada
            expected = cap.get("expected_duration_s") or (enr or {}).get("duration_s")
            if expected and cap.get("expected_duration_s") is None:
                cap["expected_duration_s"] = expected
                changed = True
            if cap.get("duration_s") is not None and expected:
                comp = evaluate_completeness(
                    float(cap["duration_s"]),
                    float(expected),
                    cap.get("started_pos_s"),
                    cap.get("end_reason"),
                )
                if cap.get("complete") != comp:
                    cap["complete"] = comp
                    changed = True

            # 3) Conversión de formato (ej. flac → opus)
            audio_name = doc.get("file")
            audio_path = jp.parent / audio_name if audio_name else None
            if convert_to and audio_path is not None and audio_path.exists():
                if audio_path.suffix.lower() != f".{convert_to}":
                    new_audio = audio_path.with_suffix(f".{convert_to}")
                    info = export_audio(audio_path, new_audio, audio_format=convert_to)
                    if new_audio.exists() and new_audio.stat().st_size > 0:
                        old_audio = audio_path
                        audio_path = new_audio
                        doc["file"] = new_audio.name
                        cap["format"] = convert_to
                        cap["bitrate_kbps"] = info["bitrate_kbps"]
                        cap["duration_s"] = info["duration_s"]
                        changed = True
                        stats["converted"] += 1
                        try:
                            old_audio.unlink()
                        except OSError:
                            log.debug("no se pudo borrar antiguo %s", old_audio, exc_info=True)

            # 4) ReplayGain + tags/carátula embebida
            if audio_path is not None and audio_path.exists():
                rg = cap.get("replaygain")
                if replaygain_flag and rg is None:
                    rg = measure_replaygain(audio_path)
                    if rg is not None:
                        cap["replaygain"] = rg
                        changed = True
                if embed_tags_flag:
                    meta = {
                        "title": (enr or {}).get("title") or src.get("title"),
                        "artist": (enr or {}).get("artist") or src.get("artist"),
                        "album": (enr or {}).get("album") or src.get("album"),
                        "year": (enr or {}).get("year"),
                        "genre": (enr or {}).get("genre"),
                        "lyrics": lyrics_text,
                    }
                    art_name = (enr or {}).get("artwork_file")
                    art_path = jp.parent / art_name if art_name else None
                    if embed_tags(audio_path, meta, artwork_path=art_path, replaygain=rg):
                        stats["tagged"] += 1

            if changed:
                tmp = jp.with_suffix(".json.tmp")
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(doc, f, ensure_ascii=False, indent=2)
                os.replace(tmp, jp)

            # 5) Reubicar en Artista/Álbum o incompletas/
            if organize or separate_incomplete:
                new_jp = relocate_track(
                    out_dir,
                    jp,
                    organize_library=organize,
                    separate_incomplete=separate_incomplete,
                )
                if new_jp.resolve() != jp.resolve():
                    stats["moved"] += 1
        except Exception:
            stats["errors"] += 1
            log.exception("error en mantenimiento para %s", jp)

    return stats
