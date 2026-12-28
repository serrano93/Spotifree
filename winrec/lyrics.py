import logging
import os
from difflib import SequenceMatcher
from pathlib import Path

import httpx

log = logging.getLogger("winrec.lyrics")

_USER_AGENT = "Spotifree/0.5.0 (local-windows-app)"


def fetch_lyrics(
    title: str,
    artist: str,
    album: str | None = None,
    duration_s: float | None = None,
) -> dict | None:
    """Busca letras sincronizadas (.lrc) o planas en LRCLIB (pública y sin clave)."""
    title = (title or "").strip()
    artist = (artist or "").strip()
    if not title or not artist:
        return None

    headers = {"User-Agent": _USER_AGENT}
    try:
        params: dict = {"artist_name": artist, "track_name": title}
        if album:
            params["album_name"] = album
        if duration_s and duration_s > 0:
            params["duration"] = int(round(duration_s))
        r = httpx.get("https://lrclib.net/api/get", params=params, headers=headers, timeout=8.0)
        if r.status_code == 200:
            data = r.json()
            if data.get("syncedLyrics") or data.get("plainLyrics") or data.get("instrumental"):
                return {
                    "synced": data.get("syncedLyrics") or None,
                    "plain": data.get("plainLyrics") or None,
                    "instrumental": bool(data.get("instrumental")),
                }
    except Exception as exc:
        log.debug("LRCLIB /get falló para %s — %s (%s)", artist, title, exc)

    try:
        rs = httpx.get(
            "https://lrclib.net/api/search",
            params={"q": f"{artist} {title}"},
            headers=headers,
            timeout=8.0,
        )
        if rs.status_code != 200:
            return None
        items = rs.json() or []
        best, best_score = None, 0.0
        for item in items:
            if not (item.get("syncedLyrics") or item.get("plainLyrics")):
                continue
            ts = SequenceMatcher(None, title.lower(), (item.get("trackName") or "").lower()).ratio()
            as_ = SequenceMatcher(None, artist.lower(), (item.get("artistName") or "").lower()).ratio()
            score = 0.6 * ts + 0.4 * as_
            if item.get("syncedLyrics"):
                score += 0.05
            if score > best_score:
                best, best_score = item, score
        if best is not None and best_score >= 0.65:
            return {
                "synced": best.get("syncedLyrics") or None,
                "plain": best.get("plainLyrics") or None,
                "instrumental": bool(best.get("instrumental")),
            }
    except Exception as exc:
        log.debug("LRCLIB /search falló para %s — %s (%s)", artist, title, exc)
    return None


def save_lrc(target_dir: Path, stem: str, lyrics: dict | None) -> str | None:
    """Guarda ``<stem>.lrc`` en UTF-8 si hay letra sincronizada. Devuelve el nombre de archivo."""
    if not lyrics or not lyrics.get("synced"):
        return None
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{stem}.lrc"
    path = target_dir / filename
    tmp = path.with_suffix(".lrc.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(lyrics["synced"].strip() + "\n")
    os.replace(tmp, path)
    log.info("letra sincronizada guardada: %s", filename)
    return filename
