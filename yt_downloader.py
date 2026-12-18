"""YouTube 下載、語音轉字幕、字幕翻譯、字幕封入影片。"""

from __future__ import annotations

import ctypes
import re
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from auth_sync import (
    SITE_TWITCASTING,
    SITE_X,
    SITE_YOUTUBE,
    SYNC_PORT,
    AuthRecord,
    CookieSyncServer,
    browser_extension_dir,
    clear_site_cookies,
    format_auth_summary,
    import_from_cookie_file,
    import_from_curl_text,
    import_latest_from_downloads,
    list_auth_records,
)
from media_tools import (
    APP_VERSION,
    DEFAULT_DOWNLOADS,
    TARGET_LANGS,
    TRANSLATE_LANGS,
    WHISPER_LANGS,
    WHISPER_MODELS,
    JobStopped,
    check_speech_environment,
    is_cohere_transcribe,
    detect_source_site,
    download_media,
    record_livestream,
    install_requirements,
    is_stopped,
    BURN_SIZE_CHOICES,
    VIDEO_QUALITY_CHOICES,
    match_burn_size,
    match_code,
    match_model,
    match_video_quality,
    merge_subtitle_files,
    mux_output_stem,
    safe_output_stem,
    mux_subtitle,
    open_folder,
    subtitle_prefix_info,
    transcribe_source,
    translate_subtitle,
    word_subtitle_path,
)
from updater import (
    UpdateInfo,
    check_for_update,
    is_frozen_app,
    prepare_and_launch_frozen_update,
    update_git_checkout,
)

FONT = "Microsoft JhengHei UI"
PRIMARY = "#2563EB"
BG = "#F4F6FB"
SURFACE = "#FFFFFF"
BORDER = "#E6E8EE"
LINE = "#E5E7EB"
TEXT = "#111827"
MUTED = "#6B7280"
FIELD_BORDER = "#D0D5DD"

_BTN_SPEC = {
    "primary": {
        "bg": PRIMARY, "fg": "#FFFFFF", "hover": "#1D4ED8", "press": "#1E40AF",
        "disabled_bg": "#BFDBFE", "disabled_fg": "#F8FAFC", "border": None,
    },
    "secondary": {
        "bg": SURFACE, "fg": "#1F2937", "hover": "#F3F4F6", "press": "#E5E7EB",
        "disabled_bg": "#F9FAFB", "disabled_fg": "#9CA3AF", "border": FIELD_BORDER,
    },
    "danger": {
        "bg": SURFACE, "fg": "#B91C1C", "hover": "#FEF2F2", "press": "#FEE2E2",
        "disabled_bg": "#F9FAFB", "disabled_fg": "#FCA5A5", "border": "#FECACA",
    },
}
MEDIA_TYPES = [
    ("影音檔", "*.mp4 *.mkv *.webm *.mp3 *.m4a *.wav *.flac *.aac *.ogg"),
    ("所有檔案", "*.*"),
]
TEXT_TYPES = [("字幕或文字", "*.srt *.txt"), ("所有檔案", "*.*")]
MUX_MEDIA_TYPES = [
    ("影片或聲音", "*.mp4 *.mkv *.webm *.mov *.avi *.m4v *.mp3 *.m4a *.wav *.flac *.aac *.ogg"),
    ("所有檔案", "*.*"),
]
SRT_TYPES = [("字幕檔", "*.srt *.txt"), ("所有檔案", "*.*")]

STEPS = (
    ("download", "1", "下載"),
    ("whisper", "2", "轉字幕"),
    ("translate", "3", "翻譯"),
    ("mux", "4", "封入"),
)


def apply_theme(root: tk.Misc) -> None:
    root.configure(bg=BG)
    root.option_add("*Font", (FONT, 10))
    root.option_add("*TCombobox*Listbox.font", (FONT, 10))
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(".", background=BG, foreground=TEXT, font=(FONT, 10))
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground=TEXT, font=(FONT, 10))
    style.configure("TRadiobutton", background=SURFACE, foreground=TEXT, font=(FONT, 10))
    style.configure(
        "TCombobox", padding=(8, 6), relief="flat", borderwidth=0,
        arrowsize=24, arrowcolor="#374151",
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", SURFACE), ("!disabled", SURFACE)],
        foreground=[("readonly", TEXT)],
        selectbackground=[("readonly", "#DBEAFE")],
        selectforeground=[("readonly", TEXT)],
    )
    style.configure(
        "Modern.Horizontal.TProgressbar",
        troughcolor=LINE,
        background=PRIMARY,
        bordercolor=LINE,
        lightcolor=PRIMARY,
        darkcolor=PRIMARY,
        thickness=8,
    )
    style.configure("Vertical.TScrollbar", background=LINE, troughcolor="#F8FAFC", borderwidth=0, arrowsize=12)


def work_area() -> tuple[int, int, int, int]:
    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long), ("top", ctypes.c_long),
            ("right", ctypes.c_long), ("bottom", ctypes.c_long),
        ]

    rect = RECT()
    try:
        ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
    except Exception:
        rect.right = rect.bottom = 0
    if rect.right <= rect.left or rect.bottom <= rect.top:
        return 0, 0, 1280, 800
    return rect.left, rect.top, rect.right, rect.bottom


def center_window(win: tk.Misc, width: int, height: int) -> None:
    win.update_idletasks()
    left, top, right, bottom = work_area()
    avail_w = right - left
    avail_h = bottom - top
    width = min(width, max(720, avail_w - 32))
    height = min(height, max(640, avail_h - 32))
    x = left + max(0, (avail_w - width) // 2)
    y = top + max(0, (avail_h - height) // 2)
    win.geometry(f"{width}x{height}+{x}+{y}")


class Btn(tk.Label):
    """可上色的按鈕。Windows 主題會忽略 tk.Button 的背景色，所以用 Label 畫。"""

    def __init__(self, parent, text, command=None, variant="secondary", compact=False, state="normal"):
        self._spec = _BTN_SPEC[variant]
        self._command = command
        self._state = "normal"
        self._hover = False
        self._pressed = False
        font = (FONT, 9 if compact else (11 if variant == "primary" else 10))
        if variant == "primary":
            font = font + ("bold",)
        super().__init__(
            parent,
            text=text,
            font=font,
            padx=10 if compact else 16,
            pady=5 if compact else 8,
            highlightthickness=0 if self._spec["border"] is None else 1,
            cursor="hand2",
        )
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        if state != "normal":
            self._state = str(state)
        self._paint()

    def _on_enter(self, _event=None):
        self._hover = True
        self._paint()

    def _on_leave(self, _event=None):
        self._hover = False
        self._pressed = False
        self._paint()

    def _on_press(self, _event=None):
        if self._state == "disabled":
            return
        self._pressed = True
        self._paint()

    def _on_release(self, event):
        pressed = self._pressed
        self._pressed = False
        self._paint()
        if not pressed or self._state == "disabled" or self._command is None:
            return
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self._command()

    def _paint(self):
        spec = self._spec
        if self._state == "disabled":
            bg, fg, cursor = spec["disabled_bg"], spec["disabled_fg"], "arrow"
        elif self._pressed:
            bg, fg, cursor = spec["press"], spec["fg"], "hand2"
        elif self._hover:
            bg, fg, cursor = spec["hover"], spec["fg"], "hand2"
        else:
            bg, fg, cursor = spec["bg"], spec["fg"], "hand2"
        border = spec["border"] or bg
        super().configure(bg=bg, fg=fg, cursor=cursor, highlightbackground=border, highlightcolor=border)

    def configure(self, cnf=None, **kw):
        if cnf is None and not kw:
            return super().configure()
        if isinstance(cnf, dict):
            kw = {**cnf, **kw}
        if "command" in kw:
            self._command = kw.pop("command")
        state = kw.pop("state", None)
        if kw:
            super().configure(**kw)
        if state is not None:
            self._state = str(state)
            self._paint()
        return None

    config = configure


def _widget_bg(widget: tk.Misc) -> str:
    try:
        return str(widget.cget("bg"))
    except tk.TclError:
        return SURFACE


def _round_points(x1: float, y1: float, x2: float, y2: float, radius: float) -> list[float]:
    radius = min(radius, (x2 - x1) / 2, (y2 - y1) / 2)
    return [
        x1 + radius, y1, x1 + radius, y1, x2 - radius, y1, x2 - radius, y1,
        x2, y1, x2, y1 + radius, x2, y1 + radius, x2, y2 - radius, x2, y2 - radius,
        x2, y2, x2 - radius, y2, x2 - radius, y2, x1 + radius, y2, x1 + radius, y2,
        x1, y2, x1, y2 - radius, x1, y2 - radius, x1, y1 + radius, x1, y1 + radius, x1, y1,
    ]


class Check(tk.Frame):
    """自繪勾選框。系統主題的勾選記號是叉叉，所以方塊和勾都自己畫。"""

    def __init__(self, parent, text="", variable=None, command=None, state="normal"):
        bg = _widget_bg(parent)
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0)
        self._bg = bg
        self._variable = variable if variable is not None else tk.BooleanVar(value=False)
        self._command = command
        self._state = "normal"
        self._hover = False
        self._pressed = False
        scale = max(1.0, self.winfo_fpixels("1i") / 96.0)
        self._box = max(16, round(16 * scale))
        self.mark = tk.Canvas(
            self, width=self._box, height=self._box, bg=bg,
            highlightthickness=0, bd=0,
        )
        self.mark.pack(side="left")
        self.caption = tk.Label(self, text=text, font=(FONT, 10), bg=bg, fg=TEXT, anchor="w")
        self.caption.pack(side="left", padx=(max(6, round(8 * scale)), 0))
        for widget in (self, self.mark, self.caption):
            widget.bind("<Enter>", self._on_enter)
            widget.bind("<Leave>", self._on_leave)
            widget.bind("<ButtonPress-1>", self._on_press)
            widget.bind("<ButtonRelease-1>", self._on_release)
        self._variable.trace_add("write", self._on_var)
        if state != "normal":
            self._state = str(state)
        self._paint()

    def _on_var(self, *_args):
        if self.winfo_exists():
            self._paint()

    def _inside(self) -> bool:
        px, py = self.winfo_pointerxy()
        target = self.winfo_containing(px, py)
        while target is not None:
            if target is self:
                return True
            target = getattr(target, "master", None)
        return False

    def _on_enter(self, _event=None):
        if self._state == "disabled":
            return
        self._hover = True
        self._paint()

    def _on_leave(self, _event=None):
        if self._inside():
            return
        self._hover = False
        self._pressed = False
        self._paint()

    def _on_press(self, _event=None):
        if self._state == "disabled":
            return
        self._pressed = True
        self._paint()

    def _on_release(self, event):
        pressed = self._pressed
        self._pressed = False
        if not pressed or self._state == "disabled":
            self._paint()
            return
        if not self._inside():
            self._paint()
            return
        self._variable.set(not bool(self._variable.get()))
        self._paint()
        if self._command is not None:
            self._command()

    def _colors(self) -> tuple[str, str, str]:
        on = bool(self._variable.get())
        if self._state == "disabled":
            if on:
                return "#93C5FD", "#93C5FD", "#FFFFFF"
            return "#F3F4F6", "#E5E7EB", ""
        if on and self._pressed:
            return "#1E40AF", "#1E40AF", "#FFFFFF"
        if on and self._hover:
            return "#1D4ED8", "#1D4ED8", "#FFFFFF"
        if on:
            return PRIMARY, PRIMARY, "#FFFFFF"
        if self._pressed:
            return "#EFF6FF", PRIMARY, ""
        if self._hover:
            return "#F8FAFC", PRIMARY, ""
        return SURFACE, FIELD_BORDER, ""

    def _paint(self):
        size = self._box
        fill, border, tick = self._colors()
        disabled = self._state == "disabled"
        cursor = "arrow" if disabled else "hand2"
        fg = "#9CA3AF" if disabled else TEXT
        self.configure(bg=self._bg, cursor=cursor)
        self.mark.configure(bg=self._bg, cursor=cursor)
        self.caption.configure(bg=self._bg, fg=fg, cursor=cursor)
        self.mark.delete("all")
        radius = max(3, round(size * 0.22))
        inset = 0.5
        self.mark.create_polygon(
            _round_points(inset, inset, size - inset, size - inset, radius),
            smooth=True, splinesteps=24, fill=border, outline=border,
        )
        pad = max(1.2, size * 0.08)
        self.mark.create_polygon(
            _round_points(inset + pad, inset + pad, size - inset - pad, size - inset - pad, max(2, radius - 1)),
            smooth=True, splinesteps=24, fill=fill, outline=fill,
        )
        if tick:
            self.mark.create_line(
                size * 0.26, size * 0.52,
                size * 0.43, size * 0.70,
                size * 0.76, size * 0.34,
                fill=tick, width=max(1.6, size * 0.11),
                capstyle="round", joinstyle="round",
            )

    def configure(self, cnf=None, **kw):
        if cnf is None and not kw:
            return super().configure()
        if isinstance(cnf, dict):
            kw = {**cnf, **kw}
        if "command" in kw:
            self._command = kw.pop("command")
        if "text" in kw:
            self.caption.configure(text=kw.pop("text"))
        state = kw.pop("state", None)
        if kw:
            super().configure(**kw)
        if state is not None:
            self._state = str(state)
            if self._state == "disabled":
                self._hover = False
                self._pressed = False
            self._paint()
        return None

    config = configure


class Field(tk.Frame):
    def __init__(self, parent, variable, font=None, readonly=False):
        super().__init__(parent, bg=SURFACE, highlightbackground=FIELD_BORDER, highlightthickness=1)
        self.entry = tk.Entry(
            self,
            textvariable=variable,
            font=font or (FONT, 10),
            relief="flat",
            bd=0,
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            readonlybackground="#F8FAFC",
            disabledbackground="#F3F4F6",
            disabledforeground="#9CA3AF",
            highlightthickness=0,
        )
        if readonly:
            self.entry.configure(state="readonly")
        self.entry.pack(fill="both", expand=True, padx=10, pady=6)
        self.entry.bind("<FocusIn>", self._focus_in, add="+")
        self.entry.bind("<FocusOut>", self._focus_out, add="+")

    def _focus_in(self, _event=None):
        if str(self.entry.cget("state")) != "disabled":
            self.configure(highlightbackground=PRIMARY)

    def _focus_out(self, _event=None):
        self.configure(highlightbackground=FIELD_BORDER)


class ScrollArea(tk.Frame):
    def __init__(self, parent):
        super().__init__(parent, bg=BG)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0, height=1)
        self.vsb = ttk.Scrollbar(self, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=BG)
        self._win = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._sync_region)
        self.canvas.bind("<Configure>", self._sync_region)
        self._wheel_bound = False
        self._bar_shown = False
        self._syncing = False

    def _content_height(self) -> int:
        return max(self.body.winfo_reqheight(), 1)

    def _fits(self) -> bool:
        return self._content_height() <= self.canvas.winfo_height() + 1

    def _sync_region(self, _event=None, _follow: bool = True):
        if self._syncing or not self.canvas.winfo_exists():
            return
        self._syncing = True
        try:
            width = max(self.canvas.winfo_width(), 1)
            height = self._content_height()
            # 視窗變高時，內框只維持內容高度，並釘在左上角。
            # 不用 bbox("all")，避免捲動範圍被拉高後在上方多出空白。
            self.canvas.coords(self._win, 0, 0)
            self.canvas.itemconfigure(self._win, width=width, height=height)
            self.canvas.configure(scrollregion=(0, 0, width, height))
            if self._fits():
                self.canvas.yview_moveto(0)
            bar_changed = self._update_scrollbar()
        finally:
            self._syncing = False
        if bar_changed and _follow:
            self._sync_region(_follow=False)

    def _update_scrollbar(self) -> bool:
        needed = not self._fits()
        if needed and not self._bar_shown:
            self._bar_shown = True
            self.vsb.pack(side="right", fill="y")
            return True
        if not needed and self._bar_shown:
            self._bar_shown = False
            self.vsb.pack_forget()
            return True
        return False

    def bind_wheel(self):
        if self._wheel_bound:
            return
        self._wheel_bound = True

        def on_wheel(event):
            if self._fits():
                return "break"
            self.canvas.yview_scroll(int(-event.delta / 120), "units")
            return "break"

        def walk(widget):
            if not isinstance(widget, (tk.Text, ttk.Scrollbar)):
                widget.bind("<MouseWheel>", on_wheel)
            for child in widget.winfo_children():
                walk(child)

        walk(self.body)
        self.canvas.bind("<MouseWheel>", on_wheel)


