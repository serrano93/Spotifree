import json
import os
import queue
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageFont, ImageTk

from .capture import list_loopback_devices
from .config import Config, default_config
from .library import export_clean_music, find_existing_track, remove_track_files, scan_library
from .maintenance import run_maintenance
from .session import RecorderSession
from .settings import is_startup_enabled, load_settings, save_settings, set_startup_enabled
from .util import setup_logging

# Paleta cálida papel / tierra / terracota / salvia
_BG = "#F5F1EA"
_CARD = "#FFFDF9"
_BORDER = "#DFD6C7"
_INK = "#231F1B"
_MUTED = "#6B6258"
_TERRACOTTA = "#B84A27"
_TERRACOTTA_HOVER = "#9E3D1E"
_SAGE = "#2F6F4E"
_METER_BG = "#EAE2D5"

_FORMAT_LABELS = {
    "Opus (~190 kbps · recomendado)": "opus",
    "FLAC (sin pérdida)": "flac",
    "MP3 (~190 kbps)": "mp3",
}
_FORMAT_BY_CODE = {code: label for label, code in _FORMAT_LABELS.items()}

_DEDUPE_LABELS = {
    "Inteligente (reemplaza si mejora)": "smart",
    "Omitir duplicados": "skip",
    "Desactivado": "off",
}
_DEDUPE_BY_CODE = {code: label for label, code in _DEDUPE_LABELS.items()}


