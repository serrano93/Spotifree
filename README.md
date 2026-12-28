# Spotifree

Captura el audio de una aplicación concreta (WASAPI Process Loopback en Windows 10/11,
con reenganche automático si la app se reinicia, sin sonidos del sistema y sin VB-Cable)
o de un endpoint de reproducción completo. Guarda cada pista en **Opus** (`~190 kbps`),
FLAC o MP3 con etiquetas y carátula incrustadas (`mutagen`), ReplayGain, sidecar JSON,
filtro de anuncios, deduplicación inteligente y separación de pistas incompletas.

> El paquete interno sigue llamándose `winrec` por compatibilidad; puedes usar tanto `spotifree` / `spotifree-ui` como `winrec` / `winrec-ui`.

## Requisitos

- Windows 10/11 (Process Loopback por app requiere Windows 10 20348+ / Windows 11)
- Python 3.10, 3.11 o 3.12 (recomendado Python 3.12)

## Instalación

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

## Uso

```powershell
# Interfaz gráfica (o doble clic en el acceso directo "Spotifree" del Escritorio)
spotifree-ui
spotifree --tray                  # arranca minimizada en la bandeja del reloj

# Grabar solo Spotify (aislamiento nativo por proceso, sin sonidos de Windows ni VB-Cable)
spotifree --app Spotify --out .\captures

# Modo biblioteca ordenado por Artista/Álbum/Título.opus
spotifree --app Spotify --library --out .\captures

# Elegir formato de salida (default: opus ~190 kbps, ~4,5 MB por canción)
spotifree --app Spotify --format opus --out .\captures
spotifree --app Spotify --format flac --out .\captures   # sin pérdida
spotifree --app Spotify --format mp3  --out .\captures

# Mantenimiento por lotes (re-enriquece, incrusta tags/ReplayGain y opcionalmente convierte/ordena)
spotifree --fix --out .\captures
spotifree --fix --convert opus --library --out .\captures

# Probar primero: muestra eventos SMTC (play, pause, track_change, seek, ad) sin grabar
spotifree --probe --app Spotify

# Opciones avanzadas
winrec --dedupe smart             # smart (reemplaza si mejora) | skip | off
winrec --no-skip-ads              # no omitir anuncios de Spotify
winrec --no-tags                  # no incrustar etiquetas/portada dentro del audio
winrec --no-replaygain            # no calcular ni escribir ReplayGain
winrec --no-separate-incomplete   # no mover pistas incompletas a incompletas/
winrec --no-trim                  # no recortar silencios
winrec --silence-db -40           # umbral de silencio en dBFS
winrec --no-artwork               # no descargar carátula local
winrec --no-split-on-seek         # no cortar la pista en seek (solo anotarlo)
winrec --no-enrich                # sin enriquecimiento online
winrec --list-devices             # listar endpoints loopback WASAPI
winrec --no-isolate-app --device "CABLE Input" --app Spotify
winrec -v                         # verbose
```

## Qué incluye v0.4

1. **Etiquetas y carátula incrustadas** (`mutagen`): título, artista, álbum, año, género y portada embebida en `.opus`, `.flac` y `.mp3`.
2. **Deduplicación inteligente** (`--dedupe smart|skip|off`): evita repetir canciones en modo aleatorio; sustituye una versión antigua solo si la nueva es más completa/larga.
3. **Filtro de anuncios**: detecta anuncios de Spotify en SMTC y corta la grabación hasta la siguiente canción.
4. **Reenganche automático**: si Spotify no está abierto aún o se cierra y vuelve a abrir, el watchdog se vuelve a enganchar al nuevo PID.
5. **Pistas completas vs incompletas**: compara la duración grabada con la esperada (SMTC `timeline.end_time` / catálogo) y separa las incompletas en `incompletas/`.
6. **Modo Biblioteca** (`--library`): guarda en `Artista/Álbum/Título.<ext>`.
7. **ReplayGain**: mide pico y nivel RMS activo en streaming y escribe `R128_TRACK_GAIN` (Opus) + `REPLAYGAIN_TRACK_GAIN`/`PEAK` sin recomprimir.
8. **Bandeja del sistema** (`pystray`): icono junto al reloj con color según estado (gris detenido, salvia en pausa, terracota grabando).
9. **Mantenimiento por lotes** (`--fix` y botón «Repasar biblioteca»): re-enriquece sidecars, incrusta tags/ReplayGain, organiza carpetas y convierte `.flac` antiguos a `.opus`.

## Salida

```
captures/
  2026-12-28T18-32-11_Artista_Titulo.opus   # tags + portada + ReplayGain incrustados
  2026-12-28T18-32-11_Artista_Titulo.json
  2026-12-28T18-32-11_Artista_Titulo.jpg
  incompletas/                              # pistas cortadas o empezadas a mitad
```

*(Con `--library`, las completas se guardan como `captures/Artista/Álbum/Título.opus`.)*

## Enriquecimiento

Cadena automática sin claves: **iTunes Search (`600x600bb`) → Deezer Search (año, género, duración y portada HD) → MusicBrainz + Cover Art Archive**.
