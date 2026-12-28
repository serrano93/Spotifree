# Spotifree

Captura el audio de una aplicación concreta (WASAPI Process Loopback en Windows 10/11,
con reenganche automático si la app se reinicia, sin sonidos del sistema y sin VB-Cable)
o de un endpoint de reproducción completo. Guarda cada pista en **Opus** (`~190 kbps`),
FLAC o MP3 con etiquetas, carátula y letras incrustadas (`mutagen`), ReplayGain,
pre-buffer circular contra la latencia de SMTC, filtro de anuncios, deduplicación
inteligente, pestaña de biblioteca, playlists `.m3u8` y exportación limpia.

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

# Exportar solo música limpia (.opus/.flac/.mp3 + .lrc + Todas.m3u8, sin .json/.jpg/incompletas)
spotifree --export D:\Musica

# Mantenimiento por lotes (re-enriquece, letras, incrusta tags/ReplayGain y convierte/ordena)
spotifree --fix --out .\captures
spotifree --fix --convert opus --library --out .\captures

# Probar primero: muestra eventos SMTC (play, pause, track_change, seek, ad) sin grabar
spotifree --probe --app Spotify

# Opciones avanzadas
spotifree --dedupe smart             # smart (reemplaza si mejora) | skip | off
spotifree --prebuffer 1.2            # segundos de pre-buffer circular (0 para desactivar)
spotifree --no-lyrics                # no descargar letras (LRCLIB)
spotifree --no-playlists             # no generar playlists .m3u8 automáticas
spotifree --no-skip-ads              # no omitir anuncios de Spotify
spotifree --no-tags                  # no incrustar etiquetas/portada/letras en el audio
spotifree --no-replaygain            # no calcular ni escribir ReplayGain
spotifree --no-separate-incomplete   # no mover pistas incompletas a incompletas/
spotifree --no-trim                  # no recortar silencios
spotifree --silence-db -40           # umbral de silencio en dBFS
spotifree --no-artwork               # no descargar carátula local
spotifree --no-split-on-seek         # no cortar la pista en seek (solo anotarlo)
spotifree --no-enrich                # sin enriquecimiento online
spotifree --list-devices             # listar endpoints loopback WASAPI
spotifree --no-isolate-app --device "CABLE Input" --app Spotify
spotifree -v                         # verbose
```

## Qué incluye v0.5

- **Preferencias persistentes + inicio con Windows** (`%APPDATA%\Spotifree\settings.json`): recuerda todos tus ajustes, permite grabar automáticamente al abrir y arrancar minimizado en la bandeja al iniciar sesión.
- **Pre-buffer circular (~1,2 s)**: recupera el primer instante de cada canción cuando Windows SMTC avisa con retraso, buscando el silencio de transición para no duplicar audio de la pista anterior.
- **Letras sincronizadas (`.lrc` + `LYRICS`/`USLT`)**: descarga automática desde [LRCLIB](https://lrclib.net) (pública y sin clave).
- **Carátula en vivo + pestaña «Biblioteca»**: portada real en *Reproduciendo ahora*, buscador instantáneo, filtro (`Todas` / `Completas` / `Incompletas`), reproducir, abrir en el Explorador y borrar sin salir de Spotifree.
- **Playlists `.m3u8` + exportación limpia**: genera playlists diarias y por género en `captures/playlists/` y permite exportar solo música lista para USB/móvil en un clic (`--export` o botón *«Exportar solo música…»*).
- **Base v0.4**: etiquetas y portada embebidas (`mutagen`), ReplayGain (`R128_TRACK_GAIN`), deduplicación inteligente, filtro de anuncios, watchdog de reenganche automático, separación de incompletas, modo `Artista/Álbum/`, bandeja del sistema (`pystray`) y mantenimiento `--fix`.

## Enriquecimiento

Cadena automática sin claves: **iTunes Search (`600x600bb`) → Deezer Search (año, género, duración y portada HD) → MusicBrainz + Cover Art Archive** + letras vía **LRCLIB**.
