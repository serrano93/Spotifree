import json
import logging
import os
import re
import shutil
import unicodedata
from pathlib import Path

log = logging.getLogger("winrec.library")

_WIN_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def track_key(artist: str | None, title: str | None) -> str | None:
    """Clave normalizada para detectar duplicados de (artista, título)."""
    a = (artist or "").strip()
    t = (title or "").strip()
    if not a or not t:
        return None

    def _norm(s: str) -> str:
        s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
        s = _NON_ALNUM.sub(" ", s.lower()).strip()
        return s

    na, nt = _norm(a), _norm(t)
    if not na or not nt:
        return None
    return f"{na}::{nt}"


def safe_path_part(name: str | None, fallback: str = "Desconocido", max_len: int = 80) -> str:
    """Limpia un nombre para usarlo como carpeta o archivo en Windows."""
    s = _WIN_BAD.sub(" ", (name or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .")
    if not s:
        s = fallback
    s = s[:max_len].strip(" .") or fallback
    if s.upper() in _RESERVED:
        s = f"_{s}"
    return s


def evaluate_completeness(
    recorded_s: float,
    expected_s: float | None,
    started_pos_s: float | None = None,
    end_reason: str | None = None,
) -> bool | None:
    """Evalúa si una grabación contiene la pista completa.

    Devuelve ``True`` (completa), ``False`` (incompleta) o ``None`` (sin datos suficientes).
    """
    if expected_s is not None and expected_s > 5.0:
        ratio = recorded_s / expected_s
        started_ok = started_pos_s is None or started_pos_s <= 10.0
        reason_ok = end_reason != "seek"
        return bool(ratio >= 0.85 and started_ok and reason_ok)
    if end_reason in ("seek", "pause", "shutdown") and recorded_s < 45.0:
        return False
    return None


def _iter_sidecars(out_dir: Path, include_incomplete: bool = False):
    if not out_dir.exists():
        return
    for jp in out_dir.rglob("*.json"):
        rel = jp.relative_to(out_dir)
        parts = {p.lower() for p in rel.parts[:-1]}
        if ".winrec" in parts:
            continue
        if not include_incomplete and "incompletas" in parts:
            continue
        yield jp


def find_existing_track(
    out_dir: Path,
    artist: str | None,
    title: str | None,
    exclude_json: Path | None = None,
) -> dict | None:
    """Busca en ``out_dir`` una grabación previa del mismo artista y título."""
    target = track_key(artist, title)
    if target is None:
        return None
    excl = exclude_json.resolve() if exclude_json is not None else None

    for jp in _iter_sidecars(out_dir, include_incomplete=False):
        if excl is not None and jp.resolve() == excl:
            continue
        try:
            doc = json.loads(jp.read_text(encoding="utf-8"))
        except Exception:
            continue
        src = doc.get("source") or {}
        enr = doc.get("enriched") or {}
        keys = {
            track_key(src.get("artist"), src.get("title")),
            track_key(enr.get("artist"), enr.get("title")),
        }
        if target not in keys:
            continue
        audio_name = doc.get("file")
        audio_path = jp.parent / audio_name if audio_name else None
        if audio_path is not None and not audio_path.exists():
            continue
        art_name = enr.get("artwork_file")
        art_path = jp.parent / art_name if art_name else None
        lrc_name = enr.get("lyrics_file")
        lrc_path = jp.parent / lrc_name if lrc_name else (jp.with_suffix(".lrc") if jp.with_suffix(".lrc").exists() else None)
        cap = doc.get("capture") or {}
        return {
            "json_path": jp,
            "audio_path": audio_path,
            "artwork_path": art_path,
            "lrc_path": lrc_path,
            "duration_s": float(cap.get("duration_s") or 0.0),
            "complete": cap.get("complete"),
        }
    return None


def decide_duplicate(
    mode: str,
    existing: dict | None,
    new_duration_s: float,
    new_complete: bool | None,
) -> str:
    """Decide qué hacer ante un duplicado: ``'keep'``, ``'skip'`` o ``'replace'``."""
    m = (mode or "off").lower()
    if m == "off" or existing is None:
        return "keep"
    if m == "skip":
        return "skip"
    # modo "smart"
    if new_complete is True and existing.get("complete") is not True:
        return "replace"
    if existing.get("complete") is True and new_duration_s <= existing.get("duration_s", 0.0) + 3.0:
        return "skip"
    if new_duration_s > existing.get("duration_s", 0.0) + 5.0:
        return "replace"
    return "skip"


def remove_track_files(entry: dict):
    """Borra de forma segura los archivos de una grabación reemplazada o eliminada."""
    for key in ("audio_path", "artwork_path", "lrc_path", "json_path"):
        p = entry.get(key)
        if p is not None:
            path = Path(p)
            if path.exists():
                try:
                    path.unlink()
                except OSError:
                    log.debug("no se pudo borrar %s", path, exc_info=True)


def _unique_stem(target_dir: Path, base_stem: str, audio_ext: str, current_paths: set[Path]) -> str:
    candidate = base_stem
    i = 0
    while True:
        a = (target_dir / f"{candidate}{audio_ext}").resolve()
        j = (target_dir / f"{candidate}.json").resolve()
        if (not a.exists() or a in current_paths) and (not j.exists() or j in current_paths):
            return candidate
        i += 1
        candidate = f"{base_stem}_{i}"


def relocate_track(
    out_dir: Path,
    json_path: Path,
    organize_library: bool = False,
    separate_incomplete: bool = True,
) -> Path:
    """Mueve audio, carátula y JSON a ``incompletas/`` o ``Artista/Álbum/Título.<ext>``."""
    out_dir = Path(out_dir)
    json_path = Path(json_path)
    if not json_path.exists():
        return json_path

    doc = json.loads(json_path.read_text(encoding="utf-8"))
    cap = doc.get("capture") or {}
    src = doc.get("source") or {}
    enr = doc.get("enriched") or {}

    audio_name = doc.get("file") or ""
    audio_path = json_path.parent / audio_name if audio_name else None
    audio_ext = audio_path.suffix if audio_path else ".opus"

    art_name = enr.get("artwork_file")
    art_path = json_path.parent / art_name if art_name else None
    lrc_name = enr.get("lyrics_file")
    lrc_path = (
        json_path.parent / lrc_name
        if lrc_name
        else (json_path.with_suffix(".lrc") if json_path.with_suffix(".lrc").exists() else None)
    )

    complete = cap.get("complete")
    in_incomplete_dir = "incompletas" in {p.lower() for p in json_path.relative_to(out_dir).parts[:-1]}

    if separate_incomplete and complete is False:
        target_dir = out_dir / "incompletas"
        target_stem = json_path.stem
    elif organize_library:
        artist = enr.get("artist") or src.get("artist") or "Artista desconocido"
        album = enr.get("album") or src.get("album") or "Singles"
        title = enr.get("title") or src.get("title") or doc.get("id") or json_path.stem
        target_dir = out_dir / safe_path_part(artist) / safe_path_part(album, "Singles")
        target_stem = safe_path_part(title, doc.get("id") or json_path.stem)
    elif in_incomplete_dir and complete is True:
        target_dir = out_dir
        target_stem = json_path.stem
    else:
        return json_path

    target_dir.mkdir(parents=True, exist_ok=True)
    current_paths = {json_path.resolve()}
    if audio_path and audio_path.exists():
        current_paths.add(audio_path.resolve())
    if art_path and art_path.exists():
        current_paths.add(art_path.resolve())
    if lrc_path and lrc_path.exists():
        current_paths.add(lrc_path.resolve())

    stem = _unique_stem(target_dir, target_stem, audio_ext, current_paths)
    new_json = target_dir / f"{stem}.json"
    new_audio = target_dir / f"{stem}{audio_ext}"

    if new_json.resolve() == json_path.resolve():
        return json_path

    if audio_path and audio_path.exists() and audio_path.resolve() != new_audio.resolve():
        os.replace(audio_path, new_audio)
        doc["file"] = new_audio.name

    if art_path and art_path.exists():
        new_art = target_dir / f"{stem}{art_path.suffix}"
        if art_path.resolve() != new_art.resolve():
            os.replace(art_path, new_art)
            doc.setdefault("enriched", {})["artwork_file"] = new_art.name

    if lrc_path and lrc_path.exists():
        new_lrc = target_dir / f"{stem}.lrc"
        if lrc_path.resolve() != new_lrc.resolve():
            os.replace(lrc_path, new_lrc)
            doc.setdefault("enriched", {})["lyrics_file"] = new_lrc.name

    tmp = new_json.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, new_json)
    if json_path.exists() and json_path.resolve() != new_json.resolve():
        try:
            json_path.unlink()
        except OSError:
            pass
    log.info("movido %s → %s", json_path.name, new_json.relative_to(out_dir))
    return new_json


def scan_library(out_dir: Path) -> list[dict]:
    """Escanea todas las grabaciones bajo ``out_dir`` (incluyendo ``incompletas/``)."""
    out_dir = Path(out_dir)
    items: list[dict] = []
    if not out_dir.exists():
        return items
    for jp in _iter_sidecars(out_dir, include_incomplete=True):
        try:
            doc = json.loads(jp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if "capture" not in doc or "source" not in doc:
            continue
        cap = doc["capture"] or {}
        src = doc["source"] or {}
        enr = doc.get("enriched") or {}
        audio_name = doc.get("file") or ""
        audio_path = jp.parent / audio_name if audio_name else None
        if audio_path is not None and not audio_path.exists():
            continue
        art_name = enr.get("artwork_file")
        art_path = jp.parent / art_name if art_name and (jp.parent / art_name).exists() else None
        lrc_name = enr.get("lyrics_file")
        lrc_cand = jp.parent / lrc_name if lrc_name else jp.with_suffix(".lrc")
        lrc_path = lrc_cand if lrc_cand.exists() else None
        rel_parts = {p.lower() for p in jp.relative_to(out_dir).parts[:-1]}
        items.append(
            {
                "id": doc.get("id") or jp.stem,
                "json_path": jp,
                "audio_path": audio_path,
                "artwork_path": art_path,
                "lrc_path": lrc_path,
                "title": enr.get("title") or src.get("title") or jp.stem,
                "artist": enr.get("artist") or src.get("artist") or "Artista desconocido",
                "album": enr.get("album") or src.get("album") or "",
                "genre": enr.get("genre") or "",
                "year": enr.get("year"),
                "duration_s": float(cap.get("duration_s") or 0.0),
                "size_bytes": audio_path.stat().st_size if audio_path else 0,
                "format": cap.get("format") or (audio_path.suffix.lstrip(".") if audio_path else ""),
                "complete": cap.get("complete"),
                "in_incomplete_dir": "incompletas" in rel_parts,
                "started_at": cap.get("started_at") or "",
                "has_artwork": art_path is not None,
                "has_lyrics": lrc_path is not None,
                "provider": enr.get("provider") or "",
            }
        )
    items.sort(key=lambda x: x["started_at"], reverse=True)
    return items


def append_to_playlist(
    playlist_path: Path,
    audio_path: Path,
    title: str | None = None,
    artist: str | None = None,
    duration_s: float = -1,
) -> Path:
    """Añade una pista a una playlist ``.m3u8`` con ruta relativa POSIX y sin duplicados."""
    playlist_path = Path(playlist_path)
    audio_path = Path(audio_path)
    playlist_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        rel_str = Path(os.path.relpath(audio_path.resolve(), playlist_path.parent.resolve())).as_posix()
    except ValueError:
        rel_str = audio_path.resolve().as_posix()

    existing_text = playlist_path.read_text(encoding="utf-8") if playlist_path.exists() else "#EXTM3U\n"
    existing_lines = {line.strip() for line in existing_text.splitlines() if line.strip() and not line.startswith("#")}
    if rel_str in existing_lines:
        return playlist_path

    label = f"{artist} - {title}" if artist and title else (title or audio_path.stem)
    dur = int(round(duration_s)) if duration_s and duration_s > 0 else -1
    if not existing_text.endswith("\n"):
        existing_text += "\n"
    existing_text += f"#EXTINF:{dur},{label}\n{rel_str}\n"
    tmp = playlist_path.with_suffix(".m3u8.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(existing_text)
    os.replace(tmp, playlist_path)
    return playlist_path


def export_clean_music(
    out_dir: Path,
    dest_dir: Path,
    include_incomplete: bool = False,
    include_lrc: bool = True,
    organize: bool = True,
) -> dict:
    """Copia solo los archivos de audio (+ .lrc opcional) a una carpeta limpia
    sin .json, sin .jpg externos y sin incompletas/, creando ``Todas.m3u8``."""
    out_dir = Path(out_dir)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stats = {"copied": 0, "skipped": 0, "lrc_copied": 0, "errors": 0}
    pl_path = dest_dir / "Todas.m3u8"

    for item in scan_library(out_dir):
        if not include_incomplete and (item["in_incomplete_dir"] or item["complete"] is False):
            continue
        src_audio = item["audio_path"]
        if src_audio is None or not src_audio.exists():
            continue
        try:
            if organize:
                target_dir = dest_dir / safe_path_part(item["artist"]) / safe_path_part(item["album"], "Singles")
                target_stem = safe_path_part(item["title"], item["id"])
            else:
                target_dir = dest_dir
                target_stem = src_audio.stem
            target_dir.mkdir(parents=True, exist_ok=True)
            dst_audio = target_dir / f"{target_stem}{src_audio.suffix}"
            if dst_audio.exists() and dst_audio.stat().st_size == src_audio.stat().st_size:
                stats["skipped"] += 1
            else:
                shutil.copy2(src_audio, dst_audio)
                stats["copied"] += 1
            if include_lrc and item["lrc_path"] is not None and item["lrc_path"].exists():
                dst_lrc = target_dir / f"{target_stem}.lrc"
                if not dst_lrc.exists() or dst_lrc.stat().st_size != item["lrc_path"].stat().st_size:
                    shutil.copy2(item["lrc_path"], dst_lrc)
                    stats["lrc_copied"] += 1
            append_to_playlist(pl_path, dst_audio, item["title"], item["artist"], item["duration_s"])
        except Exception:
            stats["errors"] += 1
            log.exception("error exportando %s", src_audio)
    return stats