class StepBar(tk.Frame):
    def __init__(self, parent, on_change):
        super().__init__(parent, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        self._on_change = on_change
        self._current = None
        self._cells = {}
        self._labels = {}
        self._bars = {}
        for key, num, title in STEPS:
            cell = tk.Frame(self, bg=SURFACE, cursor="hand2")
            cell.pack(side="left", fill="both", expand=True)
            bar = tk.Frame(cell, bg=LINE, height=3)
            bar.pack(side="bottom", fill="x")
            bar.pack_propagate(False)
            label = tk.Label(
                cell, text=f"{num}    {title}", bg=SURFACE, fg=MUTED, font=(FONT, 11), cursor="hand2"
            )
            label.pack(pady=(12, 9))
            self._cells[key] = cell
            self._labels[key] = label
            self._bars[key] = bar
            def on_leave(_event, cell=cell, key=key):
                px, py = cell.winfo_pointerxy()
                target = cell.winfo_containing(px, py)
                while target is not None:
                    if target is cell:
                        return
                    target = getattr(target, "master", None)
                self._hover(key, False)

            for widget in (cell, label):
                widget.bind("<Button-1>", lambda _e, k=key: self.select(k))
                widget.bind("<Enter>", lambda _e, k=key: self._hover(k, True))
                widget.bind("<Leave>", on_leave)

    def select(self, key: str) -> None:
        if key == self._current:
            self._on_change(key)
            return
        self._current = key
        self._paint()
        self._on_change(key)

    def _hover(self, key: str, on: bool) -> None:
        if key == self._current:
            return
        self._paint(key if on else None)

    def _paint(self, hover_key: str | None = None) -> None:
        for key, cell in self._cells.items():
            active = key == self._current
            hover = key == hover_key and not active
            bg = "#EFF6FF" if active else ("#F8FAFC" if hover else SURFACE)
            fg = PRIMARY if active else (TEXT if hover else MUTED)
            font = (FONT, 11, "bold") if active else (FONT, 11)
            cell.configure(bg=bg)
            self._labels[key].configure(bg=bg, fg=fg, font=font)
            self._bars[key].configure(bg=PRIMARY if active else LINE)


def section(parent, title: str, hint: str = "") -> tk.Frame:
    wrap = tk.Frame(parent, bg=BG)
    wrap.pack(fill="x", pady=(0, 8))
    box = tk.Frame(wrap, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
    box.pack(fill="x")
    inner = tk.Frame(box, bg=SURFACE)
    inner.pack(fill="x", padx=14, pady=(8, 10))
    tk.Label(inner, text=title, font=(FONT, 11, "bold"), bg=SURFACE, fg=TEXT, anchor="w").pack(anchor="w")
    if hint:
        tk.Label(
            inner, text=hint, font=(FONT, 9), bg=SURFACE, fg=MUTED,
            anchor="w", justify="left", wraplength=820,
        ).pack(anchor="w", pady=(3, 0))
    return inner


def caption(parent, text: str) -> None:
    tk.Label(
        parent, text=text, font=(FONT, 9), bg=SURFACE, fg=MUTED,
        anchor="w", justify="left", wraplength=820,
    ).pack(anchor="w", pady=(6, 0))


def dropdown_matches(query: str, labels: list[str], extras: dict[str, str], *, exact_shows_all: bool) -> list[str]:
    """依輸入文字找出下拉選項。空白或剛好等於某個選項時回傳全部，方便改選。"""
    text = query.strip().lower()
    if not text:
        return list(labels)
    exact = [label for label in labels if text == label.lower() or text == extras.get(label, "").lower()]
    if exact and exact_shows_all:
        return list(labels)
    return [label for label in labels if text in label.lower() or text in extras.get(label, "").lower()]


def enable_keyword_dropdown(combo: ttk.Combobox, choices: list[tuple[str, str]]) -> None:
    """可輸入的下拉：點進欄位或打字時，列出對到關鍵字的選項。"""
    labels = [label for _code, label in choices]
    extras = {label: code for code, label in choices}
    combo.configure(values=labels)

    def show(matches: list[str]) -> None:
        if not matches:
            combo.configure(values=labels)
            try:
                combo.tk.call("ttk::combobox::Unpost", combo._w)
            except tk.TclError:
                pass
            return
        combo.configure(values=matches)
        def post() -> None:
            try:
                if combo.winfo_exists():
                    combo.tk.call("ttk::combobox::Post", combo._w)
            except tk.TclError:
                pass
        combo.after(1, post)

    def on_press(event: tk.Event) -> None:
        try:
            element = combo.identify(event.x, event.y)
        except tk.TclError:
            return
        if "textarea" not in element:
            combo.configure(values=labels)

    def on_release(event: tk.Event) -> None:
        try:
            element = combo.identify(event.x, event.y)
        except tk.TclError:
            return
        if "textarea" not in element:
            return
        show(dropdown_matches(combo.get(), labels, extras, exact_shows_all=True))

    def on_key(event: tk.Event) -> None:
        if event.keysym in {"Up", "Down", "Return", "Escape", "Tab", "Shift_L", "Shift_R", "Control_L", "Control_R"}:
            return
        show(dropdown_matches(combo.get(), labels, extras, exact_shows_all=False))

    combo.bind("<ButtonPress-1>", on_press, add="+")
    combo.bind("<ButtonRelease-1>", on_release, add="+")
    combo.bind("<KeyRelease>", on_key, add="+")
    combo.bind("<<ComboboxSelected>>", lambda _event: combo.configure(values=labels), add="+")


def method_choice(parent, variable: tk.StringVar, options: list[tuple[str, str, str, str]]) -> tk.Frame:
    """並排的做法卡片。options 為 (值, 標題, 角標, 說明)，角標可留空。"""
    row = tk.Frame(parent, bg=BG)
    row.pack(fill="x", pady=(0, 8))
    cards: list[tuple[str, str, tk.Frame, tk.Frame, tk.Label, tk.Label, tk.Label | None]] = []

    def paint(*_args):
        current = variable.get()
        for value, title, card, head, title_lbl, desc_lbl, badge_lbl in cards:
            on = value == current
            bg = "#EFF6FF" if on else SURFACE
            card.configure(bg=bg, highlightbackground=PRIMARY if on else BORDER, highlightthickness=2 if on else 1)
            head.configure(bg=bg)
            title_lbl.configure(bg=bg, fg="#1E3A8A" if on else TEXT, text=(f"✓  {title}" if on else title))
            desc_lbl.configure(bg=bg)
            if badge_lbl is not None:
                badge_lbl.configure(bg="#FEF3C7")

    def select(value: str):
        variable.set(value)

    for index, (value, title, badge, desc) in enumerate(options):
        row.columnconfigure(index, weight=1, uniform="method")
        card = tk.Frame(row, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1, cursor="hand2")
        card.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 8, 0))
        head = tk.Frame(card, bg=SURFACE, cursor="hand2")
        head.pack(fill="x", padx=12, pady=(10, 0))
        title_lbl = tk.Label(head, text=title, font=(FONT, 11, "bold"), bg=SURFACE, fg=TEXT, cursor="hand2", anchor="w")
        title_lbl.pack(side="left")
        badge_lbl = None
        if badge:
            badge_lbl = tk.Label(
                head, text=badge, font=(FONT, 8, "bold"), bg="#FEF3C7", fg="#92400E", padx=6, pady=1, cursor="hand2",
            )
            badge_lbl.pack(side="left", padx=(8, 0))
        desc_lbl = tk.Label(
            card, text=desc, font=(FONT, 9), bg=SURFACE, fg=MUTED,
            justify="left", anchor="nw", wraplength=420, cursor="hand2",
        )
        desc_lbl.pack(fill="x", anchor="nw", padx=12, pady=(4, 12))

        def fit(event, label=desc_lbl):
            label.configure(wraplength=max(event.width - 24, 160))

        card.bind("<Configure>", fit)
        targets = [card, head, title_lbl, desc_lbl]
        if badge_lbl is not None:
            targets.append(badge_lbl)
        for widget in targets:
            widget.bind("<Button-1>", lambda _event, picked=value: select(picked))
        cards.append((value, title, card, head, title_lbl, desc_lbl, badge_lbl))

    variable.trace_add("write", paint)
    paint()
    return row


def choice_chips(parent, variable: tk.StringVar, labels: list[str]) -> tk.Frame:
    row = tk.Frame(parent, bg=SURFACE)
    buttons: list[tuple[str, tk.Label]] = []

    def paint(*_args):
        current = variable.get()
        for text, btn in buttons:
            on = text == current
            btn.configure(bg=PRIMARY if on else "#F3F4F6", fg="#FFFFFF" if on else TEXT)

    def pick(text: str):
        variable.set(text)

    for text in labels:
        btn = tk.Label(row, text=text, font=(FONT, 10), padx=12, pady=6, cursor="hand2")
        btn.bind("<Button-1>", lambda _e, value=text: pick(value))
        btn.pack(side="left", padx=(0, 6), pady=(6, 0))
        buttons.append((text, btn))
    variable.trace_add("write", paint)
    paint()
    return row


def toggle_card(parent, variable: tk.BooleanVar, title: str, desc: str = "") -> tk.Frame:
    card = tk.Frame(parent, bg=SURFACE, highlightthickness=1, cursor="hand2", padx=12, pady=8)
    title_lbl = tk.Label(card, text=title, font=(FONT, 11, "bold"), bg=SURFACE, fg=TEXT, cursor="hand2")
    title_lbl.pack(anchor="w")
    desc_lbl = None
    if desc:
        desc_lbl = tk.Label(card, text=desc, font=(FONT, 9), bg=SURFACE, fg=MUTED, cursor="hand2")
        desc_lbl.pack(anchor="w", pady=(2, 0))

    def paint(*_args):
        on = bool(variable.get())
        bg = "#EFF6FF" if on else SURFACE
        card.configure(bg=bg, highlightbackground=PRIMARY if on else BORDER)
        title_lbl.configure(bg=bg, fg="#1E3A8A" if on else TEXT, text=("✓   " if on else "○   ") + title)
        if desc_lbl is not None:
            desc_lbl.configure(bg=bg)

    def toggle(_event=None):
        variable.set(not bool(variable.get()))

    for widget in (card, title_lbl, desc_lbl):
        if widget is not None:
            widget.bind("<Button-1>", toggle)
    variable.trace_add("write", paint)
    paint()
    return card


