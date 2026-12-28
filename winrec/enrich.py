import json
import logging
import os
import queue
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path

import httpx

from .library import append_to_playlist, evaluate_completeness, relocate_track, safe_path_part
from .lyrics import fetch_lyrics, save_lrc
from .tags import embed_tags

log = logging.getLogger("winrec.enrich")

_USER_AGENT = "Spotifree/0.5.0 (local-windows-app)"


class Enricher:
    """Worker que enriquece sidecars vía iTunes → Deezer → MusicBrainz,
    descarga carátula local (<seg_id>.jpg/.png), incrusta tags/carátula/ReplayGain
    en el audio y opcionalmente reubica en Artista/Álbum o incompletas/."""

    def __init__(
        self,
        out_dir: Path,
        min_interval_s: float = 3.1,
        deezer_min_interval_s: float = 0.4,
        musicbrainz_min_interval_s: float = 1.1,
        download_artwork: bool = True,
        download_lyrics: bool = True,
        embed_tags_enabled: bool = True,
        organize_library: bool = False,
        separate_incomplete: bool = True,
        generate_playlists: bool = True,
        on_enriched=None,
        start_worker: bool = True,
    ):
        self._out_dir = out_dir
        self._min_interval = min_interval_s
        self._dz_min_interval = deezer_min_interval_s
        self._mb_min_interval = musicbrainz_min_interval_s
        self._download_artwork_enabled = download_artwork
        self._download_lyrics_enabled = download_lyrics
        self._embed_tags_enabled = embed_tags_enabled
        self._organize_library = organize_library
        self._separate_incomplete = separate_incomplete
        self._generate_playlists = generate_playlists
        self._on_enriched = on_enriched
        self._q: queue.Queue = queue.Queue()
        self._last_itunes_call = 0.0
        self._last_dz_call = 0.0
        self._last_mb_call = 0.0
        self._thread: threading.Thread | None = None
        if start_worker:
            self._thread = threading.Thread(target=self._run, name="enrich", daemon=True)
            self._thread.start()

    def enqueue(self, seg_id: str, title: str, artist: str, json_path: Path | None = None):
        if not title and not artist:
            return
        self._q.put((seg_id, title or "", artist or "", json_path))

    def stop(self):
        if self._thread is None:
            return
        self._q.put(None)
        self._thread.join(timeout=10)
        self._thread = None

    def lookup_sync(
        self,
        title: str,
        artist: str,
        seg_id: str,
        target_dir: Path | None = None,
    ) -> dict | None:
        """Ejecuta la cadena iTunes → Deezer → MusicBrainz y descarga carátula si procede."""
        enriched = self._lookup_itunes_safe(title, artist)
        if enriched is None:
            enriched = self._lookup_deezer_safe(title, artist)
        if enriched is None:
            enriched = self._lookup_musicbrainz_safe(title, artist)
        if enriched is not None and self._download_artwork_enabled and enriched.get("artwork_url"):
            art_file = self._download_artwork(seg_id, enriched["artwork_url"], target_dir=target_dir)
            if art_file:
                enriched["artwork_file"] = art_file
        if self._download_lyrics_enabled and title and artist:
            album = (enriched or {}).get("album")
            duration_s = (enriched or {}).get("duration_s")
            lyr = fetch_lyrics(title, artist, album=album, duration_s=duration_s)
            if lyr is not None:
                if enriched is None:
                    enriched = {"provider": "lrclib", "title": title, "artist": artist}
                lrc_dest = Path(target_dir) if target_dir is not None else self._out_dir
                lrc_file = save_lrc(lrc_dest, seg_id, lyr)
                if lrc_file:
                    enriched["lyrics_file"] = lrc_file
                lyrics_text = lyr.get("synced") or lyr.get("plain")
                if lyrics_text:
                    enriched["_lyrics_text"] = lyrics_text
        return enriched

    def _run(self):
        while True:
            item = self._q.get()
            if item is None:
                return
            seg_id, title, artist, json_path = item
            try:
                path = Path(json_path) if json_path is not None else self._out_dir / f"{seg_id}.json"
                target_dir = path.parent if path.exists() else self._out_dir
                enriched = self.lookup_sync(title, artist, seg_id, target_dir=target_dir)
                if enriched is not None:
                    updated_path = self._update_sidecar(seg_id, enriched, json_path=path)
                    if updated_path is not None and self._on_enriched is not None:
                        try:
                            self._on_enriched(seg_id, enriched)
                        except Exception:
                            log.exception("error en on_enriched para %s", seg_id)
            except Exception:
                log.exception("enrich %s", seg_id)

    def _throttle_itunes(self):
        wait = self._min_interval - (time.monotonic() - self._last_itunes_call)
        if wait > 0:
            time.sleep(wait)
        self._last_itunes_call = time.monotonic()

    def _throttle_dz(self):
        wait = self._dz_min_interval - (time.monotonic() - self._last_dz_call)
        if wait > 0:
            time.sleep(wait)
        self._last_dz_call = time.monotonic()

    def _throttle_mb(self):
        wait = self._mb_min_interval - (time.monotonic() - self._last_mb_call)
        if wait > 0:
            time.sleep(wait)
        self._last_mb_call = time.monotonic()

    def _lookup_itunes_safe(self, title: str, artist: str):
        try:
            self._throttle_itunes()
            return self._lookup_itunes(title, artist)
        except Exception as exc:
            log.warning("iTunes falló (%s); intentando fallback Deezer", exc)
            return None

    def _lookup_deezer_safe(self, title: str, artist: str):
        try:
            self._throttle_dz()
            return self._lookup_deezer(title, artist)
        except Exception as exc:
            log.warning("Deezer falló (%s); intentando fallback MusicBrainz", exc)
            return None

    def _lookup_musicbrainz_safe(self, title: str, artist: str):
        try:
            self._throttle_mb()
            return self._lookup_musicbrainz(title, artist)
        except Exception as exc:
            log.warning("MusicBrainz falló (%s)", exc)
            return None

    def _lookup_itunes(self, title: str, artist: str):
        term = f"{artist} {title}".strip()
        r = httpx.get(
            "https://itunes.apple.com/search",
            params={"term": term, "entity": "song", "limit": 3},
            timeout=10.0,
        )
        r.raise_for_status()
        results = r.json().get("results") or []
        if not results:
            return None
        best, best_score = None, 0.0
        for h in results:
            score = self._score(title, artist, h.get("trackName"), h.get("artistName"))
            if score > best_score:
                best, best_score = h, score
        if best is None or best_score < 0.55:
            return None
        art_url = best.get("artworkUrl100")
        if art_url:
            art_url = art_url.replace("100x100bb", "600x600bb")
        duration_ms = best.get("trackTimeMillis")
        duration_s = round(float(duration_ms) / 1000.0, 3) if duration_ms else None
        return {
            "provider": "itunes",
            "title": best.get("trackName"),
            "artist": best.get("artistName"),
            "album": best.get("collectionName"),
            "year": int(best["releaseDate"][:4]) if best.get("releaseDate") else None,
            "genre": best.get("primaryGenreName"),
            "duration_s": duration_s,
            "artwork_url": art_url,
            "confidence": round(best_score, 2),
        }

    def _lookup_deezer(self, title: str, artist: str):
        term = f"{artist} {title}".strip()
        r = httpx.get(
            "https://api.deezer.com/search",
            params={"q": term, "limit": 5},
            headers={"User-Agent": _USER_AGENT},
            timeout=10.0,
        )
        r.raise_for_status()
        results = r.json().get("data") or []
        if not results:
            return None
        best, best_score = None, 0.0
        for h in results:
            h_artist = (h.get("artist") or {}).get("name")
            score = self._score(title, artist, h.get("title"), h_artist)
            if score > best_score:
                best, best_score = h, score
        if best is None or best_score < 0.55:
            return None
        album_info = best.get("album") or {}
        album_id = album_info.get("id")
        art_url = (
            album_info.get("cover_xl")
            or album_info.get("cover_big")
            or album_info.get("cover_medium")
        )
        year = None
        genre = None
        if album_id:
            try:
                self._throttle_dz()
                ar = httpx.get(
                    f"https://api.deezer.com/album/{album_id}",
                    headers={"User-Agent": _USER_AGENT},
                    timeout=5.0,
                )
                ar.raise_for_status()
                adata = ar.json()
                rel_date = adata.get("release_date") or ""
                if len(rel_date) >= 4 and rel_date[:4].isdigit():
                    year = int(rel_date[:4])
                genres = (adata.get("genres") or {}).get("data") or []
                if genres:
                    genre = genres[0].get("name")
            except Exception as exc:
                log.debug("no se pudieron obtener detalles del álbum Deezer %s (%s)", album_id, exc)
        dur = best.get("duration")
        duration_s = round(float(dur), 3) if dur else None
        return {
            "provider": "deezer",
            "title": best.get("title"),
            "artist": (best.get("artist") or {}).get("name"),
            "album": album_info.get("title"),
            "year": year,
            "genre": genre,
            "duration_s": duration_s,
            "deezer_id": best.get("id"),
            "artwork_url": art_url,
            "confidence": round(best_score, 2),
        }

    def _lookup_musicbrainz(self, title: str, artist: str):
        if title and artist:
            query = f'recording:"{title}" AND artist:"{artist}"'
        else:
            query = title or artist
        r = httpx.get(
            "https://musicbrainz.org/ws/2/recording/",
            params={"query": query, "fmt": "json", "limit": 5},
            headers={"User-Agent": _USER_AGENT},
            timeout=10.0,
        )
        r.raise_for_status()
        recordings = r.json().get("recordings") or []
        if not recordings:
            return None
        best, best_score, best_artist = None, 0.0, ""
        for rec in recordings:
            credits = rec.get("artist-credit") or []
            rec_artist = "".join(
                (c.get("name") or "") + (c.get("joinphrase") or "")
                for c in credits
                if isinstance(c, dict)
            ).strip()
            score = self._score(title, artist, rec.get("title"), rec_artist)
            if score > best_score:
                best, best_score, best_artist = rec, score, rec_artist
        if best is None or best_score < 0.55:
            return None

        releases = best.get("releases") or []
        rel = releases[0] if releases else {}
        release_mbid = rel.get("id")
        rel_date = rel.get("date") or best.get("first-release-date") or ""
        year = int(rel_date[:4]) if len(rel_date) >= 4 and rel_date[:4].isdigit() else None
        tags = best.get("tags") or []
        genre = None
        if tags:
            top_tag = max(tags, key=lambda t: t.get("count", 0))
            genre = top_tag.get("name")
        length_ms = best.get("length")
        duration_s = round(float(length_ms) / 1000.0, 3) if length_ms else None
        artwork_url = (
            f"https://coverartarchive.org/release/{release_mbid}/front-500"
            if release_mbid
            else None
        )
        return {
            "provider": "musicbrainz",
            "title": best.get("title"),
            "artist": best_artist or None,
            "album": rel.get("title"),
            "year": year,
            "genre": genre,
            "duration_s": duration_s,
            "mbid": best.get("id"),
            "release_mbid": release_mbid,
            "artwork_url": artwork_url,
            "confidence": round(best_score, 2),
        }

    def _download_artwork(self, seg_id: str, url: str, target_dir: Path | None = None) -> str | None:
        dest_dir = Path(target_dir) if target_dir is not None else self._out_dir
        try:
            r = httpx.get(
                url,
                follow_redirects=True,
                timeout=10.0,
                headers={"User-Agent": _USER_AGENT},
            )
            r.raise_for_status()
            ctype = (r.headers.get("content-type") or "").lower()
            ext = ".png" if "png" in ctype else ".jpg"
            filename = f"{seg_id}{ext}"
            dest_dir.mkdir(parents=True, exist_ok=True)
            path = dest_dir / filename
            tmp = path.with_suffix(ext + ".tmp")
            with open(tmp, "wb") as f:
                f.write(r.content)
            os.replace(tmp, path)
            log.info("carátula guardada: %s", filename)
            return filename
        except Exception as exc:
            log.debug("no se pudo descargar carátula para %s (%s)", seg_id, exc)
            return None

    @staticmethod
    def _score(title: str, artist: str, hit_title: str | None, hit_artist: str | None) -> float:
        t = SequenceMatcher(None, (title or "").lower(), (hit_title or "").lower()).ratio()
        a = SequenceMatcher(None, (artist or "").lower(), (hit_artist or "").lower()).ratio()
        return 0.6 * t + 0.4 * a

    def _update_sidecar(
        self,
        seg_id: str,
        enriched: dict,
        json_path: Path | None = None,
    ) -> Path | None:
        path = Path(json_path) if json_path is not None else self._out_dir / f"{seg_id}.json"
        if not path.exists():
            log.warning("sidecar no existe: %s", path)
            return None
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        lyrics_text = enriched.pop("_lyrics_text", None)
        doc["enriched"] = enriched

        cap = doc.setdefault("capture", {})
        if cap.get("expected_duration_s") is None and enriched.get("duration_s"):
            cap["expected_duration_s"] = enriched["duration_s"]
        if cap.get("duration_s") is not None and cap.get("expected_duration_s"):
            cap["complete"] = evaluate_completeness(
                float(cap["duration_s"]),
                float(cap["expected_duration_s"]),
                cap.get("started_pos_s"),
                cap.get("end_reason"),
            )

        tmp = path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

        if self._embed_tags_enabled:
            audio_name = doc.get("file")
            audio_path = path.parent / audio_name if audio_name else None
            art_name = enriched.get("artwork_file")
            art_path = path.parent / art_name if art_name else None
            if audio_path is not None and audio_path.exists():
                src = doc.get("source") or {}
                meta = {
                    "title": enriched.get("title") or src.get("title"),
                    "artist": enriched.get("artist") or src.get("artist"),
                    "album": enriched.get("album") or src.get("album"),
                    "year": enriched.get("year"),
                    "genre": enriched.get("genre"),
                    "lyrics": lyrics_text,
                }
                embed_tags(audio_path, meta, artwork_path=art_path, replaygain=cap.get("replaygain"))

        if self._organize_library or self._separate_incomplete:
            try:
                path = relocate_track(
                    self._out_dir,
                    path,
                    organize_library=self._organize_library,
                    separate_incomplete=self._separate_incomplete,
                )
            except Exception:
                log.exception("error reubicando %s tras enriquecer", path)

        if self._generate_playlists and enriched.get("genre") and cap.get("complete") is not False:
            try:
                ref_doc = json.loads(path.read_text(encoding="utf-8"))
                audio_file = ref_doc.get("file")
                if audio_file:
                    genre_pl = self._out_dir / "playlists" / f"{safe_path_part(enriched['genre'])}.m3u8"
                    append_to_playlist(
                        genre_pl,
                        path.parent / audio_file,
                        enriched.get("title") or (ref_doc.get("source") or {}).get("title"),
                        enriched.get("artist") or (ref_doc.get("source") or {}).get("artist"),
                        float(cap.get("duration_s") or -1),
                    )
            except Exception:
                log.debug("error actualizando playlist por género", exc_info=True)

        log.info(
            "enriquecido (%s) %s → %s — %s",
            enriched.get("provider"),
            seg_id,
            enriched.get("artist"),
            enriched.get("title"),
        )
        return path
