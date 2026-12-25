"""第四步驟的剪輯視窗：預覽、影軌、右側字幕與字幕樣式。"""

from __future__ import annotations

import ctypes
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ui_widgets import (
    ED_BG,
    ED_BAR,
    ED_CARD,
    ED_FIELD,
    ED_HOVER,
    ED_LINE,
    ED_MUTED,
    ED_RAIL,
    ED_TAB,
    ED_TEXT,
    FONT,
    PRIMARY,
    Check,
    DarkBtn,
    Field,
    ScrollArea,
    apply_editor_theme,
    center_window,
    section,
    work_area,
)
from workbench.common import Cue, JobStopped, cue_covers, format_ts, is_stopped
from workbench.edit import (
    clip_index_at,
    delete_clip_at,
    delete_cue,
    insert_range,
    remove_range_at,
    clean_export_filename,
    edited_media_suffix,
    export_edited_media,
    resolve_edit_export,
    resolve_subtitle_save,
    suggest_edited_media_path,
    suggest_edited_subtitle_path,
    extract_frame,
    format_edit_time,
    is_full_keep,
    load_edit_cues,
    merge_cue_with_next,
    parse_edit_time,
    probe_media,
    ranges_duration,
    remap_cues,
    replace_cue,
    save_edited_subtitle,
    shift_cues,
    split_clip_at,
    split_cue_at,
)
from subtitle_style_ui import SubtitleStylePanel
from workbench.edit_play import PreviewPlayer
from workbench.mux import load_subtitle_style, match_burn_size, mux_subtitle

_TRACK_BG = "#0B1220"
_KEEP = "#3B82F6"
_DROP = "#1E293B"
_CUE = "#38BDF8"
_CUE_ON = "#FBBF24"
_PLAYHEAD = "#F8FAFC"
_CLIP_ON = "#F59E0B"
_ED_BG = ED_BG
_ED_BAR = ED_BAR
_ED_RAIL = ED_RAIL
_ED_LINE = ED_LINE
_ED_TEXT = ED_TEXT
_ED_MUTED = ED_MUTED
_ED_TAB = ED_TAB
_RAIL_W = 92
_SPLIT_W = 12
_PREVIEW_MIN = 680
_SIDE_MIN = 340
_STYLE_MIN = 360
_PANEL_DEFAULT = 420
_SIDE_DEFAULT = _PANEL_DEFAULT
_STYLE_DEFAULT = _PANEL_DEFAULT
_CUE_ROW_H = 24
_OVERLAP_LINE = "#F43F5E"
_CUE_ON_BG = "#1E3A5F"
_CUE_LIST_MIN = 160
_EDIT_SCROLL_MIN = 140


def cue_overlap_flags(cues: list[Cue]) -> list[bool]:
    """標出時間真正交疊的句子。前後剛好相接不算交疊。"""
    flags = [False] * len(cues)
    order = sorted(range(len(cues)), key=lambda index: (cues[index].start, cues[index].end, index))
    active: list[int] = []
    for index in order:
        cue = cues[index]
        active = [other for other in active if cues[other].end > cue.start]
        for other in active:
            if cues[other].start < cue.end and cue.start < cues[other].end:
                flags[other] = True
                flags[index] = True
        active.append(index)
    return flags


def _dark_btn(*args, **kwargs):
    kwargs.setdefault("compact", True)
    return DarkBtn(*args, **kwargs)


def _rgb_photo(rgb, max_w: int, max_h: int, allow_upscale: bool = False) -> tk.PhotoImage:
    import numpy as np

    height, width = rgb.shape[:2]
    scale = min(max_w / max(width, 1), max_h / max(height, 1))
    if not allow_upscale:
        scale = min(scale, 1.0)
    if abs(scale - 1.0) >= 0.001:
        new_h = max(1, int(height * scale))
        new_w = max(1, int(width * scale))
        ys = np.linspace(0, height - 1, new_h).astype(np.int32)
        xs = np.linspace(0, width - 1, new_w).astype(np.int32)
        rgb = rgb[ys][:, xs]
        height, width = rgb.shape[:2]
    try:
        from PIL import Image, ImageTk

        return ImageTk.PhotoImage(Image.fromarray(rgb, "RGB"))
    except Exception:
        header = f"P6\n{width} {height}\n255\n".encode("ascii")
        return tk.PhotoImage(data=header + rgb.tobytes(), format="PPM")


def ask_edit_export(
    parent: tk.Misc,
    media: Path,
    subtitle: Path | None,
    has_cues: bool,
) -> tuple[Path, Path | None, bool] | None:
    """輸出前詢問資料夾和檔名。取消時回傳 None。"""
    dialog = ExportDialog(parent, media, subtitle, has_cues)
    parent.wait_window(dialog.win)
    return dialog.result


class ExportDialog:
    """輸出剪輯前選擇資料夾與檔名。"""

    def __init__(self, parent: tk.Misc, media: Path, subtitle: Path | None, has_cues: bool):
        self.media = Path(media)
        self.subtitle = Path(subtitle) if subtitle else None
        self.has_cues = bool(has_cues)
        self.result: tuple[Path, Path | None, bool] | None = None
        self.burn = tk.BooleanVar(value=True)
        suggested = suggest_edited_media_path(self.media, burn=self.has_cues)
        self.folder = tk.StringVar(value=str(suggested.parent))
        self.filename = tk.StringVar(value=suggested.name)
        self._auto_name = suggested.name
        self.hint = tk.StringVar(value="")

        self.win = tk.Toplevel(parent)
        self.win.title("輸出剪輯")
        self.win.configure(bg=_ED_BG)
        apply_editor_theme(self.win)
        self.win.transient(parent)
        self.win.minsize(640, 400)
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._cancel)
        self.win.bind("<Escape>", lambda _e: self._cancel())
        self.win.bind("<Return>", lambda _e: self._confirm())

        wrap = tk.Frame(self.win, bg=_ED_BG)
        wrap.pack(fill="both", expand=True, padx=18, pady=16)
        tk.Label(wrap, text="輸出剪輯", font=(FONT, 14, "bold"), bg=_ED_BG, fg=_ED_TEXT, anchor="w").pack(anchor="w")
        tk.Label(
            wrap, text="選擇輸出位置。原本的影片和字幕不會被改寫。",
            font=(FONT, 9), bg=_ED_BG, fg=_ED_MUTED, anchor="w", justify="left", wraplength=580,
        ).pack(anchor="w", pady=(4, 12))

        tk.Label(wrap, text="輸出資料夾", font=(FONT, 9), bg=_ED_BG, fg=_ED_MUTED, anchor="w").pack(anchor="w")
        folder_row = tk.Frame(wrap, bg=_ED_BG)
        folder_row.pack(fill="x", pady=(4, 10))
        Field(folder_row, self.folder, dark=True).pack(side="left", fill="x", expand=True)
        _dark_btn(folder_row, "瀏覽", command=self._browse).pack(side="left", padx=(8, 0))

        tk.Label(wrap, text="檔名", font=(FONT, 9), bg=_ED_BG, fg=_ED_MUTED, anchor="w").pack(anchor="w")
        Field(wrap, self.filename, dark=True).pack(fill="x", pady=(4, 8))
        if self.has_cues:
            Check(wrap, "把字幕壓進影片", self.burn, command=self._on_burn_toggle, dark=True).pack(anchor="w", pady=(4, 8))
        tk.Label(wrap, textvariable=self.hint, font=(FONT, 9), bg=_ED_BG, fg=_ED_TEXT, anchor="w", justify="left", wraplength=580).pack(
            anchor="w"
        )

        buttons = tk.Frame(wrap, bg=_ED_BG)
        buttons.pack(fill="x", pady=(16, 0))
        _dark_btn(buttons, "取消", command=self._cancel).pack(side="right")
        _dark_btn(buttons, "開始輸出", command=self._confirm, variant="primary").pack(side="right", padx=(0, 8))

        self.folder.trace_add("write", lambda *_: self._refresh_hint())
        self.filename.trace_add("write", lambda *_: self._refresh_hint())
        self._refresh_hint()
        center_window(self.win, 660, 480 if self.has_cues else 420)
        self.win.grab_set()
        self.win.focus_force()

    def _burning(self) -> bool:
        return self.has_cues and bool(self.burn.get())

    def _on_burn_toggle(self) -> None:
        keep_custom = self.filename.get().strip() != self._auto_name
        if not keep_custom:
            suggested = suggest_edited_media_path(
                self.media, Path(self.folder.get().strip() or self.media.parent), burn=self._burning(),
            )
            self._auto_name = suggested.name
            self.filename.set(suggested.name)
        else:
            self._refresh_hint()

    def _browse(self) -> None:
        selected = filedialog.askdirectory(parent=self.win, initialdir=self.folder.get() or str(self.media.parent))
        if not selected:
            return
        folder = Path(selected)
        keep_custom = self.filename.get().strip() != self._auto_name
        self.folder.set(str(folder))
        if not keep_custom:
            suggested = suggest_edited_media_path(self.media, folder, burn=self._burning())
            self._auto_name = suggested.name
            self.filename.set(suggested.name)
        else:
            self._refresh_hint()

    def _refresh_hint(self) -> None:
        try:
            dest, subtitle_dest = resolve_edit_export(
                self.media, Path(self.folder.get().strip() or self.media.parent),
                self.filename.get(), self.subtitle, self.has_cues, burn=self._burning(),
            )
        except Exception as exc:
            self.hint.set(str(exc))
            return
        lines = [f"影片會存成：{dest.name}"]
        try:
            typed = clean_export_filename(self.filename.get(), edited_media_suffix(self.media, burn=self._burning()))
        except Exception:
            typed = self.filename.get().strip()
        if dest.name != typed:
            lines.append("這個檔名已存在，已改用不會重複的名字。")
        if subtitle_dest is not None:
            lines.append(f"字幕會存成：{subtitle_dest.name}")
        if self._burning():
            lines.append("字幕會壓進影片畫面。")
        self.hint.set("\n".join(lines))

    def _confirm(self) -> None:
        folder = Path(self.folder.get().strip())
        if not str(folder).strip():
            messagebox.showwarning("提示", "請選輸出資料夾。", parent=self.win)
            return
        try:
            folder.mkdir(parents=True, exist_ok=True)
            dest, subtitle_dest = resolve_edit_export(
                self.media, folder, self.filename.get(), self.subtitle, self.has_cues, burn=self._burning(),
            )
            self.result = (dest, subtitle_dest, self._burning())
        except Exception as exc:
            messagebox.showwarning("提示", str(exc), parent=self.win)
            return
        self.win.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.win.destroy()


def ask_save_subtitle(parent: tk.Misc, source: Path) -> Path | None:
    """儲存字幕前詢問資料夾和檔名。取消時回傳 None。"""
    dialog = SaveSubtitleDialog(parent, source)
    parent.wait_window(dialog.win)
    return dialog.result