def enable_dpi() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_SOURCE_PROMPT_PROFILES = {
    "ja": {
        "name": "日文",
        "srt_desc": "純日文 SRT 字幕",
        "expertise": "精通日語網路文化、次文化、遊戲與音樂領域",
        "asr_issue": (
            "語音辨識極易將專有名詞、人名、歌曲名、圈內術語轉成「同音異字」或「怪異片假名」"
            "（例如：將活動「公演」誤聽為「公園」、將人名或歌名拆成不合邏輯的漢字）。"
        ),
        "asr_fix": "回溯修正日文原文中的同音誤字、錯誤漢字拼寫與不自然斷詞，還原說話者真正想表達的日文詞彙",
        "work_orig": "先確認其正確日文原名並修正日文行",
        "honorific_zh": (
            "修正同音誤判的人名或團體名；中文譯文中的日文敬稱可依語境自然處理"
            "（例如「〜さん」譯為「桑」或「先生/小姐」，「〜ちゃん」保留「醬」或原名）。"
        ),
        "honorific_other": "修正同音誤判的人名或團體名；譯文中的日文敬稱（如「〜さん」「〜ちゃん」）依語境自然處理。",
        "filler": "「あの」「えっと」「なんか」等口頭禪與拉長音，依語氣自然融入譯文，不必每一個都硬翻成無意義的贅字。",
    },
    "en": {
        "name": "英文",
        "srt_desc": "純英文 SRT 字幕",
        "expertise": "精通英語網路文化、次文化、遊戲與音樂領域",
        "asr_issue": (
            "語音辨識極易將專有名詞、人名、歌曲名、縮寫與連音轉成「同音誤字」或「拼寫錯誤」"
            "（例如：將專有名詞或圈內術語誤聽為常見單字、大小寫與斷句錯位）。"
        ),
        "asr_fix": "回溯修正英文原文中的同音誤字、拼寫錯誤、大小寫與不自然斷詞，還原說話者真正想表達的英文詞彙",
        "work_orig": "先確認其正確英文原名並修正英文行",
        "honorific_zh": "修正同音誤判的人名、頻道名、團體名或外號；中文譯文中的稱呼依語境自然處理。",
        "honorific_other": "修正同音誤判的人名、頻道名、團體名或外號；譯文中的稱呼依語境自然處理。",
        "filler": "「uh」「um」「like」「you know」等口頭禪與語氣詞，依語氣自然融入譯文，不必每一個都硬翻成無意義的贅字。",
    },
    "ko": {
        "name": "韓文",
        "srt_desc": "純韓文 SRT 字幕",
        "expertise": "精通韓語網路文化、次文化、流行音樂與遊戲領域",
        "asr_issue": (
            "語音辨識極易將專有名詞、人名、歌曲名、外來語與連音轉成「同音異字」或「錯誤分詞」"
            "（例如：將人名、團體名或圈內縮略語拆成不合邏輯的韓文字）。"
        ),
        "asr_fix": "回溯修正韓文原文中的同音誤字、拼寫錯誤與不自然分詞，還原說話者真正想表達的韓文詞彙",
        "work_orig": "先確認其正確韓文原名並修正韓文行",
        "honorific_zh": (
            "修正同音誤判的人名或團體名；中文譯文中的韓文稱謂（如「오빠」「언니」「형」「누나」「〜님」「〜씨」）依語境自然處理。"
        ),
        "honorific_other": "修正同音誤判的人名或團體名；譯文中的韓文稱謂與敬稱依語境自然處理。",
        "filler": "「어」「음」「그냥」「막」等口頭禪與語氣詞，依語氣自然融入譯文，不必每一個都硬翻成無意義的贅字。",
    },
    "zh-CN": {
        "name": "簡體中文",
        "srt_desc": "純簡體中文 SRT 字幕",
        "expertise": "精通華語網路文化、次文化、遊戲與音樂領域",
        "asr_issue": "語音辨識極易將專有名詞、人名、歌曲名、網路梗與圈內術語轉成「同音錯別字」或「怪異斷詞」。",
        "asr_fix": "回溯修正簡體中文原文中的同音錯別字、專有名詞拼寫與不自然斷詞，還原說話者真正想表達的詞彙",
        "work_orig": "先確認其正確作品名稱並修正原文行",
        "honorific_zh": "修正同音誤判的人名、團體名與稱呼，並依目標語境自然調整用語。",
        "honorific_other": "修正同音誤判的人名、團體名與稱呼，並依語境自然翻成目標語言習慣的說法。",
        "filler": "「那個」「就是」「然後」「嗯」等口頭禪與拉長音，依語氣自然融入譯文，不必每一個都硬翻成無意義的贅字。",
    },
    "auto": {
        "name": "原文",
        "srt_desc": "純原文 SRT 字幕（請先自動判斷主要語言）",
        "expertise": "精通多國語言網路文化、次文化、遊戲與音樂領域",
        "asr_issue": "語音辨識極易將專有名詞、人名、歌曲名與圈內術語轉成「同音誤字」、「怪異音譯」或「拼寫錯誤」。",
        "asr_fix": "回溯修正原文中的同音誤字、錯誤拼寫與不自然斷詞，還原說話者真正想表達的詞彙",
        "work_orig": "先確認其正確原名並修正原文行",
        "honorific_zh": "修正同音誤判的人名、團體名與敬稱；中文譯文中的稱呼依語境自然處理。",
        "honorific_other": "修正同音誤判的人名、團體名與稱呼，並依語境自然處理。",
        "filler": "原文中的口頭禪、停頓詞與拉長音，依語氣自然融入譯文，不必每一個都硬翻成無意義的贅字。",
    },
}


def _resolve_target_prompt(target_label: str) -> dict[str, str]:
    raw = (target_label or "").strip()
    code = match_code(raw, TARGET_LANGS, allow_custom=True) or "zh-TW"
    if code == "zh-TW":
        return {
            "code": code,
            "display": "臺灣繁體中文",
            "audience": "臺灣觀眾",
            "line_name": "中文行",
            "is_zh": "1",
            "work_rule": (
                "中文行請加上《書名號》，並優先採用**華語圈最通用的正式譯名**"
                "（若該作品在華語圈普遍直接保留英文或原名，則保留通用寫法）。"
            ),
            "script_rule_title": "純繁體中文限制（零容忍）",
            "script_rule_body": (
                "中文行**嚴禁出現任何簡體字**（如「后、里、发、觉、体、转、么、于」等），"
                "且須符合臺灣繁體中文的用字與標點習慣。"
            ),
        }
    if code == "zh-CN":
        return {
            "code": code,
            "display": "簡體中文",
            "audience": "華語觀眾",
            "line_name": "中文行",
            "is_zh": "1",
            "work_rule": (
                "中文行請加上《書名號》，並優先採用**華語圈最通用的正式譯名**"
                "（若該作品在華語圈普遍直接保留英文或原名，則保留通用寫法）。"
            ),
            "script_rule_title": "純簡體中文規範",
            "script_rule_body": "中文行須統一使用規範簡體中文與標點習慣，不可夾雜繁簡混用。",
        }
    display = raw or code
    for pair_code, pair_label in TARGET_LANGS:
        if pair_code == code:
            display = pair_label
            break
    return {
        "code": code,
        "display": display,
        "audience": f"{display}母語觀眾",
        "line_name": f"{display}譯文行",
        "is_zh": "",
        "work_rule": (
            f"{display}譯文行請依該語言習慣標示作品名稱，並優先採用該語區最通用的正式譯名"
            "（若普遍直接保留原名，則保留通用寫法）。"
        ),
        "script_rule_title": f"自然{display}規範",
        "script_rule_body": (
            f"譯文行須完全符合{display}的自然語法、用字與標點習慣，"
            "不可殘留未翻完的原文（專有名詞與習慣保留詞除外）。"
        ),
    }


_PROMPT_LANG_SUFFIX = re.compile(
    r"\.[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?(?:\+[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?)?$"
)
_PROMPT_MODEL_PREFIX = re.compile(r"^【[^】]*】")


def _prompt_video_name(subtitle_path: str | Path | None) -> str:
    raw = str(subtitle_path or "").strip().strip('"')
    if not raw:
        return ""
    stem = Path(raw).stem.strip()
    if not stem:
        return ""
    cleaned = _PROMPT_LANG_SUFFIX.sub("", stem).strip()
    return cleaned or stem


def ai_subtitle_prompt(
    source_label: str,
    target_label: str,
    subtitle_path: str | Path | None = None,
) -> str:
    source_code = match_code(source_label, TRANSLATE_LANGS) or "ja"
    src = _SOURCE_PROMPT_PROFILES.get(source_code, _SOURCE_PROMPT_PROFILES["auto"])
    tgt = _resolve_target_prompt(target_label)

    src_name = src["name"]
    src_original = "原文" if src_name == "原文" else f"{src_name}原文"
    tgt_display = tgt["display"]
    honorific_rule = src["honorific_zh"] if tgt["is_zh"] else src["honorific_other"]
    filler_rule = src["filler"].replace("譯文", "中文") if tgt["is_zh"] else src["filler"]
    video_name = _prompt_video_name(subtitle_path)
    header = f"這是 [ {video_name} ] 的語音辨識原文字幕。\n\n" if video_name else ""

    return (
        f"{header}"
        f"你是一位{src['expertise']}的專業字幕翻譯與校對師。\n"
        f"我會提供一份由語音辨識（ASR）產生的{src['srt_desc']}。請你直接透過三階段推理與校對流程，"
        f"將{src_original}除錯潤字並翻譯成自然道地的「{tgt_display}」，最後輸出標準雙語 `.srt` 檔案。\n"
        "\n"
        "---\n"
        "\n"
        "### 一、 三階段全自動處理邏輯（必須在內部嚴格執行後再輸出）\n"
        "\n"
        "1. **第一階段：全篇通讀與背景自動推理（Global Context Inference）**\n"
        "    - 在動筆翻譯前，請先快速掃描整份 SRT 字幕的頭尾與高頻詞彙，自行建立這份音檔的「背景知識庫」：\n"
        "        - 判斷直播／影片類型（如：個人雜談、雙人連動、遊戲實況、歌回、企劃訪談等）。\n"
        "        - 推斷說話者身分、常見口頭禪、性格與說話節奏（如：自嘲、毒舌、謙虛、嗨咖等）。\n"
        "        - 盤點全篇反覆出現的**人名、團體名、歌曲名、遊戲名稱、活動名稱與圈內術語**。\n"
        f"2. **第二階段：ASR 語音辨識除錯與{src_name}潤字**\n"
        f"    - {src['asr_issue']}\n"
        f"    - 請依據第一階段推斷出的背景知識與領域常識，{src['asr_fix']}，但**不可擅自增減原意或改寫句型**。\n"
        f"3. **第三階段：自然口語化翻譯（{tgt_display}）**\n"
        f"    - 譯文必須像{tgt['audience']}在看直播時聽到的自然口語，貼合第一階段判讀出的說話者語氣與情緒起伏，避免生硬的逐字機翻或書面腔。\n"
        "\n"
        "---\n"
        "\n"
        "### 二、 專有名詞與用字規範\n"
        "\n"
        "1. **歌曲／作品／遊戲名稱處理**：\n"
        f"    - 遇到歌名、動畫、遊戲或企劃名稱時，{src['work_orig']}。\n"
        f"    - {tgt['work_rule']}\n"
        "2. **人名與稱呼**：\n"
        f"    - {honorific_rule}\n"
        f"3. **{tgt['script_rule_title']}**：\n"
        f"    - {tgt['script_rule_body']}\n"
        "4. **語氣詞處理**：\n"
        f"    - {filler_rule}\n"
        "\n"
        "---\n"
        "\n"
        "### 三、 輸出格式嚴格限制\n"
        "\n"
        "1. **檔案交付與防截斷**：\n"
        "    - 直接產出可下載的 `.srt` 檔案（對話回覆中**不要貼出字幕全文**，僅需簡短列出你推斷出的影片背景與修正的重點專有名詞即可；若這個環境不支援提供檔案下載，再把完整 `.srt` 放進程式碼區塊方便一次複製）。\n"
        "    - 若字幕行數過多超過單次輸出上限，請自動拆分成 `Part1`、`Part2` 等多個完整檔案，**絕對不可摘要、省略或中途截斷**。\n"
        "2. **結構鎖死**：\n"
        "    - 序號與時間軸必須 100% 原樣保留，不可合併、刪除或拆開段落（僅修正明顯的跨小時時間軸系統筆誤）。\n"
        "    - 每一段固定為四行結構：\n"
        "        1. 序號\n"
        "        2. 時間軸\n"
        f"        3. 修正後的正確{src_original}\n"
        f"        4. {tgt_display}譯文\n"
    )


