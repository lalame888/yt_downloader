"""剪輯視窗右側的字幕樣式面板。"""

from __future__ import annotations

import re
import tkinter as tk
from tkinter import messagebox, simpledialog

from ui_widgets import (
    ED_BG,
    ED_CARD,
    ED_FIELD,
    ED_LINE,
    ED_MUTED,
    ED_TEXT,
    FONT,
    PRIMARY,
    Check,
    DarkBtn,
    DarkCombo,
    DarkScale,
    Field,
    ScrollArea,
    section,
)
from workbench.common import Cue, cue_covers
from workbench.mux import (
    SUBTITLE_ALIGNMENTS,
    SUBTITLE_FONTS,
    SubtitleStyle,
    delete_subtitle_preset,
    list_subtitle_presets,
    default_preview_cue_index,
    load_subtitle_style,
    save_subtitle_preset,
    save_subtitle_style,
    subtitle_safe_box_pixels,
    wrap_capacity_for_style,
    wrap_subtitle_text,
    wrap_width_for_style,
)

_ALIGN_GRID = (
    (7, 8, 9),
    (4, 5, 6),
    (1, 2, 3),
)
_ALIGN_LABELS = {code: label for code, label in SUBTITLE_ALIGNMENTS}
_FONT_LABELS = {name: label for name, label in SUBTITLE_FONTS}
_FONT_NAMES = {label: name for name, label in SUBTITLE_FONTS}
_COLOR_CHIPS = (
    ("#FFFFFF", "白"),
    ("#FFE566", "黃"),
    ("#7DD3FC", "藍"),
    ("#000000", "黑"),
)
_WRAP = 300


def _dark_btn(*args, **kwargs):
    kwargs.setdefault("compact", True)
    return DarkBtn(*args, **kwargs)


_PLAY_RES_X = 1920
_PLAY_RES_Y = 1080
_ANCHORS = {
    1: "sw", 2: "s", 3: "se",
    4: "w", 5: "center", 6: "e",
    7: "nw", 8: "n", 9: "ne",
}
_JUSTIFY = {
    1: "left", 2: "center", 3: "right",
    4: "left", 5: "center", 6: "right",
    7: "left", 8: "center", 9: "right",
}


