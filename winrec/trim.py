import logging
import math
import os
from pathlib import Path

import numpy as np
import soundfile as sf

log = logging.getLogger("winrec.trim")

_OPUS_RATES = (8000, 12000, 16000, 24000, 48000)

FORMAT_SPECS: dict[str, dict] = {
    "opus": {"format": "OGG", "subtype": "OPUS", "compression_level": 0.65},
    "mp3": {"format": "MP3", "subtype": "MPEG_LAYER_III", "compression_level": 0.2},
    "flac": {"format": "FLAC", "subtype": "PCM_16"},
}


def find_silence_bounds(
    src_path: Path,
    threshold_db: float = -45.0,
    pad_ms: float = 80.0,
    min_remaining_s: float = 0.5,
) -> dict:
    """Localiza los límites activos de un archivo de audio en streaming (ventanas de 10 ms).

    Devuelve un dict con ``trimmed``, ``start``, ``end``, ``total_frames``,
    ``samplerate``, ``channels``, ``trimmed_start_s``, ``trimmed_end_s`` y ``duration_s``.
    """
    src_path = Path(src_path)
    if not src_path.exists():
        return {"trimmed": False, "reason": "missing"}

    threshold = 10.0 ** (threshold_db / 20.0)
    first_active: int | None = None
    last_active: int | None = None

    with sf.SoundFile(str(src_path), mode="r") as src:
        sr = src.samplerate
        channels = src.channels
        total_frames = src.frames
        if total_frames == 0 or sr <= 0:
            return {"trimmed": False, "reason": "empty", "total_frames": 0, "samplerate": sr, "channels": channels}

        block_frames = max(1, int(sr * 0.01))  # ventanas de 10 ms
        offset = 0
        while True:
            block = src.read(block_frames, dtype="float32", always_2d=True)
            if block.shape[0] == 0:
                break
            peak = float(np.max(np.abs(block)))
            if peak >= threshold:
                frame_idx = np.flatnonzero(np.max(np.abs(block), axis=1) >= threshold)
                if frame_idx.size:
                    if first_active is None:
                        first_active = offset + int(frame_idx[0])
                    last_active = offset + int(frame_idx[-1]) + 1
            offset += block.shape[0]

    base = {
        "total_frames": total_frames,
        "samplerate": sr,
        "channels": channels,
        "duration_s": round(total_frames / sr, 3),
    }
    if first_active is None or last_active is None:
        return {"trimmed": False, "reason": "all_silence", "start": 0, "end": total_frames, **base}

    pad_frames = int(sr * (pad_ms / 1000.0))
    start = max(0, first_active - pad_frames)
    end = min(total_frames, last_active + pad_frames)

    trimmed_start_s = start / sr
    trimmed_end_s = (total_frames - end) / sr
    duration_s = (end - start) / sr

    if trimmed_start_s + trimmed_end_s < 0.15:
        return {"trimmed": False, "reason": "negligible", "start": 0, "end": total_frames, **base}
    if duration_s < min_remaining_s:
        return {"trimmed": False, "reason": "too_short", "start": 0, "end": total_frames, **base}

    return {
        "trimmed": True,
        "start": start,
        "end": end,
        "total_frames": total_frames,
        "samplerate": sr,
        "channels": channels,
        "trimmed_start_s": round(trimmed_start_s, 3),
        "trimmed_end_s": round(trimmed_end_s, 3),
        "duration_s": round(duration_s, 3),
    }


