"""第四步驟的剪輯視窗：預覽、影軌、右側字幕與字幕設定。"""

from __future__ import annotations

import ctypes
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ui_widgets import (
    BG,
    BORDER,
    FONT,
    MUTED,
    PRIMARY,
    SURFACE,
    TEXT,
    Btn,
    Check,
    Field,
    center_window,
    work_area,
)
from workbench.common import Cue, JobStopped, format_ts, is_stopped
from workbench.edit import (
    clip_index_at,
    delete_clip_at,
    delete_cue,
    insert_range,
    remove_range_at,
    clean_export_filename,
    edited_media_suffix,
    edited_subtitle_path,
    export_edited_media,
    resolve_edit_export,
    suggest_edited_media_path,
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

_TRACK_BG = "#0F172A"
_KEEP = "#2563EB"
_DROP = "#1E293B"
_CUE = "#38BDF8"
_CUE_ON = "#FBBF24"
_PLAYHEAD = "#F8FAFC"
_CLIP_ON = "#F59E0B"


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
        self.win.configure(bg=BG)
        self.win.transient(parent)
        self.win.minsize(640, 400)
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self._cancel)
        self.win.bind("<Escape>", lambda _e: self._cancel())
        self.win.bind("<Return>", lambda _e: self._confirm())

        wrap = tk.Frame(self.win, bg=BG)
        wrap.pack(fill="both", expand=True, padx=18, pady=16)
        tk.Label(wrap, text="輸出剪輯", font=(FONT, 14, "bold"), bg=BG, fg=TEXT, anchor="w").pack(anchor="w")
        tk.Label(
            wrap, text="原本的影片和字幕不會被改寫。同名檔已存在時，會自動改成檔名(1)、檔名(2)。",
            font=(FONT, 9), bg=BG, fg=MUTED, anchor="w", justify="left", wraplength=580,
        ).pack(anchor="w", pady=(4, 12))

        tk.Label(wrap, text="輸出資料夾", font=(FONT, 9), bg=BG, fg=MUTED, anchor="w").pack(anchor="w")
        folder_row = tk.Frame(wrap, bg=BG)
        folder_row.pack(fill="x", pady=(4, 10))
        Field(folder_row, self.folder).pack(side="left", fill="x", expand=True)
        Btn(folder_row, "瀏覽", command=self._browse, compact=True).pack(side="left", padx=(8, 0))

        tk.Label(wrap, text="檔名", font=(FONT, 9), bg=BG, fg=MUTED, anchor="w").pack(anchor="w")
        Field(wrap, self.filename).pack(fill="x", pady=(4, 8))
        if self.has_cues:
            Check(wrap, "把字幕壓進影片", self.burn, command=self._on_burn_toggle).pack(anchor="w", pady=(4, 8))
        tk.Label(wrap, textvariable=self.hint, font=(FONT, 9), bg=BG, fg=TEXT, anchor="w", justify="left", wraplength=580).pack(
            anchor="w"
        )

        buttons = tk.Frame(wrap, bg=BG)
        buttons.pack(fill="x", pady=(16, 0))
        Btn(buttons, "取消", command=self._cancel, compact=True).pack(side="right")
        Btn(buttons, "開始輸出", command=self._confirm, variant="primary", compact=True).pack(side="right", padx=(0, 8))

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
        self.style_panel: SubtitleStylePanel | None = None
        self._drag_mode = None
        self._drag_origin = 0.0
        self._frame_serial = -1
        self._photo = None
        self._preview_win = None
        self._preview_canvas = None
        self._preview_photo = None
        self._play_job = None
        self._fallback_frame = None
        self._work_frame = Path(tempfile.mkdtemp(prefix="yt_edit_")) / "frame.png"
        self._stop_export = threading.Event()
        self.player = PreviewPlayer(self.media, self.info["has_video"], self.info["has_audio"])
        self._player_ok = self.player.open()

        self.win = tk.Toplevel(parent)
        self.win.title("剪輯")
        self.win.minsize(1280, 760)
        self.win.configure(bg=BG)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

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

        self._build_ui()
        self._refresh_keep_label()
        self._reload_cue_list()
        self._show_cue_fields()
        self._paint_timeline()
        self._update_time_label()
        center_window(self.win, 1480, 860)
        self._enable_window_maximize()
        self.win.bind("<space>", self._on_space)
        self.win.bind("<Left>", self._on_left_key)
        self.win.bind("<Right>", self._on_right_key)
        self.win.bind("<Shift-Left>", self._on_shift_left_key)
        self.win.bind("<Shift-Right>", self._on_shift_right_key)
        self.win.bind("<Control-z>", self._on_undo_key)
        self.win.bind("<Control-Z>", self._on_undo_key)
        self.win.bind("<Control-y>", self._on_redo_key)
        self.win.bind("<Control-Y>", self._on_redo_key)
        self.win.bind("<Control-Shift-Z>", self._on_redo_key)
        self.win.bind("<Control-Shift-z>", self._on_redo_key)
        self.win.bind("<KeyPress-c>", self._on_cut_key)
        self.win.bind("<KeyPress-C>", self._on_cut_key)
        self.win.bind("<Delete>", self._on_delete_key)
        self.win.bind("<Home>", self._on_home_key)
        self.win.bind("<End>", self._on_end_key)
        if self._player_ok:
            self.status.set("點選影軌上的片段後可刪除或復原。滾輪縮放影軌。")
        else:
            self.status.set(self.player.error or "無法即時播放，改以逐張畫面預覽。")
        self._show_still()
        self._tick_preview()

    def _build_ui(self) -> None:
        bottom = tk.Frame(self.win, bg="#F8FAFC", highlightbackground=BORDER, highlightthickness=1)
        bottom.pack(fill="x", side="bottom")
        inner = tk.Frame(bottom, bg="#F8FAFC")
        inner.pack(fill="x", padx=16, pady=8)
        tk.Label(
            inner, textvariable=self.status, font=(FONT, 9), fg=TEXT, bg="#F8FAFC",
            anchor="w", justify="left", wraplength=760,
        ).pack(side="left", fill="x", expand=True)
        self.stop_btn = Btn(inner, "停止", command=self._stop_export, compact=True, state="disabled")
        self.stop_btn.pack(side="right", padx=(8, 0))
        Btn(inner, "關閉", command=self.close, compact=True).pack(side="right", padx=(8, 0))
        self.export_btn = Btn(inner, "輸出剪輯", command=self._export, variant="primary", compact=True)
        self.export_btn.pack(side="right")

        shell = tk.Frame(self.win, bg=BG)
        shell.pack(fill="both", expand=True)

        self.rail = tk.Frame(shell, bg="#E8EEF8", width=92, highlightbackground=BORDER, highlightthickness=1)
        self.rail.pack(side="right", fill="y")
        self.rail.pack_propagate(False)
        tk.Label(self.rail, text="選單", font=(FONT, 8), bg="#E8EEF8", fg=MUTED).pack(pady=(12, 8))
        self.subtitle_tab = tk.Label(
            self.rail, text="字幕", font=(FONT, 10, "bold"), bg=SURFACE, fg=TEXT,
            padx=6, pady=14, cursor="hand2",
        )
        self.subtitle_tab.pack(fill="x", padx=8)
        self.subtitle_tab.bind("<Button-1>", lambda _e: self._toggle_subtitle_panel())
        self.style_tab = tk.Label(
            self.rail, text="字幕設定", font=(FONT, 10, "bold"), bg=SURFACE, fg=TEXT,
            padx=4, pady=14, cursor="hand2", wraplength=76, justify="center",
        )
        self.style_tab.pack(fill="x", padx=8, pady=(8, 0))
        self.style_tab.bind("<Button-1>", lambda _e: self._toggle_style_panel())

        self.side = tk.Frame(shell, bg=BG, width=340)
        self._build_subtitle_panel(self.side)
        self.style_side = tk.Frame(shell, bg=BG, width=420)
        self.style_side.pack_propagate(False)
        self.style_panel = SubtitleStylePanel(
            self.style_side, self, self._burn_style(), self._on_style_saved,
        )

        main = tk.Frame(shell, bg=BG)
        main.pack(side="left", fill="both", expand=True, padx=(12, 8), pady=(10, 8))

        self.preview_box = tk.Frame(main, bg="#111827", highlightbackground=BORDER, highlightthickness=1)
        self.preview_box.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(self.preview_box, bg="#111827", highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._draw_preview())

        transport = tk.Frame(main, bg=BG)
        transport.pack(fill="x", pady=(8, 0))
        self.play_btn = Btn(transport, "播放", command=self._toggle_play, compact=True, tooltip="空白鍵")
        self.play_btn.pack(side="left")
        Btn(transport, "－5 秒", command=lambda: self._nudge(-5), compact=True).pack(side="left", padx=(6, 0))
        Btn(transport, "－1 秒", command=lambda: self._nudge(-1), compact=True).pack(side="left", padx=(6, 0))
        Btn(transport, "＋1 秒", command=lambda: self._nudge(1), compact=True).pack(side="left", padx=(6, 0))
        Btn(transport, "＋5 秒", command=lambda: self._nudge(5), compact=True).pack(side="left", padx=(6, 0))
        self.time_field = Field(transport, self.time_text, font=("Consolas", 10))
        self.time_field.pack(side="left", padx=(12, 6))
        self.time_field.entry.configure(width=12, justify="center")
        self.time_field.entry.bind("<FocusIn>", self._on_time_focus_in, add="+")
        self.time_field.entry.bind("<FocusOut>", self._on_time_focus_out, add="+")
        self.time_field.entry.bind("<KeyRelease>", self._on_time_typed)
        self.time_field.entry.bind("<Return>", self._on_time_typed)
        self.time_field.entry.bind("<Up>", self._on_time_arrow)
        self.time_field.entry.bind("<Down>", self._on_time_arrow)
        tk.Label(transport, textvariable=self.duration_text, font=(FONT, 10), bg=BG, fg=TEXT, anchor="w").pack(
            side="left"
        )
        Btn(transport, "另開視窗", command=self._open_preview_window, compact=True).pack(side="right")

        tools = tk.Frame(main, bg=BG)
        tools.pack(fill="x", pady=(8, 0))
        cut_row = tk.Frame(tools, bg=BG)
        cut_row.pack(fill="x")
        Btn(cut_row, "切一刀", command=self._split_at_playhead, compact=True, tooltip="C").pack(side="left")
        self.clip_btn = Btn(cut_row, "刪除這一段", command=self._clip_action, compact=True, tooltip="Delete")
        self.clip_btn.pack(side="left", padx=(6, 0))
        Btn(cut_row, "上一動", command=self._undo_last, compact=True, tooltip="Ctrl+Z").pack(side="left", padx=(6, 0))
        Btn(cut_row, "下一動", command=self._redo_last, compact=True, tooltip="Ctrl+Y").pack(side="left", padx=(6, 0))
        Btn(cut_row, "重設", command=self._reset_keeps, compact=True).pack(side="left", padx=(6, 0))

        tk.Label(main, textvariable=self.mark_label, font=(FONT, 9), bg=BG, fg=MUTED, anchor="w").pack(
            fill="x", pady=(6, 0)
        )
        tk.Label(main, textvariable=self.keep_label, font=(FONT, 9), bg=BG, fg=TEXT, anchor="w").pack(fill="x")

        tracks = tk.Frame(main, bg=_TRACK_BG, highlightbackground=BORDER, highlightthickness=1)
        tracks.pack(fill="x", pady=(8, 0))
        labels = tk.Frame(tracks, bg=_TRACK_BG, width=52)
        labels.pack(side="left", fill="y")
        labels.pack_propagate(False)
        tk.Label(labels, text="", bg=_TRACK_BG, height=1).pack(fill="x")
        tk.Label(labels, text="影片", font=(FONT, 8), bg=_TRACK_BG, fg="#CBD5E1").pack(fill="x", pady=(18, 10))
        tk.Label(labels, text="字幕", font=(FONT, 8), bg=_TRACK_BG, fg="#CBD5E1").pack(fill="x", pady=(8, 0))
        self.timeline = tk.Canvas(tracks, height=118, bg=_TRACK_BG, highlightthickness=0, bd=0, cursor="hand2")
        self.timeline.pack(side="left", fill="x", expand=True)
        self.timeline.bind("<Configure>", lambda _e: self._paint_timeline())
        self.timeline.bind("<Button-1>", self._on_timeline_press)
        self.timeline.bind("<B1-Motion>", self._on_timeline_drag)
        self.timeline.bind("<ButtonRelease-1>", self._on_timeline_release)
        self.timeline.bind("<MouseWheel>", self._on_timeline_wheel)
        self.timeline.bind("<Shift-MouseWheel>", self._on_timeline_wheel)

    def _build_subtitle_panel(self, right: tk.Frame) -> None:
        wrap = tk.Frame(right, bg=BG)
        wrap.pack(fill="both", expand=True, padx=(0, 8), pady=(10, 8))
        tk.Label(wrap, text="字幕", font=(FONT, 14, "bold"), bg=BG, fg=TEXT, anchor="w").pack(anchor="w")
        hint = "點句子會跳到該時間。改完按套用。輸出時會先問資料夾和檔名，並依保留片段重算時間。"
        if not self.subtitle:
            hint = "這次沒有選字幕。若要改字幕，請關閉後回到步驟選字幕檔。"
        tk.Label(wrap, text=hint, font=(FONT, 9), bg=BG, fg=MUTED, anchor="w", justify="left", wraplength=310).pack(
            anchor="w", pady=(4, 8)
        )
        list_box = tk.Frame(wrap, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        list_box.pack(fill="both", expand=True)
        scroll = ttk.Scrollbar(list_box)
        self.cue_list = tk.Listbox(
            list_box, font=(FONT, 9), bg=SURFACE, fg=TEXT, relief="flat", bd=0,
            highlightthickness=0, activestyle="none", selectbackground="#DBEAFE",
            selectforeground=TEXT, yscrollcommand=scroll.set, exportselection=False,
        )
        scroll.config(command=self.cue_list.yview)
        scroll.pack(side="right", fill="y")
        self.cue_list.pack(side="left", fill="both", expand=True, padx=6, pady=6)
        self.cue_list.bind("<<ListboxSelect>>", self._on_cue_select)

        times = tk.Frame(wrap, bg=BG)
        times.pack(fill="x", pady=(8, 0))
        tk.Label(times, text="開始", font=(FONT, 9), bg=BG, fg=MUTED).pack(side="left")
        Field(times, self.cue_start, font=("Consolas", 10)).pack(side="left", fill="x", expand=True, padx=(6, 8))
        tk.Label(times, text="結束", font=(FONT, 9), bg=BG, fg=MUTED).pack(side="left")
        Field(times, self.cue_end, font=("Consolas", 10)).pack(side="left", fill="x", expand=True, padx=(6, 0))

        text_box = tk.Frame(wrap, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        text_box.pack(fill="x", pady=(8, 0))
        self.cue_text = tk.Text(
            text_box, height=4, font=(FONT, 10), wrap="word", bg=SURFACE, fg=TEXT,
            relief="flat", bd=0, padx=8, pady=6, highlightthickness=0,
        )
        self.cue_text.pack(fill="x")

        row = tk.Frame(wrap, bg=BG)
        row.pack(fill="x", pady=(8, 0))
        Btn(row, "套用這一句", command=self._apply_cue, compact=True).pack(side="left")
        Btn(row, "用播放位置拆開", command=self._split_cue, compact=True).pack(side="left", padx=(6, 0))
        row2 = tk.Frame(wrap, bg=BG)
        row2.pack(fill="x", pady=(6, 0))
        Btn(row2, "和下一句合併", command=self._merge_cue, compact=True).pack(side="left")
        Btn(row2, "刪除這一句", command=self._delete_cue, compact=True).pack(side="left", padx=(6, 0))
        row3 = tk.Frame(wrap, bg=BG)
        row3.pack(fill="x", pady=(6, 0))
        Btn(row3, "開始＝播放位置", command=lambda: self._stamp_cue("start"), compact=True).pack(side="left")
        Btn(row3, "結束＝播放位置", command=lambda: self._stamp_cue("end"), compact=True).pack(side="left", padx=(6, 0))
        shift = tk.Frame(wrap, bg=BG)
        shift.pack(fill="x", pady=(8, 0))
        tk.Label(shift, text="整份平移（秒）", font=(FONT, 9), bg=BG, fg=MUTED).pack(side="left")
        Field(shift, self.shift_text, font=("Consolas", 10)).pack(side="left", fill="x", expand=True, padx=(6, 6))
        Btn(shift, "平移", command=self._shift_all, compact=True).pack(side="left")
        Btn(wrap, "儲存字幕", command=self._save_subtitle, compact=True).pack(anchor="w", pady=(8, 0))
        if not self.cues:
            self.cue_list.insert("end", "尚未載入字幕")
            self.cue_text.configure(state="disabled")

    def _toggle_subtitle_panel(self) -> None:
        if self._style_open:
            self._close_style_panel()
        self._subtitle_open = not self._subtitle_open
        if self._subtitle_open:
            self.side.pack(side="right", fill="y", before=self.rail)
            self.subtitle_tab.configure(bg=PRIMARY, fg="#FFFFFF")
            self._reload_cue_list()
            self._show_cue_fields()
        else:
            self.side.pack_forget()
            self.subtitle_tab.configure(bg=SURFACE, fg=TEXT)
        self._resize_for_panel()
        self.win.after_idle(self._paint_timeline)

    def _toggle_style_panel(self) -> None:
        if not self.cues or self.subtitle is None:
            messagebox.showwarning("提示", "請先選擇字幕檔，才能設定字幕。", parent=self.win)
            return
        if self._style_open:
            self._close_style_panel()
        else:
            if self._subtitle_open:
                self._subtitle_open = False
                self.side.pack_forget()
                self.subtitle_tab.configure(bg=SURFACE, fg=TEXT)
            self._style_open = True
            self.style_side.pack(side="right", fill="y", before=self.rail)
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
        self.style_tab.configure(bg=SURFACE, fg=TEXT)
        if self.style_panel is not None:
            self.style_panel.hide_preview_tools()
        self._draw_preview()

    def _on_style_saved(self, style) -> None:
        if self.on_style_saved is not None:
            self.on_style_saved(style)

    def _resize_for_panel(self) -> None:
        self.win.update_idletasks()
        left, top, right, bottom = work_area()
        avail_w = right - left
        if self._style_open:
            need = 1880
        elif self._subtitle_open:
            need = 1760
        else:
            need = 1480
        need = min(need, max(720, avail_w - 32))
        width = self.win.winfo_width()
        height = self.win.winfo_height()
        x = self.win.winfo_x()
        y = self.win.winfo_y()
        if width < need:
            width = need
        if x + width > right - 8:
            x = max(left + 8, right - 8 - width)
        self.win.geometry(f"{width}x{height}+{x}+{y}")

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
        self._closed = True
        self._playing = False
        if self._play_job is not None:
            try:
                self.win.after_cancel(self._play_job)
            except tk.TclError:
                pass
        self.player.close()
        self._close_preview_window()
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

    def _edit_state(self) -> tuple:
        copied = [Cue(cue.start, cue.end, cue.text, cue.translated) for cue in self.cues]
        return (
            list(self.clips),
            list(self.drops),
            copied,
            self.cue_index,
            self.clip_index,
            self.drop_index,
        )

    def _apply_edit_state(self, state: tuple) -> None:
        clips, drops, cues, index, clip_index, drop_index = state
        self._set_clips(clips, clip_index, drops, drop_index)
        self.cues = cues
        self.cue_index = index if cues else -1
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
            if cue.start <= stamp <= cue.end:
                return index
        return None

    def _nudge(self, delta: float) -> None:
        self._seek(self.playhead + delta)

    def _set_time_field(self, stamp: float) -> None:
        self._time_syncing = True
        self.time_text.set(format_edit_time(stamp))
        self._time_syncing = False

    def _time_part_range(self) -> tuple[int, int, float]:
        cursor = int(self.time_field.entry.index("insert"))
        if cursor <= 2:
            return 0, 2, 3600.0
        if cursor <= 5:
            return 3, 5, 60.0
        if cursor <= 8:
            return 6, 8, 1.0
        return 9, 12, 0.001

    def _select_time_part(self) -> None:
        start, end, _unit = self._time_part_range()
        self.time_field.entry.selection_range(start, end)
        self.time_field.entry.icursor(end)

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

    def _on_left_key(self, _event=None) -> str | None:
        if self._typing():
            return None
        self._nudge(-1)
        return "break"

    def _on_right_key(self, _event=None) -> str | None:
        if self._typing():
            return None
        self._nudge(1)
        return "break"

    def _on_shift_left_key(self, _event=None) -> str | None:
        if self._typing():
            return None
        self._nudge(-5)
        return "break"

    def _on_shift_right_key(self, _event=None) -> str | None:
        if self._typing():
            return None
        self._nudge(5)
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

    def _typing(self) -> bool:
        widget = self.win.focus_get()
        return isinstance(widget, (tk.Entry, tk.Text))

    def _on_space(self, event) -> str | None:
        if self._typing():
            return None
        self._toggle_play()
        return "break"

    def _on_undo_key(self, _event=None) -> str | None:
        if self._typing():
            return None
        self._undo_last()
        return "break"

    def _on_redo_key(self, _event=None) -> str | None:
        if self._typing():
            return None
        self._redo_last()
        return "break"

    def _on_cut_key(self, _event=None) -> str | None:
        if self._typing():
            return None
        self._split_at_playhead()
        return "break"

    def _on_delete_key(self, _event=None) -> str | None:
        if self._typing():
            return None
        self._clip_action()
        return "break"

    def _on_home_key(self, _event=None) -> str | None:
        if self._typing():
            return None
        self._seek(0)
        return "break"

    def _on_end_key(self, _event=None) -> str | None:
        if self._typing():
            return None
        self._seek(self.duration)
        return "break"

    def _play(self) -> None:
        if not self._in_keep(self.playhead):
            nxt = self._next_keep_start(self.playhead)
            if nxt is None:
                self.status.set("後面沒有保留的片段。")
                return
            self._seek(nxt)
        self._playing = True
        self.play_btn.config(text="暫停")
        if self._player_ok:
            self.player.seek(self.playhead)
            self.player.play()

    def _pause(self) -> None:
        self._playing = False
        self.play_btn.config(text="播放")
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
        if not self._time_editing:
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
        win.configure(bg="#111827")
        win.minsize(480, 270)
        canvas = tk.Canvas(win, bg="#111827", highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        canvas.bind("<Configure>", lambda _e: self._draw_preview())
        win.protocol("WM_DELETE_WINDOW", self._close_preview_window)
        self._preview_win = win
        self._preview_canvas = canvas
        center_window(win, 960, 540)
        self._draw_preview()

    def _close_preview_window(self) -> None:
        win = self._preview_win
        self._preview_win = None
        self._preview_canvas = None
        self._preview_photo = None
        if win is None:
            return
        try:
            win.destroy()
        except tk.TclError:
            pass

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
            if cue.start <= self.playhead <= cue.end:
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

    def _reload_cue_list(self) -> None:
        if not hasattr(self, "cue_list"):
            return
        self._cue_selecting = True
        try:
            self.cue_list.delete(0, "end")
            if not self.cues:
                self.cue_list.insert("end", "尚未載入字幕")
                return
            for index, cue in enumerate(self.cues):
                self.cue_list.insert("end", self._cue_line(index, cue))
            if 0 <= self.cue_index < len(self.cues):
                self.cue_list.selection_set(self.cue_index)
                self.cue_list.see(self.cue_index)
        finally:
            self._cue_selecting = False

    def _show_cue_fields(self) -> None:
        if not hasattr(self, "cue_text"):
            return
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

    def _editing_cue_fields(self) -> bool:
        focused = self.win.focus_get()
        if focused is self.cue_text:
            return True
        return isinstance(focused, tk.Entry) and focused.winfo_toplevel() == self.win

    def _on_cue_select(self, _event=None) -> None:
        if self._cue_selecting or not self.cues:
            return
        picked = self.cue_list.curselection()
        if not picked:
            return
        self.cue_index = int(picked[0])
        self._show_cue_fields()
        self._seek(self.cues[self.cue_index].start)

    def _sync_cue_to_playhead(self) -> None:
        if not self.cues:
            return
        for index, cue in enumerate(self.cues):
            if cue.start <= self.playhead <= cue.end:
                if index != self.cue_index:
                    self.cue_index = index
                    if self._subtitle_open:
                        self._cue_selecting = True
                        try:
                            self.cue_list.selection_clear(0, "end")
                            self.cue_list.selection_set(index)
                            self.cue_list.see(index)
                        finally:
                            self._cue_selecting = False
                        if not self._editing_cue_fields():
                            self._show_cue_fields()
                    self._paint_timeline()
                return

    def _require_cues(self) -> bool:
        if self.cues:
            return True
        messagebox.showwarning("提示", "請先選擇字幕檔。", parent=self.win)
        return False

    def _apply_cue(self) -> None:
        if not self._require_cues():
            return
        try:
            start = parse_edit_time(self.cue_start.get())
            end = parse_edit_time(self.cue_end.get())
            text = self.cue_text.get("1.0", "end")
            self._snapshot()
            self.cues = replace_cue(self.cues, self.cue_index, start, end, text)
        except Exception as exc:
            if self._undo:
                self._undo.pop()
            messagebox.showwarning("提示", str(exc), parent=self.win)
            return
        self._reload_cue_list()
        self._show_cue_fields()
        self._paint_timeline()
        self._update_caption()
        self.status.set("已更新這一句。儲存或輸出時才會寫入新檔。")

    def _split_cue(self) -> None:
        if not self._require_cues():
            return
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

    def _shift_all(self) -> None:
        if not self._require_cues():
            return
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
        source = self.subtitle or self.media.with_suffix(".srt")
        dest = edited_subtitle_path(source)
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