class SubtitleStylePanel:
    """嵌在剪輯視窗右側，用目前畫面預覽字幕樣式。"""

    def __init__(self, parent: tk.Misc, host, style: SubtitleStyle, on_saved):
        self.host = host
        self.win = host.win
        self.on_saved = on_saved
        self.style = style.clamp()
        self._closed = False
        self._syncing = False

        self.status = tk.StringVar(value="調整參數後，共用預覽會立刻顯示目前樣式。")
        self.preset_name = tk.StringVar(value="")
        self.font_label = tk.StringVar(value=_FONT_LABELS.get(self.style.font_name, self.style.font_name))
        self.font_size = tk.IntVar(value=self.style.font_size)
        self.bold = tk.BooleanVar(value=self.style.bold)
        self.italic = tk.BooleanVar(value=self.style.italic)
        self.primary_color = tk.StringVar(value=self.style.primary_color)
        self.outline_color = tk.StringVar(value=self.style.outline_color)
        self.outline = tk.DoubleVar(value=self.style.outline)
        self.shadow = tk.DoubleVar(value=self.style.shadow)
        self.alignment = tk.IntVar(value=self.style.alignment)
        self.offset_x = tk.IntVar(value=self.style.offset_x)
        self.offset_y = tk.IntVar(value=self.style.offset_y)
        self.pad_left = tk.IntVar(value=self.style.pad_left)
        self.pad_right = tk.IntVar(value=self.style.pad_right)
        self.pad_v = tk.IntVar(value=self.style.pad_v)
        self.wrap_width = tk.IntVar(value=self.style.wrap_width)
        self.show_safe_mask = tk.BooleanVar(value=True)
        self.wrap_hint = tk.StringVar(value="")
        self._editing_entry = None
        self._entry_commits: dict[tk.Entry, object] = {}

        self._wrap = _WRAP
        self._wrap_labels: list[tk.Label] = []
        self.frame = tk.Frame(parent, bg=ED_BG)
        self.frame.pack(fill="both", expand=True)
        self._build_ui()
        self.win.bind("<Button-1>", self._commit_entry_if_click_outside, add="+")
        self._refresh_presets()
        self._sync_wrap_hint()
        for variable in (
            self.font_label, self.font_size, self.bold, self.italic, self.primary_color, self.outline_color,
            self.outline, self.shadow, self.alignment, self.offset_x, self.offset_y, self.pad_left,
            self.pad_right, self.pad_v, self.wrap_width,
        ):
            variable.trace_add("write", self._on_style_changed)

    def _build_ui(self) -> None:
        wrap = tk.Frame(self.frame, bg=ED_BG)
        wrap.pack(fill="both", expand=True, padx=(12, 10), pady=(12, 10))
        tk.Label(wrap, text="字幕樣式", font=(FONT, 14, "bold"), bg=ED_BG, fg=ED_TEXT, anchor="w").pack(anchor="w")
        hint = tk.Label(
            wrap,
            text="調整後會立刻顯示在預覽上，並遵守留白範圍。",
            font=(FONT, 9), bg=ED_BG, fg=ED_MUTED, anchor="w", justify="left", wraplength=self._wrap,
        )
        hint.pack(anchor="w", pady=(4, 8))
        self._wrap_labels.append(hint)

        nav = tk.Frame(wrap, bg=ED_BG)
        nav.pack(fill="x")
        _dark_btn(nav, "最長句", command=self._jump_longest_cue).pack(side="left")

        self.scroll = ScrollArea(wrap, bg=ED_BG, dark=True)
        self.scroll.pack(fill="both", expand=True, pady=(8, 0))
        form = tk.Frame(self.scroll.body, bg=ED_BG)
        form.pack(fill="x", padx=(0, 8), pady=(0, 8))
        self._build_form(form)
        self.scroll.bind_wheel()

        status = tk.Label(
            wrap, textvariable=self.status, font=(FONT, 8), bg=ED_BG, fg=ED_TEXT,
            anchor="w", justify="left", wraplength=self._wrap,
        )
        status.pack(anchor="w", pady=(8, 0))
        self._wrap_labels.append(status)
        _dark_btn(wrap, "儲存並套用", command=self._save_default, variant="primary").pack(
            anchor="w", pady=(8, 0)
        )

    def set_panel_width(self, width: int) -> None:
        self._wrap = max(180, int(width) - 48)
        for label in self._wrap_labels:
            try:
                label.configure(wraplength=self._wrap)
            except tk.TclError:
                pass
        self.win.after_idle(self._refresh_scroll)

    def _dark_section(self, form, title: str, hint: str = "") -> tk.Frame:
        inner = section(form, title, hint, wraplength=self._wrap, dark=True)
        hint_label = getattr(inner, "_hint_label", None)
        if hint_label is not None:
            self._wrap_labels.append(hint_label)
        return inner

    def _build_form(self, form: tk.Frame) -> None:
        presets = self._dark_section(form, "設定組合", "可把常用參數存成命名組合，之後一鍵套用。")
        row = tk.Frame(presets, bg=ED_CARD)
        row.pack(fill="x", pady=(8, 0))
        _dark_btn(row, "套用", command=self._apply_preset).pack(side="right")
        self.preset_combo = DarkCombo(
            row, textvariable=self.preset_name, state="readonly", font=(FONT, 10),
        )
        self.preset_combo.pack(side="left", fill="x", expand=True, padx=(0, 8))
        preset_btns = tk.Frame(presets, bg=ED_CARD)
        preset_btns.pack(fill="x", pady=(8, 0))
        _dark_btn(preset_btns, "儲存成組合", command=self._save_preset).pack(side="left")
        _dark_btn(preset_btns, "刪除組合", command=self._delete_preset).pack(side="left", padx=(8, 0))
        restore_row = tk.Frame(presets, bg=ED_CARD)
        restore_row.pack(fill="x", pady=(8, 0))
        _dark_btn(restore_row, "還原成目前預設", command=self._restore_saved).pack(anchor="w")

        font = self._dark_section(form, "字體與樣式")
        tk.Label(font, text="字體", font=(FONT, 9), bg=ED_CARD, fg=ED_MUTED, anchor="w").pack(anchor="w", pady=(8, 0))
        DarkCombo(
            font, textvariable=self.font_label, state="readonly", font=(FONT, 10),
            values=[label for _name, label in SUBTITLE_FONTS],
        ).pack(fill="x", pady=(4, 0))
        self._scale_row(font, "字體大小", self.font_size, 16, 96)
        flags = tk.Frame(font, bg=ED_CARD)
        flags.pack(fill="x", pady=(8, 0))
        Check(flags, text="粗體", variable=self.bold, dark=True).pack(side="left", padx=(0, 16))
        Check(flags, text="斜體", variable=self.italic, dark=True).pack(side="left")
        self._color_row(font, "文字顏色", self.primary_color)
        self._color_row(font, "外框顏色", self.outline_color)
        self._scale_row(font, "外框粗細", self.outline, 0, 8, resolution=0.5)
        self._scale_row(font, "陰影", self.shadow, 0, 8, resolution=0.5)

        place = self._dark_section(
            form, "位置",
            "先選字幕靠哪一邊，再用偏移微調。水平正值往右、負值往左；垂直正值往下、負值往上。",
        )
        grid = tk.Frame(place, bg=ED_CARD)
        grid.pack(anchor="w", pady=(8, 0))
        self._align_btns: dict[int, tk.Label] = {}
        for r, codes in enumerate(_ALIGN_GRID):
            for c, code in enumerate(codes):
                btn = tk.Label(
                    grid, text=_ALIGN_LABELS[code], font=(FONT, 9), width=6, pady=7, cursor="hand2",
                    highlightthickness=1, highlightbackground=ED_LINE,
                )
                btn.grid(row=r, column=c, padx=3, pady=3)
                btn.bind("<Button-1>", lambda _e, value=code: self.alignment.set(value))
                btn.bind("<Enter>", lambda _e, value=code: self._hover_alignment(value, True))
                btn.bind("<Leave>", lambda _e, value=code: self._hover_alignment(value, False))
                self._align_btns[code] = btn
        self.alignment.trace_add("write", lambda *_: self._paint_alignment())
        self._paint_alignment()
        self._scale_row(place, "水平偏移", self.offset_x, -400, 400)
        self._scale_row(place, "垂直偏移", self.offset_y, -300, 300)

        pad = self._dark_section(
            form, "留白與換行",
            "留白決定字幕可以出現的範圍，對齊會貼齊這個範圍的邊緣或在範圍內置中。"
            "每行最大寬度用來控制一行不要太長；若安全區放不下，會自動改短。中日文字算 2、英數算 1。",
        )
        self._scale_row(pad, "左邊留白", self.pad_left, 0, 400)
        self._scale_row(pad, "右邊留白", self.pad_right, 0, 400)
        self._scale_row(pad, "上下留白", self.pad_v, 0, 240)
        Check(
            pad, text="顯示留白範圍", variable=self.show_safe_mask, command=self._redraw_host, dark=True,
        ).pack(anchor="w", pady=(10, 0))
        self._scale_row(pad, "每行最大寬度", self.wrap_width, 12, 120)
        wrap_hint = tk.Label(
            pad, textvariable=self.wrap_hint, font=(FONT, 9), bg=ED_CARD, fg=ED_MUTED,
            anchor="w", justify="left", wraplength=self._wrap,
        )
        wrap_hint.pack(anchor="w", pady=(6, 0))
        self._wrap_labels.append(wrap_hint)

    def _scale_row(self, parent, title: str, variable, low, high, resolution=1) -> None:
        block = tk.Frame(parent, bg=ED_CARD)
        block.pack(fill="x", pady=(10, 0))
        head = tk.Frame(block, bg=ED_CARD)
        head.pack(fill="x")
        tk.Label(head, text=title, font=(FONT, 9), bg=ED_CARD, fg=ED_MUTED, anchor="w").pack(side="left")
        shown = tk.StringVar()
        box = tk.Frame(head, bg=ED_FIELD, highlightbackground=ED_LINE, highlightthickness=1)
        box.pack(side="right")
        entry = tk.Entry(
            box, textvariable=shown, font=("Consolas", 10), width=6, justify="right",
            relief="flat", bd=0, bg=ED_FIELD, fg=ED_TEXT, insertbackground=ED_TEXT, highlightthickness=0,
        )
        entry.pack(padx=6, pady=3)
        scale = DarkScale(block, variable, from_=low, to=high, resolution=resolution)
        scale.pack(fill="x", pady=(6, 0))

        def format_value(value) -> str:
            if float(resolution) == 1:
                return str(int(round(float(value))))
            return f"{float(value):g}"

        def sync_from_var(*_args):
            if self._editing_entry is entry:
                return
            try:
                shown.set(format_value(variable.get()))
            except (tk.TclError, TypeError, ValueError):
                pass

        def restore() -> None:
            self._editing_entry = None
            try:
                shown.set(format_value(variable.get()))
            except (tk.TclError, TypeError, ValueError):
                shown.set(format_value(low))

        def commit(_event=None):
            raw = shown.get().strip().translate(str.maketrans("０１２３４５６７８９．－＋", "0123456789.-+"))
            raw = raw.replace(",", "").replace("＋", "+")
            if raw in {"", "+", "-", ".", "+.", "-."}:
                restore()
                return "break" if _event is not None and getattr(_event, "keysym", "") == "Return" else None
            try:
                number = float(raw)
            except ValueError:
                restore()
                return "break" if _event is not None and getattr(_event, "keysym", "") == "Return" else None
            if float(resolution) == 1:
                number = int(round(number))
            else:
                steps = round(number / float(resolution))
                number = round(steps * float(resolution), 5)
            number = max(low, min(high, number))
            self._editing_entry = None
            try:
                current = variable.get()
            except (tk.TclError, TypeError, ValueError):
                current = None
            if current != number:
                variable.set(number)
            shown.set(format_value(number))
            if _event is not None and getattr(_event, "keysym", "") == "Return":
                self.win.focus_set()
                return "break"
            return None

        def on_focus_in(_event=None):
            self._editing_entry = entry
            box.configure(highlightbackground=PRIMARY)
            entry.select_range(0, "end")

        def on_focus_out(event=None):
            box.configure(highlightbackground=ED_LINE)
            commit(event)

        def nudge(direction: int):
            raw = shown.get().strip().translate(str.maketrans("０１２３４５６７８９．－＋", "0123456789.-+"))
            try:
                base = float(raw)
            except ValueError:
                try:
                    base = float(variable.get())
                except (tk.TclError, TypeError, ValueError):
                    base = float(low)
            if float(resolution) == 1:
                number = int(round(base)) + direction
            else:
                number = round(base + direction * float(resolution), 5)
            number = max(low, min(high, number))
            self._editing_entry = entry
            variable.set(number)
            shown.set(format_value(number))
            entry.select_range(0, "end")
            return "break"

        variable.trace_add("write", sync_from_var)
        sync_from_var()
        self._entry_commits[entry] = commit
        entry.bind("<FocusIn>", on_focus_in)
        entry.bind("<FocusOut>", on_focus_out)
        entry.bind("<Return>", commit)
        entry.bind("<KP_Enter>", commit)
        entry.bind("<Escape>", lambda _e: (restore(), self.win.focus_set()))
        entry.bind("<Up>", lambda _e: nudge(1))
        entry.bind("<Down>", lambda _e: nudge(-1))

    def _color_row(self, parent, title: str, variable: tk.StringVar) -> None:
        row = tk.Frame(parent, bg=ED_CARD)
        row.pack(fill="x", pady=(10, 0))
        tk.Label(row, text=title, font=(FONT, 9), bg=ED_CARD, fg=ED_MUTED, anchor="w").pack(anchor="w")
        value_row = tk.Frame(row, bg=ED_CARD)
        value_row.pack(fill="x", pady=(4, 0))
        swatch = tk.Label(value_row, width=3, bg=variable.get(), highlightbackground=ED_LINE, highlightthickness=1)
        swatch.pack(side="left", padx=(0, 8))
        Field(value_row, variable, font=("Consolas", 10), dark=True).pack(side="left", fill="x", expand=True)
        chips = tk.Frame(parent, bg=ED_CARD)
        chips.pack(fill="x", pady=(6, 0))
        for color, label in _COLOR_CHIPS:
            chip = tk.Label(
                chips, text=label, font=(FONT, 8), bg=color, fg="#111827" if color != "#000000" else "#FFFFFF",
                padx=8, pady=2, cursor="hand2", highlightbackground=ED_LINE, highlightthickness=1,
            )
            chip.pack(side="left", padx=(0, 6))
            chip.bind("<Button-1>", lambda _e, value=color: variable.set(value))

        def paint(*_args):
            color = variable.get().strip()
            if re.fullmatch(r"#?[0-9A-Fa-f]{6}", color):
                if not color.startswith("#"):
                    color = f"#{color}"
                try:
                    swatch.configure(bg=color)
                except tk.TclError:
                    pass

        variable.trace_add("write", paint)

    def _hover_alignment(self, code: int, hovering: bool) -> None:
        btn = self._align_btns.get(code)
        if btn is None:
            return
        current = int(self.alignment.get() or 2)
        if code == current:
            return
        btn.configure(bg="#243041" if hovering else ED_FIELD, fg=ED_TEXT)

    def _paint_alignment(self) -> None:
        current = int(self.alignment.get() or 2)
        for code, btn in self._align_btns.items():
            on = code == current
            btn.configure(
                bg="#3B82F6" if on else ED_FIELD,
                fg="#FFFFFF" if on else ED_TEXT,
                highlightbackground="#3B82F6" if on else ED_LINE,
            )

    def _commit_entry_if_click_outside(self, event) -> None:
        if self._closed:
            return
        entry = self._editing_entry
        if entry is None:
            return
        widget = event.widget
        if widget is entry:
            return
        commit = self._entry_commits.get(entry)
        if commit is None:
            return
        commit()
        try:
            if self.win.focus_get() is entry:
                self.win.focus_set()
        except tk.TclError:
            pass

    def current_style(self) -> SubtitleStyle:
        font_name = _FONT_NAMES.get(self.font_label.get(), self.style.font_name)
        return SubtitleStyle(
            font_name=font_name,
            font_size=self.font_size.get(),
            bold=self.bold.get(),
            italic=self.italic.get(),
            primary_color=self.primary_color.get(),
            outline_color=self.outline_color.get(),
            outline=self.outline.get(),
            shadow=self.shadow.get(),
            alignment=self.alignment.get(),
            offset_x=self.offset_x.get(),
            offset_y=self.offset_y.get(),
            pad_left=self.pad_left.get(),
            pad_right=self.pad_right.get(),
            pad_v=self.pad_v.get(),
            wrap_width=self.wrap_width.get(),
            wrap_auto=False,
        ).clamp()

    def _apply_style_to_form(self, style: SubtitleStyle) -> None:
        current = style.clamp()
        self._syncing = True
        try:
            self.font_label.set(_FONT_LABELS.get(current.font_name, current.font_name))
            self.font_size.set(current.font_size)
            self.bold.set(current.bold)
            self.italic.set(current.italic)
            self.primary_color.set(current.primary_color)
            self.outline_color.set(current.outline_color)
            self.outline.set(current.outline)
            self.shadow.set(current.shadow)
            self.alignment.set(current.alignment)
            self.offset_x.set(current.offset_x)
            self.offset_y.set(current.offset_y)
            self.pad_left.set(current.pad_left)
            self.pad_right.set(current.pad_right)
            self.pad_v.set(current.pad_v)
            self.wrap_width.set(current.wrap_width)
        finally:
            self._syncing = False
        self._sync_wrap_hint()
        self._redraw_host()

    def _sync_wrap_hint(self) -> None:
        style = self.current_style()
        width = wrap_width_for_style(style)
        capacity = wrap_capacity_for_style(style)
        hint = f"目前每行最多約 {width // 2} 字。安全區寬度大約可放 {capacity // 2} 字。"
        if width < style.wrap_width:
            hint += " 每行寬度已收到安全區能放下的範圍。"
        self.wrap_hint.set(hint)

    def _on_style_changed(self, *_args) -> None:
        if self._syncing or self._closed:
            return
        self._sync_wrap_hint()
        self._redraw_host()


    def _font_tuple(self, style: SubtitleStyle, size: int) -> tuple:
        weight = 'bold' if style.bold else 'normal'
        slant = 'italic' if style.italic else 'roman'
        return (style.font_name, size, weight, slant)

    def _active_cues(self, cues: list[Cue], playhead: float) -> list[Cue]:
        return [cue for cue in cues if cue_covers(cue, playhead)]

    def _host_cues(self) -> list[Cue]:
        return list(getattr(self.host, "cues", []) or [])

    def _index_for_playhead(self) -> int:
        cues = self._host_cues()
        if not cues:
            return 0
        stamp = float(getattr(self.host, "playhead", 0.0) or 0.0)
        current = int(getattr(self.host, "cue_index", -1))
        if 0 <= current < len(cues) and cue_covers(cues[current], stamp):
            return current
        for index, cue in enumerate(cues):
            if cue_covers(cue, stamp):
                return index
        best = 0
        best_dist = abs(cues[0].start - stamp)
        for index, cue in enumerate(cues):
            dist = abs(cue.start - stamp)
            if dist < best_dist:
                best = index
                best_dist = dist
        return best

    def _goto_cue(self, index: int) -> None:
        cues = self._host_cues()
        if not cues:
            return
        index = max(0, min(len(cues) - 1, int(index)))
        select = getattr(self.host, "_select_cue", None)
        if callable(select):
            select(index)
            return
        self.host.cue_index = index
        self.host._seek(cues[index].start)

    def _shift_cue(self, delta: int) -> None:
        cues = self._host_cues()
        if not cues:
            return
        current = int(getattr(self.host, "cue_index", -1))
        stamp = float(getattr(self.host, "playhead", 0.0) or 0.0)
        if not (0 <= current < len(cues) and cue_covers(cues[current], stamp)):
            current = self._index_for_playhead()
        self._goto_cue(current + delta)

    def _jump_longest_cue(self) -> None:
        cues = self._host_cues()
        if cues:
            self._goto_cue(default_preview_cue_index(cues))

    def _preview_style(self) -> SubtitleStyle:
        if getattr(self.host, "_style_open", False):
            return self.current_style()
        getter = getattr(self.host, "_burn_style", None)
        if callable(getter):
            try:
                return getter().clamp()
            except Exception:
                pass
        return self.style.clamp()

    def draw_on_preview(
        self,
        canvas: tk.Canvas,
        origin_x: float,
        origin_y: float,
        video_w: int,
        video_h: int,
        cues: list[Cue],
        playhead: float,
    ) -> None:
        if self._closed:
            return
        style = self._preview_style()
        video_w = max(int(video_w), 1)
        video_h = max(int(video_h), 1)
        show_mask = bool(getattr(self.host, "_style_open", False) and self.show_safe_mask.get())
        if show_mask:
            self._draw_safe_mask(canvas, origin_x, origin_y, video_w, video_h, style)
        active = self._active_cues(cues, playhead)
        if not active:
            return
        scale_x = video_w / _PLAY_RES_X
        scale_y = video_h / _PLAY_RES_Y
        font_size = max(10, int(round(style.font_size * scale_y)))
        outline = max(0, int(round(style.outline * scale_y)))
        shadow = max(0, int(round(style.shadow * scale_y)))
        wrap_units = wrap_width_for_style(style)
        left, right, top, bottom = subtitle_safe_box_pixels(style, video_w, video_h)
        safe_x1 = origin_x + left
        safe_x2 = origin_x + right
        safe_y1 = origin_y + top
        safe_y2 = origin_y + bottom
        inset = outline + shadow
        safe_w = max(20, int(round(right - left - 2 * inset)))
        column = (style.alignment - 1) % 3
        row = (style.alignment - 1) // 3
        if column == 0:
            base_x = left
        elif column == 2:
            base_x = right
        else:
            base_x = (left + right) / 2
        if row == 0:
            base_y = bottom
        elif row == 2:
            base_y = top
        else:
            base_y = (top + bottom) / 2
        base_x = min(max(base_x + style.offset_x * scale_x, left), right)
        base_y = min(max(base_y + style.offset_y * scale_y, top), bottom)
        stacked = sorted(active, key=lambda cue: (cue.start, cue.end))
        direction = 1 if row == 2 else -1
        font = self._font_tuple(style, font_size)
        anchor = _ANCHORS.get(style.alignment, "s")
        justify = _JUSTIFY.get(style.alignment, "center")
        gap = max(10.0, font_size * 0.4)
        box_left = safe_x1 + inset
        box_right = safe_x2 - inset
        box_top = safe_y1 + inset
        box_bottom = safe_y2 - inset
        groups: list[list[int]] = []
        prev_box = None
        x = origin_x + base_x
        y = origin_y + base_y
        for cue in stacked:
            text = wrap_subtitle_text(cue.text, wrap_units).strip()
            if not text:
                continue
            item_ids = self._draw_caption_group(
                canvas, x, y, text, font, style, outline, shadow, anchor, justify, safe_w,
            )
            self._clamp_items_x(canvas, item_ids, box_left, box_right)
            box = self._items_bbox(canvas, item_ids)
            if box is None:
                continue
            if prev_box is not None:
                if direction < 0:
                    dy = (prev_box[1] - gap) - box[3]
                else:
                    dy = (prev_box[3] + gap) - box[1]
                if dy:
                    for item in item_ids:
                        canvas.move(item, 0, dy)
                    box = self._items_bbox(canvas, item_ids)
                    if box is None:
                        continue
            groups.append(item_ids)
            prev_box = box
        self._clamp_groups_y(canvas, groups, box_top, box_bottom)

    def _draw_caption_text(self, canvas, x, y, text, font, color, anchor, justify, width) -> int:
        return canvas.create_text(
            x, y, text=text, fill=color, font=font, anchor=anchor, justify=justify, width=width,
        )

    def _draw_caption_group(
        self, canvas, x, y, text, font, style, outline, shadow, anchor, justify, width,
    ) -> list[int]:
        item_ids = []
        if shadow:
            item_ids.append(self._draw_caption_text(
                canvas, x + shadow, y + shadow, text, font, style.outline_color, anchor, justify, width,
            ))
        if outline:
            for dx, dy in (
                (-outline, 0), (outline, 0), (0, -outline), (0, outline),
                (-outline, -outline), (-outline, outline), (outline, -outline), (outline, outline),
            ):
                item_ids.append(self._draw_caption_text(
                    canvas, x + dx, y + dy, text, font, style.outline_color, anchor, justify, width,
                ))
        item_ids.append(self._draw_caption_text(
            canvas, x, y, text, font, style.primary_color, anchor, justify, width,
        ))
        return item_ids

    def _items_bbox(self, canvas, item_ids) -> tuple[float, float, float, float] | None:
        boxes = [canvas.bbox(item) for item in item_ids if canvas.bbox(item)]
        if not boxes:
            return None
        return (
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        )

    def _clamp_items_x(self, canvas, item_ids, left, right) -> None:
        box = self._items_bbox(canvas, item_ids)
        if box is None:
            return
        x1, _y1, x2, _y2 = box
        dx = 0.0
        if x2 - x1 > right - left:
            dx = left - x1
        elif x1 < left:
            dx = left - x1
        elif x2 > right:
            dx = right - x2
        if dx:
            for item in item_ids:
                canvas.move(item, dx, 0)

    def _clamp_groups_y(self, canvas, groups, top, bottom) -> None:
        boxes = []
        item_ids: list[int] = []
        for group in groups:
            box = self._items_bbox(canvas, group)
            if box is None:
                continue
            boxes.append(box)
            item_ids.extend(group)
        if not boxes:
            return
        y1 = min(box[1] for box in boxes)
        y2 = max(box[3] for box in boxes)
        dy = 0.0
        if y2 - y1 > bottom - top:
            dy = top - y1
        elif y1 < top:
            dy = top - y1
        elif y2 > bottom:
            dy = bottom - y2
        if dy:
            for item in item_ids:
                canvas.move(item, 0, dy)

    def _draw_safe_mask(
        self,
        canvas: tk.Canvas,
        origin_x: float,
        origin_y: float,
        video_w: int,
        video_h: int,
        style: SubtitleStyle,
    ) -> None:
        left, right, top, bottom = subtitle_safe_box_pixels(style, video_w, video_h)
        x1 = origin_x + left
        x2 = origin_x + right
        y1 = origin_y + top
        y2 = origin_y + bottom
        image_right = origin_x + video_w
        image_bottom = origin_y + video_h
        shade = {'fill': '#020617', 'stipple': 'gray50', 'outline': '', 'width': 0}
        canvas.create_rectangle(origin_x, origin_y, image_right, y1, **shade)
        canvas.create_rectangle(origin_x, y2, image_right, image_bottom, **shade)
        canvas.create_rectangle(origin_x, y1, x1, y2, **shade)
        canvas.create_rectangle(x2, y1, image_right, y2, **shade)
        canvas.create_rectangle(x1, y1, x2, y2, outline='#FDE68A', width=2)

    def _redraw_host(self) -> None:
        if self._closed:
            return
        try:
            self.host._draw_preview()
        except tk.TclError:
            pass

    def show_preview_tools(self) -> None:
        if self._closed:
            return
        self.show_safe_mask.set(True)
        self._redraw_host()
        self.win.after_idle(self._refresh_scroll)

    def _refresh_scroll(self) -> None:
        if self._closed:
            return
        try:
            self.scroll._sync_region()
            self.scroll.bind_wheel()
        except tk.TclError:
            pass

    def hide_preview_tools(self) -> None:
        self._redraw_host()

    def _refresh_presets(self) -> None:
        names = [item['name'] for item in list_subtitle_presets()]
        self.preset_combo.configure(values=names)
        if self.preset_name.get() not in names:
            self.preset_name.set(names[0] if names else '')

    def _apply_preset(self) -> None:
        name = self.preset_name.get().strip()
        for item in list_subtitle_presets():
            if item['name'] == name:
                self._apply_style_to_form(SubtitleStyle.from_dict(item['style']))
                self.status.set(f'已套用組合「{name}」。若要下次開啟也用這組，請再按「儲存並套用」。')
                return
        messagebox.showinfo('提示', '請先選擇一組已儲存的設定。', parent=self.win)

    def _save_preset(self) -> None:
        name = simpledialog.askstring('儲存成組合', '請輸入這組字幕設定的名稱：', parent=self.win)
        if name is None:
            return
        try:
            save_subtitle_preset(name, self.current_style())
        except RuntimeError as exc:
            messagebox.showwarning('提示', str(exc), parent=self.win)
            return
        self.preset_name.set(name.strip())
        self._refresh_presets()
        self.status.set(f'已儲存組合「{name.strip()}」。')

    def _delete_preset(self) -> None:
        name = self.preset_name.get().strip()
        if not name:
            messagebox.showinfo('提示', '目前沒有可刪除的組合。', parent=self.win)
            return
        if not messagebox.askyesno('刪除組合', f'要刪除「{name}」嗎？', parent=self.win):
            return
        delete_subtitle_preset(name)
        self._refresh_presets()
        self.status.set(f'已刪除組合「{name}」。')

    def _restore_saved(self) -> None:
        self._apply_style_to_form(load_subtitle_style())
        self.status.set('已還原成目前儲存的預設。')

    def _save_default(self) -> None:
        saved = save_subtitle_style(self.current_style())
        self.style = saved
        self.on_saved(saved)
        self.status.set('已儲存並套用。下次開啟程式會沿用這組字幕設定。')

    def close(self) -> None:
        self._closed = True
