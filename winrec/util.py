import logging
import re
import sys
from datetime import datetime, timezone


def setup_logging(verbose: bool = False):
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stderr,
    )


_log_bad = re.compile(r"[^\w\-.]+", re.UNICODE)


def slug(text: str, max_len: int = 60) -> str:
    if not text:
        return "unknown"
    s = _log_bad.sub("_", text.strip())
    s = re.sub(r"_+", "_", s).strip("_.")
    return s[:max_len] or "unknown"


def utc_iso(dt: datetime | None = None) -> str:
    dt = dt or datetime.now(timezone.utc)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def unique_id(base: str, out_dir, extra_used: set[str] | None = None) -> str:
    """Devuelve base, o base_1, base_2... si ya existe en out_dir (.json/.opus/.flac/.mp3)."""
    exts = ("json", "opus", "flac", "mp3")

    def _taken(name: str) -> bool:
        if extra_used is not None and name in extra_used:
            return True
        return any((out_dir / f"{name}.{ext}").exists() for ext in exts)

    candidate = base
    i = 0
    while _taken(candidate):
        i += 1
        candidate = f"{base}_{i}"
    return candidate