class SaveSubtitleDialog:
    """儲存字幕前選擇資料夾與檔名。"""

    def __init__(self, parent: tk.Misc, source: Path):
        self.source = Path(source)
        self.result: Path | None = None
        suggested = suggest_edited_subtitle_path(self.source)
        self.folder = tk.StringVar(value=str(suggested.parent))
        self.filename = tk.StringVar(value=suggested.name)
        self._auto_name = suggested.name
        self.hint = tk.StringVar(value="")

        self.win = tk.Toplevel(parent)
        self.win.title("儲存字幕")
        self.win.configure(bg=_ED_BG)
        apply_editor_theme(self.win)
        self.win.transient(parent)
        self.win.minsize(640, 320)
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._cancel)
        self.win.bind("<Escape>", lambda _e: self._cancel())
        self.win.bind("<Return>", lambda _e: self._confirm())

        wrap = tk.Frame(self.win, bg=_ED_BG)
        wrap.pack(fill="both", expand=True, padx=18, pady=16)
        tk.Label(wrap, text="儲存字幕", font=(FONT, 14, "bold"), bg=_ED_BG, fg=_ED_TEXT, anchor="w").pack(anchor="w")
        tk.Label(
            wrap, text="選擇存放位置。原本的字幕不會被改寫。",
            font=(FONT, 9), bg=_ED_BG, fg=_ED_MUTED, anchor="w", justify="left", wraplength=580,
        ).pack(anchor="w", pady=(4, 12))

        tk.Label(wrap, text="存放資料夾", font=(FONT, 9), bg=_ED_BG, fg=_ED_MUTED, anchor="w").pack(anchor="w")
        folder_row = tk.Frame(wrap, bg=_ED_BG)
        folder_row.pack(fill="x", pady=(4, 10))
        Field(folder_row, self.folder, dark=True).pack(side="left", fill="x", expand=True)
        _dark_btn(folder_row, "瀏覽", command=self._browse).pack(side="left", padx=(8, 0))

        tk.Label(wrap, text="檔名", font=(FONT, 9), bg=_ED_BG, fg=_ED_MUTED, anchor="w").pack(anchor="w")
        Field(wrap, self.filename, dark=True).pack(fill="x", pady=(4, 8))
        tk.Label(wrap, textvariable=self.hint, font=(FONT, 9), bg=_ED_BG, fg=_ED_TEXT, anchor="w", justify="left", wraplength=580).pack(
            anchor="w"
        )

        buttons = tk.Frame(wrap, bg=_ED_BG)
        buttons.pack(fill="x", pady=(16, 0))
        _dark_btn(buttons, "取消", command=self._cancel).pack(side="right")
        _dark_btn(buttons, "儲存", command=self._confirm, variant="primary").pack(side="right", padx=(0, 8))

        self.folder.trace_add("write", lambda *_: self._refresh_hint())
        self.filename.trace_add("write", lambda *_: self._refresh_hint())
        self._refresh_hint()
        center_window(self.win, 660, 360)
        self.win.grab_set()
        self.win.focus_force()

    def _browse(self) -> None:
        selected = filedialog.askdirectory(parent=self.win, initialdir=self.folder.get() or str(self.source.parent))
        if not selected:
            return
        folder = Path(selected)
        keep_custom = self.filename.get().strip() != self._auto_name
        self.folder.set(str(folder))
        if not keep_custom:
            suggested = suggest_edited_subtitle_path(self.source, folder)
            self._auto_name = suggested.name
            self.filename.set(suggested.name)
        else:
            self._refresh_hint()

    def _refresh_hint(self) -> None:
        try:
            dest = resolve_subtitle_save(
                Path(self.folder.get().strip() or self.source.parent),
                self.filename.get(),
                self.source,
            )
        except Exception as exc:
            self.hint.set(str(exc))
            return
        lines = [f"字幕會存成：{dest.name}"]
        try:
            typed = clean_export_filename(self.filename.get(), ".srt")
        except Exception:
            typed = self.filename.get().strip()
        if dest.name != typed:
            lines.append("這個檔名已存在，已改用不會重複的名字。")
        self.hint.set("\n".join(lines))

    def _confirm(self) -> None:
        folder = Path(self.folder.get().strip())
        if not str(folder).strip():
            messagebox.showwarning("提示", "請選存放資料夾。", parent=self.win)
            return
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self.result = resolve_subtitle_save(folder, self.filename.get(), self.source)
        except Exception as exc:
            messagebox.showwarning("提示", str(exc), parent=self.win)
            return
        self.win.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.win.destroy()