def _fmt_duration(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    m, sec = divmod(s, 60)
    return f"{m:02d}:{sec:02d}"


def _fmt_size(size_bytes: int) -> str:
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB".replace(".", ",")
    if size_bytes >= 1024:
        return f"{size_bytes / 1024:.0f} KB"
    return f"{size_bytes} B"


def _load_icon_font(size: int):
    for candidate in ("segoeuib.ttf", "arialbd.ttf", "calibrib.ttf"):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def make_tray_icon(state: str = "stopped") -> Image.Image:
    """Genera un icono 64x64 estilo Spotify (círculo verde + 'f' negra) con punto de estado."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    bg = "#1DB954" if state != "stopped" else "#6E6A65"
    draw.ellipse((2, 2, 62, 62), fill=bg)

    font = _load_icon_font(48)
    bbox = draw.textbbox((0, 0), "f", font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = (64 - tw) / 2 - bbox[0]
    ty = (64 - th) / 2 - bbox[1] + 1
    draw.text((tx, ty), "f", font=font, fill="#121212")

    if state == "recording":
        draw.ellipse((42, 42, 62, 62), fill="#D9381E", outline="#FFFFFF", width=2)
    elif state == "waiting":
        draw.ellipse((44, 44, 60, 60), fill="#FFFDF9", outline="#121212", width=2)
    return img


def _make_cover_placeholder(size: int = 72) -> Image.Image:
    img = Image.new("RGB", (size, size), (236, 229, 216))
    draw = ImageDraw.Draw(img)
    cx, cy = size // 2, size // 2
    draw.ellipse((14, 14, size - 14, size - 14), outline=(180, 168, 152), width=3)
    draw.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), fill=(180, 168, 152))
    return img


class WinrecApp:
    def __init__(
        self,
        root: tk.Tk,
        cfg: Config | None = None,
        enable_tray: bool = True,
        persist_settings: bool = True,
    ):
        self.root = root
        self._persist_settings = persist_settings
        if cfg is not None:
            self.cfg = cfg
        elif persist_settings:
            self.cfg = load_settings(default_config())
        else:
            self.cfg = default_config()

        self._ui_q: queue.Queue = queue.Queue()
        self._session: RecorderSession | None = None
        self._active_seg_id: str | None = None
        self._active_started_mono: float | None = None
        self._device_map: dict[str, str | None] = {}
        self._row_paths: dict[str, Path] = {}
        self._lib_items: dict[str, dict] = {}
        self._all_lib_items: list[dict] = []
        self._input_widgets: list[tk.Widget] = []
        self._level = 0.0
        self._tray_icon = None
        self._tray_state = "stopped"
        self._maint_running = False
        self._export_running = False
        self._cover_photo: ImageTk.PhotoImage | None = None
        self._placeholder_photo: ImageTk.PhotoImage | None = None

        self.root.title("Spotifree")
        self.root.geometry("860x760")
        self.root.minsize(720, 620)
        self.root.configure(bg=_BG)
        ico_path = Path(__file__).resolve().parent.parent / "assets" / "spotifree.ico"
        if ico_path.exists():
            try:
                self.root.iconbitmap(str(ico_path))
            except Exception:
                pass

        self._setup_styles()
        self._build_ui()
        self._refresh_devices()
        self._sync_device_state()
        self._refresh_library()

        if enable_tray:
            self._start_tray()
        if self.cfg.start_in_tray and self._tray_icon is not None:
            self.root.withdraw()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._after_id = self.root.after(100, self._poll_queue)
        if self.cfg.auto_start_recording and persist_settings:
            self.root.after(400, self._start_session)

    def _setup_styles(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=_BG)
        style.configure("Card.TFrame", background=_CARD)
        style.configure("TLabel", background=_BG, foreground=_INK, font=("Segoe UI", 9))
        style.configure("TCheckbutton", background=_CARD, foreground=_INK, font=("Segoe UI", 9))
        style.map("TCheckbutton", background=[("active", _CARD)])
        style.configure("TNotebook", background=_BG, borderwidth=0)
        style.configure("TNotebook.Tab", background="#ECE5D8", foreground=_INK, padding=(12, 5), font=("Segoe UI", 9, "bold"))
        style.map("TNotebook.Tab", background=[("selected", _CARD)], foreground=[("selected", _INK)])
        style.configure(
            "Treeview",
            background=_CARD,
            fieldbackground=_CARD,
            foreground=_INK,
            rowheight=26,
            borderwidth=0,
            font=("Segoe UI", 9),
        )
        style.configure(
            "Treeview.Heading",
            background="#ECE5D8",
            foreground=_INK,
            font=("Segoe UI", 9, "bold"),
            relief="flat",
        )
        style.map("Treeview", background=[("selected", "#E9D9C8")], foreground=[("selected", _INK)])

    def _build_ui(self):
        outer = tk.Frame(self.root, bg=_BG, padx=16, pady=14)
        outer.pack(fill="both", expand=True)

        # Cabecera
        header = tk.Frame(outer, bg=_BG)
        header.pack(fill="x", pady=(0, 12))

        status_box = tk.Frame(header, bg=_BG)
        status_box.pack(side="left", fill="x", expand=True)
        self.status_dot = tk.Label(status_box, text="●", bg=_BG, fg=_MUTED, font=("Segoe UI", 12))
        self.status_dot.pack(side="left", padx=(0, 6))
        self.status_var = tk.StringVar(value="DETENIDO")
        tk.Label(
            status_box,
            textvariable=self.status_var,
            bg=_BG,
            fg=_INK,
            font=("Segoe UI", 11, "bold"),
        ).pack(side="left")
        self.timer_var = tk.StringVar(value="")
        tk.Label(
            status_box,
            textvariable=self.timer_var,
            bg=_BG,
            fg=_MUTED,
            font=("Consolas", 10),
        ).pack(side="left", padx=(10, 0))

        self.tray_btn = tk.Button(
            header,
            text="A bandeja",
            command=self._hide_to_tray,
            bg="#ECE5D8",
            fg=_INK,
            activebackground="#E0D6C5",
            relief="flat",
            padx=10,
            pady=6,
            font=("Segoe UI", 9),
            cursor="hand2",
        )
        self.tray_btn.pack(side="right", padx=(6, 0))

        self.fix_btn = tk.Button(
            header,
            text="Repasar biblioteca",
            command=self._run_maintenance_ui,
            bg="#ECE5D8",
            fg=_INK,
            activebackground="#E0D6C5",
            relief="flat",
            padx=10,
            pady=6,
            font=("Segoe UI", 9),
            cursor="hand2",
        )
        self.fix_btn.pack(side="right", padx=(6, 0))

        self.open_btn = tk.Button(
            header,
            text="Abrir carpeta",
            command=self._open_out_dir,
            bg="#ECE5D8",
            fg=_INK,
            activebackground="#E0D6C5",
            relief="flat",
            padx=10,
            pady=6,
            font=("Segoe UI", 9),
            cursor="hand2",
        )
        self.open_btn.pack(side="right", padx=(6, 0))

        self.toggle_btn = tk.Button(
            header,
            text="Iniciar grabación",
            command=self._toggle_session,
            bg=_TERRACOTTA,
            fg="#FFFFFF",
            activebackground=_TERRACOTTA_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=14,
            pady=6,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )
        self.toggle_btn.pack(side="right")

        # Tarjeta: carátula + pista actual + vúmetro
        now_card = tk.Frame(outer, bg=_CARD, highlightbackground=_BORDER, highlightthickness=1, padx=14, pady=12)
        now_card.pack(fill="x", pady=(0, 12))

        self._placeholder_photo = ImageTk.PhotoImage(_make_cover_placeholder(72))
        self.cover_label = tk.Label(
            now_card,
            image=self._placeholder_photo,
            bg=_CARD,
            bd=0,
            highlightbackground=_BORDER,
            highlightthickness=1,
        )
        self.cover_label.pack(side="left", padx=(0, 14))

        now_right = tk.Frame(now_card, bg=_CARD)
        now_right.pack(side="left", fill="both", expand=True)

        top_row = tk.Frame(now_right, bg=_CARD)
        top_row.pack(fill="x")
        tk.Label(
            top_row,
            text="REPRODUCIENDO AHORA",
            bg=_CARD,
            fg=_MUTED,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left")
        self.source_badge_var = tk.StringVar(value="")
        tk.Label(
            top_row,
            textvariable=self.source_badge_var,
            bg=_CARD,
            fg=_SAGE,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="right")

        self.track_title_var = tk.StringVar(value="Sin pista activa")
        tk.Label(
            now_right,
            textvariable=self.track_title_var,
            bg=_CARD,
            fg=_INK,
            font=("Segoe UI", 13, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(2, 0))
        self.track_sub_var = tk.StringVar(
            value="Elige una app (ej. Spotify) para grabar solo su audio sin sonidos de Windows."
        )
        tk.Label(
            now_right,
            textvariable=self.track_sub_var,
            bg=_CARD,
            fg=_MUTED,
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(fill="x", pady=(2, 8))

        meter_row = tk.Frame(now_right, bg=_CARD)
        meter_row.pack(fill="x")
        tk.Label(meter_row, text="Nivel:", bg=_CARD, fg=_MUTED, font=("Segoe UI", 8)).pack(side="left", padx=(0, 8))
        self.meter_canvas = tk.Canvas(meter_row, height=10, bg=_METER_BG, highlightthickness=0)
        self.meter_canvas.pack(side="left", fill="x", expand=True)
        self.meter_bar = self.meter_canvas.create_rectangle(0, 0, 0, 10, fill=_SAGE, width=0)

        # Panel de ajustes
        cfg_card = tk.Frame(outer, bg=_CARD, highlightbackground=_BORDER, highlightthickness=1, padx=14, pady=10)
        cfg_card.pack(fill="x", pady=(0, 12))

        cfg_grid = tk.Frame(cfg_card, bg=_CARD)
        cfg_grid.pack(fill="x")
        cfg_grid.columnconfigure(1, weight=1)

        # Fila 0: App + aislar
        tk.Label(cfg_grid, text="App:", bg=_CARD, fg=_MUTED, font=("Segoe UI", 9)).grid(
            row=0, column=0, sticky="w", pady=3, padx=(0, 8)
        )
        self.app_var = tk.StringVar(value=self.cfg.app_filter or "Spotify")
        self.app_combo = ttk.Combobox(
            cfg_grid,
            textvariable=self.app_var,
            values=["", "Spotify", "chrome", "msedge"],
        )
        self.app_combo.grid(row=0, column=1, sticky="ew", pady=3)
        self.app_combo.bind("<<ComboboxSelected>>", lambda _e: self._sync_device_state())
        self.app_var.trace_add("write", lambda *_: self._sync_device_state())

        self.isolate_var = tk.BooleanVar(value=self.cfg.isolate_app)
        self.isolate_cb = ttk.Checkbutton(
            cfg_grid,
            text="Aislar solo esta app (sin sonidos de Windows)",
            variable=self.isolate_var,
            command=self._sync_device_state,
        )
        self.isolate_cb.grid(row=0, column=2, sticky="w", padx=(10, 0), pady=3)

        # Fila 1: Dispositivo
        tk.Label(cfg_grid, text="Dispositivo:", bg=_CARD, fg=_MUTED, font=("Segoe UI", 9)).grid(
            row=1, column=0, sticky="w", pady=3, padx=(0, 8)
        )
        self.device_var = tk.StringVar()
        self.device_combo = ttk.Combobox(cfg_grid, textvariable=self.device_var, state="readonly")
        self.device_combo.grid(row=1, column=1, sticky="ew", pady=3)
        self.refresh_btn = tk.Button(
            cfg_grid,
            text="↻",
            command=self._refresh_devices,
            bg="#ECE5D8",
            fg=_INK,
            relief="flat",
            padx=8,
            cursor="hand2",
        )
        self.refresh_btn.grid(row=1, column=2, sticky="w", padx=(10, 0), pady=3)

        # Fila 2: Formato + Duplicados
        tk.Label(cfg_grid, text="Formato:", bg=_CARD, fg=_MUTED, font=("Segoe UI", 9)).grid(
            row=2, column=0, sticky="w", pady=3, padx=(0, 8)
        )
        default_fmt_label = _FORMAT_BY_CODE.get(self.cfg.audio_format.lower(), _FORMAT_BY_CODE["opus"])
        self.format_var = tk.StringVar(value=default_fmt_label)
        self.format_combo = ttk.Combobox(
            cfg_grid,
            textvariable=self.format_var,
            values=list(_FORMAT_LABELS.keys()),
            state="readonly",
        )
        self.format_combo.grid(row=2, column=1, sticky="ew", pady=3)

        dedupe_box = tk.Frame(cfg_grid, bg=_CARD)
        dedupe_box.grid(row=2, column=2, sticky="w", padx=(10, 0), pady=3)
        tk.Label(dedupe_box, text="Duplicados:", bg=_CARD, fg=_MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
        default_dedupe_label = _DEDUPE_BY_CODE.get(self.cfg.dedupe.lower(), _DEDUPE_BY_CODE["smart"])
        self.dedupe_var = tk.StringVar(value=default_dedupe_label)
        self.dedupe_combo = ttk.Combobox(
            dedupe_box,
            textvariable=self.dedupe_var,
            values=list(_DEDUPE_LABELS.keys()),
            state="readonly",
            width=26,
        )
        self.dedupe_combo.pack(side="left")

        # Fila 3: Carpeta de salida
        tk.Label(cfg_grid, text="Carpeta:", bg=_CARD, fg=_MUTED, font=("Segoe UI", 9)).grid(
            row=3, column=0, sticky="w", pady=3, padx=(0, 8)
        )
        self.out_var = tk.StringVar(value=str(self.cfg.out_dir))
        self.out_entry = ttk.Entry(cfg_grid, textvariable=self.out_var)
        self.out_entry.grid(row=3, column=1, sticky="ew", pady=3)
        self.browse_btn = tk.Button(
            cfg_grid,
            text="Elegir…",
            command=self._choose_dir,
            bg="#ECE5D8",
            fg=_INK,
            relief="flat",
            padx=8,
            cursor="hand2",
        )
        self.browse_btn.grid(row=3, column=2, sticky="w", padx=(10, 0), pady=3)

        # Opciones en tres filas compactas
        opts_row1 = tk.Frame(cfg_card, bg=_CARD)
        opts_row1.pack(fill="x", pady=(8, 0))
        opts_row2 = tk.Frame(cfg_card, bg=_CARD)
        opts_row2.pack(fill="x", pady=(4, 0))
        opts_row3 = tk.Frame(cfg_card, bg=_CARD)
        opts_row3.pack(fill="x", pady=(4, 0))

        self.enrich_var = tk.BooleanVar(value=self.cfg.enrich)
        self.art_var = tk.BooleanVar(value=self.cfg.download_artwork)
        self.lyrics_var = tk.BooleanVar(value=self.cfg.download_lyrics)
        self.tags_var = tk.BooleanVar(value=self.cfg.embed_tags)
        self.rg_var = tk.BooleanVar(value=self.cfg.replaygain)

        self.trim_var = tk.BooleanVar(value=self.cfg.trim_silence)
        self.seek_split_var = tk.BooleanVar(value=self.cfg.split_on_seek)
        self.skip_ads_var = tk.BooleanVar(value=self.cfg.skip_ads)
        self.sep_inc_var = tk.BooleanVar(value=self.cfg.separate_incomplete)
        self.organize_var = tk.BooleanVar(value=self.cfg.organize_library)

        self.playlists_var = tk.BooleanVar(value=self.cfg.generate_playlists)
        self.auto_rec_var = tk.BooleanVar(value=self.cfg.auto_start_recording)
        startup_now = is_startup_enabled() if self._persist_settings else self.cfg.start_with_windows
        self.startup_var = tk.BooleanVar(value=startup_now)

        row1_cbs = [
            ttk.Checkbutton(opts_row1, text="Enriquecer metadatos", variable=self.enrich_var),
            ttk.Checkbutton(opts_row1, text="Carátula local", variable=self.art_var),
            ttk.Checkbutton(opts_row1, text="Letras (.lrc)", variable=self.lyrics_var),
            ttk.Checkbutton(opts_row1, text="Incrustar tags/portada", variable=self.tags_var),
            ttk.Checkbutton(opts_row1, text="ReplayGain", variable=self.rg_var),
        ]
        row2_cbs = [
            ttk.Checkbutton(opts_row2, text="Recortar silencios", variable=self.trim_var),
            ttk.Checkbutton(opts_row2, text="Cortar en seek", variable=self.seek_split_var),
            ttk.Checkbutton(opts_row2, text="Saltar anuncios", variable=self.skip_ads_var),
            ttk.Checkbutton(opts_row2, text="Separar incompletas", variable=self.sep_inc_var),
            ttk.Checkbutton(opts_row2, text="Artista/Álbum", variable=self.organize_var),
        ]
        row3_cbs = [
            ttk.Checkbutton(opts_row3, text="Playlists .m3u8", variable=self.playlists_var),
            ttk.Checkbutton(opts_row3, text="Grabar al abrir", variable=self.auto_rec_var),
            ttk.Checkbutton(
                opts_row3,
                text="Arrancar con Windows (bandeja)",
                variable=self.startup_var,
                command=self._on_toggle_startup,
            ),
        ]
        for cb in row1_cbs + row2_cbs + row3_cbs:
            cb.pack(side="left", padx=(0, 12))

        self._input_widgets = [
            self.app_combo,
            self.isolate_cb,
            self.device_combo,
            self.refresh_btn,
            self.format_combo,
            self.dedupe_combo,
            self.out_entry,
            self.browse_btn,
            *row1_cbs,
            *row2_cbs,
            row3_cbs[0],  # playlists_var bloqueado mientras graba; auto_rec y startup editables siempre
        ]

        # Pestañas: Sesión actual / Biblioteca
        self.notebook = ttk.Notebook(outer)
        self.notebook.pack(fill="both", expand=True)

        # Pestaña 1: Sesión actual
        session_tab = tk.Frame(self.notebook, bg=_CARD, highlightbackground=_BORDER, highlightthickness=1, padx=10, pady=10)
        self.notebook.add(session_tab, text="Sesión actual")

        cols = ("track", "duration", "reason", "meta")
        self.tree = ttk.Treeview(session_tab, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("track", text="Pista")
        self.tree.heading("duration", text="Duración")
        self.tree.heading("reason", text="Estado")
        self.tree.heading("meta", text="Metadatos")
        self.tree.column("track", width=360, anchor="w")
        self.tree.column("duration", width=80, anchor="center")
        self.tree.column("reason", width=130, anchor="center")
        self.tree.column("meta", width=210, anchor="w")

        vsb = ttk.Scrollbar(session_tab, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self._open_selected)

        # Pestaña 2: Biblioteca
        lib_tab = tk.Frame(self.notebook, bg=_CARD, highlightbackground=_BORDER, highlightthickness=1, padx=10, pady=10)
        self.notebook.add(lib_tab, text="Biblioteca")

        lib_bar = tk.Frame(lib_tab, bg=_CARD)
        lib_bar.pack(fill="x", pady=(0, 8))

        tk.Label(lib_bar, text="Buscar:", bg=_CARD, fg=_MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))
        self.lib_search_var = tk.StringVar()
        self.lib_search_var.trace_add("write", lambda *_: self._apply_library_filter())
        ttk.Entry(lib_bar, textvariable=self.lib_search_var, width=24).pack(side="left", padx=(0, 8))

        self.lib_filter_var = tk.StringVar(value="Todas")
        self.lib_filter_combo = ttk.Combobox(
            lib_bar,
            textvariable=self.lib_filter_var,
            values=["Todas", "Completas", "Incompletas"],
            state="readonly",
            width=12,
        )
        self.lib_filter_combo.pack(side="left", padx=(0, 10))
        self.lib_filter_combo.bind("<<ComboboxSelected>>", lambda _e: self._apply_library_filter())

        self.lib_count_var = tk.StringVar(value="0 pistas")
        tk.Label(lib_bar, textvariable=self.lib_count_var, bg=_CARD, fg=_MUTED, font=("Segoe UI", 8)).pack(side="left")

        for label, cmd in (
            ("Exportar solo música…", self._export_music_ui),
            ("↻", self._refresh_library),
            ("Borrar", self._delete_library_selected),
            ("Carpeta", self._reveal_library_selected),
            ("Reproducir", self._play_library_selected),
        ):
            tk.Button(
                lib_bar,
                text=label,
                command=cmd,
                bg="#ECE5D8",
                fg=_INK,
                activebackground="#E0D6C5",
                relief="flat",
                padx=8,
                pady=4,
                font=("Segoe UI", 8),
                cursor="hand2",
            ).pack(side="right", padx=(4, 0))

        lib_cols = ("track", "album", "duration", "size", "status")
        self.lib_tree = ttk.Treeview(lib_tab, columns=lib_cols, show="headings", selectmode="browse")
        self.lib_tree.heading("track", text="Pista")
        self.lib_tree.heading("album", text="Álbum")
        self.lib_tree.heading("duration", text="Duración")
        self.lib_tree.heading("size", text="Tamaño")
        self.lib_tree.heading("status", text="Estado")
        self.lib_tree.column("track", width=270, anchor="w")
        self.lib_tree.column("album", width=190, anchor="w")
        self.lib_tree.column("duration", width=75, anchor="center")
        self.lib_tree.column("size", width=75, anchor="center")
        self.lib_tree.column("status", width=160, anchor="w")

        lib_vsb = ttk.Scrollbar(lib_tab, orient="vertical", command=self.lib_tree.yview)
        self.lib_tree.configure(yscrollcommand=lib_vsb.set)
        self.lib_tree.pack(side="left", fill="both", expand=True)
        lib_vsb.pack(side="right", fill="y")
        self.lib_tree.bind("<Double-1>", lambda _e: self._play_library_selected())

    # --- Portada en vivo ---------------------------------------------------
    def _set_cover_image(self, img_path: Path | None):
        if img_path is None or not img_path.exists():
            if self._placeholder_photo is not None:
                self.cover_label.configure(image=self._placeholder_photo)
                self._cover_photo = None
            return
        try:
            with Image.open(str(img_path)) as im:
                im = im.convert("RGB").resize((72, 72), Image.Resampling.LANCZOS)
                self._cover_photo = ImageTk.PhotoImage(im)
                self.cover_label.configure(image=self._cover_photo)
        except Exception:
            if self._placeholder_photo is not None:
                self.cover_label.configure(image=self._placeholder_photo)

    # --- Preferencias e inicio con Windows ---------------------------------
    def _sync_cfg_from_ui(self):
        app_filter = self.app_var.get().strip() or None
        isolate = bool(self.isolate_var.get() and app_filter)
        self.cfg.out_dir = Path(self.out_var.get().strip() or "./captures")
        self.cfg.audio_format = _FORMAT_LABELS.get(self.format_var.get(), "opus")
        self.cfg.dedupe = _DEDUPE_LABELS.get(self.dedupe_var.get(), "smart")
        self.cfg.app_filter = app_filter
        self.cfg.isolate_app = isolate
        self.cfg.device = None if isolate else self._device_map.get(self.device_var.get())
        self.cfg.enrich = self.enrich_var.get()
        self.cfg.download_artwork = self.art_var.get()
        self.cfg.download_lyrics = self.lyrics_var.get()
        self.cfg.embed_tags = self.tags_var.get()
        self.cfg.replaygain = self.rg_var.get()
        self.cfg.trim_silence = self.trim_var.get()
        self.cfg.split_on_seek = self.seek_split_var.get()
        self.cfg.skip_ads = self.skip_ads_var.get()
        self.cfg.separate_incomplete = self.sep_inc_var.get()
        self.cfg.organize_library = self.organize_var.get()
        self.cfg.generate_playlists = self.playlists_var.get()
        self.cfg.auto_start_recording = self.auto_rec_var.get()
        self.cfg.start_with_windows = self.startup_var.get()

    def _save_ui_settings(self):
        self._sync_cfg_from_ui()
        if not self._persist_settings:
            return
        try:
            save_settings(self.cfg)
        except Exception:
            pass

    def _on_toggle_startup(self):
        enabled = self.startup_var.get()
        self.cfg.start_with_windows = enabled
        if self._persist_settings:
            if not set_startup_enabled(enabled):
                messagebox.showwarning(
                    "Inicio con Windows",
                    "No se pudo actualizar la clave de inicio automático de Windows.",
                )
            self._save_ui_settings()

    # --- Bandeja del sistema -----------------------------------------------
    def _start_tray(self):
        try:
            import pystray

            menu = pystray.Menu(
                pystray.MenuItem("Mostrar Spotifree", lambda: self._ui_q.put(("tray_show", None)), default=True),
                pystray.MenuItem(
                    "Iniciar / Detener grabación",
                    lambda: self._ui_q.put(("tray_toggle", None)),
                ),
                pystray.MenuItem("Abrir carpeta", lambda: self._ui_q.put(("tray_open_dir", None))),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Salir", lambda: self._ui_q.put(("tray_quit", None))),
            )
            self._tray_icon = pystray.Icon(
                "spotifree",
                make_tray_icon("stopped"),
                "Spotifree — Detenido",
                menu=menu,
            )
            threading.Thread(target=self._tray_icon.run, name="tray", daemon=True).start()
        except Exception:
            self._tray_icon = None

    def _set_tray_state(self, state: str, tooltip: str):
        if self._tray_icon is None or self._tray_state == state:
            if self._tray_icon is not None:
                self._tray_icon.title = tooltip
            return
        self._tray_state = state
        try:
            self._tray_icon.icon = make_tray_icon(state)
            self._tray_icon.title = tooltip
        except Exception:
            pass

    def _hide_to_tray(self):
        if self._tray_icon is None:
            self.root.iconify()
            return
        self.root.withdraw()

    def _show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    # --- Dispositivos y carpeta --------------------------------------------
    def _sync_device_state(self):
        if self._session is not None:
            return
        isolating = bool(self.isolate_var.get() and self.app_var.get().strip())
        if isolating:
            self.device_combo.configure(state="disabled")
            self.refresh_btn.configure(state="disabled")
        else:
            self.device_combo.configure(state="readonly")
            self.refresh_btn.configure(state="normal")

    def _refresh_devices(self):
        self._device_map.clear()
        labels = ["Por defecto del sistema"]
        self._device_map[labels[0]] = None
        selected = labels[0]
        try:
            devices = list_loopback_devices()
        except Exception:
            devices = []
        for d in devices:
            tag = " [default]" if d["is_default"] else ""
            label = f"[{d['index']}] {d['name']}{tag}"
            labels.append(label)
            self._device_map[label] = str(d["index"])
            if self.cfg.device and (
                str(d["index"]) == str(self.cfg.device)
                or self.cfg.device.lower() in d["name"].lower()
            ):
                selected = label
        self.device_combo["values"] = labels
        self.device_var.set(selected)

    def _choose_dir(self):
        path = filedialog.askdirectory(initialdir=self.out_var.get() or ".")
        if path:
            self.out_var.set(path)
            self._save_ui_settings()
            self._refresh_library()

    def _open_out_dir(self):
        target = Path(self.out_var.get() or "./captures").resolve()
        target.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(target))
        except Exception as exc:
            messagebox.showerror("Error", f"No se pudo abrir la carpeta:\n{exc}")

    def _open_selected(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        seg_id = sel[0]
        path = self._row_paths.get(seg_id)
        if path and path.exists():
            try:
                os.startfile(str(path))
                return
            except Exception:
                pass
        self._open_out_dir()

    # --- Pestaña Biblioteca + exportación ----------------------------------
    def _refresh_library(self):
        out_dir = Path(self.out_var.get().strip() or "./captures")
        self._all_lib_items = scan_library(out_dir)
        self._apply_library_filter()

    def _apply_library_filter(self):
        query = self.lib_search_var.get().strip().lower()
        mode = self.lib_filter_var.get()
        self._lib_items.clear()
        for iid in self.lib_tree.get_children():
            self.lib_tree.delete(iid)

        total_bytes = 0
        shown = 0
        for item in self._all_lib_items:
            is_inc = bool(item["in_incomplete_dir"] or item["complete"] is False)
            if mode == "Completas" and is_inc:
                continue
            if mode == "Incompletas" and not is_inc:
                continue
            if query:
                hay = f"{item['artist']} {item['title']} {item['album']} {item['genre']}".lower()
                if query not in hay:
                    continue
            iid = str(item["json_path"])
            self._lib_items[iid] = item
            label = f"{item['artist']} — {item['title']}"
            flags = []
            if is_inc:
                flags.append("incompleta")
            elif item["complete"] is True:
                flags.append("✓ completa")
            if item["has_artwork"]:
                flags.append("img")
            if item["has_lyrics"]:
                flags.append("lrc")
            self.lib_tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    label,
                    item["album"] or "—",
                    _fmt_duration(item["duration_s"]),
                    _fmt_size(item["size_bytes"]),
                    " · ".join(flags) or item["format"],
                ),
            )
            total_bytes += item["size_bytes"]
            shown += 1
        self.lib_count_var.set(f"{shown} pista{'s' if shown != 1 else ''} · {_fmt_size(total_bytes)}")

    def _selected_lib_item(self) -> dict | None:
        sel = self.lib_tree.selection()
        if not sel:
            return None
        return self._lib_items.get(sel[0])

    def _play_library_selected(self):
        item = self._selected_lib_item()
        if not item:
            return
        audio = item.get("audio_path")
        if audio and Path(audio).exists():
            try:
                os.startfile(str(audio))
            except Exception as exc:
                messagebox.showerror("Error", f"No se pudo abrir el archivo:\n{exc}")

    def _reveal_library_selected(self):
        item = self._selected_lib_item()
        if not item:
            self._open_out_dir()
            return
        audio = item.get("audio_path")
        if audio and Path(audio).exists():
            try:
                subprocess.Popen(["explorer", "/select,", str(Path(audio).resolve())])
                return
            except Exception:
                pass
        self._open_out_dir()

    def _delete_library_selected(self):
        item = self._selected_lib_item()
        if not item:
            return
        if not messagebox.askyesno(
            "Borrar pista",
            f"¿Seguro que quieres borrar «{item['artist']} — {item['title']}»\n"
            "(audio, JSON, portada y .lrc)?",
        ):
            return
        remove_track_files(item)
        self._refresh_library()

    def _export_music_ui(self):
        if self._export_running:
            return
        out_dir = Path(self.out_var.get().strip() or "./captures")
        if not out_dir.exists():
            messagebox.showinfo("Exportar", "La carpeta de salida aún no existe.")
            return
        dest = filedialog.askdirectory(title="Elige la carpeta destino para la música limpia")
        if not dest:
            return
        self._export_running = True

        def _worker():
            stats = export_clean_music(
                out_dir,
                Path(dest),
                include_incomplete=False,
                include_lrc=True,
                organize=True,
            )
            self._ui_q.put(("export_done", (dest, stats)))

        threading.Thread(target=_worker, name="export", daemon=True).start()

    # --- Mantenimiento -----------------------------------------------------
    def _run_maintenance_ui(self):
        if self._maint_running:
            return
        out_dir = Path(self.out_var.get().strip() or "./captures")
        if not out_dir.exists():
            messagebox.showinfo("Biblioteca", "La carpeta de salida aún no existe.")
            return

        convert_to = None
        flac_count = sum(
            1
            for p in out_dir.rglob("*.flac")
            if ".winrec" not in {part.lower() for part in p.relative_to(out_dir).parts[:-1]}
        )
        if flac_count > 0:
            if messagebox.askyesno(
                "Convertir FLAC antiguos",
                f"Se encontraron {flac_count} archivo(s) .flac en la carpeta.\n"
                "¿Quieres convertirlos también a Opus (~190 kbps)?",
            ):
                convert_to = "opus"

        self._maint_running = True
        self.fix_btn.configure(state="disabled", text="Repasando…")
        organize = self.organize_var.get()
        sep_inc = self.sep_inc_var.get()
        enrich = self.enrich_var.get()
        art = self.art_var.get()
        lyr = self.lyrics_var.get()
        tags = self.tags_var.get()
        rg = self.rg_var.get()

        def _worker():
            stats = run_maintenance(
                out_dir,
                convert_to=convert_to,
                re_enrich=enrich,
                embed_tags_flag=tags,
                replaygain_flag=rg,
                organize=organize,
                separate_incomplete=sep_inc,
                download_artwork=art,
                download_lyrics=lyr,
            )
            self._ui_q.put(("maint_done", stats))

        threading.Thread(target=_worker, name="maint", daemon=True).start()

    # --- Sesión de grabación -----------------------------------------------
    def _set_inputs_enabled(self, enabled: bool):
        for w in self._input_widgets:
            if w in (self.device_combo, self.format_combo, self.dedupe_combo):
                w.configure(state="readonly" if enabled else "disabled")
            else:
                w.configure(state="normal" if enabled else "disabled")
        if enabled:
            self._sync_device_state()

    def _toggle_session(self):
        if self._session is not None and self._session.is_running:
            self._stop_session()
        else:
            self._start_session()

    def _start_session(self):
        if self._session is not None and self._session.is_running:
            return
        self._save_ui_settings()

        session = RecorderSession(
            self.cfg,
            on_event=lambda ev: self._ui_q.put(("event", ev)),
            on_segment_open=lambda seg: self._ui_q.put(("open", seg)),
            on_segment_close=lambda seg: self._ui_q.put(("close", seg)),
            on_segment_saved=lambda seg: self._ui_q.put(("saved", seg)),
            on_segment_discarded=lambda seg, reason="too_short": self._ui_q.put(("discarded", (seg, reason))),
            on_enriched=lambda seg_id, enriched: self._ui_q.put(("enriched", (seg_id, enriched))),
            on_level=lambda peak: self._ui_q.put(("level", peak)),
            on_capture_status=lambda msg: self._ui_q.put(("cap_status", msg)),
        )
        try:
            session.start()
        except Exception as exc:
            messagebox.showerror("No se pudo iniciar la captura", str(exc))
            return

        self._session = session
        self._set_inputs_enabled(False)
        self.toggle_btn.configure(text="Detener grabación", bg="#3D3731", activebackground="#2B2622")
        self.status_dot.configure(fg=_SAGE)
        self.status_var.set("EN PAUSA (esperando play)")
        self._set_tray_state("waiting", "Spotifree — En pausa")
        if session.is_isolated:
            self.source_badge_var.set(f"Aislado: {session.device_name}")
        else:
            self.source_badge_var.set(f"Dispositivo: {session.device_name}")

    def _stop_session(self):
        session = self._session
        self._session = None
        self.toggle_btn.configure(state="disabled", text="Deteniendo…")

        def _worker():
            if session is not None:
                session.stop()
            self._ui_q.put(("stopped", None))

        threading.Thread(target=_worker, name="ui-stop", daemon=True).start()

    def _draw_meter(self):
        w = max(1, self.meter_canvas.winfo_width())
        fill_w = int(w * min(1.0, max(0.0, self._level)))
        color = _TERRACOTTA if self._level > 0.82 else _SAGE
        self.meter_canvas.coords(self.meter_bar, 0, 0, fill_w, 10)
        self.meter_canvas.itemconfigure(self.meter_bar, fill=color)

    def _poll_queue(self):
        got_level = False
        while True:
            try:
                kind, payload = self._ui_q.get_nowait()
            except queue.Empty:
                break
            if kind == "event":
                self._handle_smtc_event(payload)
            elif kind == "open":
                self._handle_open(payload)
            elif kind == "close":
                self._handle_close(payload)
            elif kind == "saved":
                self._handle_saved(payload)
            elif kind == "discarded":
                seg, reason = payload
                self._handle_discarded(seg, reason)
            elif kind == "enriched":
                seg_id, enriched = payload
                self._handle_enriched(seg_id, enriched)
            elif kind == "cap_status":
                prefix = "Aislado: " if (self._session and self._session.is_isolated) else ""
                self.source_badge_var.set(f"{prefix}{payload}")
            elif kind == "level":
                self._level = max(payload, self._level * 0.65)
                got_level = True
            elif kind == "maint_done":
                self._maint_running = False
                self.fix_btn.configure(state="normal", text="Repasar biblioteca")
                self._refresh_library()
                messagebox.showinfo(
                    "Repaso completado",
                    f"Revisadas: {payload['scanned']}\n"
                    f"Enriquecidas: {payload['enriched']}\n"
                    f"Convertidas: {payload['converted']}\n"
                    f"Etiquetadas: {payload['tagged']}\n"
                    f"Movidas: {payload['moved']}\n"
                    f"Errores: {payload['errors']}",
                )
            elif kind == "export_done":
                dest, stats = payload
                self._export_running = False
                messagebox.showinfo(
                    "Exportación completada",
                    f"Carpeta: {dest}\n\n"
                    f"Copiadas: {stats['copied']}\n"
                    f"Omitidas (ya estaban): {stats['skipped']}\n"
                    f"Letras (.lrc): {stats['lrc_copied']}\n"
                    f"Errores: {stats['errors']}\n\n"
                    "Se ha creado también la playlist Todas.m3u8.",
                )
            elif kind == "tray_show":
                self._show_window()
            elif kind == "tray_toggle":
                self._toggle_session()
            elif kind == "tray_open_dir":
                self._open_out_dir()
            elif kind == "tray_quit":
                self._on_close()
                return
            elif kind == "stopped":
                self._active_seg_id = None
                self._active_started_mono = None
                self._level = 0.0
                self._set_inputs_enabled(True)
                self.toggle_btn.configure(
                    state="normal",
                    text="Iniciar grabación",
                    bg=_TERRACOTTA,
                    activebackground=_TERRACOTTA_HOVER,
                )
                self.status_dot.configure(fg=_MUTED)
                self.status_var.set("DETENIDO")
                self.timer_var.set("")
                self.source_badge_var.set("")
                self._set_tray_state("stopped", "Spotifree — Detenido")

        if not got_level:
            self._level *= 0.82
            if self._level < 0.005:
                self._level = 0.0
        self._draw_meter()

        if self._active_started_mono is not None:
            self.timer_var.set(_fmt_duration(time.monotonic() - self._active_started_mono))

        self._after_id = self.root.after(100, self._poll_queue)

    def _handle_smtc_event(self, ev):
        kind = ev[0]
        if kind == "track_change":
            info = ev[1]
            self.track_title_var.set(info.title or "Sin título")
            parts = [p for p in (info.artist, info.album, info.app_id) if p]
            self.track_sub_var.set(" · ".join(parts) if parts else "Sesión SMTC activa")
            # si ya existe portada local en la biblioteca, mostrarla al instante
            existing = find_existing_track(self.cfg.out_dir, info.artist, info.title)
            self._set_cover_image(existing.get("artwork_path") if existing else None)
        elif kind == "ad":
            self.track_title_var.set("Anuncio detectado (omitido)")
            self.track_sub_var.set("Esperando a la siguiente canción…")
            self._set_cover_image(None)
            if self._session is not None:
                self.status_dot.configure(fg=_SAGE)
                self.status_var.set("ANUNCIO OMITIDO")
                self.timer_var.set("")
                self._set_tray_state("waiting", "Spotifree — Anuncio omitido")
        elif kind == "pause" and self._session is not None:
            self.status_dot.configure(fg=_SAGE)
            self.status_var.set("EN PAUSA (esperando play)")
            self.timer_var.set("")
            self._set_tray_state("waiting", "Spotifree — En pausa")

    def _handle_open(self, seg):
        self._active_seg_id = seg.id
        self._active_started_mono = seg.started_mono
        self.status_dot.configure(fg=_TERRACOTTA)
        self.status_var.set("GRABANDO")
        artist = seg.source.get("artist") or ""
        title = seg.source.get("title") or seg.id
        label = f"{artist} — {title}" if artist else title
        self._set_tray_state("recording", f"Spotifree — Grabando: {label}")
        self._row_paths[seg.id] = self.cfg.out_dir / f"{seg.id}.{self.cfg.audio_format}"
        if not self.tree.exists(seg.id):
            self.tree.insert("", 0, iid=seg.id, values=(label, "…", "grabando", "pendiente"))

    def _handle_close(self, seg):
        if self._active_seg_id == seg.id:
            self._active_seg_id = None
            self._active_started_mono = None
            if self._session is not None:
                self.status_dot.configure(fg=_SAGE)
                self.status_var.set("EN PAUSA (esperando play)")
                self.timer_var.set("")
                self._set_tray_state("waiting", "Spotifree — En pausa")
        dur = _fmt_duration((seg.ended_mono or seg.started_mono) - seg.started_mono)
        meta = "buscando…" if self.cfg.enrich else "guardada"
        if self.tree.exists(seg.id):
            vals = list(self.tree.item(seg.id, "values"))
            vals[1] = dur
            vals[2] = seg.end_reason or "procesando"
            vals[3] = meta
            self.tree.item(seg.id, values=vals)

    def _handle_saved(self, seg):
        if seg.audio_path is not None:
            self._row_paths[seg.id] = seg.audio_path
        if self.tree.exists(seg.id):
            vals = list(self.tree.item(seg.id, "values"))
            if seg.json_path and seg.json_path.exists():
                try:
                    doc = json.loads(seg.json_path.read_text(encoding="utf-8"))
                    cap = doc.get("capture") or {}
                    if cap.get("duration_s") is not None:
                        vals[1] = _fmt_duration(float(cap["duration_s"]))
                    comp = cap.get("complete")
                    if comp is True:
                        vals[2] = "✓ completa"
                    elif comp is False:
                        vals[2] = "incompleta"
                except Exception:
                    pass
            self.tree.item(seg.id, values=vals)
        self._refresh_library()

    def _handle_discarded(self, seg, reason: str = "too_short"):
        if self._active_seg_id == seg.id:
            self._active_seg_id = None
            self._active_started_mono = None
            if self._session is not None:
                self.status_dot.configure(fg=_SAGE)
                self.status_var.set("EN PAUSA (esperando play)")
                self.timer_var.set("")
                self._set_tray_state("waiting", "Spotifree — En pausa")
        self._row_paths.pop(seg.id, None)
        if not self.tree.exists(seg.id):
            return
        if reason == "duplicate":
            vals = list(self.tree.item(seg.id, "values"))
            vals[2] = "duplicado"
            vals[3] = "omitido"
            self.tree.item(seg.id, values=vals)
        else:
            self.tree.delete(seg.id)

    def _handle_enriched(self, seg_id: str, enriched: dict):
        if self.tree.exists(seg_id):
            vals = list(self.tree.item(seg_id, "values"))
            provider = enriched.get("provider", "ok")
            extras = []
            if enriched.get("artwork_file"):
                extras.append("img")
            if enriched.get("lyrics_file"):
                extras.append("lrc")
            if self.cfg.embed_tags:
                extras.append("tags")
            suffix = f" ({'+'.join(extras)})" if extras else ""
            vals[3] = f"{provider}{suffix}"
            self.tree.item(seg_id, values=vals)
        # actualizar portada si corresponde a una pista ya guardada
        p = self._row_paths.get(seg_id)
        if p is not None and enriched.get("artwork_file"):
            art_cand = p.parent / enriched["artwork_file"]
            if art_cand.exists():
                self._set_cover_image(art_cand)
        self._refresh_library()

    def _on_close(self):
        self._save_ui_settings()
        if getattr(self, "_after_id", None):
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
        if self._session is not None:
            self._session.stop()
            self._session = None
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
            self._tray_icon = None
        self.root.destroy()


def run_ui(cfg: Config | None = None):
    setup_logging(False)
    root = tk.Tk()
    WinrecApp(root, cfg=cfg)
    root.mainloop()


def main():
    run_ui()


if __name__ == "__main__":
    main()