def transcribe_word_prompt(
    source_label: str,
    target_label: str,
    subtitle_path: str | Path | None = None,
) -> str:
    """給 Transcribe 逐詞時間軸。背景與用字要求比照通用提示，輸入是尚未分句的詞。"""
    source_code = match_code(source_label, TRANSLATE_LANGS) or "ja"
    src = _SOURCE_PROMPT_PROFILES.get(source_code, _SOURCE_PROMPT_PROFILES["auto"])
    tgt = _resolve_target_prompt(target_label)

    src_name = src["name"]
    src_original = "原文" if src_name == "原文" else f"{src_name}原文"
    tgt_display = tgt["display"]
    honorific_rule = src["honorific_zh"] if tgt["is_zh"] else src["honorific_other"]
    filler_rule = src["filler"].replace("譯文", "中文") if tgt["is_zh"] else src["filler"]
    video_name = _PROMPT_MODEL_PREFIX.sub("", _prompt_video_name(subtitle_path)).strip()
    header = f"這是 [ {video_name} ] 的語音辨識逐詞稿。\n\n" if video_name else ""

    return (
        f"{header}"
        f"你是一位{src['expertise']}的專業字幕翻譯與校對師。\n"
        f"我會提供一份由語音辨識（ASR）產生的逐詞時間軸，而不是已經分好句的字幕。"
        f"每一段只是模型聽出來的一個詞，以及那個詞被說出來的時間。"
        f"請你直接透過三階段推理與校對流程，先把這些零碎的詞重組成分句，"
        f"再將{src_original}除錯潤字並翻譯成自然道地的「{tgt_display}」，最後輸出標準雙語 `.srt` 檔案。\n"
        "\n"
        "---\n"
        "\n"
        "### 一、 三階段全自動處理邏輯（必須在內部嚴格執行後再輸出）\n"
        "\n"
        "1. **第一階段：全篇通讀與背景自動推理（Global Context Inference）**\n"
        "    - 在動筆翻譯前，請先快速掃描整份逐詞稿的頭尾與高頻詞彙，自行建立這份音檔的「背景知識庫」：\n"
        "        - 判斷直播／影片類型（如：個人雜談、雙人連動、遊戲實況、歌回、企劃訪談等）。\n"
        "        - 推斷說話者身分、常見口頭禪、性格與說話節奏（如：自嘲、毒舌、謙虛、嗨咖等）。\n"
        "        - 盤點全篇反覆出現的**人名、團體名、歌曲名、遊戲名稱、活動名稱與圈內術語**。\n"
        f"2. **第二階段：ASR 語音辨識除錯與{src_name}潤字**\n"
        f"    - {src['asr_issue']}\n"
        f"    - 請依據第一階段推斷出的背景知識與領域常識，{src['asr_fix']}，但**不可擅自增減原意或改寫句型**。\n"
        f"3. **第三階段：自然口語化翻譯（{tgt_display}）**\n"
        f"    - 譯文必須像{tgt['audience']}在看直播時聽到的自然口語，貼合第一階段判讀出的說話者語氣與情緒起伏，避免生硬的逐字機翻或書面腔。\n"
        "\n"
        "---\n"
        "\n"
        "### 二、 專有名詞與用字規範\n"
        "\n"
        "1. **歌曲／作品／遊戲名稱處理**：\n"
        f"    - 遇到歌名、動畫、遊戲或企劃名稱時，{src['work_orig']}。\n"
        f"    - {tgt['work_rule']}\n"
        "2. **人名與稱呼**：\n"
        f"    - {honorific_rule}\n"
        f"3. **{tgt['script_rule_title']}**：\n"
        f"    - {tgt['script_rule_body']}\n"
        "4. **語氣詞處理**：\n"
        f"    - {filler_rule}\n"
        "\n"
        "---\n"
        "\n"
        "### 三、 輸出格式\n"
        "\n"
        "1. **檔案交付與防截斷**：\n"
        "    - 直接產出可下載的 `.srt` 檔案（對話回覆中**不要貼出字幕全文**，僅需簡短列出你推斷出的影片背景與修正的重點專有名詞即可；若這個環境不支援提供檔案下載，再把完整 `.srt` 放進程式碼區塊方便一次複製）。\n"
        "    - 若字幕行數過多超過單次輸出上限，請自動拆分成 `Part1`、`Part2` 等多個完整檔案，**絕對不可摘要、省略或中途截斷**。\n"
        "2. **把零碎的詞組成字幕**：\n"
        "    - 輸入還沒有分成句子。請自行重組，讓每一段都是觀眾讀得完、也跟得上說話的一句。\n"
        "    - 斷在哪裡、一段放進哪些詞、時間從哪裡到哪裡，請依語意、停頓和可讀性自己決定。詞上的時間只是這些字大約在什麼時候被說出來的依據。\n"
        "    - 每一段固定為四行結構：\n"
        "        1. 序號\n"
        "        2. 時間軸\n"
        f"        3. 修正後的正確{src_original}\n"
        f"        4. {tgt_display}譯文\n"
    )


def code_of(label: str, pairs: list[tuple[str, str]]) -> str:
    for code, text in pairs:
        if text == label:
            return code
    return pairs[0][0]


AUTH_SITE_CHOICES = [
    ("auto", "自動判斷"),
    (SITE_TWITCASTING, "TwitCasting"),
    (SITE_YOUTUBE, "YouTube"),
    (SITE_X, "X"),
]


class AuthDialog:
    """下載分頁附屬的登入憑證管理視窗（瀏覽器擴充一鍵同步 + cURL / cookies.txt 匯入）。"""

    def __init__(self, parent: tk.Tk, on_changed):
        self.parent = parent
        self.on_changed = on_changed
        self.win = tk.Toplevel(parent)
        self.win.title("管理登入憑證")
        self.win.minsize(680, 640)
        self.win.configure(bg=BG)
        self.win.transient(parent)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self.server = CookieSyncServer(on_synced=self._handle_synced_from_thread)
        self._row_widgets: dict[str, dict[str, object]] = {}
        self.sync_status = tk.StringVar(value="正在啟動本機同步接收器…")
        self.feedback = tk.StringVar(value="")
        self.site_choice = tk.StringVar(value=AUTH_SITE_CHOICES[0][1])

        self._build_ui()
        self.refresh_records()
        self._start_sync_server()
        center_window(self.win, 820, 860)

    def _build_ui(self) -> None:
        bottom = tk.Frame(self.win, bg="#F8FAFC", highlightbackground=BORDER, highlightthickness=1)
        bottom.pack(fill="x", side="bottom")
        self.feedback_bar = bottom
        inner = tk.Frame(bottom, bg="#F8FAFC")
        inner.pack(fill="x", padx=18, pady=10)
        self.feedback_lbl = tk.Label(
            inner, textvariable=self.feedback, font=(FONT, 9), fg=TEXT, bg="#F8FAFC",
            anchor="w", justify="left", wraplength=620,
        )
        self.feedback_lbl.pack(side="left", fill="x", expand=True)
        Btn(inner, "關閉", command=self.close, compact=True).pack(side="right", padx=(12, 0))

        scroll = ScrollArea(self.win)
        scroll.pack(fill="both", expand=True)
        shell = tk.Frame(scroll.body, bg=BG)
        shell.pack(fill="x", padx=18, pady=(16, 12))
        self._auth_scroll = scroll

        tk.Label(shell, text="登入憑證", font=(FONT, 16, "bold"), bg=BG, fg=TEXT, anchor="w").pack(
            anchor="w", pady=(0, 12)
        )

        saved = section(shell, "已儲存")
        header = tk.Frame(saved, bg=SURFACE)
        header.pack(fill="x", pady=(10, 2))
        for text, width in (("網站", 14), ("狀態", 16), ("上次更新", 20)):
            tk.Label(header, text=text, font=(FONT, 8), bg=SURFACE, fg=MUTED, width=width, anchor="w").pack(side="left")
        tk.Label(header, text="來源", font=(FONT, 8), bg=SURFACE, fg=MUTED, anchor="w").pack(side="left")
        self.rows_frame = tk.Frame(saved, bg=SURFACE)
        self.rows_frame.pack(fill="x")

        ext = section(shell, "瀏覽器同步", "登入網站後，按擴充圖示同步。")
        self.sync_status_lbl = tk.Label(
            ext, textvariable=self.sync_status, font=(FONT, 9, "bold"), fg="#166534", bg=SURFACE,
            anchor="w", justify="left",
        )
        self.sync_status_lbl.pack(fill="x", pady=(10, 4))
        ext_btns = tk.Frame(ext, bg=SURFACE)
        ext_btns.pack(fill="x", pady=(10, 0))
        Btn(ext_btns, "開啟擴充資料夾", command=self._open_extension_folder, variant="secondary", compact=True).pack(side="left")
        Btn(
            ext_btns, "複製 Chrome 擴充頁", compact=True,
            command=lambda: self._copy_text("chrome://extensions", "已複製 chrome://extensions，請貼到 Chrome 網址列。"),
        ).pack(side="left", padx=(8, 0))
        Btn(
            ext_btns, "複製 Edge 擴充頁", compact=True,
            command=lambda: self._copy_text("edge://extensions", "已複製 edge://extensions，請貼到 Edge 網址列。"),
        ).pack(side="left", padx=(8, 0))
        self.retry_sync_btn = Btn(ext_btns, "重試啟動接收", command=self._start_sync_server, compact=True)

        manual = section(shell, "cURL 或 cookies.txt")
        tk.Label(manual, text="網站", font=(FONT, 9), bg=SURFACE, fg=MUTED, anchor="w").pack(
            anchor="w", pady=(10, 0)
        )
        choice_chips(manual, self.site_choice, [label for _, label in AUTH_SITE_CHOICES]).pack(anchor="w")
        imp_btns = tk.Frame(manual, bg=SURFACE)
        imp_btns.pack(fill="x", pady=(12, 0))
        Btn(imp_btns, "從剪貼簿匯入 cURL", command=self._import_curl_clipboard, variant="primary", compact=True).pack(side="left")
        Btn(imp_btns, "讀取下載資料夾的 cookies.txt", command=self._import_latest_downloads, compact=True).pack(
            side="left", padx=(8, 0)
        )
        Btn(imp_btns, "選擇檔案", command=self._import_pick_file, compact=True).pack(side="left", padx=(8, 0))
        scroll.bind_wheel()

    def _selected_site_hint(self) -> str:
        return code_of(self.site_choice.get(), AUTH_SITE_CHOICES)

    def _set_feedback(self, text: str, ok: bool = True) -> None:
        self.feedback.set(text)
        bg = "#F0FDF4" if ok else "#FEF2F2"
        fg = "#166534" if ok else "#B91C1C"
        try:
            self.feedback_lbl.config(fg=fg, bg=bg)
            self.feedback_bar.config(bg=bg)
            self.feedback_lbl.master.config(bg=bg)
        except tk.TclError:
            pass

    def _start_sync_server(self) -> None:
        try:
            self.server.start()
            self.sync_status.set("可以同步。到瀏覽器按擴充圖示。")
            self.sync_status_lbl.config(fg="#166534")
            self.retry_sync_btn.pack_forget()
        except OSError as exc:
            self.sync_status.set(f"● 無法啟動本機接收（埠口 {SYNC_PORT} 可能被佔用）：{exc}")
            self.sync_status_lbl.config(fg="#B91C1C")
            self.retry_sync_btn.pack(side="left", padx=(8, 0))

    def _handle_synced_from_thread(self, record: AuthRecord) -> None:
        def update():
            if not self.win.winfo_exists():
                return
            self.refresh_records()
            self._set_feedback(
                f"已收到瀏覽器同步：{record.label}（更新時間：{record.updated_at}，共 {record.cookie_count} 筆 Cookie）",
                ok=True,
            )
            self.on_changed(record)

        try:
            self.win.after(0, update)
        except tk.TclError:
            pass

    def refresh_records(self) -> None:
        for child in self.rows_frame.winfo_children():
            child.destroy()
        for rec in list_auth_records():
            row = tk.Frame(self.rows_frame, bg=SURFACE)
            row.pack(fill="x", pady=3)
            tk.Label(row, text=rec.label, font=(FONT, 9, "bold"), bg=SURFACE, fg=TEXT, width=14, anchor="w").pack(side="left")
            if rec.exists:
                status_text = f"已儲存（{rec.cookie_count} 筆）" if rec.cookie_count else "已儲存"
                status_fg = "#047857"
                time_text = rec.updated_at or "—"
                source_text = rec.source or "—"
            else:
                status_text = "尚未設定"
                status_fg = MUTED
                time_text = "—"
                source_text = "—"
            tk.Label(row, text=status_text, font=(FONT, 9), fg=status_fg, bg=SURFACE, width=16, anchor="w").pack(side="left")
            tk.Label(row, text=time_text, font=(FONT, 9), fg=TEXT, bg=SURFACE, width=20, anchor="w").pack(side="left")
            tk.Label(row, text=source_text, font=(FONT, 9), fg=MUTED, bg=SURFACE, anchor="w").pack(
                side="left", fill="x", expand=True
            )
            Btn(
                row, "清除", variant="danger", compact=True,
                state="normal" if rec.exists else "disabled",
                command=lambda s=rec.site, lbl=rec.label: self._clear_site(s, lbl),
            ).pack(side="right")

    def _clear_site(self, site: str, label: str) -> None:
        if not messagebox.askyesno("清除憑證", f"確定要清除已儲存的 {label} 登入憑證嗎？", parent=self.win):
            return
        clear_site_cookies(site)
        self.refresh_records()
        self._set_feedback(f"已清除 {label} 的登入憑證。", ok=True)
        self.on_changed(None)

    def _open_extension_folder(self) -> None:
        folder = browser_extension_dir()
        if not folder.is_dir():
            messagebox.showerror("錯誤", f"找不到擴充功能資料夾：\n{folder}", parent=self.win)
            return
        try:
            open_folder(folder)
            self._set_feedback(f"已開啟擴充資料夾：{folder}", ok=True)
        except Exception as exc:
            messagebox.showerror("錯誤", f"無法開啟資料夾：\n{exc}", parent=self.win)

    def _copy_text(self, value: str, note: str) -> None:
        self.win.clipboard_clear()
        self.win.clipboard_append(value)
        self.win.update()
        self._set_feedback(note, ok=True)

    def _import_curl_clipboard(self) -> None:
        try:
            raw = self.win.clipboard_get()
        except tk.TclError:
            self._set_feedback("剪貼簿裡沒有文字。請先在瀏覽器複製 cURL。", ok=False)
            return
        try:
            rec = import_from_curl_text(raw, site_hint=self._selected_site_hint())
        except Exception as exc:
            self._set_feedback(str(exc), ok=False)
            messagebox.showerror("匯入失敗", str(exc), parent=self.win)
            return
        self.refresh_records()
        self._set_feedback(
            f"已從 cURL 更新 {rec.label} 登入憑證（{rec.updated_at}，共 {rec.cookie_count} 筆 Cookie）。",
            ok=True,
        )
        self.on_changed(rec)

    def _import_latest_downloads(self) -> None:
        try:
            found, records = import_latest_from_downloads(site_hint=self._selected_site_hint())
        except Exception as exc:
            self._set_feedback(str(exc), ok=False)
            messagebox.showerror("找不到檔案", str(exc), parent=self.win)
            return
        self.refresh_records()
        summary = "、".join(f"{r.label}（{r.updated_at}）" for r in records)
        self._set_feedback(f"已從 {found.name} 匯入：{summary}", ok=True)
        self.on_changed(records[0] if records else None)

    def _import_pick_file(self) -> None:
        selected = filedialog.askopenfilename(
            parent=self.win,
            filetypes=[("cookies", "*.txt"), ("所有檔案", "*.*")],
        )
        if not selected:
            return
        try:
            records = import_from_cookie_file(Path(selected), site_hint=self._selected_site_hint())
        except Exception as exc:
            self._set_feedback(str(exc), ok=False)
            messagebox.showerror("匯入失敗", str(exc), parent=self.win)
            return
        self.refresh_records()
        summary = "、".join(f"{r.label}（{r.updated_at}）" for r in records)
        self._set_feedback(f"已匯入 {Path(selected).name}：{summary}", ok=True)
        self.on_changed(records[0] if records else None)

    def focus(self) -> None:
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
        except tk.TclError:
            pass

    def close(self) -> None:
        self.server.stop()
        try:
            self.win.destroy()
        except tk.TclError:
            pass