class EditDialog:
    """剪輯軟體式版面：上方預覽，下方影軌，右側選單打開字幕。"""

    def __init__(
        self,
        parent: tk.Tk,
        media: Path,
        subtitle: Path | None,
        on_exported,
        style_getter=None,
        size_getter=None,
        on_style_saved=None,
    ):
        self.parent = parent
        self.media = Path(media)
        self.subtitle = Path(subtitle) if subtitle else None
        self.on_exported = on_exported
        self.style_getter = style_getter
        self.size_getter = size_getter
        self.on_style_saved = on_style_saved
        self.info = probe_media(self.media)
        self.duration = float(self.info["duration"])
        self.clips = [(0.0, self.duration)]
        self.keeps = list(self.clips)
        self.drops: list[tuple[float, float]] = []
        self.clip_index = 0
        self.drop_index = -1
        self.cues: list[Cue] = load_edit_cues(self.subtitle) if self.subtitle else []
        self.cue_index = 0 if self.cues else -1
        self.playhead = 0.0
        self.view_start = 0.0
        self.view_end = self.duration
        self._undo: list[tuple] = []
        self._redo: list[tuple] = []
        self._closed = False
        self._playing = False
        self._exporting = False
        self._cue_selecting = False
        self._subtitle_open = False
        self._style_open = False
        self._side_width = _SIDE_DEFAULT
        self._style_width = _STYLE_DEFAULT
        self._split_dragging = False
        self._split_origin = 0
        self._split_start_w = 0
        self.style_panel: SubtitleStylePanel | None = None
        self._drag_mode = None
        self._drag_origin = 0.0
        self._frame_serial = -1
        self._photo = None
        self._preview_win = None
        self._preview_canvas = None
        self._preview_photo = None
        self._preview_play_btn = None
        self._play_job = None
        self._fallback_frame = None
        self._work_frame = Path(tempfile.mkdtemp(prefix="yt_edit_")) / "frame.png"
        self._stop_export = threading.Event()
        self.player = PreviewPlayer(self.media, self.info["has_video"], self.info["has_audio"])
        self._player_ok = self.player.open()

        self.win = tk.Toplevel(parent)
        self.win.title("進階剪輯")
        self.win.minsize(1280, 760)
        self.win.configure(bg=_ED_BG)
        apply_editor_theme(self.win)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.bind("<Configure>", self._on_win_configure, add="+")
        self.win.bind("<B1-Motion>", self._on_split_drag, add="+")
        self.win.bind("<ButtonRelease-1>", self._on_split_release, add="+")

        self.status = tk.StringVar(value="")
        self.time_text = tk.StringVar(value=format_edit_time(0))
        self.duration_text = tk.StringVar(value="")
        self.keep_label = tk.StringVar(value="")
        self.mark_label = tk.StringVar(value="把播放位置移到要切開的地方，按「切一刀」。再點選某一段刪除。")
        self.cue_start = tk.StringVar()
        self.cue_end = tk.StringVar()
        self.shift_text = tk.StringVar(value="0")
        self._time_editing = False
        self._time_syncing = False
        self._cue_fields_loading = False
        self._cue_edit_open = False
        self._follow_playback = True

        self._build_ui()
        self._refresh_keep_label()
        self._reload_cue_list()
        self._show_cue_fields()
        self._paint_timeline()
        self._update_time_label()
        center_window(self.win, 1480, 860)
        self._enable_window_maximize()
        self.cue_text.configure(undo=True, maxundo=-1, autoseparators=True)
        self._prepare_field_undo(self.win)
        self._bind_shortcuts()
        if not self._player_ok:
            self.status.set(self.player.error or "無法即時播放，改以逐張畫面預覽。")
        self._show_still()
        self._tick_preview()

    def _build_ui(self) -> None:
        bottom = tk.Frame(self.win, bg=_ED_BAR, highlightbackground=_ED_LINE, highlightthickness=1)
        bottom.pack(fill="x", side="bottom")
        inner = tk.Frame(bottom, bg=_ED_BAR)
        inner.pack(fill="x", padx=16, pady=10)
        tk.Label(
            inner, textvariable=self.status, font=(FONT, 9), fg=_ED_MUTED, bg=_ED_BAR,
            anchor="w", justify="left", wraplength=760,
        ).pack(side="left", fill="x", expand=True)
        self.stop_btn = _dark_btn(inner, "停止", command=self._stop_export, state="disabled")
        self.stop_btn.pack(side="right", padx=(8, 0))
        _dark_btn(inner, "關閉", command=self.close).pack(side="right", padx=(8, 0))
        self.export_btn = _dark_btn(inner, "輸出剪輯", command=self._export, variant="primary")
        self.export_btn.pack(side="right")

        self.shell = tk.Frame(self.win, bg=_ED_BG)
        self.shell.pack(fill="both", expand=True)

        self.rail = tk.Frame(self.shell, bg=_ED_RAIL, width=_RAIL_W, highlightbackground=_ED_LINE, highlightthickness=1)
        self.rail.pack(side="right", fill="y")
        self.rail.pack_propagate(False)
        tk.Label(self.rail, text="工具", font=(FONT, 8), bg=_ED_RAIL, fg=_ED_MUTED).pack(pady=(16, 10))
        self.subtitle_tab = tk.Label(
            self.rail, text="字幕", font=(FONT, 10, "bold"), bg=_ED_TAB, fg=_ED_TEXT,
            padx=6, pady=16, cursor="hand2",
        )
        self.subtitle_tab.pack(fill="x", padx=10)
        self.subtitle_tab.bind("<Button-1>", lambda _e: self._toggle_subtitle_panel())
        self.subtitle_tab.bind("<Enter>", lambda _e: self._hover_rail(self.subtitle_tab, True))
        self.subtitle_tab.bind("<Leave>", lambda _e: self._hover_rail(self.subtitle_tab, False))
        self.style_tab = tk.Label(
            self.rail, text="字幕樣式", font=(FONT, 10, "bold"), bg=_ED_TAB, fg=_ED_TEXT,
            padx=4, pady=16, cursor="hand2", wraplength=72, justify="center",
        )
        self.style_tab.pack(fill="x", padx=10, pady=(8, 0))
        self.style_tab.bind("<Button-1>", lambda _e: self._toggle_style_panel())
        self.style_tab.bind("<Enter>", lambda _e: self._hover_rail(self.style_tab, True))
        self.style_tab.bind("<Leave>", lambda _e: self._hover_rail(self.style_tab, False))

        self.splitter = tk.Frame(self.shell, bg="#1A2330", width=_SPLIT_W, cursor="sb_h_double_arrow")
        self.splitter.pack_propagate(False)
        self.splitter.bind("<ButtonPress-1>", self._on_split_press)
        self.splitter.bind("<B1-Motion>", self._on_split_drag)
        self.splitter.bind("<ButtonRelease-1>", self._on_split_release)
        self.splitter.bind("<Enter>", lambda _e: self._paint_splitter(True))
        self.splitter.bind("<Leave>", lambda _e: self._paint_splitter(False))
        grip = tk.Frame(self.splitter, bg="#64748B", width=4, cursor="sb_h_double_arrow")
        grip.place(relx=0.5, rely=0.5, anchor="center", relheight=0.22)
        grip.bind("<ButtonPress-1>", self._on_split_press)
        grip.bind("<B1-Motion>", self._on_split_drag)
        grip.bind("<ButtonRelease-1>", self._on_split_release)
        grip.bind("<Enter>", lambda _e: self._paint_splitter(True))
        grip.bind("<Leave>", lambda _e: self._paint_splitter(False))
        self._split_grip = grip

        self.side = tk.Frame(self.shell, bg=_ED_BG, width=self._side_width)
        self.side.pack_propagate(False)
        self._build_subtitle_panel(self.side)
        self.style_side = tk.Frame(self.shell, bg=_ED_BG, width=self._style_width)
        self.style_side.pack_propagate(False)
        self.style_panel = SubtitleStylePanel(
            self.style_side, self, self._burn_style(), self._on_style_saved,
        )

        main = tk.Frame(self.shell, bg=_ED_BG)
        main.pack(side="left", fill="both", expand=True, padx=(12, 10), pady=(12, 10))

        self.preview_box = tk.Frame(main, bg="#070B12", highlightbackground=_ED_LINE, highlightthickness=1)
        self.preview_box.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(self.preview_box, bg="#070B12", highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._draw_preview())
        self._bind_preview_style_drag(self.canvas)

        transport = tk.Frame(main, bg=ED_CARD, highlightbackground=_ED_LINE, highlightthickness=1)
        transport.pack(fill="x", pady=(10, 0))
        transport_inner = tk.Frame(transport, bg=ED_CARD)
        transport_inner.pack(fill="x", padx=10, pady=8)
        self.play_btn = _dark_btn(
            transport_inner, "播放", command=self._toggle_play, variant="primary", tooltip="空白鍵",
        )
        self.play_btn.pack(side="left")
        _dark_btn(transport_inner, "－5 秒", command=lambda: self._nudge(-5)).pack(side="left", padx=(8, 0))
        _dark_btn(transport_inner, "＋10 秒", command=lambda: self._nudge(10)).pack(side="left", padx=(6, 0))
        _dark_btn(transport_inner, "上一句", command=lambda: self._shift_cue(-1)).pack(side="left", padx=(10, 0))
        _dark_btn(transport_inner, "下一句", command=lambda: self._shift_cue(1)).pack(side="left", padx=(6, 0))
        self.time_field = Field(transport_inner, self.time_text, font=("Consolas", 10), dark=True)
        self.time_field.pack(side="left", padx=(14, 6))
        self.time_field.entry.configure(width=12, justify="center")
        self.time_field.entry.bind("<FocusIn>", self._on_time_focus_in, add="+")
        self.time_field.entry.bind("<FocusOut>", self._on_time_focus_out, add="+")
        self.time_field.entry.bind("<KeyRelease>", self._on_time_typed)
        self.time_field.entry.bind("<Return>", self._on_time_typed)
        self.time_field.entry.bind("<Up>", self._on_time_arrow)
        self.time_field.entry.bind("<Down>", self._on_time_arrow)
        tk.Label(
            transport_inner, textvariable=self.duration_text, font=(FONT, 10), bg=ED_CARD, fg=_ED_TEXT, anchor="w",
        ).pack(side="left")
        _dark_btn(transport_inner, "另開視窗", command=self._open_preview_window).pack(side="right")

        tools = tk.Frame(main, bg=ED_CARD, highlightbackground=_ED_LINE, highlightthickness=1)
        tools.pack(fill="x", pady=(8, 0))
        cut_row = tk.Frame(tools, bg=ED_CARD)
        cut_row.pack(fill="x", padx=10, pady=8)
        _dark_btn(cut_row, "切一刀", command=self._split_at_playhead, tooltip="C").pack(side="left")
        self.clip_btn = _dark_btn(cut_row, "刪除這一段", command=self._clip_action, tooltip="Delete")
        self.clip_btn.pack(side="left", padx=(6, 0))
        tk.Frame(cut_row, bg=_ED_LINE, width=1, height=22).pack(side="left", padx=10)
        _dark_btn(cut_row, "上一動", command=self._undo_last, tooltip="Ctrl+Z").pack(side="left")
        _dark_btn(cut_row, "下一動", command=self._redo_last, tooltip="Ctrl+Y").pack(side="left", padx=(6, 0))
        _dark_btn(cut_row, "重設", command=self._reset_keeps).pack(side="left", padx=(6, 0))

        tk.Label(main, textvariable=self.mark_label, font=(FONT, 9), bg=_ED_BG, fg=_ED_MUTED, anchor="w").pack(
            fill="x", pady=(8, 0)
        )
        tk.Label(main, textvariable=self.keep_label, font=(FONT, 9), bg=_ED_BG, fg=_ED_TEXT, anchor="w").pack(fill="x")

        tracks = tk.Frame(main, bg=_TRACK_BG, highlightbackground=_ED_LINE, highlightthickness=1)
        tracks.pack(fill="x", pady=(8, 0))
        labels = tk.Frame(tracks, bg=_TRACK_BG, width=52)
        labels.pack(side="left", fill="y")
        labels.pack_propagate(False)
        tk.Label(labels, text="", bg=_TRACK_BG, height=1).pack(fill="x")
        tk.Label(labels, text="影片", font=(FONT, 8), bg=_TRACK_BG, fg="#CBD5E1").pack(fill="x", pady=(18, 10))
        tk.Label(labels, text="字幕", font=(FONT, 8), bg=_TRACK_BG, fg="#CBD5E1").pack(fill="x", pady=(8, 0))
        self.timeline = tk.Canvas(tracks, height=124, bg=_TRACK_BG, highlightthickness=0, bd=0, cursor="hand2")
        self.timeline.pack(side="left", fill="x", expand=True)
        self.timeline.bind("<Configure>", lambda _e: self._paint_timeline())
        self.timeline.bind("<Button-1>", self._on_timeline_press)
        self.timeline.bind("<B1-Motion>", self._on_timeline_drag)
        self.timeline.bind("<ButtonRelease-1>", self._on_timeline_release)
        self.timeline.bind("<MouseWheel>", self._on_timeline_wheel)
        self.timeline.bind("<Shift-MouseWheel>", self._on_timeline_wheel)

    def _build_subtitle_panel(self, right: tk.Frame) -> None:
        wrap = tk.Frame(right, bg=_ED_BG)
        wrap.pack(fill="both", expand=True, padx=(12, 10), pady=(12, 10))
        self._subtitle_wrap = wrap
        tk.Label(wrap, text="字幕", font=(FONT, 14, "bold"), bg=_ED_BG, fg=_ED_TEXT, anchor="w").pack(anchor="w")
        hint = "點句子會跳到該時間。改動會立刻顯示。"
        if not self.subtitle:
            hint = "這次沒有選字幕。若要改字幕，請關閉後回到步驟選字幕檔。"
        self.side_hint = tk.Label(
            wrap, text=hint, font=(FONT, 9), bg=_ED_BG, fg=_ED_MUTED, anchor="w", justify="left", wraplength=300,
        )
        self.side_hint.pack(anchor="w", pady=(4, 8))

        list_card = section(wrap, "句子", dark=True)
        title = list_card.winfo_children()[0]
        title.pack_forget()
        head = tk.Frame(list_card, bg=ED_CARD)
        head.pack(fill="x")
        tk.Label(head, text="句子", font=(FONT, 11, "bold"), bg=ED_CARD, fg=_ED_TEXT, anchor="w").pack(side="left")
        title.destroy()
        self.follow_btn = DarkBtn(
            head, "", command=self._toggle_follow_playback, size=28,
            painter=self._paint_follow_icon, tooltip="取消跟隨播放",
        )
        self.follow_btn.pack(side="right")
        self._refresh_follow_btn()
        list_box = tk.Frame(list_card, bg=ED_FIELD, highlightbackground=_ED_LINE, highlightthickness=1)
        list_box.pack(fill="both", expand=True, pady=(8, 0))
        scroll = ttk.Scrollbar(list_box, style="Editor.Vertical.TScrollbar")
        self.cue_canvas = tk.Canvas(
            list_box, bg=ED_FIELD, highlightthickness=0, bd=0, cursor="hand2", height=_CUE_LIST_MIN,
        )
        scroll.config(command=self.cue_canvas.yview)
        self.cue_canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.cue_canvas.pack(side="left", fill="both", expand=True, padx=6, pady=6)
        self.cue_canvas.bind("<Button-1>", self._on_cue_canvas_click)
        self.cue_canvas.bind("<MouseWheel>", self._on_cue_canvas_wheel)
        self.cue_canvas.bind("<Configure>", lambda _e: self._paint_cue_list())
        list_wrap = list_card.master.master
        list_wrap.pack_configure(fill="both", expand=True)
        list_card.master.pack_configure(fill="both", expand=True)
        list_card.pack_configure(fill="both", expand=True)
        self._cue_list_wrap = list_wrap

        self.edit_scroll = ScrollArea(wrap, bg=_ED_BG, dark=True)
        self.edit_scroll.pack(fill="x")
        edit_body = self.edit_scroll.body

        edit_card = section(edit_body, "編輯字幕", "可改時間和文字，也可用播放位置對齊起迄。", wraplength=300, dark=True)
        self._cue_hint = getattr(edit_card, "_hint_label", None)
        start_row = tk.Frame(edit_card, bg=ED_CARD)
        start_row.pack(fill="x", pady=(8, 0))
        tk.Label(start_row, text="開始", font=(FONT, 9), bg=ED_CARD, fg=_ED_MUTED, width=4, anchor="w").pack(side="left")
        self.stamp_start_btn = DarkBtn(
            start_row, "", command=lambda: self._stamp_cue("start"), size=32,
            painter=self._paint_stamp_start, tooltip="開始設為播放位置",
        )
        self.stamp_start_btn.pack(side="right", padx=(6, 0))
        self.cue_start_field = Field(start_row, self.cue_start, font=("Consolas", 10), dark=True)
        self.cue_start_field.pack(side="left", fill="x", expand=True, padx=(6, 0))
        end_row = tk.Frame(edit_card, bg=ED_CARD)
        end_row.pack(fill="x", pady=(6, 0))
        tk.Label(end_row, text="結束", font=(FONT, 9), bg=ED_CARD, fg=_ED_MUTED, width=4, anchor="w").pack(side="left")
        self.stamp_end_btn = DarkBtn(
            end_row, "", command=lambda: self._stamp_cue("end"), size=32,
            painter=self._paint_stamp_end, tooltip="結束設為播放位置",
        )
        self.stamp_end_btn.pack(side="right", padx=(6, 0))
        self.cue_end_field = Field(end_row, self.cue_end, font=("Consolas", 10), dark=True)
        self.cue_end_field.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.cue_start_field.bind("<Configure>", self._sync_stamp_btn_size, add="+")
        self.cue_end_field.bind("<Configure>", self._sync_stamp_btn_size, add="+")
        start_row.after_idle(self._sync_stamp_btn_size)
        for field in (self.cue_start_field, self.cue_end_field):
            field.entry.bind("<FocusIn>", self._on_cue_time_focus_in, add="+")
            field.entry.bind("<ButtonRelease-1>", self._on_cue_time_click, add="+")
            field.entry.bind("<FocusOut>", self._on_cue_time_blur, add="+")
            field.entry.bind("<Return>", self._on_cue_time_blur, add="+")
            field.entry.bind("<Up>", self._on_cue_time_arrow)
            field.entry.bind("<Down>", self._on_cue_time_arrow)

        text_box = tk.Frame(edit_card, bg=ED_FIELD, highlightbackground=_ED_LINE, highlightthickness=1)
        text_box.pack(fill="x", pady=(8, 0))
        self.cue_text = tk.Text(
            text_box, height=4, font=(FONT, 10), wrap="word", bg=ED_FIELD, fg=_ED_TEXT,
            insertbackground=_ED_TEXT, relief="flat", bd=0, padx=8, pady=6, highlightthickness=0,
        )
        self.cue_text.pack(fill="x")
        self.cue_text.bind("<KeyRelease>", self._on_cue_text_changed, add="+")
        self.cue_text.bind("<<Paste>>", self._on_cue_text_changed, add="+")
        self.cue_text.bind("<FocusOut>", self._on_cue_text_blur, add="+")

        row = tk.Frame(edit_card, bg=ED_CARD)
        row.pack(fill="x", pady=(8, 0))
        self.split_btn = _dark_btn(row, "拆句", command=self._split_cue, tooltip="在播放位置拆成兩句")
        self.split_btn.pack(side="left")
        _dark_btn(row, "合併", command=self._merge_cue, tooltip="和下一句合成一句").pack(side="left", padx=(6, 0))
        self.delete_cue_btn = DarkBtn(
            row, "", command=self._delete_cue, variant="danger", size=28,
            painter=self._paint_delete_icon, tooltip="刪除這一句",
        )
        self.delete_cue_btn.pack(side="right")
        row.after_idle(self._sync_delete_cue_btn_size)
        shift_card = section(edit_body, "整份平移", "正值往後、負值往前，單位是秒。", wraplength=300, dark=True)
        self._shift_hint = getattr(shift_card, "_hint_label", None)
        shift_row = tk.Frame(shift_card, bg=ED_CARD)
        shift_row.pack(fill="x", pady=(8, 0))
        _dark_btn(shift_row, "平移", command=self._shift_all).pack(side="right")
        Field(shift_row, self.shift_text, font=("Consolas", 10), dark=True).pack(
            side="left", fill="x", expand=True, padx=(0, 6),
        )
        _dark_btn(edit_body, "儲存字幕", command=self._save_subtitle, variant="primary").pack(anchor="w", pady=(4, 0))
        self.edit_scroll.bind_wheel()
        wrap.bind("<Configure>", self._on_subtitle_wrap_configure)
        wrap.after_idle(self._sync_subtitle_edit_height)
        if not self.cues:
            self._paint_cue_list()
            self.cue_text.configure(state="disabled")

    def _hover_rail(self, tab: tk.Label, hovering: bool) -> None:
        active = (tab is self.subtitle_tab and self._subtitle_open) or (tab is self.style_tab and self._style_open)
        if active:
            tab.configure(bg=PRIMARY, fg="#FFFFFF")
            return
        tab.configure(bg=ED_HOVER if hovering else _ED_TAB, fg=_ED_TEXT)

    def _panel_open(self) -> bool:
        return self._subtitle_open or self._style_open

    def _active_panel(self) -> tk.Frame | None:
        if self._style_open:
            return self.style_side
        if self._subtitle_open:
            return self.side
        return None

    def _active_panel_min(self) -> int:
        return _STYLE_MIN if self._style_open else _SIDE_MIN

    def _active_panel_width(self) -> int:
        return self._style_width if self._style_open else self._side_width

    def _paint_splitter(self, hovering: bool) -> None:
        if self._split_dragging:
            hovering = True
        color = "#1E3A5F" if hovering else "#1A2330"
        grip = "#93C5FD" if hovering else "#64748B"
        self.splitter.configure(bg=color)
        self._split_grip.configure(bg=grip)

    def _show_splitter(self) -> None:
        panel = self._active_panel()
        if panel is None:
            self.splitter.pack_forget()
            return
        self.side.pack_forget()
        self.style_side.pack_forget()
        self.splitter.pack_forget()
        panel.pack(side="right", fill="y")
        self.splitter.pack(side="right", fill="y")
        self._apply_panel_width(self._active_panel_width())
        self._update_minsize()

    def _hide_splitter(self) -> None:
        self.splitter.pack_forget()
        self._update_minsize()

    def _layout_width(self) -> int:
        try:
            width = int(self.shell.winfo_width())
        except (tk.TclError, AttributeError, ValueError):
            width = 0
        if width <= 1:
            width = int(self.win.winfo_width())
        return max(width, 1)

    def _clamp_panel_width(self, width: int) -> int:
        max_panel = max(self._active_panel_min(), self._layout_width() - _PREVIEW_MIN - _RAIL_W - _SPLIT_W)
        return int(max(self._active_panel_min(), min(max_panel, width)))

    def _apply_panel_width(self, width: int) -> None:
        width = self._clamp_panel_width(width)
        if self._style_open:
            self._style_width = width
            self.style_side.configure(width=width)
            if self.style_panel is not None:
                self.style_panel.set_panel_width(width)
        elif self._subtitle_open:
            self._side_width = width
            self.side.configure(width=width)
            wrap = max(180, width - 48)
            if hasattr(self, "side_hint"):
                self.side_hint.configure(wraplength=wrap)
            for hint in (getattr(self, "_cue_hint", None), getattr(self, "_shift_hint", None)):
                if hint is not None:
                    hint.configure(wraplength=wrap)
            self.win.after_idle(self._sync_subtitle_edit_height)

    def _on_split_press(self, event) -> None:
        if not self._panel_open():
            return
        self._split_dragging = True
        self._split_origin = event.x_root
        self._split_start_w = self._active_panel_width()
        try:
            self.splitter.grab_set()
        except tk.TclError:
            pass
        self._paint_splitter(True)

    def _on_split_drag(self, event) -> None:
        if not self._split_dragging:
            return
        delta = self._split_origin - event.x_root
        self._apply_panel_width(self._split_start_w + delta)
        self._paint_timeline()
        self._draw_preview()

    def _on_split_release(self, _event=None) -> None:
        if not self._split_dragging:
            return
        self._split_dragging = False
        try:
            self.splitter.grab_release()
        except tk.TclError:
            pass
        self._paint_splitter(False)

    def _update_minsize(self) -> None:
        if self._style_open:
            width = _PREVIEW_MIN + _STYLE_MIN + _RAIL_W + _SPLIT_W + 28
        elif self._subtitle_open:
            width = _PREVIEW_MIN + _SIDE_MIN + _RAIL_W + _SPLIT_W + 28
        else:
            width = 1100
        self.win.minsize(width, 720)

    def _on_win_configure(self, event) -> None:
        if event.widget is not self.win or not self._panel_open() or self._split_dragging:
            return
        self._apply_panel_width(self._active_panel_width())

    def _toggle_subtitle_panel(self) -> None:
        if self._style_open:
            self._close_style_panel()
        self._subtitle_open = not self._subtitle_open
        if self._subtitle_open:
            self._show_splitter()
            self.subtitle_tab.configure(bg=PRIMARY, fg="#FFFFFF")
            self._reload_cue_list()
            self._show_cue_fields()
            self.win.after_idle(self._sync_subtitle_edit_height)
        else:
            self.side.pack_forget()
            self._hide_splitter()
            self.subtitle_tab.configure(bg=_ED_TAB, fg=_ED_TEXT)
        self._resize_for_panel()
        self.win.after_idle(self._paint_timeline)

    def _toggle_style_panel(self) -> None:
        if not self.cues or self.subtitle is None:
            messagebox.showwarning("提示", "請先選擇字幕檔，才能調整字幕樣式。", parent=self.win)
            return
        if self._style_open:
            self._close_style_panel()
        else:
            if self._subtitle_open:
                self._subtitle_open = False
                self.side.pack_forget()
                self.subtitle_tab.configure(bg=_ED_TAB, fg=_ED_TEXT)
            self._style_open = True
            self._show_splitter()
            self.style_tab.configure(bg=PRIMARY, fg="#FFFFFF")
            if self.style_panel is not None:
                self.style_panel.show_preview_tools()
        self._resize_for_panel()
        self.win.after_idle(self._paint_timeline)
        self._draw_preview()

    def _close_style_panel(self) -> None:
        if not self._style_open:
            return
        self._style_open = False
        self.style_side.pack_forget()
        self._hide_splitter()
        self.style_tab.configure(bg=_ED_TAB, fg=_ED_TEXT)
        if self.style_panel is not None:
            self.style_panel.hide_preview_tools()
        self._draw_preview()

    def _on_style_saved(self, style) -> None:
        if self.on_style_saved is not None:
            self.on_style_saved(style)

    def _bind_preview_style_drag(self, canvas: tk.Canvas) -> None:
        canvas.bind("<ButtonPress-1>", lambda event, target=canvas: self._on_preview_style_press(event, target))
        canvas.bind("<B1-Motion>", lambda event, target=canvas: self._on_preview_style_drag(event, target))
        canvas.bind("<ButtonRelease-1>", lambda event, target=canvas: self._on_preview_style_release(event, target))
        canvas.bind("<Motion>", lambda event, target=canvas: self._on_preview_style_motion(event, target))

    def _style_drag_ready(self) -> bool:
        return bool(self._style_open and self.style_panel is not None and not self.style_panel._closed)

    def _on_preview_style_press(self, event, canvas: tk.Canvas):
        if not self._style_drag_ready():
            return None
        if self.style_panel.preview_press(canvas, event.x, event.y):
            return "break"
        return None

    def _on_preview_style_drag(self, event, canvas: tk.Canvas):
        if not self._style_drag_ready():
            return None
        if self.style_panel.preview_drag(canvas, event.x, event.y):
            return "break"
        return None

    def _on_preview_style_release(self, event, canvas: tk.Canvas):
        if self.style_panel is None:
            return None
        if self.style_panel.preview_release():
            return "break"
        return None

    def _on_preview_style_motion(self, event, canvas: tk.Canvas):
        if not self._style_drag_ready():
            canvas.configure(cursor="")
            return None
        canvas.configure(cursor=self.style_panel.preview_cursor(canvas, event.x, event.y))
        return None

    def _resize_for_panel(self) -> None:
        self.win.update_idletasks()
        left, top, right, bottom = work_area()
        avail_w = right - left
        if self._style_open:
            need = _PREVIEW_MIN + self._style_width + _RAIL_W + _SPLIT_W + 24
        elif self._subtitle_open:
            need = _PREVIEW_MIN + self._side_width + _RAIL_W + _SPLIT_W + 24
        else:
            need = 1280
        need = min(max(need, 1280), max(720, avail_w - 32))
        width = self.win.winfo_width()
        height = self.win.winfo_height()
        x = self.win.winfo_x()
        y = self.win.winfo_y()
        if width < need:
            width = need
        if x + width > right - 8:
            x = max(left + 8, right - 8 - width)
        self.win.geometry(f"{width}x{height}+{x}+{y}")
        if self._panel_open():
            self._apply_panel_width(self._active_panel_width())

    def _enable_window_maximize(self) -> None:
        self.win.resizable(True, True)
        self.win.update_idletasks()
        try:
            hwnd = ctypes.windll.user32.GetParent(self.win.winfo_id()) or self.win.winfo_id()
            style = ctypes.windll.user32.GetWindowLongW(hwnd, -16)
            style |= 0x00010000 | 0x00020000 | 0x00040000
            ctypes.windll.user32.SetWindowLongW(hwnd, -16, style)
            ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
        except Exception:
            pass

    def focus(self) -> None:
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()

    def close(self) -> None:
        if self._exporting:
            if not messagebox.askyesno("剪輯尚未完成", "正在輸出剪輯。要停止並關閉嗎？", parent=self.win):
                return
            self._stop_export.set()
        if self.style_panel is not None and self.style_panel.is_dirty():
            if not messagebox.askyesno("字幕樣式尚未儲存", "關閉後會回到上次儲存的字幕樣式。要關閉嗎？", parent=self.win):
                return
        self._closed = True
        self._playing = False
        if self._play_job is not None:
            try:
                self.win.after_cancel(self._play_job)
            except tk.TclError:
                pass
        self.player.close()
        self._close_preview_window()
        self._unbind_shortcuts()
        if self.style_panel is not None:
            self.style_panel.close()
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        work = self._work_frame.parent
        for path in work.glob("*"):
            path.unlink(missing_ok=True)
        try:
            work.rmdir()
        except OSError:
            pass

    def _ui(self, callback) -> None:
        if self._closed:
            return
        try:
            self.win.after(0, callback)
        except (tk.TclError, RuntimeError):
            pass

    def _current_style_dict(self) -> dict | None:
        if self.style_panel is None:
            return None
        try:
            return self.style_panel.current_style().to_dict()
        except (tk.TclError, TypeError, ValueError):
            return None

    def _edit_state(self) -> tuple:
        copied = [Cue(cue.start, cue.end, cue.text, cue.translated) for cue in self.cues]
        return (
            list(self.clips),
            list(self.drops),
            copied,
            self.cue_index,
            self.clip_index,
            self.drop_index,
            self._current_style_dict(),
        )

    def _snapshot_style(self, previous_style: dict | None) -> None:
        state = list(self._edit_state())
        if previous_style is not None:
            state[-1] = previous_style
        self._undo.append(tuple(state))
        if len(self._undo) > 40:
            self._undo.pop(0)
        self._redo.clear()

    def _apply_edit_state(self, state: tuple) -> None:
        clips, drops, cues, index, clip_index, drop_index = state[:6]
        style = state[6] if len(state) > 6 else None
        self._set_clips(clips, clip_index, drops, drop_index)
        self.cues = cues
        self.cue_index = index if cues else -1
        self._cue_edit_open = False
        if style is not None and self.style_panel is not None:
            self.style_panel.apply_style_dict(style)
        self._refresh_keep_label()
        self._reload_cue_list()
        self._show_cue_fields()
        self._paint_timeline()
        self._update_caption()

    def _snapshot(self) -> None:
        self._undo.append(self._edit_state())
        if len(self._undo) > 40:
            self._undo.pop(0)
        self._redo.clear()

    def _undo_last(self) -> None:
        if not self._undo:
            self.status.set("沒有上一動。")
            return
        self._redo.append(self._edit_state())
        self._apply_edit_state(self._undo.pop())
        self.status.set("已回到上一動。")

    def _redo_last(self) -> None:
        if not self._redo:
            self.status.set("沒有下一動。")
            return
        self._undo.append(self._edit_state())
        self._apply_edit_state(self._redo.pop())
        self.status.set("已前往下一動。")

    def _set_clips(
        self,
        clips: list[tuple[float, float]],
        clip_index: int | None = None,
        drops: list[tuple[float, float]] | None = None,
        drop_index: int | None = None,
    ) -> None:
        self.clips = list(clips)
        self.keeps = list(self.clips)
        if drops is not None:
            self.drops = list(drops)
        if drop_index is not None and 0 <= drop_index < len(self.drops):
            self.drop_index = drop_index
            self.clip_index = -1
            return
        self.drop_index = -1
        if not self.clips:
            self.clip_index = -1
            return
        if clip_index is None:
            found = clip_index_at(self.clips, self.playhead)
            self.clip_index = 0 if found is None else found
            return
        if clip_index < 0:
            self.clip_index = -1
            return
        self.clip_index = min(max(clip_index, 0), len(self.clips) - 1)

    def _refresh_clip_btn(self) -> None:
        if not hasattr(self, "clip_btn"):
            return
        if self.drop_index >= 0:
            self.clip_btn.configure(text="復原這一段", tooltip="Delete")
        else:
            self.clip_btn.configure(text="刪除這一段", tooltip="Delete")

    def _refresh_mark_label(self) -> None:
        self._refresh_clip_btn()
        if 0 <= self.drop_index < len(self.drops):
            start, end = self.drops[self.drop_index]
            self.mark_label.set(
                f"目前選已刪除的片段，{format_edit_time(start)} 到 {format_edit_time(end)}。"
            )
            return
        if self.clip_index < 0 or self.clip_index >= len(self.clips):
            self.mark_label.set("把播放位置移到要切開的地方，按「切一刀」。再點選某一段刪除。")
            return
        start, end = self.clips[self.clip_index]
        self.mark_label.set(
            f"目前選第 {self.clip_index + 1} 段，{format_edit_time(start)} 到 {format_edit_time(end)}。"
        )

    def _select_at(self, stamp: float) -> None:
        found = clip_index_at(self.clips, stamp)
        if found is not None:
            self.clip_index = found
            self.drop_index = -1
            self._refresh_mark_label()
            return
        dropped = clip_index_at(self.drops, stamp)
        if dropped is not None:
            self.drop_index = dropped
            self.clip_index = -1
            self._refresh_mark_label()

    def _refresh_keep_label(self) -> None:
        kept = ranges_duration(self.clips)
        if is_full_keep(self.clips, self.duration) and len(self.clips) == 1:
            self.keep_label.set(f"目前保留整支，長度 {format_edit_time(self.duration)}。")
            self._refresh_mark_label()
            return
        dropped = ranges_duration(self.drops)
        extra = f"已刪除 {len(self.drops)} 段，合計 {format_edit_time(dropped)}。" if self.drops else "深色是會剪掉的部分。"
        self.keep_label.set(f"目前 {len(self.clips)} 段，合計 {format_edit_time(kept)}。{extra}")
        self._refresh_mark_label()

    def _split_at_playhead(self) -> None:
        if clip_index_at(self.clips, self.playhead) is None:
            return
        try:
            self._snapshot()
            clips = split_clip_at(self.clips, self.playhead, self.duration)
        except Exception as exc:
            if self._undo:
                self._undo.pop()
            messagebox.showwarning("提示", str(exc), parent=self.win)
            return
        self._set_clips(clips)
        self._refresh_keep_label()
        self._paint_timeline()
        self.status.set("已在目前位置切開。點選某一段後，可按「刪除這一段」。")

    def _clip_action(self) -> None:
        if self.drop_index >= 0:
            self._restore_selected_drop()
            return
        self._delete_selected_clip()

    def _delete_selected_clip(self) -> None:
        index = self.clip_index
        if index < 0:
            found = clip_index_at(self.clips, self.playhead)
            if found is None:
                messagebox.showwarning("提示", "請先在影軌上點選要刪除的那一段。", parent=self.win)
                return
            index = found
        try:
            self._snapshot()
            start, end = self.clips[index]
            clips = delete_clip_at(self.clips, index)
            drops = insert_range(self.drops, start, end)
        except Exception as exc:
            if self._undo:
                self._undo.pop()
            messagebox.showwarning("提示", str(exc), parent=self.win)
            return
        next_index = min(index, len(clips) - 1)
        self._set_clips(clips, next_index, drops, -1)
        start, _end = clips[next_index]
        self._refresh_keep_label()
        self._seek(start)
        self.status.set("已刪除這一段。播放時會跳過剪掉的部分。")

    def _restore_selected_drop(self) -> None:
        index = self.drop_index
        if index < 0 or index >= len(self.drops):
            messagebox.showwarning("提示", "請先在影軌上點選要復原的已刪除片段。", parent=self.win)
            return
        try:
            self._snapshot()
            start, end = self.drops[index]
            drops = remove_range_at(self.drops, index, "請先在影軌上點選要復原的已刪除片段。")
            clips = insert_range(self.clips, start, end)
        except Exception as exc:
            if self._undo:
                self._undo.pop()
            messagebox.showwarning("提示", str(exc), parent=self.win)
            return
        found = clip_index_at(clips, start)
        self._set_clips(clips, 0 if found is None else found, drops, -1)
        self._refresh_keep_label()
        self._seek(start)
        self.status.set("已復原這一段。")

    def _reset_keeps(self) -> None:
        self._snapshot()
        self._set_clips([(0.0, self.duration)], 0, [], -1)
        self._refresh_keep_label()
        self._paint_timeline()
        self.status.set("已重設成保留整支影片。")

    def _view_span(self) -> float:
        return max(0.2, self.view_end - self.view_start)

    def _time_to_x(self, stamp: float, width: int) -> float:
        return (stamp - self.view_start) / self._view_span() * width

    def _x_to_time(self, x: float, width: int) -> float:
        ratio = min(1.0, max(0.0, x / max(width, 1)))
        return self.view_start + ratio * self._view_span()

    def _ensure_playhead_visible(self) -> None:
        span = self._view_span()
        if self.playhead < self.view_start or self.playhead > self.view_end:
            self.view_start = max(0.0, self.playhead - span * 0.2)
            self.view_end = min(self.duration, self.view_start + span)
            self.view_start = max(0.0, self.view_end - span)

    def _on_timeline_press(self, event) -> None:
        stamp = self._x_to_time(event.x, self.timeline.winfo_width())
        self._drag_origin = stamp
        cue = self._cue_at(stamp)
        if cue is not None and event.y >= 70:
            self.cue_index = cue
            if not self._subtitle_open:
                self._toggle_subtitle_panel()
            self._reload_cue_list()
            self._show_cue_fields()
        if event.y < 70:
            self._select_at(stamp)
        self._drag_mode = "seek"
        self._seek(stamp)

    def _on_timeline_drag(self, event) -> None:
        stamp = self._x_to_time(event.x, self.timeline.winfo_width())
        if event.y < 70:
            self._select_at(stamp)
        self._seek(stamp)

    def _on_timeline_release(self, _event=None) -> None:
        self._drag_mode = None

    def _on_timeline_wheel(self, event) -> str:
        width = max(self.timeline.winfo_width(), 1)
        anchor = self._x_to_time(event.x, width)
        span = self._view_span()
        factor = 0.8 if event.delta > 0 else 1.25
        new_span = min(self.duration, max(1.0, span * factor))
        ratio = 0 if span <= 0 else (anchor - self.view_start) / span
        self.view_start = max(0.0, anchor - new_span * ratio)
        self.view_end = min(self.duration, self.view_start + new_span)
        self.view_start = max(0.0, self.view_end - new_span)
        self._paint_timeline()
        return "break"

    def _cue_at(self, stamp: float) -> int | None:
        for index, cue in enumerate(self.cues):
            if cue_covers(cue, stamp):
                return index
        return None

    def _nudge(self, delta: float) -> None:
        self._seek(self.playhead + delta)

    def _shift_cue(self, delta: int) -> None:
        if self.style_panel is not None:
            self.style_panel._shift_cue(delta)
            return
        if not self.cues:
            return
        index = self.cue_index if 0 <= self.cue_index < len(self.cues) else 0
        self._select_cue(index + delta)

    def _set_time_field(self, stamp: float) -> None:
        self._time_syncing = True
        self.time_text.set(format_edit_time(stamp))
        self._time_syncing = False

    def _time_part_range(self, entry=None) -> tuple[int, int, float]:
        if entry is None:
            entry = self.time_field.entry
        cursor = int(entry.index("insert"))
        if cursor <= 2:
            return 0, 2, 3600.0
        if cursor <= 5:
            return 3, 5, 60.0
        if cursor <= 8:
            return 6, 8, 1.0
        return 9, 12, 0.001

    def _select_time_part(self, entry=None) -> None:
        if entry is None:
            entry = self.time_field.entry
        start, end, _unit = self._time_part_range(entry)
        entry.selection_range(start, end)
        entry.icursor(end)

    def _apply_time_field(self) -> bool:
        try:
            stamp = parse_edit_time(self.time_text.get())
        except ValueError:
            return False
        clamped = min(self.duration, max(0.0, stamp))
        if abs(clamped - self.playhead) > 0.0005:
            self._seek(clamped)
        if abs(clamped - stamp) > 0.0005:
            self._set_time_field(clamped)
            self._select_time_part()
        return True

    def _on_time_focus_in(self, _event=None) -> None:
        self._time_editing = True
        if self._playing:
            self._pause()
        self.win.after_idle(self._select_time_part)

    def _on_time_focus_out(self, _event=None) -> None:
        self._time_editing = False
        if not self._apply_time_field():
            self._set_time_field(self.playhead)
        else:
            self._set_time_field(self.playhead)

    def _on_time_typed(self, _event=None) -> None:
        if self._time_syncing:
            return
        self._apply_time_field()

    def _on_time_arrow(self, event) -> str:
        delta = 1 if event.keysym == "Up" else -1
        _start, _end, unit = self._time_part_range()
        try:
            current = parse_edit_time(self.time_text.get())
        except ValueError:
            current = self.playhead
        self._seek(current + delta * unit)
        self._set_time_field(self.playhead)
        self._select_time_part()
        return "break"

    def _on_left_key(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        if self._text_widget(event.widget):
            return None
        self._nudge(-1)
        return "break"

    def _on_right_key(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        if self._text_widget(event.widget):
            return None
        self._nudge(1)
        return "break"

    def _on_shift_left_key(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        if self._text_widget(event.widget):
            return None
        self._nudge(-5)
        return "break"

    def _on_shift_right_key(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        if self._text_widget(event.widget):
            return None
        self._nudge(10)
        return "break"

    def _in_keep(self, stamp: float) -> bool:
        return any(start <= stamp < end or abs(stamp - end) < 0.001 for start, end in self.keeps)

    def _next_keep_start(self, stamp: float) -> float | None:
        for start, end in self.keeps:
            if end <= stamp + 0.001:
                continue
            if start >= stamp:
                return start
            return stamp
        return None

    def _seek(self, stamp: float) -> None:
        self.playhead = min(self.duration, max(0.0, float(stamp)))
        self._select_at(self.playhead)
        self._ensure_playhead_visible()
        self._update_time_label()
        self._paint_timeline()
        self._update_caption()
        self._sync_cue_to_playhead()
        if self._player_ok:
            self.player.seek(self.playhead)
            if self._playing:
                self.player.play()
        self._show_still()

    def _toggle_play(self) -> None:
        if self._playing:
            self._pause()
        else:
            self._play()

    def _owns_event(self, event) -> bool:
        if self._closed or event is None:
            return False
        widget = getattr(event, "widget", None)
        current = widget
        seen: set[int] = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if current is self.win or current is self._preview_win:
                return True
            try:
                current = current.master
            except (tk.TclError, AttributeError):
                return False
        return False

    def _text_widget(self, widget) -> bool:
        return isinstance(widget, (tk.Entry, tk.Text, ttk.Entry, ttk.Combobox))

    def _typing(self) -> bool:
        try:
            widget = self.win.focus_get()
        except tk.TclError:
            return False
        return self._text_widget(widget)

    def _bind_shortcuts(self) -> None:
        pairs = (
            ("<space>", self._on_space),
            ("<Left>", self._on_left_key),
            ("<Right>", self._on_right_key),
            ("<Shift-Left>", self._on_shift_left_key),
            ("<Shift-Right>", self._on_shift_right_key),
            ("<Control-z>", self._on_undo_key),
            ("<Control-Z>", self._on_undo_key),
            ("<Control-y>", self._on_redo_key),
            ("<Control-Y>", self._on_redo_key),
            ("<Control-Shift-Z>", self._on_redo_key),
            ("<Control-Shift-z>", self._on_redo_key),
            ("<KeyPress-c>", self._on_cut_key),
            ("<KeyPress-C>", self._on_cut_key),
            ("<Delete>", self._on_delete_key),
            ("<Home>", self._on_home_key),
            ("<End>", self._on_end_key),
            ("<FocusIn>", self._on_field_focus_in),
            ("<Button-1>", self._on_editor_click),
        )
        self._shortcut_seqs = []
        for seq, handler in pairs:
            self.win.bind_all(seq, handler)
            self._shortcut_seqs.append(seq)

    def _unbind_shortcuts(self) -> None:
        for seq in getattr(self, "_shortcut_seqs", []):
            try:
                self.win.unbind_all(seq)
            except tk.TclError:
                pass
        self._shortcut_seqs = []

    def _prepare_field_undo(self, root: tk.Misc) -> None:
        for child in root.winfo_children():
            if isinstance(child, (tk.Entry, ttk.Entry, ttk.Combobox)):
                self._ensure_entry_undo(child)
            elif isinstance(child, tk.Text):
                child.configure(undo=True, maxundo=-1, autoseparators=True)
            self._prepare_field_undo(child)

    def _ensure_entry_undo(self, entry) -> None:
        if getattr(entry, "_undo_ready", False):
            return
        entry._undo_ready = True
        entry._undo_stack = [entry.get()]
        entry._undo_index = 0
        entry._undo_lock = False
        entry.bind("<FocusIn>", lambda _e, widget=entry: self._reset_entry_undo(widget), add="+")
        entry.bind("<KeyRelease>", lambda _e, widget=entry: self._record_entry_undo(widget), add="+")

    def _reset_entry_undo(self, entry) -> None:
        try:
            entry._undo_stack = [entry.get()]
            entry._undo_index = 0
        except tk.TclError:
            pass

    def _record_entry_undo(self, entry) -> None:
        if getattr(entry, "_undo_lock", False):
            return
        try:
            value = entry.get()
        except tk.TclError:
            return
        stack = getattr(entry, "_undo_stack", [value])
        index = int(getattr(entry, "_undo_index", 0))
        if stack and stack[index] == value:
            return
        entry._undo_stack = stack[: index + 1] + [value]
        entry._undo_index = index + 1

    def _apply_entry_undo_value(self, entry, value: str) -> None:
        entry._undo_lock = True
        try:
            entry.delete(0, "end")
            entry.insert(0, value)
        finally:
            entry._undo_lock = False
        if hasattr(self, "time_field") and entry is self.time_field.entry:
            self._on_time_typed()

    def _undo_entry(self, entry) -> None:
        self._ensure_entry_undo(entry)
        if entry._undo_index <= 0:
            return
        entry._undo_index -= 1
        self._apply_entry_undo_value(entry, entry._undo_stack[entry._undo_index])

    def _redo_entry(self, entry) -> None:
        self._ensure_entry_undo(entry)
        if entry._undo_index >= len(entry._undo_stack) - 1:
            return
        entry._undo_index += 1
        self._apply_entry_undo_value(entry, entry._undo_stack[entry._undo_index])

    def _on_editor_click(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        try:
            top = event.widget.winfo_toplevel()
        except tk.TclError:
            return None
        if top is not self.win and top is not self._preview_win:
            return None
        if self._text_widget(event.widget):
            return None
        try:
            self.win.focus_set()
        except tk.TclError:
            pass
        return None

    def _on_field_focus_in(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        widget = event.widget
        if isinstance(widget, (tk.Entry, ttk.Entry, ttk.Combobox)):
            self._ensure_entry_undo(widget)
            self._reset_entry_undo(widget)
        return None

    def _on_space(self, event) -> str | None:
        if not self._owns_event(event):
            return None
        if self._text_widget(event.widget):
            return None
        self._toggle_play()
        return "break"

    def _on_undo_key(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        widget = event.widget
        if isinstance(widget, tk.Text):
            try:
                widget.edit_undo()
            except tk.TclError:
                pass
            return "break"
        if isinstance(widget, (tk.Entry, ttk.Entry, ttk.Combobox)):
            self._undo_entry(widget)
            return "break"
        self._undo_last()
        return "break"

    def _on_redo_key(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        widget = event.widget
        if isinstance(widget, tk.Text):
            try:
                widget.edit_redo()
            except tk.TclError:
                pass
            return "break"
        if isinstance(widget, (tk.Entry, ttk.Entry, ttk.Combobox)):
            self._redo_entry(widget)
            return "break"
        self._redo_last()
        return "break"

    def _on_cut_key(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        if self._text_widget(event.widget):
            return None
        self._split_at_playhead()
        return "break"

    def _on_delete_key(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        if self._text_widget(event.widget):
            return None
        self._clip_action()
        return "break"

    def _on_home_key(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        if self._text_widget(event.widget):
            return None
        self._seek(0)
        return "break"

    def _on_end_key(self, event=None) -> str | None:
        if not self._owns_event(event):
            return None
        if self._text_widget(event.widget):
            return None
        self._seek(self.duration)
        return "break"

    def _finish_time_edit(self) -> None:
        if not self._time_editing:
            return
        self._time_editing = False
        if not self._apply_time_field():
            self._set_time_field(self.playhead)
        try:
            focused = self.win.focus_get()
        except tk.TclError:
            focused = None
        if focused is self.time_field.entry:
            self.win.focus_set()

    def _play(self) -> None:
        self._finish_time_edit()
        if not self._in_keep(self.playhead):
            nxt = self._next_keep_start(self.playhead)
            if nxt is None:
                self.status.set("後面沒有保留的片段。")
                return
            self._seek(nxt)
        self._playing = True
        self.play_btn.config(text="暫停")
        self._sync_preview_play_btn()
        if self._player_ok:
            self.player.seek(self.playhead)
            self.player.play()

    def _pause(self) -> None:
        self._playing = False
        self.play_btn.config(text="播放")
        self._sync_preview_play_btn()
        if self._player_ok:
            self.player.pause()
            self.playhead = min(self.duration, max(0.0, self.player.position()))
        self._select_at(self.playhead)
        self._update_time_label()
        self._paint_timeline()
        self._show_still()

    def _tick_preview(self) -> None:
        if self._closed:
            return
        if self._playing:
            if self._player_ok:
                self.playhead = min(self.duration, max(0.0, self.player.position()))
            if self.playhead >= self.duration - 0.04:
                self._pause()
            elif not self._in_keep(self.playhead):
                nxt = self._next_keep_start(self.playhead)
                if nxt is None:
                    self._pause()
                else:
                    self._seek(nxt)
                    if self._player_ok:
                        self.player.play()
            else:
                self._select_at(self.playhead)
                self._ensure_playhead_visible()
                self._update_time_label()
                self._paint_timeline()
                self._update_caption()
                self._sync_cue_to_playhead()
                self._draw_preview()
        else:
            self._draw_preview()
        self._play_job = self.win.after(33, self._tick_preview)

    def _update_time_label(self) -> None:
        self.duration_text.set(f"/ {format_edit_time(self.duration)}")
        if self._playing or not self._time_editing:
            self._set_time_field(self.playhead)

    def _paint_timeline(self) -> None:
        canvas = self.timeline
        canvas.delete("all")
        width = max(canvas.winfo_width(), 1)
        canvas.create_rectangle(0, 0, width, 22, fill="#111827", outline="")
        span = self._view_span()
        step = 1.0
        if span > 600:
            step = 60
        elif span > 180:
            step = 30
        elif span > 60:
            step = 10
        elif span > 20:
            step = 5
        while step < span and (step / span) * width < 72:
            step *= 2
        tick = (int(self.view_start / step) + 1) * step
        last_label_x = -999.0
        while tick < self.view_end:
            x = self._time_to_x(tick, width)
            canvas.create_line(x, 12, x, 22, fill="#64748B")
            if x - last_label_x >= 72:
                canvas.create_text(x + 3, 10, text=format_edit_time(tick)[:8], fill="#94A3B8", font=(FONT, 7), anchor="w")
                last_label_x = x
            tick += step

        canvas.create_rectangle(0, 28, width, 68, fill=_TRACK_BG, outline="")
        for index, (start, end) in enumerate(self.drops):
            if end < self.view_start or start > self.view_end:
                continue
            x1 = self._time_to_x(max(start, self.view_start), width)
            x2 = self._time_to_x(min(end, self.view_end), width)
            if x2 - x1 > 3:
                x1 += 1
                x2 -= 1
            canvas.create_rectangle(x1, 32, x2, 64, fill=_DROP, outline="")
            if index == self.drop_index:
                canvas.create_rectangle(x1, 32, x2, 64, fill="", outline="#F8FAFC", width=2)
        for index, (start, end) in enumerate(self.clips):
            if end < self.view_start or start > self.view_end:
                continue
            x1 = self._time_to_x(max(start, self.view_start), width)
            x2 = self._time_to_x(min(end, self.view_end), width)
            if x2 - x1 > 3:
                x1 += 1
                x2 -= 1
            color = _CLIP_ON if index == self.clip_index else _KEEP
            canvas.create_rectangle(x1, 32, x2, 64, fill=color, outline="")

        canvas.create_rectangle(0, 74, width, 110, fill="#111827", outline="")
        for index, cue in enumerate(self.cues):
            if cue.end < self.view_start or cue.start > self.view_end:
                continue
            x1 = self._time_to_x(max(cue.start, self.view_start), width)
            x2 = max(x1 + 2, self._time_to_x(min(cue.end, self.view_end), width))
            color = _CUE_ON if index == self.cue_index else _CUE
            canvas.create_rectangle(x1, 80, x2, 104, fill=color, outline="")

        play_x = self._time_to_x(self.playhead, width)
        canvas.create_line(play_x, 0, play_x, 118, fill=_PLAYHEAD, width=2)

    def _show_still(self) -> None:
        if self._player_ok:
            self._draw_preview()
            return
        if self.info["audio_only"]:
            self._draw_preview()
            return

        def worker():
            dest = self._work_frame
            try:
                extract_frame(self.media, self.playhead, dest)
                self._fallback_frame = dest
            except Exception:
                return
            self._ui(self._draw_preview)

        threading.Thread(target=worker, daemon=True).start()

    def _open_preview_window(self) -> None:
        if self._preview_win is not None:
            try:
                if self._preview_win.winfo_exists():
                    self._preview_win.deiconify()
                    self._preview_win.lift()
                    self._preview_win.focus_force()
                    self._draw_preview()
                    return
            except tk.TclError:
                pass
            self._preview_win = None
            self._preview_canvas = None
        win = tk.Toplevel(self.win)
        win.title("預覽")
        win.configure(bg=_ED_BG)
        win.minsize(480, 320)
        bar = tk.Frame(win, bg=ED_CARD, highlightbackground=_ED_LINE, highlightthickness=1)
        bar.pack(fill="x", side="bottom")
        bar_inner = tk.Frame(bar, bg=ED_CARD)
        bar_inner.pack(fill="x", padx=12, pady=8)
        self._preview_play_btn = _dark_btn(
            bar_inner, "播放", command=self._toggle_play, variant="primary", tooltip="空白鍵",
        )
        self._preview_play_btn.pack(side="left")
        tk.Label(
            bar_inner, textvariable=self.time_text, font=("Consolas", 10), bg=ED_CARD, fg=_ED_TEXT,
        ).pack(side="left", padx=(12, 4))
        tk.Label(
            bar_inner, textvariable=self.duration_text, font=(FONT, 10), bg=ED_CARD, fg=_ED_MUTED,
        ).pack(side="left")
        _dark_btn(bar_inner, "關閉", command=self._close_preview_window).pack(side="right")
        preview_box = tk.Frame(win, bg="#070B12", highlightbackground=_ED_LINE, highlightthickness=1)
        preview_box.pack(fill="both", expand=True, padx=10, pady=10)
        canvas = tk.Canvas(preview_box, bg="#070B12", highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        canvas.bind("<Configure>", lambda _e: self._draw_preview())
        self._bind_preview_style_drag(canvas)
        win.protocol("WM_DELETE_WINDOW", self._close_preview_window)
        self._preview_win = win
        self._preview_canvas = canvas
        center_window(win, 960, 580)
        self._sync_preview_play_btn()
        self._draw_preview()

    def _close_preview_window(self) -> None:
        win = self._preview_win
        self._preview_win = None
        self._preview_canvas = None
        self._preview_photo = None
        self._preview_play_btn = None
        if win is None:
            return
        try:
            win.destroy()
        except tk.TclError:
            pass

    def _sync_preview_play_btn(self) -> None:
        btn = self._preview_play_btn
        if btn is None:
            return
        try:
            if btn.winfo_exists():
                btn.config(text="暫停" if self._playing else "播放")
        except tk.TclError:
            self._preview_play_btn = None

    def _draw_preview(self) -> None:
        if self._closed:
            return
        frame = None
        if self._player_ok and not self.info["audio_only"]:
            frame, serial = self.player.frame()
            if frame is not None:
                self._frame_serial = serial
        self._photo = self._draw_preview_on(self.canvas, frame, allow_upscale=False)
        if self._preview_canvas is not None:
            try:
                if self._preview_canvas.winfo_exists():
                    self._preview_photo = self._draw_preview_on(
                        self._preview_canvas, frame, allow_upscale=True,
                    )
            except tk.TclError:
                self._preview_win = None
                self._preview_canvas = None
                self._preview_photo = None
                self._preview_play_btn = None

    def _draw_preview_on(self, canvas: tk.Canvas, frame, allow_upscale: bool):
        canvas_w = max(canvas.winfo_width(), 1)
        canvas_h = max(canvas.winfo_height(), 1)
        if self.info["audio_only"]:
            canvas.delete("all")
            canvas.create_text(canvas_w / 2, canvas_h / 2, text="聲音檔", fill="#E5E7EB", font=(FONT, 18, "bold"))
            self._draw_preview_captions(canvas, 0, 0, canvas_w, canvas_h)
            return None
        photo = None
        if frame is not None:
            photo = _rgb_photo(frame, canvas_w, canvas_h, allow_upscale=allow_upscale)
        elif self._fallback_frame and Path(self._fallback_frame).is_file():
            try:
                photo = tk.PhotoImage(file=str(self._fallback_frame))
            except tk.TclError:
                photo = None
        if photo is None:
            return None
        canvas.delete("all")
        canvas.create_image(canvas_w // 2, canvas_h // 2, image=photo)
        photo_w = max(photo.width(), 1)
        photo_h = max(photo.height(), 1)
        origin_x = canvas_w // 2 - photo_w // 2
        origin_y = canvas_h // 2 - photo_h // 2
        self._draw_preview_captions(canvas, origin_x, origin_y, photo_w, photo_h)
        return photo

    def _draw_preview_captions(
        self, canvas: tk.Canvas, origin_x: float, origin_y: float, video_w: int, video_h: int,
    ) -> None:
        if self.style_panel is not None and self.cues:
            self.style_panel.draw_on_preview(
                canvas, origin_x, origin_y, video_w, video_h, self.cues, self.playhead,
            )
            return
        video_bottom = origin_y + video_h
        self._draw_caption_overlay(canvas, origin_x + video_w / 2, video_bottom, max(80, video_w - 32))

    def _current_caption(self) -> str:
        for cue in self.cues:
            if cue_covers(cue, self.playhead):
                return cue.text
        return ""

    def _draw_caption_overlay(self, canvas: tk.Canvas, cx: float, video_bottom: float, wrap: int) -> None:
        text = self._current_caption().strip()
        if not text:
            return
        font = (FONT, 14, "bold")
        y = video_bottom - 14
        for dx, dy in (
            (-2, 0), (2, 0), (0, -2), (0, 2),
            (-1, -1), (-1, 1), (1, -1), (1, 1),
        ):
            canvas.create_text(
                cx + dx, y + dy, text=text, fill="#111111", font=font,
                width=wrap, justify="center", anchor="s",
            )
        canvas.create_text(
            cx, y, text=text, fill="#FFFFFF", font=font,
            width=wrap, justify="center", anchor="s",
        )

    def _update_caption(self) -> None:
        self._draw_preview()

    def _cue_line(self, index: int, cue: Cue) -> str:
        preview = cue.text.replace("\n", " ")
        if len(preview) > 28:
            preview = preview[:28] + "…"
        return f"{index + 1:>4}  {format_ts(cue.start)[:8]}  {preview}"

    def _on_subtitle_wrap_configure(self, event=None) -> None:
        if event is not None and event.widget is not getattr(self, "_subtitle_wrap", None):
            return
        self._sync_subtitle_edit_height()

    def _sync_subtitle_edit_height(self) -> None:
        wrap = getattr(self, "_subtitle_wrap", None)
        scroll = getattr(self, "edit_scroll", None)
        list_wrap = getattr(self, "_cue_list_wrap", None)
        if wrap is None or scroll is None or list_wrap is None:
            return
        try:
            if not wrap.winfo_exists():
                return
            wrap.update_idletasks()
            wrap_h = wrap.winfo_height()
            if wrap_h <= 1:
                return
            hint = getattr(self, "side_hint", None)
            if hint is not None and hint.winfo_ismapped():
                head_h = hint.winfo_rooty() - wrap.winfo_rooty() + hint.winfo_height() + 8
            else:
                head_h = max(list_wrap.winfo_y(), 64)
            available = wrap_h - max(head_h, 0) - 4
            if available <= 1:
                return
            edit_need = max(scroll._content_height(), 1)
            if available >= edit_need + _CUE_LIST_MIN:
                edit_h = edit_need
            else:
                list_keep = max(_CUE_LIST_MIN, int(available * 0.42))
                list_keep = min(list_keep, max(_CUE_LIST_MIN, available - _EDIT_SCROLL_MIN))
                edit_h = max(80, available - list_keep)
            edit_h = min(edit_h, available - 48)
            if abs(scroll.canvas.winfo_height() - edit_h) > 1:
                scroll.canvas.configure(height=edit_h)
            scroll._sync_region()
        except tk.TclError:
            return

    def _overlap_flags(self) -> list[bool]:
        return cue_overlap_flags(self.cues)

    def _paint_cue_list(self) -> None:
        canvas = getattr(self, "cue_canvas", None)
        if canvas is None:
            return
        try:
            if not canvas.winfo_exists():
                return
        except tk.TclError:
            return
        canvas.delete("all")
        width = max(canvas.winfo_width(), 1)
        if not self.cues:
            canvas.create_text(10, 12, text="尚未載入字幕", fill=_ED_MUTED, font=(FONT, 9), anchor="w")
            canvas.configure(scrollregion=(0, 0, width, 28))
            return
        flags = self._overlap_flags()
        height = max(len(self.cues) * _CUE_ROW_H, 1)
        for index, cue in enumerate(self.cues):
            top = index * _CUE_ROW_H
            bottom = top + _CUE_ROW_H
            if index == self.cue_index:
                canvas.create_rectangle(0, top, width, bottom, fill=_CUE_ON_BG, outline="")
            if flags[index]:
                canvas.create_rectangle(
                    3, top + 2, width - 4, bottom - 2, outline=_OVERLAP_LINE, width=2,
                )
            canvas.create_text(
                10, top + _CUE_ROW_H / 2, text=self._cue_line(index, cue),
                fill=_ED_TEXT, font=(FONT, 9), anchor="w",
            )
        canvas.configure(scrollregion=(0, 0, width, height))

    def _see_cue(self, index: int) -> None:
        canvas = getattr(self, "cue_canvas", None)
        if canvas is None or not self.cues:
            return
        total = max(len(self.cues) * _CUE_ROW_H, 1)
        view_h = max(canvas.winfo_height(), 1)
        top = index * _CUE_ROW_H
        bottom = top + _CUE_ROW_H
        y0 = canvas.canvasy(0)
        y1 = y0 + view_h
        if top < y0:
            canvas.yview_moveto(top / total)
        elif bottom > y1:
            canvas.yview_moveto(max(0.0, (bottom - view_h) / total))

    def _on_cue_canvas_click(self, event) -> None:
        if not self.cues:
            return
        index = int(self.cue_canvas.canvasy(event.y) // _CUE_ROW_H)
        if 0 <= index < len(self.cues):
            self._select_cue(index)

    def _on_cue_canvas_wheel(self, event) -> str:
        if self.cues:
            self.cue_canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def _reload_cue_list(self) -> None:
        if not hasattr(self, "cue_canvas"):
            return
        self._paint_cue_list()
        if 0 <= self.cue_index < len(self.cues):
            self._see_cue(self.cue_index)

    def _show_cue_fields(self) -> None:
        if not hasattr(self, "cue_text"):
            return
        self._cue_fields_loading = True
        try:
            self.cue_text.configure(state="normal")
            self.cue_text.delete("1.0", "end")
            if not (0 <= self.cue_index < len(self.cues)):
                self.cue_start.set("")
                self.cue_end.set("")
                if not self.cues:
                    self.cue_text.configure(state="disabled")
                return
            cue = self.cues[self.cue_index]
            self.cue_start.set(format_edit_time(cue.start))
            self.cue_end.set(format_edit_time(cue.end))
            self.cue_text.insert("1.0", cue.text)
            self.cue_text.edit_reset()
        finally:
            self._cue_fields_loading = False

    def _editing_cue_fields(self) -> bool:
        try:
            focused = self.win.focus_get()
        except tk.TclError:
            return False
        if focused is getattr(self, "cue_text", None):
            return True
        start_entry = getattr(getattr(self, "cue_start_field", None), "entry", None)
        end_entry = getattr(getattr(self, "cue_end_field", None), "entry", None)
        return focused is start_entry or focused is end_entry

    def _cue_covers(self, index: int, stamp: float) -> bool:
        if not (0 <= index < len(self.cues)):
            return False
        cue = self.cues[index]
        return cue_covers(cue, stamp)

    def _select_cue(self, index: int) -> None:
        if not self.cues:
            return
        self._commit_cue_fields()
        self._cue_edit_open = False
        self.cue_index = max(0, min(len(self.cues) - 1, int(index)))
        if self._subtitle_open:
            self._reload_cue_list()
            self._show_cue_fields()
        self._seek(self.cues[self.cue_index].start)

    def _toggle_follow_playback(self) -> None:
        self._follow_playback = not self._follow_playback
        self._refresh_follow_btn()
        if self._follow_playback:
            self._sync_cue_to_playhead()

    def _refresh_follow_btn(self) -> None:
        btn = getattr(self, "follow_btn", None)
        if btn is None:
            return
        if self._follow_playback:
            btn.configure(variant="primary", tooltip="取消跟隨播放", painter=self._paint_follow_icon)
        else:
            btn.configure(variant="secondary", tooltip="跟隨播放", painter=self._paint_follow_icon)

    def _sync_stamp_btn_size(self, _event=None) -> None:
        field = getattr(self, "cue_start_field", None)
        if field is None:
            return
        try:
            height = int(field.winfo_height())
        except tk.TclError:
            return
        if height <= 1:
            return
        for btn in (getattr(self, "stamp_start_btn", None), getattr(self, "stamp_end_btn", None)):
            if btn is None:
                continue
            if int(getattr(btn, "_size", 0) or 0) != height:
                btn.set_size(height)

    def _paint_stamp_start(self, canvas, width, height, fg) -> None:
        cx, cy = width / 2, height / 2
        canvas.create_line(cx - 7, cy - 8, cx - 7, cy + 8, fill=fg, width=2)
        canvas.create_rectangle(cx - 7, cy - 4, cx + 8, cy + 4, outline=fg, width=2)

    def _paint_stamp_end(self, canvas, width, height, fg) -> None:
        cx, cy = width / 2, height / 2
        canvas.create_line(cx + 7, cy - 8, cx + 7, cy + 8, fill=fg, width=2)
        canvas.create_rectangle(cx - 8, cy - 4, cx + 7, cy + 4, outline=fg, width=2)

    def _sync_delete_cue_btn_size(self) -> None:
        btn = getattr(self, "split_btn", None)
        trash = getattr(self, "delete_cue_btn", None)
        if btn is None or trash is None:
            return
        try:
            height = int(btn.winfo_height())
        except tk.TclError:
            return
        if height <= 1:
            return
        if int(getattr(trash, "_size", 0) or 0) != height:
            trash.set_size(height)

    def _paint_delete_icon(self, canvas, width, height, fg) -> None:
        cx, cy = width / 2, height / 2
        canvas.create_line(cx - 7, cy - 5, cx + 7, cy - 5, fill=fg, width=2)
        canvas.create_line(cx - 3, cy - 8, cx + 3, cy - 8, fill=fg, width=2)
        canvas.create_line(cx - 3, cy - 8, cx - 3, cy - 5, fill=fg, width=2)
        canvas.create_line(cx + 3, cy - 8, cx + 3, cy - 5, fill=fg, width=2)
        canvas.create_rectangle(cx - 6, cy - 4, cx + 6, cy + 8, outline=fg, width=2)
        canvas.create_line(cx - 2, cy - 1, cx - 2, cy + 5, fill=fg, width=1)
        canvas.create_line(cx + 2, cy - 1, cx + 2, cy + 5, fill=fg, width=1)

    def _paint_follow_icon(self, canvas, width, height, fg) -> None:
        cx, cy = width / 2, height / 2
        if self._follow_playback:
            canvas.create_oval(cx - 9, cy - 5, cx - 1, cy + 5, outline=fg, width=2)
            canvas.create_oval(cx + 1, cy - 5, cx + 9, cy + 5, outline=fg, width=2)
            canvas.create_line(cx - 3, cy, cx + 3, cy, fill=fg, width=2)
            return
        canvas.create_oval(cx - 10, cy - 5, cx - 3, cy + 5, outline=fg, width=2)
        canvas.create_oval(cx + 3, cy - 5, cx + 10, cy + 5, outline=fg, width=2)
        canvas.create_line(cx - 2, cy - 6, cx + 2, cy + 6, fill=fg, width=2)

    def _sync_cue_to_playhead(self) -> None:
        if not self.cues or not self._follow_playback:
            return
        if self._cue_covers(self.cue_index, self.playhead):
            return
        for index, cue in enumerate(self.cues):
            if cue_covers(cue, self.playhead):
                if index != self.cue_index:
                    if self._editing_cue_fields():
                        return
                    self.cue_index = index
                    if self._subtitle_open:
                        self._paint_cue_list()
                        self._see_cue(index)
                        self._show_cue_fields()
                    self._paint_timeline()
                return

    def _require_cues(self) -> bool:
        if self.cues:
            return True
        messagebox.showwarning("提示", "請先選擇字幕檔。", parent=self.win)
        return False

    def _ensure_cue_edit_snapshot(self) -> None:
        if self._cue_edit_open:
            return
        self._snapshot()
        self._cue_edit_open = True

    def _restore_cue_times(self) -> None:
        if not (0 <= self.cue_index < len(self.cues)):
            return
        cue = self.cues[self.cue_index]
        self._cue_fields_loading = True
        try:
            self.cue_start.set(format_edit_time(cue.start))
            self.cue_end.set(format_edit_time(cue.end))
        finally:
            self._cue_fields_loading = False

    def _refresh_cue_preview(self) -> None:
        self._reload_cue_list()
        self._paint_timeline()
        self._update_caption()
        self.status.set("已更新這一句。儲存或輸出時才會寫入新檔。")

    def _commit_cue_text(self) -> bool:
        if self._cue_fields_loading or not self.cues or not (0 <= self.cue_index < len(self.cues)):
            return False
        if not hasattr(self, "cue_text"):
            return False
        text = self.cue_text.get("1.0", "end")
        body = (text or "").strip()
        cue = self.cues[self.cue_index]
        if not body or body == cue.text:
            return False
        try:
            self._ensure_cue_edit_snapshot()
            self.cues = replace_cue(self.cues, self.cue_index, cue.start, cue.end, body)
        except Exception:
            if self._cue_edit_open and self._undo:
                self._undo.pop()
                self._cue_edit_open = False
            return False
        self._refresh_cue_preview()
        return True

    def _commit_cue_times(self, restore_invalid: bool = True) -> bool:
        if self._cue_fields_loading or not self.cues or not (0 <= self.cue_index < len(self.cues)):
            return False
        cue = self.cues[self.cue_index]
        try:
            start = parse_edit_time(self.cue_start.get())
            end = parse_edit_time(self.cue_end.get())
            text = (self.cue_text.get("1.0", "end") or "").strip() or cue.text
            updated = replace_cue(self.cues, self.cue_index, start, end, text)
        except Exception:
            if restore_invalid:
                self._restore_cue_times()
            return False
        same = (
            abs(updated[self.cue_index].start - cue.start) < 0.0005
            and abs(updated[self.cue_index].end - cue.end) < 0.0005
            and updated[self.cue_index].text == cue.text
        )
        if same:
            self._restore_cue_times()
            return False
        self._ensure_cue_edit_snapshot()
        self.cues = updated
        self._restore_cue_times()
        self._refresh_cue_preview()
        return True

    def _commit_cue_fields(self) -> None:
        self._commit_cue_text()
        self._commit_cue_times(restore_invalid=True)
        if hasattr(self, "cue_text") and 0 <= self.cue_index < len(self.cues):
            body = (self.cue_text.get("1.0", "end") or "").strip()
            if not body:
                self._cue_fields_loading = True
                try:
                    self.cue_text.delete("1.0", "end")
                    self.cue_text.insert("1.0", self.cues[self.cue_index].text)
                    self.cue_text.edit_reset()
                finally:
                    self._cue_fields_loading = False

    def _on_cue_text_changed(self, _event=None) -> None:
        if self._cue_fields_loading:
            return
        self.win.after_idle(self._commit_cue_text)

    def _on_cue_text_blur(self, _event=None) -> None:
        self._commit_cue_fields()

    def _on_cue_time_blur(self, _event=None) -> str | None:
        self._commit_cue_times(restore_invalid=True)
        return None

    def _on_cue_time_focus_in(self, event=None) -> None:
        entry = getattr(event, "widget", None)
        if entry is None:
            return
        self.win.after_idle(lambda widget=entry: self._select_cue_time_part(widget))

    def _on_cue_time_click(self, event=None) -> None:
        entry = getattr(event, "widget", None)
        if entry is None:
            return
        self.win.after_idle(lambda widget=entry: self._select_cue_time_part(widget))

    def _select_cue_time_part(self, entry) -> None:
        try:
            if str(entry.cget("state")) == "disabled":
                return
            self._select_time_part(entry)
        except tk.TclError:
            pass

    def _on_cue_time_arrow(self, event) -> str:
        if not self.cues or not (0 <= self.cue_index < len(self.cues)):
            return "break"
        entry = event.widget
        start_entry = getattr(getattr(self, "cue_start_field", None), "entry", None)
        which_start = entry is start_entry
        var = self.cue_start if which_start else self.cue_end
        cue = self.cues[self.cue_index]
        fallback = cue.start if which_start else cue.end
        delta = 1 if event.keysym == "Up" else -1
        _part_start, _part_end, unit = self._time_part_range(entry)
        try:
            current = parse_edit_time(var.get())
        except ValueError:
            current = fallback
        var.set(format_edit_time(max(0.0, current + delta * unit)))
        self._commit_cue_times(restore_invalid=True)
        self._select_cue_time_part(entry)
        return "break"

    def _split_cue(self) -> None:
        if not self._require_cues():
            return
        self._commit_cue_fields()
        self._cue_edit_open = False
        try:
            self._snapshot()
            self.cues = split_cue_at(self.cues, self.cue_index, self.playhead)
        except Exception as exc:
            if self._undo:
                self._undo.pop()
            messagebox.showwarning("提示", str(exc), parent=self.win)
            return
        self._reload_cue_list()
        self._show_cue_fields()
        self._paint_timeline()
        self.status.set("已把這一句拆成兩句。")

    def _merge_cue(self) -> None:
        if not self._require_cues():
            return
        self._commit_cue_fields()
        self._cue_edit_open = False
        try:
            self._snapshot()
            self.cues = merge_cue_with_next(self.cues, self.cue_index)
        except Exception as exc:
            if self._undo:
                self._undo.pop()
            messagebox.showwarning("提示", str(exc), parent=self.win)
            return
        self._reload_cue_list()
        self._show_cue_fields()
        self._paint_timeline()
        self.status.set("已和下一句合併。")

    def _delete_cue(self) -> None:
        if not self._require_cues():
            return
        self._commit_cue_fields()
        self._cue_edit_open = False
        try:
            self._snapshot()
            self.cues = delete_cue(self.cues, self.cue_index)
        except Exception as exc:
            if self._undo:
                self._undo.pop()
            messagebox.showwarning("提示", str(exc), parent=self.win)
            return
        if self.cue_index >= len(self.cues):
            self.cue_index = len(self.cues) - 1
        self._reload_cue_list()
        self._show_cue_fields()
        self._paint_timeline()
        self._update_caption()
        self.status.set("已刪除這一句。")

    def _stamp_cue(self, which: str) -> None:
        if not self._require_cues() or not (0 <= self.cue_index < len(self.cues)):
            return
        if which == "start":
            self.cue_start.set(format_edit_time(self.playhead))
        else:
            self.cue_end.set(format_edit_time(self.playhead))
        self._commit_cue_times(restore_invalid=True)

    def _shift_all(self) -> None:
        if not self._require_cues():
            return
        self._commit_cue_fields()
        self._cue_edit_open = False
        try:
            delta = float(self.shift_text.get().strip().replace("，", ".").replace(",", "."))
        except ValueError:
            messagebox.showwarning("提示", "平移秒數請填數字，例如 0.5 或 -1.2。", parent=self.win)
            return
        self._snapshot()
        self.cues = shift_cues(self.cues, delta)
        if not self.cues:
            self.cue_index = -1
        elif self.cue_index >= len(self.cues):
            self.cue_index = len(self.cues) - 1
        self._reload_cue_list()
        self._show_cue_fields()
        self._paint_timeline()
        self._update_caption()
        self.status.set(f"已把字幕平移 {delta:g} 秒。")

    def _save_subtitle(self) -> None:
        if not self._require_cues():
            return
        self._commit_cue_fields()
        source = self.subtitle or self.media.with_suffix(".srt")
        dest = ask_save_subtitle(self.win, source)
        if dest is None:
            return
        try:
            save_edited_subtitle(dest, self.cues)
        except Exception as exc:
            messagebox.showerror("錯誤", str(exc), parent=self.win)
            return
        self.subtitle = dest
        if self.on_exported:
            self.on_exported(None, dest)
        note = "字幕已儲存。這份時間仍對應原影片。"
        if not is_full_keep(self.keeps, self.duration):
            note += "若也剪了影片，請改按「輸出剪輯」，才會產出對過時間的字幕。"
        self.status.set(note)
        messagebox.showinfo("完成", f"{note}\n\n{dest}", parent=self.win)

    def _stop_export(self) -> None:
        self._stop_export.set()
        self.status.set("正在停止輸出…")

    def _burn_style(self):
        panel = self.style_panel
        if panel is not None and not getattr(panel, "_closed", False):
            try:
                return panel.current_style()
            except (tk.TclError, TypeError, ValueError):
                pass
        if self.style_getter is not None:
            return self.style_getter()
        return load_subtitle_style()

    def _burn_size(self) -> str:
        if self.size_getter is not None:
            return match_burn_size(self.size_getter())
        return "source"

    def _export(self) -> None:
        if self._exporting:
            return
        if self.cues:
            self._commit_cue_fields()
        source = self.subtitle or self.media.with_suffix(".srt")
        choice = ask_edit_export(self.win, self.media, source if self.cues else None, bool(self.cues))
        if choice is None:
            return
        dest, subtitle_dest, burn = choice
        remapped = remap_cues(self.cues, self.keeps, self.duration) if self.cues else None
        self._pause()
        self._exporting = True
        self._stop_export.clear()
        self.export_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.status.set("正在輸出剪輯…")

        def report(message: str, _to_log: bool = True) -> None:
            self._ui(lambda m=message: self.status.set(m))

        def worker() -> None:
            media_out = None
            srt_out = None
            cut_path = None
            try:
                burn_now = bool(burn and remapped)
                cut_suffix = edited_media_suffix(self.media)
                cut_path = dest if not burn_now else dest.with_name(dest.stem + ".cut" + cut_suffix)
                media_out = export_edited_media(
                    self.media, self.keeps, cut_path, report, self._stop_export,
                )
                if remapped is not None and subtitle_dest is not None:
                    if remapped:
                        srt_out = save_edited_subtitle(subtitle_dest, remapped)
                    else:
                        report("剪輯後沒有剩下字幕，所以沒有另存字幕檔。")
                if burn_now and srt_out is not None:
                    report("正在把字幕壓進影片…")
                    media_out = mux_subtitle(
                        media_out,
                        srt_out,
                        report,
                        self._stop_export,
                        size=self._burn_size(),
                        style=self._burn_style(),
                        dest=dest,
                    )
            except Exception as exc:
                def fail(err=exc):
                    self._exporting = False
                    self.export_btn.config(state="normal")
                    self.stop_btn.config(state="disabled")
                    if isinstance(err, JobStopped) or is_stopped(err):
                        self.status.set("已停止輸出。")
                    else:
                        self.status.set("輸出失敗。")
                        messagebox.showerror("錯誤", str(err), parent=self.win)

                if cut_path is not None and dest is not None and Path(cut_path).resolve() != Path(dest).resolve():
                    Path(cut_path).unlink(missing_ok=True)
                self._ui(fail)
                return
            finally:
                if (
                    cut_path is not None
                    and media_out is not None
                    and Path(cut_path).exists()
                    and Path(cut_path).resolve() != Path(media_out).resolve()
                ):
                    Path(cut_path).unlink(missing_ok=True)

            def done():
                self._exporting = False
                self.export_btn.config(state="normal")
                self.stop_btn.config(state="disabled")
                if self.on_exported:
                    self.on_exported(media_out, srt_out)
                lines = [f"影片已儲存：\n{media_out}"]
                if srt_out:
                    lines.append(f"字幕已儲存：\n{srt_out}")
                if burn and srt_out:
                    lines.append("字幕已壓進影片。")
                self.status.set("剪輯完成。")
                messagebox.showinfo("完成", "\n\n".join(lines), parent=self.win)

            self._ui(done)

        threading.Thread(target=worker, daemon=True).start()