def export_audio(
    src_path: Path,
    dst_path: Path,
    audio_format: str = "opus",
    start_frame: int = 0,
    end_frame: int | None = None,
) -> dict:
    """Exporta ``[start_frame:end_frame]`` de ``src_path`` al formato indicado de forma atómica."""
    fmt = audio_format.lower()
    if fmt not in FORMAT_SPECS:
        raise ValueError(f"Formato no soportado: {audio_format} (válidos: {', '.join(FORMAT_SPECS)})")
    spec = FORMAT_SPECS[fmt]

    src_path = Path(src_path)
    dst_path = Path(dst_path)
    tmp_path = dst_path.with_name(dst_path.name + ".tmp")

    copy_block = 65536
    try:
        with sf.SoundFile(str(src_path), mode="r") as src:
            sr = src.samplerate
            channels = src.channels
            total = src.frames
            start = max(0, min(start_frame, total))
            end = total if end_frame is None else max(start, min(end_frame, total))
            remaining = end - start

            need_resample = fmt == "opus" and sr not in _OPUS_RATES
            out_sr = 48000 if need_resample else sr
            write_kwargs = dict(spec)

            with sf.SoundFile(
                str(tmp_path),
                mode="w",
                samplerate=out_sr,
                channels=channels,
                **write_kwargs,
            ) as dst:
                src.seek(start)
                if need_resample:
                    from scipy.signal import resample_poly

                    g = math.gcd(out_sr, sr)
                    up, down = out_sr // g, sr // g
                    # remuestrear en bloque completo para evitar clics en bordes de chunk
                    data = src.read(remaining, dtype="float32", always_2d=True)
                    if data.shape[0]:
                        resampled = resample_poly(data, up, down, axis=0).astype(np.float32, copy=False)
                        dst.write(resampled)
                else:
                    while remaining > 0:
                        chunk = src.read(min(copy_block, remaining), dtype="float32", always_2d=True)
                        if chunk.shape[0] == 0:
                            break
                        dst.write(chunk)
                        remaining -= chunk.shape[0]

        os.replace(tmp_path, dst_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    duration_s = (end - start) / sr if sr > 0 else 0.0
    size_bytes = dst_path.stat().st_size
    bitrate_kbps = round((size_bytes * 8) / (duration_s * 1000)) if duration_s > 0 else 0
    return {
        "duration_s": round(duration_s, 3),
        "bitrate_kbps": bitrate_kbps,
        "samplerate": out_sr,
    }


def slice_prebuffer(
    pcm_bytes: bytes,
    samplerate: int,
    channels: int,
    from_idle: bool,
    max_s: float = 1.2,
    threshold_db: float = -42.0,
) -> bytes:
    """Extrae la cola útil del ring-buffer previo para compensar la latencia de SMTC.

    - Si ``from_idle`` es ``True`` (veníamos de pausa): devuelve hasta ``max_s`` segundos completos.
    - Si ``from_idle`` es ``False`` (cambio directo Pista A → Pista B): busca un valle de silencio
      de al menos 30 ms hacia atrás; si existe, devuelve solo lo que va después del valle para
      rescatar el arranque de la Pista B sin duplicar el final de la Pista A. Si no hay valle
      (transición gapless), devuelve ``b""``.
    """
    if not pcm_bytes or samplerate <= 0 or channels <= 0 or max_s <= 0:
        return b""
    frame_bytes = channels * 4  # float32 interleaved
    usable = (len(pcm_bytes) // frame_bytes) * frame_bytes
    if usable <= 0:
        return b""
    arr = np.frombuffer(pcm_bytes[:usable], dtype=np.float32).reshape(-1, channels)
    max_frames = int(samplerate * max_s)
    if arr.shape[0] > max_frames:
        arr = arr[-max_frames:]

    if from_idle:
        return arr.tobytes()

    win = max(1, int(samplerate * 0.01))  # 10 ms
    n_wins = arr.shape[0] // win
    if n_wins < 3:
        return b""
    threshold = 10.0 ** (threshold_db / 20.0)
    tail = arr[-n_wins * win :].reshape(n_wins, win, channels)
    peaks = np.max(np.abs(tail), axis=(1, 2))
    silent = peaks < threshold

    # buscar desde atrás el último tramo de >= 3 ventanas (30 ms) en silencio
    run = 0
    for i in range(n_wins - 1, -1, -1):
        if silent[i]:
            run += 1
            if run >= 3:
                cut_win = i + run  # primer bloque justo después del valle silencioso
                if cut_win >= n_wins:
                    return b""
                cut_frame = cut_win * win
                return tail[cut_win:].reshape(-1, channels).tobytes()
        else:
            run = 0
    return b""


def measure_replaygain(
    src_path: Path,
    start_frame: int = 0,
    end_frame: int | None = None,
    target_dbfs: float = -18.0,
) -> dict | None:
    """Mide pico y ganancia ReplayGain aproximada en streaming (sin recomprimir)."""
    src_path = Path(src_path)
    if not src_path.exists():
        return None
    try:
        peak = 0.0
        sum_sq = 0.0
        counted = 0
        block_size = 65536
        with sf.SoundFile(str(src_path), mode="r") as src:
            total = src.frames
            if total <= 0:
                return None
            start = max(0, min(start_frame, total))
            end = total if end_frame is None else max(start, min(end_frame, total))
            remaining = end - start
            src.seek(start)
            while remaining > 0:
                block = src.read(min(block_size, remaining), dtype="float32", always_2d=True)
                if block.shape[0] == 0:
                    break
                b_peak = float(np.max(np.abs(block)))
                if b_peak > peak:
                    peak = b_peak
                b_mean_sq = float(np.mean(block * block))
                # ignorar bloques casi silenciosos para no inflar la ganancia artificialmente
                if b_mean_sq > 1e-10:
                    sum_sq += b_mean_sq * block.shape[0]
                    counted += block.shape[0]
                remaining -= block.shape[0]
        if counted == 0 or sum_sq <= 0.0:
            return None
        rms = math.sqrt(sum_sq / counted)
        rms_dbfs = 20.0 * math.log10(max(rms, 1e-12))
        gain_db = max(-18.0, min(18.0, target_dbfs - rms_dbfs))
        return {
            "track_gain_db": round(gain_db, 2),
            "track_peak": round(peak, 6),
        }
    except Exception:
        log.exception("error midiendo ReplayGain en %s", src_path)
        return None


def trim_silence(
    flac_path: Path,
    threshold_db: float = -45.0,
    pad_ms: float = 80.0,
    min_remaining_s: float = 0.5,
) -> dict:
    """Recorta silencios al inicio y al final de un FLAC in-place."""
    flac_path = Path(flac_path)
    bounds = find_silence_bounds(
        flac_path,
        threshold_db=threshold_db,
        pad_ms=pad_ms,
        min_remaining_s=min_remaining_s,
    )
    if not bounds.get("trimmed"):
        return bounds

    export_audio(
        flac_path,
        flac_path,
        audio_format="flac",
        start_frame=bounds["start"],
        end_frame=bounds["end"],
    )
    log.info(
        "silencio recortado en %s: -%.2fs inicio, -%.2fs final → %.2fs",
        flac_path.name,
        bounds["trimmed_start_s"],
        bounds["trimmed_end_s"],
        bounds["duration_s"],
    )
    return {
        "trimmed": True,
        "trimmed_start_s": bounds["trimmed_start_s"],
        "trimmed_end_s": bounds["trimmed_end_s"],
        "duration_s": bounds["duration_s"],
    }