class UpdateDialog:
    """版本更新視窗：顯示更新日誌、下載進度並執行自動更新或 git pull。"""

    def __init__(self, parent: tk.Tk, info: UpdateInfo, is_busy_fn, on_restart_for_update):
        self.parent = parent
        self.info = info
        self.is_busy_fn = is_busy_fn
        self.on_restart_for_update = on_restart_for_update
        self.stop_event = threading.Event()
        self._working = False

        self.win = tk.Toplevel(parent)
        self.win.title(f"發現新版本 {info.tag_name}")
        self.win.minsize(520, 420)
        self.win.configure(bg=BG)
        self.win.transient(parent)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self.status_var = tk.StringVar(value=self._initial_hint())
        self._build_ui()
        center_window(self.win, 620, 480)

    def _initial_hint(self) -> str:
        if is_frozen_app():
            return "完成後會重新開啟。"
        return "將更新程式碼。"

    def _build_ui(self) -> None:
        size_text = f"  ·  約 {self.info.asset_size / (1024 * 1024):.1f} MB" if self.info.asset_size > 0 else ""
        banner = tk.Frame(self.win, bg=PRIMARY)
        banner.pack(fill="x")
        tk.Label(banner, text="有新版本", font=(FONT, 9), bg=PRIMARY, fg="#DBEAFE", anchor="w").pack(
            anchor="w", padx=20, pady=(16, 0)
        )
        tk.Label(
            banner,
            text=f"v{self.info.current_version}   →   {self.info.tag_name}{size_text}",
            font=(FONT, 16, "bold"), bg=PRIMARY, fg="#FFFFFF", anchor="w",
        ).pack(anchor="w", padx=20, pady=(2, 16))

        btns = tk.Frame(self.win, bg=BG)
        btns.pack(fill="x", side="bottom", padx=20, pady=(0, 16))
        action_label = "下載並自動更新" if is_frozen_app() else "更新原始碼（git pull）"
        self.action_btn = Btn(btns, action_label, command=self._start_update, variant="primary")
        self.action_btn.pack(side="left")
        self.cancel_btn = Btn(btns, "關閉", command=self.close)
        self.cancel_btn.pack(side="right")
        link = tk.Label(btns, text="前往 GitHub Release 頁面", font=(FONT, 9, "underline"), fg=PRIMARY, bg=BG, cursor="hand2")
        link.pack(side="left", padx=(14, 0))
        link.bind("<Button-1>", lambda _e: webbrowser.open(self.info.release_url))
        link.bind("<Enter>", lambda _e: link.config(fg="#1E40AF"))
        link.bind("<Leave>", lambda _e: link.config(fg=PRIMARY))

        status = tk.Label(
            self.win, textvariable=self.status_var, font=(FONT, 9), fg=MUTED, bg=BG,
            anchor="w", justify="left", wraplength=560,
        )
        status.pack(fill="x", side="bottom", padx=20, pady=(0, 8))
        self.progress = ttk.Progressbar(self.win, style="Modern.Horizontal.TProgressbar", mode="determinate", maximum=100)
        self.progress.pack(fill="x", side="bottom", padx=20, pady=(8, 4))

        body = tk.Frame(self.win, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=(16, 8))
        tk.Label(body, text="這次更新了什麼", font=(FONT, 10, "bold"), bg=BG, fg=TEXT, anchor="w").pack(anchor="w")
        notes_frame = tk.Frame(body, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        notes_frame.pack(fill="both", expand=True, pady=(8, 0))
        scroll = ttk.Scrollbar(notes_frame)
        notes_box = tk.Text(
            notes_frame, height=8, font=(FONT, 10), wrap="word", bg=SURFACE, fg=TEXT,
            relief="flat", bd=0, padx=12, pady=10, highlightthickness=0, yscrollcommand=scroll.set,
        )
        scroll.config(command=notes_box.yview)
        scroll.pack(side="right", fill="y")
        notes_box.pack(side="left", fill="both", expand=True)
        notes_box.insert("1.0", self.info.notes or "（此版本未填寫更新說明，可點下方連結到 GitHub 查看。）")
        notes_box.config(state="disabled")

    def _set_status(self, text: str) -> None:
        try:
            self.win.after(0, lambda: self.status_var.set(text))
        except tk.TclError:
            pass

    def _set_download_progress(self, downloaded: int, total: int, pct: float, speed_mb: float) -> None:
        dl_mb = downloaded / (1024 * 1024)
        if total > 0:
            tot_mb = total / (1024 * 1024)
            text = f"下載更新中：{pct:.1f}%（{dl_mb:.1f} / {tot_mb:.1f} MB，速度 {speed_mb:.1f} MB/s）"
        else:
            text = f"下載更新中：已下載 {dl_mb:.1f} MB（速度 {speed_mb:.1f} MB/s）"

        def apply():
            try:
                if total > 0:
                    self.progress.config(mode="determinate", value=min(100.0, pct))
                self.status_var.set(text)
            except tk.TclError:
                pass

        try:
            self.win.after(0, apply)
        except tk.TclError:
            pass

    def _start_update(self) -> None:
        if self._working:
            return
        if self.is_busy_fn():
            messagebox.showwarning(
                "無法立即更新",
                "目前仍有下載、轉字幕、翻譯或封裝作業正在進行中。\n請等任務完成或按「停止」後再執行更新。",
                parent=self.win,
            )
            return

        self._working = True
        self.stop_event.clear()
        self.action_btn.config(state="disabled")
        self.cancel_btn.config(text="取消")

        if is_frozen_app():
            if not self.info.asset_url:
                self._working = False
                self.action_btn.config(state="normal")
                self.cancel_btn.config(text="關閉")
                if messagebox.askyesno(
                    "手動下載",
                    "此版本沒有附帶自動更新壓縮檔，要開啟 GitHub Release 頁面手動下載嗎？",
                    parent=self.win,
                ):
                    webbrowser.open(self.info.release_url)
                return

            def frozen_worker():
                try:
                    prepare_and_launch_frozen_update(
                        self.info,
                        on_status=self._set_status,
                        on_download_progress=self._set_download_progress,
                        stop_event=self.stop_event,
                    )
                    self.win.after(0, self.on_restart_for_update)
                except InterruptedError:
                    self._finish_worker("已取消更新。")
                except Exception as exc:
                    self._finish_worker(f"更新失敗：{exc}", show_error=str(exc))

            threading.Thread(target=frozen_worker, daemon=True).start()
        else:
            self.progress.config(mode="indeterminate")
            self.progress.start(12)
            self.status_var.set("正在執行 git pull 更新原始碼...")

            def git_worker():
                try:
                    out = update_git_checkout()
                    def done_ok():
                        self._working = False
                        try:
                            self.progress.stop()
                            self.progress.config(mode="determinate", value=100)
                            self.status_var.set("更新完成！請關閉並重新啟動程式以套用新版本。")
                            self.cancel_btn.config(text="關閉")
                            messagebox.showinfo(
                                "更新完成",
                                f"原始碼已更新：\n{out}\n\n請重新啟動程式以套用新版本。",
                                parent=self.win,
                            )
                        except tk.TclError:
                            pass

                    self.win.after(0, done_ok)
                except Exception as exc:
                    self._finish_worker(f"更新失敗：{exc}", show_error=str(exc))

            threading.Thread(target=git_worker, daemon=True).start()

    def _finish_worker(self, status_text: str, show_error: str | None = None) -> None:
        def reset():
            self._working = False
            try:
                self.progress.stop()
                self.progress.config(mode="determinate", value=0)
                self.status_var.set(status_text)
                self.action_btn.config(state="normal")
                self.cancel_btn.config(text="關閉")
                if show_error:
                    messagebox.showerror("更新失敗", show_error, parent=self.win)
            except tk.TclError:
                pass

        try:
            self.win.after(0, reset)
        except tk.TclError:
            pass

    def focus(self) -> None:
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
        except tk.TclError:
            pass

    def close(self) -> None:
        if self._working:
            self.stop_event.set()
            self.status_var.set("正在取消更新，請稍候...")
            return
        try:
            self.win.destroy()
        except tk.TclError:
            pass


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title(f"影片工作台 v{APP_VERSION}")
        root.minsize(920, 700)
        apply_theme(root)
        DEFAULT_DOWNLOADS.mkdir(parents=True, exist_ok=True)

        self.update_info: UpdateInfo | None = None
        self._update_dialog: UpdateDialog | None = None

        shell = tk.Frame(root, bg=BG)
        shell.pack(fill="both", expand=True)
        header = tk.Frame(shell, bg=BG)
        header.pack(fill="x", padx=20, pady=(16, 10))
        tk.Label(header, text="YT", font=(FONT, 11, "bold"), bg=PRIMARY, fg="#FFFFFF", padx=8, pady=4).pack(side="left")
        titles = tk.Frame(header, bg=BG)
        titles.pack(side="left", padx=(10, 0))
        tk.Label(titles, text="影片工作台", font=(FONT, 16, "bold"), bg=BG, fg=TEXT, anchor="w").pack(anchor="w")
        tk.Label(header, text=f"v{APP_VERSION}", font=(FONT, 9), bg="#E7ECF5", fg="#475569", padx=8, pady=3).pack(side="right")

        self.update_bar = tk.Frame(shell, bg="#EFF6FF", highlightbackground="#BFDBFE", highlightthickness=1)
        self.update_msg = tk.StringVar()
        tk.Label(
            self.update_bar, textvariable=self.update_msg, font=(FONT, 9),
            bg="#EFF6FF", fg="#1E3A8A", anchor="w",
        ).pack(side="left", padx=(12, 6), pady=8)
        self.update_link = tk.Label(
            self.update_bar, text="立即更新", font=(FONT, 9, "bold"),
            bg="#EFF6FF", fg=PRIMARY, cursor="hand2",
        )
        self.update_link.pack(side="left", pady=8)
        self.update_link.bind("<Button-1>", lambda _e: self._open_update_dialog())
        self.update_link.bind("<Enter>", lambda _e: self.update_link.config(fg="#1E40AF"))
        self.update_link.bind("<Leave>", lambda _e: self.update_link.config(fg=PRIMARY))
        dismiss = tk.Label(self.update_bar, text="稍後", font=(FONT, 9), bg="#EFF6FF", fg=MUTED, cursor="hand2", padx=10)
        dismiss.pack(side="right", pady=8)
        dismiss.bind("<Button-1>", lambda _e: self.update_bar.pack_forget())

        self.stepbar = StepBar(shell, self.show_step)
        self.stepbar.pack(fill="x", padx=20, pady=(12, 0))

        self.body = tk.Frame(shell, bg=BG)
        self.body.pack(fill="both", expand=True, pady=(8, 0))
        self.pages: dict[str, tk.Frame] = {}
        download_page, download_form, download_scroll = self._make_page()
        whisper_page, whisper_form, whisper_scroll = self._make_page()
        translate_page, translate_form, translate_scroll = self._make_page()
        mux_page, mux_form, mux_scroll = self._make_page()
        self.pages["download"] = download_page
        self.pages["whisper"] = whisper_page
        self.pages["translate"] = translate_page
        self.pages["mux"] = mux_page
        self._build_download(download_page, download_form, download_scroll)
        self._build_whisper(whisper_page, whisper_form, whisper_scroll)
        self._build_translate(translate_page, translate_form, translate_scroll)
        self._build_mux(mux_page, mux_form, mux_scroll)
        self.stepbar.select("download")
        self._fit_initial_window()

        self.dl_stop = threading.Event()
        self.dl_pause = threading.Event()
        self.whisper_stop = threading.Event()
        self.translate_stop = threading.Event()
        self.mux_stop = threading.Event()
        self.dl_last = DEFAULT_DOWNLOADS
        self.whisper_last = DEFAULT_DOWNLOADS
        self.translate_last = DEFAULT_DOWNLOADS
        self.mux_last = DEFAULT_DOWNLOADS
        self._busy = {"dl": False, "whisper": False, "translate": False, "mux": False}
        self._auth_dialog: AuthDialog | None = None
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._start_update_check()

    def _start_update_check(self):
        def worker():
            try:
                info = check_for_update(APP_VERSION)
            except Exception:
                return
            if info is not None:
                try:
                    self.root.after(0, lambda: self._show_update_bar(info))
                except tk.TclError:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    def _show_update_bar(self, info: UpdateInfo):
        self.update_info = info
        self.update_msg.set(f"發現新版本 {info.tag_name}（目前 v{info.current_version}）")
        try:
            self.update_bar.pack(fill="x", padx=20, pady=(10, 0), before=self.stepbar)
        except tk.TclError:
            pass

    def _open_update_dialog(self):
        if self.update_info is None:
            return
        if self._update_dialog is not None:
            try:
                if self._update_dialog.win.winfo_exists():
                    self._update_dialog.focus()
                    return
            except tk.TclError:
                pass
            self._update_dialog = None
        self._update_dialog = UpdateDialog(
            self.root,
            self.update_info,
            is_busy_fn=lambda: any(self._busy.values()),
            on_restart_for_update=self._on_close,
        )

    def _on_close(self):
        if self._auth_dialog is not None:
            self._auth_dialog.close()
            self._auth_dialog = None
        if self._update_dialog is not None:
            try:
                if self._update_dialog.win.winfo_exists():
                    self._update_dialog.win.destroy()
            except tk.TclError:
                pass
            self._update_dialog = None
        self.root.destroy()

    def _scroll_of(self, page: tk.Frame) -> ScrollArea:
        return next(child for child in page.winfo_children() if isinstance(child, ScrollArea))

    def _form_heights(self) -> list[int]:
        saved_step = self.stepbar._current or "download"
        saved_mode = self.tr_mode.get()
        heights: list[int] = []
        try:
            for key, page in self.pages.items():
                self.stepbar.select(key)
                choices = ("ai", "google") if key == "translate" else (None,)
                for choice in choices:
                    if choice is not None:
                        self.tr_mode.set(choice)
                    self.root.update_idletasks()
                    heights.append(self._scroll_of(page).body.winfo_reqheight())
        finally:
            self.tr_mode.set(saved_mode)
            self.stepbar.select(saved_step)
            self.root.update_idletasks()
        return heights

    def _fit_initial_window(self) -> None:
        left, top, right, bottom = work_area()
        avail_w = max(1, right - left)
        avail_h = max(1, bottom - top)
        width = min(1080, max(920, avail_w - 32))
        self.root.withdraw()
        # 先在畫面外用螢幕可容納的高度排版，量到的才是不換行、也不出現捲軸時的內容高度。
        self.root.geometry(f"{width}x{max(480, avail_h - 48)}+{left}+{-avail_h - 80}")
        self.root.deiconify()
        self.root.update_idletasks()
        self.root.update()

        max_form = max(self._form_heights())
        canvas = self._scroll_of(self.pages[self.stepbar._current or "download"]).canvas
        chrome = max(0, self.root.winfo_height() - canvas.winfo_height())
        border_top = max(0, self.root.winfo_rooty() - self.root.winfo_y())
        border_side = max(0, self.root.winfo_rootx() - self.root.winfo_x())
        limit = avail_h - border_top - border_side - 8
        if limit < 480:
            limit = max(480, avail_h - 16)
        height = min(chrome + max_form, limit)
        self.root.minsize(920, min(700, height))
        center_window(self.root, width, height)

    def show_step(self, key: str) -> None:
        for name, page in self.pages.items():
            if name == key:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()

    def _make_page(self):
        page = tk.Frame(self.body, bg=BG)
        scroll = ScrollArea(page)
        form = tk.Frame(scroll.body, bg=BG)
        form.pack(fill="x", padx=20, pady=(2, 6))
        return page, form, scroll

    def _entry_row(self, parent, variable, button_text, command, font=None, readonly=False):
        row = tk.Frame(parent, bg=SURFACE)
        row.pack(fill="x", pady=(8, 0))
        field = Field(row, variable, font=font, readonly=readonly)
        field.pack(side="left", fill="x", expand=True)
        button = Btn(row, button_text, command=command, compact=True)
        button.pack(side="left", padx=(8, 0))
        return field, button

    def _actions(self, parent, start_text, start_cmd, stop_cmd, open_cmd, status: tk.StringVar, pause_cmd=None):
        bar = tk.Frame(parent, bg=BG)
        bar.pack(side="bottom", fill="x", padx=20, pady=(8, 10))
        start = Btn(bar, start_text, command=start_cmd, variant="primary")
        start.pack(side="left")
        pause = None
        if pause_cmd is not None:
            pause = Btn(bar, "暫停", command=pause_cmd, state="disabled")
            pause.pack(side="left", padx=(8, 0))
        stop = Btn(bar, "停止", command=stop_cmd, state="disabled")
        stop.pack(side="left", padx=(8, 0))
        Btn(bar, "開啟資料夾", command=open_cmd).pack(side="left", padx=(8, 0))
        tk.Label(bar, textvariable=status, font=(FONT, 9), bg=BG, fg=MUTED, anchor="e").pack(side="right", padx=(16, 0))
        return start, stop, pause

    def _log_box(self, parent):
        status = tk.StringVar(value="準備就緒")
        wrap = tk.Frame(parent, bg=BG)
        wrap.pack(fill="x", pady=(2, 0))
        tk.Label(wrap, text="執行紀錄", font=(FONT, 10, "bold"), bg=BG, fg=TEXT, anchor="w").pack(anchor="w", pady=(0, 4))
        frame = tk.Frame(wrap, bg="#F8FAFC", highlightbackground=BORDER, highlightthickness=1)
        frame.pack(fill="x")
        scroll = ttk.Scrollbar(frame)
        box = tk.Text(
            frame, height=3, font=(FONT, 9), wrap="word", bg="#F8FAFC", fg=TEXT,
            relief="flat", bd=0, padx=10, pady=4, highlightthickness=0,
            selectbackground="#DBEAFE", selectforeground=TEXT, yscrollcommand=scroll.set,
        )
        scroll.config(command=box.yview)
        scroll.pack(side="right", fill="y")
        box.pack(side="left", fill="both", expand=True)
        return status, box

    def _segmented(self, parent, variable: tk.StringVar, options, command) -> None:
        wrap = tk.Frame(parent, bg="#E5E7EB", padx=3, pady=3)
        wrap.pack(anchor="w")
        buttons: dict[str, tk.Label] = {}

        def paint(*_args):
            current = variable.get()
            for value, btn in buttons.items():
                on = value == current
                btn.configure(
                    bg=SURFACE if on else "#E5E7EB",
                    fg=TEXT if on else MUTED,
                    font=(FONT, 10, "bold") if on else (FONT, 10),
                )

        def select(value: str):
            variable.set(value)
            command()

        for value, label in options:
            btn = tk.Label(wrap, text=label, padx=16, pady=6, cursor="hand2")
            btn.pack(side="left")
            btn.bind("<Button-1>", lambda _e, picked=value: select(picked))
            buttons[value] = btn
        variable.trace_add("write", paint)
        paint()

    def _callout(self, parent, variable: tk.StringVar) -> None:
        box = tk.Frame(parent, bg="#EFF6FF", highlightbackground="#DBEAFE", highlightthickness=1)
        tk.Label(
            box, textvariable=variable, bg="#EFF6FF", fg="#1E3A8A", font=(FONT, 9),
            anchor="w", justify="left", wraplength=760, padx=12, pady=8,
        ).pack(fill="x")

        def sync(*_args):
            if variable.get().strip():
                if not box.winfo_ismapped():
                    box.pack(fill="x", pady=(10, 0))
            else:
                box.pack_forget()

        variable.trace_add("write", sync)
        sync()

    def _report(self, status: tk.StringVar, box: tk.Text):
        def report(message: str, to_log: bool = True):
            def update():
                try:
                    status.set(message)
                    if to_log:
                        box.insert("end", message + "\n")
                        box.see("end")
                except tk.TclError:
                    pass

            try:
                self.root.after(0, update)
            except tk.TclError:
                pass

        return report

    def _run(self, key: str, worker, start_btn, stop_btn, stop_event: threading.Event, busy: str, idle: str, restore=None):
        if self._busy[key]:
            return
        self._busy[key] = True
        stop_event.clear()

        def wrapped():
            try:
                worker()
            finally:
                def finish():
                    self._busy[key] = False
                    try:
                        if restore is not None:
                            restore()
                        else:
                            start_btn.config(state="normal", text=idle)
                        stop_btn.config(state="disabled")
                    except tk.TclError:
                        pass

                try:
                    self.root.after(0, finish)
                except tk.TclError:
                    pass

        start_btn.config(state="disabled", text=busy)
        stop_btn.config(state="normal")
        threading.Thread(target=wrapped, daemon=True).start()

    def _finish_ok(self, title: str, message: str):
        self.root.after(0, lambda: messagebox.showinfo(title, message))

    def _finish_error(self, message: str):
        self.root.after(0, lambda: messagebox.showerror("錯誤", message))

    def _watch_stop(self, exc: Exception, report) -> bool:
        if isinstance(exc, JobStopped) or is_stopped(exc):
            output = exc.output if isinstance(exc, JobStopped) else None
            if output:
                report(f"已停止，目前內容已存到：{output}")
            else:
                report("已停止")
            return True
        text = str(exc).strip() or exc.__class__.__name__
        report("失敗：" + text)
        self._finish_error(text if len(text) < 900 else text[:900] + "...")
        return False

    def _build_download(self, page, form, scroll):
        source = section(
            form,
            "影片網址",
            "支援 YouTube、TwitCasting 直播存檔，以及 X（Twitter）直播與回放。X 請貼 https://x.com/i/broadcasts/編號。",
        )
        self.dl_mode = tk.StringVar(value="download")
        mode_row = tk.Frame(source, bg=SURFACE)
        mode_row.pack(anchor="w", pady=(6, 0))
        self._segmented(
            mode_row,
            self.dl_mode,
            (("download", "一般下載"), ("record", "錄製直播")),
            self._sync_download_mode,
        )
        self.dl_mode_hint = tk.StringVar()
        tk.Label(
            source, textvariable=self.dl_mode_hint, font=(FONT, 9), bg=SURFACE, fg=MUTED,
            anchor="w", justify="left", wraplength=860,
        ).pack(anchor="w", pady=(8, 0))
        self.record_from_now = tk.BooleanVar(value=False)
        self.record_from_now_btn = Check(source, text="從按下開始錄", variable=self.record_from_now)
        self.dl_url = tk.StringVar()
        _url_field, _url_button = self._entry_row(
            source, self.dl_url, "貼上網址", self._paste(self.dl_url), font=("Consolas", 11),
        )
        self._dl_url_row = _url_field.master
        self.dl_url.trace_add("write", lambda *_: self._sync_download_mode())
        self._sync_download_mode()
        login_row = tk.Frame(source, bg=SURFACE)
        login_row.pack(fill="x", pady=(8, 0))
        self.auth_summary = tk.StringVar(value=format_auth_summary())
        tk.Label(
            login_row, textvariable=self.auth_summary, font=(FONT, 9), bg=SURFACE, fg=TEXT,
            anchor="w", justify="left",
        ).pack(side="left", fill="x", expand=True)
        Btn(login_row, "管理憑證", command=self._open_auth_dialog, compact=True).pack(side="right", padx=(12, 0))

        output = section(form, "要下載什麼")
        picks = tk.Frame(output, bg=SURFACE)
        picks.pack(fill="x", pady=(12, 0))
        picks.columnconfigure(0, weight=1)
        picks.columnconfigure(1, weight=1)
        self.want_mp4 = tk.BooleanVar(value=True)
        self.want_mp3 = tk.BooleanVar(value=True)
        toggle_card(picks, self.want_mp4, "MP4 影片").grid(row=0, column=0, sticky="ew", padx=(0, 6))
        toggle_card(picks, self.want_mp3, "MP3 聲音").grid(row=0, column=1, sticky="ew", padx=(6, 0))
        tk.Label(output, text="畫質", font=(FONT, 10, "bold"), bg=SURFACE, fg=TEXT, anchor="w").pack(
            anchor="w", pady=(14, 0)
        )
        self.dl_quality = tk.StringVar(value=dict(VIDEO_QUALITY_CHOICES)["best"])
        choice_chips(output, self.dl_quality, [label for _, label in VIDEO_QUALITY_CHOICES]).pack(anchor="w")

        save = section(form, "存到哪裡")
        self.dl_path = tk.StringVar(value=str(DEFAULT_DOWNLOADS))
        self._entry_row(save, self.dl_path, "變更資料夾", lambda: self._choose_dir(self.dl_path), readonly=True)

        self.dl_status, self.dl_log = self._log_box(form)
        self.dl_start, self.dl_stop_btn, self.dl_pause_btn = self._actions(
            page, "開始下載", self.start_download, self._stop_download, lambda: self._open(self.dl_last), self.dl_status,
            pause_cmd=self._toggle_record_pause,
        )
        scroll.pack(fill="both", expand=True)
        scroll.bind_wheel()

    def _build_whisper(self, page, form, scroll):
        source = section(form, "聲音來源")
        mode_row = tk.Frame(source, bg=SURFACE)
        mode_row.pack(anchor="w", pady=(6, 0))
        self.whisper_mode = tk.StringVar(value="file")
        self._segmented(mode_row, self.whisper_mode, (("file", "本機檔案"), ("url", "網址")), self._sync_whisper_mode)
        self.whisper_source = tk.StringVar()
        _field, self.whisper_pick = self._entry_row(
            source, self.whisper_source, "選擇檔案", self._choose_media, font=("Consolas", 11)
        )

        options = section(form, "辨識設定")
        tk.Label(options, text="影片主要語言", font=(FONT, 10, "bold"), bg=SURFACE, fg=TEXT, anchor="w").pack(
            anchor="w", pady=(6, 0)
        )
        self.whisper_lang = tk.StringVar(value=WHISPER_LANGS[0][1])
        choice_chips(options, self.whisper_lang, [item[1] for item in WHISPER_LANGS]).pack(anchor="w")
        tk.Label(options, text="模型", font=(FONT, 10, "bold"), bg=SURFACE, fg=TEXT, anchor="w").pack(
            anchor="w", pady=(8, 0)
        )
        self.whisper_model = tk.StringVar(value=WHISPER_MODELS[0][1])
        ttk.Combobox(
            options, textvariable=self.whisper_model, state="readonly",
            values=[item[1] for item in WHISPER_MODELS], font=(FONT, 10),
        ).pack(fill="x", pady=(6, 0))

        flags = tk.Frame(options, bg=SURFACE)
        flags.pack(anchor="w", pady=(8, 0))
        self.reuse_mp3 = tk.BooleanVar(value=True)
        self.overwrite_srt = tk.BooleanVar(value=False)
        self.transcribe_clean = tk.BooleanVar(value=False)
        Check(flags, text="已有 MP3 就直接用", variable=self.reuse_mp3).pack(side="left", padx=(0, 16))
        Check(flags, text="覆蓋產出字幕", variable=self.overwrite_srt).pack(side="left", padx=(0, 16))
        self.transcribe_clean_btn = Check(flags, text="去除口語贅詞", variable=self.transcribe_clean)
        self.transcribe_clean_btn.pack(side="left")
        self.whisper_model.trace_add("write", self._sync_speech_model)

        save = section(form, "字幕與提示語")
        self.whisper_path = tk.StringVar(value=str(DEFAULT_DOWNLOADS))
        self._entry_row(save, self.whisper_path, "變更資料夾", lambda: self._choose_dir(self.whisper_path), readonly=True)
        prompt_row = tk.Frame(save, bg=SURFACE)
        prompt_row.pack(fill="x", pady=(8, 0))
        tk.Label(prompt_row, text="提示語", font=(FONT, 9), bg=SURFACE, fg=MUTED, width=8, anchor="w").pack(side="left")
        self.whisper_prompt = tk.StringVar()
        self.whisper_prompt_field = Field(prompt_row, self.whisper_prompt)
        self.whisper_prompt_field.pack(side="left", fill="x", expand=True)
        self.whisper_prompt_entry = self.whisper_prompt_field.entry
        self._sync_speech_model()

        self.whisper_status, self.whisper_log = self._log_box(form)
        self.whisper_start, self.whisper_stop_btn, _pause = self._actions(
            page, "開始轉字幕", self.start_whisper, self._stop_whisper, lambda: self._open(self.whisper_last), self.whisper_status,
        )
        scroll.pack(fill="both", expand=True)
        scroll.bind_wheel()

    def _build_translate(self, page, form, scroll):
        source = section(form, "純原文字幕檔")
        self.tr_path = tk.StringVar()
        self._entry_row(source, self.tr_path, "選擇檔案", self._choose_subtitle, font=("Consolas", 11))

        self.tr_mode = tk.StringVar(value="ai")
        method_choice(
            form,
            self.tr_mode,
            [
                (
                    "ai",
                    "交給其他 AI",
                    "推薦",
                    "依檔名和翻譯方向組成通用提示。複製後連同原文 SRT 交給其他 AI，補足背景知識，並以全文上下文翻譯。",
                ),
                ("google", "Google 翻譯", "", "交給 Google 機翻，效果較差。"),
            ],
        )

        langs = section(form, "翻譯方向")
        grid = tk.Frame(langs, bg=SURFACE)
        grid.pack(fill="x", pady=(12, 0))
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(2, weight=1)
        tk.Label(grid, text="原文", font=(FONT, 9), bg=SURFACE, fg=MUTED, anchor="w").grid(row=0, column=0, sticky="w")
        tk.Label(grid, text="譯文", font=(FONT, 9), bg=SURFACE, fg=MUTED, anchor="w").grid(row=0, column=2, sticky="w")
        self.tr_lang = tk.StringVar(value=TRANSLATE_LANGS[0][1])
        self.tr_target = tk.StringVar(value=TARGET_LANGS[0][1])
        ttk.Combobox(
            grid, textvariable=self.tr_lang, state="readonly", values=[item[1] for item in TRANSLATE_LANGS], font=(FONT, 10),
        ).grid(row=1, column=0, sticky="ew", pady=(4, 0))
        tk.Label(grid, text="→", font=(FONT, 16, "bold"), bg=SURFACE, fg=PRIMARY).grid(row=1, column=1, padx=14)
        target_box = ttk.Combobox(grid, textvariable=self.tr_target, font=(FONT, 10))
        enable_keyword_dropdown(target_box, list(TARGET_LANGS))
        target_box.grid(row=1, column=2, sticky="ew", pady=(4, 0))
        self.tr_preview = tk.StringVar()
        self.tr_lang.trace_add("write", lambda *_: self._sync_translate_preview())
        self.tr_target.trace_add("write", lambda *_: self._sync_translate_preview())
        self._sync_translate_preview()

        extra = tk.Frame(form, bg=BG)
        extra.pack(fill="x")
        self.tr_ai_extra = tk.Frame(extra, bg=BG)
        Btn(self.tr_ai_extra, "合併多個檔案成 SRT", command=self._merge_ai_subtitles, compact=True).pack(
            anchor="w", pady=(0, 8)
        )
        self.tr_word_prompt_btn = Btn(
            self.tr_ai_extra, "複製逐詞版本提示", command=self._copy_word_prompt, compact=True,
        )
        self.tr_path.trace_add("write", lambda *_: self._sync_word_prompt_button())
        self.tr_google_extra = tk.Frame(extra, bg=BG)
        self._callout(self.tr_google_extra, self.tr_preview)

        self.tr_status, self.tr_log = self._log_box(form)
        self.tr_start, self.tr_stop_btn, _pause = self._actions(
            page, "複製給 AI 的提示", self._copy_translate_prompt, self._stop_translate,
            lambda: self._open(self.translate_last), self.tr_status,
        )
        self.tr_mode.trace_add("write", self._sync_translate_mode)
        self._sync_translate_mode()
        scroll.pack(fill="both", expand=True)
        scroll.bind_wheel()

    def _build_mux(self, page, form, scroll):
        tk.Label(
            form,
            text="這個步驟會把字幕燒進畫面，產出一支看得到字幕的 MP4。若是聲音檔，會做成黑底影片。",
            font=(FONT, 10), bg=BG, fg="#4B5563", anchor="w", justify="left", wraplength=860,
        ).pack(anchor="w", pady=(0, 8))
        media = section(form, "影片或聲音")
        self.mux_media = tk.StringVar()
        self.mux_media.trace_add("write", lambda *_: self._sync_mux_preview())
        self._entry_row(media, self.mux_media, "選擇檔案", self._choose_mux_media, font=("Consolas", 11))

        srt = section(form, "字幕檔")
        self.mux_srt = tk.StringVar()
        self.mux_srt.trace_add("write", lambda *_: self._sync_mux_preview())
        self._entry_row(srt, self.mux_srt, "選擇字幕", self._choose_mux_srt, font=("Consolas", 11))

        size = section(form, "成品大小")
        self.mux_size = tk.StringVar(value=dict(BURN_SIZE_CHOICES)["source"])
        choice_chips(size, self.mux_size, [label for _, label in BURN_SIZE_CHOICES]).pack(anchor="w")
        name_row = tk.Frame(size, bg=SURFACE)
        name_row.pack(fill="x", pady=(10, 0))
        tk.Label(name_row, text="輸出檔名", font=(FONT, 10), bg=SURFACE, fg=TEXT, anchor="w").pack(side="left")
        self.mux_name = tk.StringVar()
        self._mux_name_auto = ""
        Field(name_row, self.mux_name).pack(side="left", fill="x", expand=True, padx=(8, 8))
        tk.Label(name_row, text=".mp4", font=(FONT, 11, "bold"), bg=SURFACE, fg=TEXT).pack(side="left")

        self.mux_status, self.mux_log = self._log_box(form)
        self.mux_start, self.mux_stop_btn, _pause = self._actions(
            page, "開始封入", self.start_mux, self._stop_mux, lambda: self._open(self.mux_last), self.mux_status,
        )
        scroll.pack(fill="both", expand=True)
        scroll.bind_wheel()

    def _paste(self, variable: tk.StringVar):
        def paste():
            try:
                variable.set(self.root.clipboard_get().strip())
            except tk.TclError:
                pass

        return paste

    def _refresh_auth_summary(self, updated: AuthRecord | None = None):
        self.auth_summary.set(format_auth_summary())
        if updated is not None:
            self.dl_status.set(f"已更新 {updated.label} 登入憑證（{updated.updated_at}）。")

    def _open_auth_dialog(self):
        if self._auth_dialog is not None:
            try:
                if self._auth_dialog.win.winfo_exists():
                    self._auth_dialog.focus()
                    return
            except tk.TclError:
                pass
            self._auth_dialog = None
        self._auth_dialog = AuthDialog(self.root, on_changed=self._refresh_auth_summary)

    def _choose_dir(self, variable: tk.StringVar):
        selected = filedialog.askdirectory(initialdir=variable.get() or str(DEFAULT_DOWNLOADS))
        if selected:
            variable.set(selected)

    def _choose_media(self):
        selected = filedialog.askopenfilename(initialdir=str(DEFAULT_DOWNLOADS), filetypes=MEDIA_TYPES)
        if selected:
            self.whisper_source.set(selected)

    def _choose_mux_media(self):
        selected = filedialog.askopenfilename(initialdir=str(self.mux_last), filetypes=MUX_MEDIA_TYPES)
        if not selected:
            return
        self.mux_media.set(selected)
        self.mux_last = Path(selected).parent
        if not self.mux_srt.get().strip():
            self.mux_srt.set(str(self._guess_subtitle(Path(selected))))

    def _guess_subtitle(self, media: Path) -> str:
        names = [
            media.with_name(media.stem + ".zh-TW.srt"),
            media.with_suffix(".srt"),
            media.with_name(media.stem + ".ja-zh.srt"),
            media.with_suffix(".txt"),
        ]
        for candidate in names:
            if candidate.exists():
                return str(candidate)
        return ""

    def _choose_mux_srt(self):
        selected = filedialog.askopenfilename(initialdir=str(self.mux_last), filetypes=SRT_TYPES)
        if selected:
            self.mux_srt.set(selected)
            self.mux_last = Path(selected).parent

    def _sync_mux_preview(self):
        raw = self.mux_media.get().strip().strip('"')
        srt_raw = self.mux_srt.get().strip().strip('"')
        srt_path = Path(srt_raw) if srt_raw else None
        stem = mux_output_stem(Path(raw), srt_path) if raw else ""
        current = self.mux_name.get().strip()
        if current and current != self._mux_name_auto:
            return
        self._mux_name_auto = stem
        if current != stem:
            self.mux_name.set(stem)

    def _choose_subtitle(self):
        selected = filedialog.askopenfilename(initialdir=str(DEFAULT_DOWNLOADS), filetypes=TEXT_TYPES)
        if selected:
            self.tr_path.set(selected)
            self.translate_last = Path(selected).parent

    def _sync_whisper_mode(self):
        if self.whisper_mode.get() == "file":
            self.whisper_pick.config(text="選擇檔案", command=self._choose_media)
        else:
            self.whisper_pick.config(text="貼上網址", command=self._paste(self.whisper_source))

    def _sync_translate_mode(self, *_args):
        use_ai = self.tr_mode.get() != "google"
        if use_ai:
            self.tr_google_extra.pack_forget()
            self.tr_ai_extra.pack(fill="x")
        else:
            self.tr_ai_extra.pack_forget()
            self.tr_google_extra.pack(fill="x")
        if getattr(self, "_busy", {}).get("translate"):
            return
        if use_ai:
            self.tr_start.config(text="複製給 AI 的提示", command=self._copy_translate_prompt, state="normal")
        else:
            self.tr_start.config(text="開始翻譯", command=self.start_translate, state="normal")
        self._sync_word_prompt_button()

    def _sync_translate_preview(self):
        source = match_code(self.tr_lang.get(), TRANSLATE_LANGS) or "ja"
        target = match_code(self.tr_target.get(), TARGET_LANGS, allow_custom=True)
        source_name = {"ja": "ja", "en": "en", "ko": "ko", "zh-CN": "zh-CN", "auto": "src"}.get(source, source)
        target_name = target or "語言代碼"
        self.tr_preview.set(f"譯文 .{target_name}.srt　·　對照 .{source_name}+{target_name}.srt")

    def _subtitle_names_transcribe(self) -> bool:
        raw = self.tr_path.get().strip().strip('"')
        return "transcribe" in Path(raw).name.lower()

    def _sync_word_prompt_button(self, *_args):
        button = getattr(self, "tr_word_prompt_btn", None)
        if button is None:
            return
        if self.tr_mode.get() != "google" and self._subtitle_names_transcribe():
            button.pack(anchor="w", pady=(0, 8))
        else:
            button.pack_forget()

    def _copy_prompt(self, builder, kind: str):
        source = self.tr_lang.get()
        target = self.tr_target.get()
        subtitle_raw = self.tr_path.get()
        text = builder(source, target, subtitle_raw)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update()
        src_name = _SOURCE_PROMPT_PROFILES.get(match_code(source, TRANSLATE_LANGS) or "ja", _SOURCE_PROMPT_PROFILES["auto"])["name"]
        tgt_name = _resolve_target_prompt(target)["display"]
        video_name = _prompt_video_name(subtitle_raw)
        if video_name:
            self.tr_status.set(f"已複製{kind}（{src_name} → {tgt_name}，{video_name}）")
        else:
            self.tr_status.set(f"已複製{kind}（{src_name} → {tgt_name}）")

    def _copy_translate_prompt(self):
        self._copy_prompt(ai_subtitle_prompt, "提示")

    def _copy_word_prompt(self):
        self._copy_prompt(transcribe_word_prompt, "逐詞版本提示")

    def _merge_ai_subtitles(self):
        ref_raw = self.tr_path.get().strip().strip('"')
        initial_dir = str(self.translate_last)
        if ref_raw:
            ref_path = Path(ref_raw)
            if ref_path.is_dir():
                initial_dir = str(ref_path)
            elif ref_path.parent.exists():
                initial_dir = str(ref_path.parent)
        selected = filedialog.askopenfilenames(
            title="選擇多個要合併的字幕檔（將依內容的 SRT 時間軸與序號排序）",
            initialdir=initial_dir,
            filetypes=[
                ("字幕與文字檔", "*.srt *.md *.txt"),
                ("Markdown 檔", "*.md"),
                ("SRT 字幕", "*.srt"),
                ("純文字檔", "*.txt"),
                ("全部檔案", "*.*"),
            ],
        )
        if not selected:
            return
        try:
            out_path, ordered_details, cue_count = merge_subtitle_files(list(selected), reference=ref_raw or None)
        except Exception as exc:
            messagebox.showerror("合併失敗", str(exc))
            return
        self.translate_last = out_path.parent
        order_names = " → ".join(
            f"{p.name} ({lbl})" if lbl else f"{p.name} (無字幕段)"
            for p, lbl, _cnt in ordered_details
        )
        self.tr_log.insert("end", f"合併順序（{len(ordered_details)} 檔）：{order_names}\n")
        summary = f"已合併 {len(ordered_details)} 個檔案（共 {cue_count} 段字幕）：{out_path.name}"
        self.tr_log.insert("end", f"輸出檔案：{out_path}\n")
        self.tr_log.see("end")
        self.tr_status.set(summary)
        if not self.mux_srt.get().strip():
            self.mux_srt.set(str(out_path))
        lines = [
            f"{i}. {p.name}（{lbl} 起，{cnt} 段）" if cnt else f"{i}. {p.name}（未偵測到 SRT 段落，已略過）"
            for i, (p, lbl, cnt) in enumerate(ordered_details, 1)
        ]
        detail = (
            f"已依 SRT 時間軸與序號合併 {len(ordered_details)} 個檔案：\n"
            + "\n".join(lines)
            + f"\n\n共 {cue_count} 段字幕。\n\n已儲存到：\n{out_path}"
        )
        messagebox.showinfo("合併完成", detail)

    def _apply_downloaded_media(self, whisper_path: Path | None, mux_path: Path | None):
        if whisper_path:
            self.whisper_mode.set("file")
            self._sync_whisper_mode()
            self.whisper_source.set(str(whisper_path))
            self.whisper_last = whisper_path.parent
        if mux_path:
            self.mux_media.set(str(mux_path))
            self.mux_last = mux_path.parent

    def _apply_transcribed_srt(self, srt_path: Path):
        self.tr_path.set(str(srt_path))
        self.translate_last = srt_path.parent

    def _open(self, path: Path):
        try:
            open_folder(path)
        except Exception as exc:
            messagebox.showerror("錯誤", f"無法開啟資料夾：\n{exc}")

    def _sync_download_mode(self):
        recording = self.dl_mode.get() == "record"
        url = self.dl_url.get().strip() if getattr(self, "dl_url", None) is not None else ""
        youtube = detect_source_site(url) == SITE_YOUTUBE
        before = getattr(self, "_dl_url_row", None)
        if recording and youtube:
            self.dl_mode_hint.set(
                "YouTube 預設從直播開頭錄。勾選「從按下開始錄」則只錄按下之後的內容，檔名會加上開始和結束時間。"
            )
            if not self.record_from_now_btn.winfo_ismapped():
                self.record_from_now_btn.pack(anchor="w", pady=(6, 0), before=before)
        elif recording:
            self.dl_mode_hint.set(
                "這個網站不能從開頭補錄，只會從現在錄到結束。檔名會寫上開始和結束時間，避免和另一段錄影撞名。"
            )
            self.record_from_now_btn.pack_forget()
        else:
            self.dl_mode_hint.set("下載已公開的影片、直播回放，或正在進行的 X 直播。")
            self.record_from_now_btn.pack_forget()
        if getattr(self, "_busy", {}).get("dl"):
            return
        if getattr(self, "dl_start", None) is not None:
            self.dl_start.config(text="開始錄製" if recording else "開始下載")

    def _toggle_record_pause(self):
        if not self._busy.get("dl") or self.dl_mode.get() != "record":
            return
        if self.dl_pause.is_set():
            self.dl_pause.clear()
            self.dl_pause_btn.config(text="暫停")
            self.dl_status.set("繼續錄製...")
        else:
            self.dl_pause.set()
            self.dl_pause_btn.config(text="繼續")
            self.dl_status.set("已暫停")

    def _stop_download(self):
        self.dl_stop.set()
        if getattr(self, "dl_pause", None) is not None:
            self.dl_pause.clear()
        self.dl_status.set("正在停止，請稍候...")

    def _stop_whisper(self):
        self.whisper_stop.set()
        self.whisper_status.set("正在停止，請稍候...")

    def _stop_translate(self):
        self.translate_stop.set()
        self.tr_status.set("正在停止，請稍候...")

    def _stop_mux(self):
        self.mux_stop.set()
        self.mux_status.set("正在停止，請稍候...")

    def start_download(self):
        url = self.dl_url.get().strip()
        want_mp4 = bool(self.want_mp4.get())
        want_mp3 = bool(self.want_mp3.get())
        base = Path(self.dl_path.get())
        if not url:
            messagebox.showwarning("提示", "請先輸入網址。")
            return
        if not want_mp4 and not want_mp3:
            messagebox.showwarning("提示", "請至少勾選 MP4 或 MP3。")
            return
        report = self._report(self.dl_status, self.dl_log)
        recording = self.dl_mode.get() == "record"
        from_now = bool(self.record_from_now.get())

        def worker():
            try:
                if recording:
                    result = record_livestream(
                        url, base, want_mp4, want_mp3, report, self.dl_stop,
                        pause_event=self.dl_pause,
                        video_quality=match_video_quality(self.dl_quality.get()),
                        login="saved",
                        from_now=from_now,
                    )
                else:
                    result = download_media(
                        url, base, want_mp4, want_mp3, report, self.dl_stop,
                        video_quality=match_video_quality(self.dl_quality.get()),
                        login="saved",
                    )
                self.dl_last = result.folder
                names = [path.name for path in (result.mp4, result.mp3) if path]
                whisper_media = result.mp3 or result.mp4
                mux_media = result.mp4 or result.mp3
                if whisper_media or mux_media:
                    try:
                        self.root.after(
                            0,
                            lambda wp=whisper_media, mp=mux_media: self._apply_downloaded_media(wp, mp),
                        )
                    except tk.TclError:
                        pass
                report("完成：" + "、".join(names))
                self._finish_ok("完成", "已儲存到：\n" + str(result.folder))
            except Exception as exc:
                self._watch_stop(exc, report)

        def restore():
            self.dl_pause.clear()
            try:
                self.dl_pause_btn.config(state="disabled", text="暫停")
                self.dl_start.config(
                    state="normal",
                    text="開始錄製" if self.dl_mode.get() == "record" else "開始下載",
                )
            except tk.TclError:
                pass

        self.dl_pause.clear()
        self._run(
            "dl", worker, self.dl_start, self.dl_stop_btn, self.dl_stop,
            "錄製中..." if recording else "下載中...",
            "開始錄製" if recording else "開始下載",
            restore=restore,
        )
        if recording and self._busy.get("dl"):
            self.dl_pause_btn.config(state="normal", text="暫停")

    def _ask_yes(self, title: str, message: str) -> bool:
        done = threading.Event()
        answer = {"ok": False}

        def ask():
            try:
                answer["ok"] = bool(messagebox.askyesno(title, message))
            except tk.TclError:
                answer["ok"] = False
            done.set()

        try:
            self.root.after(0, ask)
        except tk.TclError:
            return False
        done.wait()
        return answer["ok"]

    def _sync_speech_model(self, *_args):
        raw = self.whisper_model.get()
        chosen = match_model(raw) or raw
        cohere = is_cohere_transcribe(chosen)
        try:
            self.whisper_prompt_entry.config(state="disabled" if cohere else "normal")
            self.whisper_prompt_field.configure(highlightbackground="#E5E7EB" if cohere else FIELD_BORDER)
            self.transcribe_clean_btn.config(state="normal" if cohere else "disabled")
        except tk.TclError:
            pass

    def _ensure_whisper_ready(self, report, model_size: str) -> tuple[bool, bool]:
        report("正在檢查語音辨識環境...")
        ready = check_speech_environment(model_size)
        for line in ready.lines:
            report(line)
        if ready.ok:
            return True, False
        report("環境尚未就緒，先不要開始轉字幕。")
        if ready.requirement and self._ask_yes("環境尚未就緒", ready.summary + "\n\n要現在安裝嗎？"):
            report(f"開始安裝 {ready.requirement}")
            try:
                install_requirements(ready.requirement, report, self.whisper_stop)
            except Exception as exc:
                if is_stopped(exc):
                    raise
                report(f"自動安裝失敗：{exc}")
                if ready.can_fallback_cpu and self._ask_yes(
                    "改用 CPU 繼續？",
                    f"顯示卡程式庫沒有安裝成功：\n{exc}\n\n要改用 CPU 繼續轉字幕嗎？（速度會慢很多，但可以執行）",
                ):
                    report("改用 CPU 繼續辨識（速度會慢很多）。")
                    return True, True
                if ready.can_fallback_cpu:
                    self._finish_error(f"安裝失敗：{exc}")
                    return False, False
                raise
            report("安裝完成，重新檢查環境...")
            ready = check_speech_environment(model_size)
            for line in ready.lines:
                report(line)
            if ready.ok:
                report("環境檢查通過，開始辨識。")
                return True, False
        if ready.can_fallback_cpu and self._ask_yes(
            "改用 CPU 繼續？",
            "目前無法使用 NVIDIA 顯示卡程式庫。\n改用 CPU 執行語音辨識會慢很多，但仍可產生字幕。\n\n要改用 CPU 繼續轉字幕嗎？",
        ):
            report("未啟用顯示卡程式庫，改用 CPU 繼續辨識。")
            return True, True
        self._finish_error(ready.summary)
        return False, False

    def start_whisper(self):
        source = self.whisper_source.get().strip().strip('"')
        is_url = self.whisper_mode.get() == "url"
        if not source:
            messagebox.showwarning("提示", "請先選擇檔案或輸入網址。")
            return
        if is_url and not source.lower().startswith(("http://", "https://")):
            messagebox.showwarning("提示", "網址需要以 http:// 或 https:// 開頭。")
            return
        base = Path(self.whisper_path.get())
        language = code_of(self.whisper_lang.get(), WHISPER_LANGS)
        model_size = match_model(self.whisper_model.get())
        if not model_size:
            messagebox.showwarning("提示", "請從清單選擇一個模型。")
            return
        prompt = self.whisper_prompt.get()
        reuse_mp3 = bool(self.reuse_mp3.get())
        overwrite_srt = bool(self.overwrite_srt.get())
        transcript_mode = "clean" if self.transcribe_clean.get() and is_cohere_transcribe(model_size) else "verbatim"
        report = self._report(self.whisper_status, self.whisper_log)

        def worker():
            try:
                ok, force_cpu = self._ensure_whisper_ready(report, model_size)
                if not ok:
                    return
                srt_path = transcribe_source(
                    source, is_url, base, language, model_size, prompt, reuse_mp3, overwrite_srt, report, self.whisper_stop,
                    skip_env_check=True,
                    transcript_mode=transcript_mode,
                    force_cpu=force_cpu,
                )
                self.whisper_last = srt_path.parent
                word_path = word_subtitle_path(srt_path)
                has_words = word_path.exists()
                try:
                    self.root.after(0, lambda p=srt_path: self._apply_transcribed_srt(p))
                except tk.TclError:
                    pass
                report(f"完成：{srt_path.name}")
                if has_words:
                    report(f"逐詞時間軸：{word_path.name}")
                    self._finish_ok(
                        "完成",
                        "程式斷句字幕：\n"
                        + str(srt_path)
                        + "\n\n模型逐詞時間軸：\n"
                        + str(word_path)
                        + "\n\n翻譯步驟已帶入程式斷句的字幕。",
                    )
                else:
                    self._finish_ok("完成", "字幕已儲存：\n" + str(srt_path))
            except Exception as exc:
                self._watch_stop(exc, report)

        self._run("whisper", worker, self.whisper_start, self.whisper_stop_btn, self.whisper_stop, "辨識中...", "開始轉字幕")

    def start_translate(self):
        raw = self.tr_path.get().strip().strip('"')
        if not raw:
            messagebox.showwarning("提示", "請先選擇字幕或文字檔。")
            return
        path = Path(raw)
        source = code_of(self.tr_lang.get(), TRANSLATE_LANGS)
        target = match_code(self.tr_target.get(), TARGET_LANGS, allow_custom=True)
        if not target:
            messagebox.showwarning("提示", "請選擇譯文語言，或填入語言代碼，例如 zh-TW、en、th、pt-BR。")
            return
        report = self._report(self.tr_status, self.tr_log)

        def worker():
            try:
                zh_path, bi_path = translate_subtitle(path, source, report, self.translate_stop, target=target)
                self.translate_last = zh_path.parent
                report("翻譯完成")
                self._finish_ok("完成", f"譯文：\n{zh_path}\n\n對照檔：\n{bi_path}")
            except Exception as exc:
                self._watch_stop(exc, report)

        self._run(
            "translate", worker, self.tr_start, self.tr_stop_btn, self.translate_stop,
            "翻譯中...", "開始翻譯", restore=self._sync_translate_mode,
        )

    def start_mux(self):
        media_raw = self.mux_media.get().strip().strip('"')
        srt_raw = self.mux_srt.get().strip().strip('"')
        if not media_raw or not srt_raw:
            messagebox.showwarning("提示", "請先選擇影片（或 MP3）和字幕檔。")
            return
        media = Path(media_raw)
        subtitle = Path(srt_raw)
        output_stem = safe_output_stem(self.mux_name.get())
        if not output_stem:
            messagebox.showwarning("提示", "請填輸出檔名。")
            return
        size = match_burn_size(self.mux_size.get())
        report = self._report(self.mux_status, self.mux_log)

        def worker():
            try:
                output = mux_subtitle(
                    media, subtitle, report, self.mux_stop, size=size, output_stem=output_stem,
                )
                self.mux_last = output.parent
                report(f"完成：{output.name}")
                self._finish_ok("完成", "已儲存：\n" + str(output))
            except Exception as exc:
                self._watch_stop(exc, report)

        self._run("mux", worker, self.mux_start, self.mux_stop_btn, self.mux_stop, "封裝中...", "開始封入")


if __name__ == "__main__":
    enable_dpi()
    root = tk.Tk()
    App(root)
    root.mainloop()
