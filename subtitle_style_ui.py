"""剪輯視窗右側的字幕樣式面板。"""

from __future__ import annotations

import re
import tkinter as tk
from dataclasses import replace
from tkinter import colorchooser, messagebox, simpledialog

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
    load_recent_subtitle_colors,
    load_subtitle_style,
    remember_subtitle_color,
    save_subtitle_preset,
    save_subtitle_style,
    subtitle_safe_box_pixels,
    wrap_capacity_for_style,
    wrap_subtitle_text,
    wrap_width_for_style,
)

_PRESET_PLACEHOLDER = "請選擇組合"
_ALIGN_GRID = (
    (7, 8, 9),
    (4, 5, 6),
    (1, 2, 3),
)
_ALIGN_LABELS = {code: label for code, label in SUBTITLE_ALIGNMENTS}
_FONT_LABELS = {name: label for name, label in SUBTITLE_FONTS}
_FONT_NAMES = {label: name for name, label in SUBTITLE_FONTS}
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
        self._saved_style = self.style.clamp()
        self._last_style = self.style.clamp()
        self._style_gesture = False
        self._gesture_job = None
        self._preview_hits: dict[int, dict] = {}
        self._drag = None
        self._hover_font_name = None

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
        self.line_spacing = tk.IntVar(value=self.style.line_spacing)
        self.box = tk.BooleanVar(value=self.style.box)
        self.box_color = tk.StringVar(value=self.style.box_color)
        self.show_safe_mask = tk.BooleanVar(value=True)
        self.wrap_hint = tk.StringVar(value="")
        self._editing_entry = None
        self._entry_commits: dict[tk.Entry, object] = {}
        self._recent_colors = load_recent_subtitle_colors()
        self._recent_rows: list[tk.Frame] = []
        self._preset_rows: list[dict] = []
        self._preset_action_signature = None
        if not self._recent_colors:
            for color in (self.style.outline_color, self.style.primary_color, self.style.box_color):
                self._recent_colors = remember_subtitle_color(color)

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
            self.pad_right, self.pad_v, self.wrap_width, self.line_spacing, self.box, self.box_color,
        ):
            variable.trace_add("write", self._on_style_changed)

    def _build_ui(self) -> None:
        wrap = tk.Frame(self.frame, bg=ED_BG)
        wrap.pack(fill="both", expand=True, padx=(12, 10), pady=(12, 10))
        head = tk.Frame(wrap, bg=ED_BG)
        head.pack(fill="x")
        tk.Label(head, text="字幕樣式", font=(FONT, 14, "bold"), bg=ED_BG, fg=ED_TEXT, anchor="w").pack(side="left")
        _dark_btn(head, "最長句", command=self._jump_longest_cue, tooltip="跳到字數最多的那一句").pack(side="right")

        self.scroll = ScrollArea(wrap, bg=ED_BG, dark=True)
        self.scroll.pack(fill="both", expand=True, pady=(10, 0))
        form = tk.Frame(self.scroll.body, bg=ED_BG)
        form.pack(fill="x", padx=(0, 8), pady=(0, 8))
        self._build_form(form)
        self.scroll.bind_wheel()

        save_row = tk.Frame(wrap, bg=ED_BG)
        save_row.pack(fill="x", pady=(8, 0))
        self.unsaved_label = tk.Label(
            save_row, text="", font=(FONT, 9), bg=ED_BG, fg="#FBBF24", anchor="w",
        )
        self.unsaved_label.pack(side="left")
        self.save_btn = _dark_btn(save_row, "儲存並套用", command=self._save_default, variant="primary")
        self.save_btn.pack(side="right")
        self._refresh_dirty()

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
        presets = self._dark_section(form, "設定組合")
        row = tk.Frame(presets, bg=ED_CARD)
        row.pack(fill="x", pady=(8, 0))
        self.delete_preset_slot = tk.Frame(row, bg=ED_CARD, width=28, height=28)
        self.delete_preset_slot.pack(side="right")
        self.delete_preset_slot.pack_propagate(False)
        self.delete_preset_btn = DarkBtn(
            self.delete_preset_slot, "", command=self._delete_preset, variant="danger", size=28,
            painter=self._paint_delete_icon, tooltip="刪除組合",
        )
        self.preset_combo = DarkCombo(
            row, textvariable=self.preset_name, state="readonly", font=(FONT, 10),
        )
        self.preset_combo.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.preset_combo.bind("<<ComboboxSelected>>", self._on_preset_selected)
        row.after_idle(self._sync_preset_delete_size)
        preset_actions = tk.Frame(presets, bg=ED_CARD)
        preset_actions.pack(fill="x", pady=(8, 0))
        self.update_preset_btn = _dark_btn(
            preset_actions, "更新組合", command=self._update_preset, tooltip="用目前設定更新這個組合",
        )
        self.save_preset_btn = _dark_btn(
            preset_actions, "儲存組合", command=self._save_as_preset, tooltip="把目前設定存成組合",
        )
        self.save_as_preset_btn = _dark_btn(
            preset_actions, "另存組合", command=self._save_as_preset, tooltip="把目前設定另存成新組合",
        )
        self.restore_preset_btn = _dark_btn(
            preset_actions, "還原設定", command=self._restore_saved,
            tooltip="回到上次儲存並套用的設定",
        )

        font = self._dark_section(form, "字體與樣式")
        tk.Label(font, text="字體", font=(FONT, 9), bg=ED_CARD, fg=ED_MUTED, anchor="w").pack(anchor="w", pady=(8, 0))
        self.font_combo = DarkCombo(
            font, textvariable=self.font_label, state="readonly", font=(FONT, 10),
            values=[label for _name, label in SUBTITLE_FONTS],
        )
        self.font_combo.pack(fill="x", pady=(4, 0))
        self.font_combo.set_item_hover(self._on_font_hover)
        self._scale_row(font, "字體大小", self.font_size, 16, 96)
        flags = tk.Frame(font, bg=ED_CARD)
        flags.pack(fill="x", pady=(8, 0))
        Check(flags, text="粗體", variable=self.bold, dark=True).pack(side="left", padx=(0, 16))
        Check(flags, text="斜體", variable=self.italic, dark=True).pack(side="left")
        self._color_row(font, "文字顏色", self.primary_color)
        self._color_row(font, "外框顏色", self.outline_color)
        self._scale_row(font, "外框粗細", self.outline, 0, 8, resolution=0.5)
        self._scale_row(font, "陰影", self.shadow, 0, 8, resolution=0.5)
        self._scale_row(font, "行距", self.line_spacing, 0, 40)
        Check(font, text="底框", variable=self.box, dark=True).pack(anchor="w", pady=(10, 0))
        self._color_row(font, "底框顏色", self.box_color)

        place = self._dark_section(form, "位置")
        grid = tk.Frame(place, bg=ED_CARD)
        grid.pack(anchor="w", pady=(8, 0))
        self._align_btns: dict[int, tk.Canvas] = {}
        self._align_hover = 0
        for r, codes in enumerate(_ALIGN_GRID):
            for c, code in enumerate(codes):
                btn = tk.Canvas(
                    grid, width=34, height=34, bg=ED_CARD, highlightthickness=0, bd=0, cursor="hand2",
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

        pad = self._dark_section(form, "留白與換行")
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
        swatch = tk.Frame(
            value_row, width=28, height=28, bg=variable.get(), highlightbackground=ED_LINE,
            highlightthickness=1, cursor="hand2",
        )
        swatch.pack(side="left", padx=(0, 8))
        swatch.pack_propagate(False)
        swatch.bind("<Button-1>", lambda _e, target=variable: self._pick_color(target))
        field = Field(value_row, variable, font=("Consolas", 10), dark=True)
        field.pack(side="left", fill="x", expand=True)
        field.entry.bind("<FocusOut>", lambda _e, target=variable: self._remember_typed_color(target), add="+")
        field.entry.bind("<Return>", lambda _e, target=variable: self._remember_typed_color(target), add="+")
        chips = tk.Frame(row, bg=ED_CARD)
        chips.pack(fill="x", pady=(6, 0))
        chips._color_variable = variable
        self._recent_rows.append(chips)
        self._paint_recent_chips(chips)

        def paint(*_args):
            color = variable.get().strip()
            if re.fullmatch(r"#?[0-9A-Fa-f]{6}", color):
                if not color.startswith("#"):
                    color = f"#{color}"
                try:
                    swatch.configure(bg=color)
                except tk.TclError:
                    pass
            self._refresh_recent_chips()

        variable.trace_add("write", paint)

    def _normalized_color(self, value: str) -> str:
        color = str(value or "").strip()
        if re.fullmatch(r"#?[0-9A-Fa-f]{6}", color):
            if not color.startswith("#"):
                color = f"#{color}"
            return color.upper()
        return ""

    def _pick_color(self, variable: tk.StringVar) -> None:
        current = self._normalized_color(variable.get()) or "#FFFFFF"
        _rgb, chosen = colorchooser.askcolor(color=current, parent=self.win, title="選擇顏色")
        if not chosen:
            return
        color = self._normalized_color(chosen) or chosen.upper()
        variable.set(color)
        self._remember_color(color)

    def _remember_typed_color(self, variable: tk.StringVar) -> None:
        color = self._normalized_color(variable.get())
        if color:
            self._remember_color(color)

    def _remember_color(self, color: str) -> None:
        self._recent_colors = remember_subtitle_color(color)
        self._refresh_recent_chips()

    def _refresh_recent_chips(self) -> None:
        for chips in self._recent_rows:
            self._paint_recent_chips(chips)

    def _paint_recent_chips(self, chips: tk.Frame) -> None:
        for child in chips.winfo_children():
            child.destroy()
        variable = getattr(chips, "_color_variable", None)
        if variable is None:
            return
        for color in self._recent_colors:
            current = self._normalized_color(variable.get())
            selected = current == color
            chip = tk.Frame(
                chips, width=32, height=32, bg=color, cursor="hand2",
                highlightbackground="#3B82F6" if selected else ED_LINE,
                highlightthickness=2 if selected else 1,
            )
            chip.pack(side="left", padx=(0, 6))
            chip.pack_propagate(False)
            chip.bind("<Button-1>", lambda _e, value=color, target=variable: self._apply_recent_color(target, value))
            chip.configure(cursor="hand2")

    def _apply_recent_color(self, variable: tk.StringVar, color: str) -> None:
        variable.set(color)
        self._remember_color(color)

    def _hover_alignment(self, code: int, hovering: bool) -> None:
        self._align_hover = code if hovering else 0
        self._paint_alignment()

    def _paint_alignment(self) -> None:
        current = int(self.alignment.get() or 2)
        for code, btn in self._align_btns.items():
            on = code == current
            hover = code == self._align_hover and not on
            fill = "#3B82F6" if on else ("#243041" if hover else ED_FIELD)
            outline = "#3B82F6" if on else ED_LINE
            btn.delete("all")
            btn.create_rectangle(1, 1, 33, 33, fill=fill, outline=outline, width=1)
            col = (code - 1) % 3
            row = 2 - (code - 1) // 3
            for r in range(3):
                for c in range(3):
                    x = 9 + c * 8
                    y = 9 + r * 8
                    active = r == row and c == col
                    color = "#FFFFFF" if on and active else ("#93C5FD" if active else "#64748B")
                    radius = 2.4 if active else 1.6
                    btn.create_oval(x - radius, y - radius, x + radius, y + radius, fill=color, outline="")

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
            line_spacing=self.line_spacing.get(),
            box=self.box.get(),
            box_color=self.box_color.get(),
        ).clamp()

    def apply_style_dict(self, data: dict | None) -> None:
        self._apply_style_to_form(SubtitleStyle.from_dict(data))
        self._last_style = self.current_style()
        self._refresh_dirty()
        self._refresh_presets()

    def is_dirty(self) -> bool:
        try:
            return self.current_style().to_dict() != self._saved_style.to_dict()
        except (tk.TclError, TypeError, ValueError):
            return False

    def _refresh_dirty(self) -> None:
        label = getattr(self, "unsaved_label", None)
        if label is None:
            return
        try:
            label.configure(text="尚未儲存" if self.is_dirty() else "")
        except tk.TclError:
            pass

    def _begin_style_gesture(self) -> None:
        if self._syncing or self._closed:
            return
        if not self._style_gesture:
            snapshot = getattr(self.host, "_snapshot_style", None)
            if callable(snapshot):
                snapshot(self._last_style.to_dict())
            self._style_gesture = True
        self._arm_gesture_end()

    def _arm_gesture_end(self) -> None:
        if self._gesture_job is not None:
            try:
                self.win.after_cancel(self._gesture_job)
            except tk.TclError:
                pass
        self._gesture_job = self.win.after(350, self._end_style_gesture)

    def _end_style_gesture(self) -> None:
        self._gesture_job = None
        self._style_gesture = False
        try:
            self._last_style = self.current_style()
        except (tk.TclError, TypeError, ValueError):
            pass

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
            self.line_spacing.set(current.line_spacing)
            self.box.set(current.box)
            self.box_color.set(current.box_color)
        finally:
            self._syncing = False
        self._refresh_recent_chips()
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
        self._begin_style_gesture()
        self._sync_wrap_hint()
        self._redraw_host()
        self._refresh_preset_actions()
        self._refresh_dirty()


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

    def _on_font_hover(self, label: str | None) -> None:
        if self._closed:
            return
        name = _FONT_NAMES.get(label, "") if label else ""
        current = _FONT_NAMES.get(self.font_label.get(), self.style.font_name)
        hover = name if name and name != current else None
        if hover == self._hover_font_name:
            return
        self._hover_font_name = hover
        self._redraw_host()

    def _preview_style(self) -> SubtitleStyle:
        if getattr(self.host, "_style_open", False):
            style = self.current_style()
            if self._hover_font_name:
                return replace(style, font_name=self._hover_font_name).clamp()
            return style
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
        hit = {
            "origin_x": float(origin_x),
            "origin_y": float(origin_y),
            "video_w": video_w,
            "video_h": video_h,
            "safe": None,
            "caption": None,
        }
        self._preview_hits[id(canvas)] = hit
        show_mask = bool(getattr(self.host, "_style_open", False) and self.show_safe_mask.get())
        if show_mask:
            self._draw_safe_mask(canvas, origin_x, origin_y, video_w, video_h, style)
            left, right, top, bottom = subtitle_safe_box_pixels(style, video_w, video_h)
            hit["safe"] = (origin_x + left, origin_y + top, origin_x + right, origin_y + bottom)
        active = self._active_cues(cues, playhead)
        if not active:
            return
        scale_x = video_w / _PLAY_RES_X
        scale_y = video_h / _PLAY_RES_Y
        font_size = max(10, int(round(style.font_size * scale_y)))
        outline = max(0, int(round(style.outline * scale_y)))
        if style.box and outline <= 0:
            outline = max(2, int(round(4 * scale_y)))
        shadow = max(0, int(round(style.shadow * scale_y)))
        line_spacing = max(0, int(round(style.line_spacing * scale_y)))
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
                font_size, line_spacing,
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
        boxes = [self._items_bbox(canvas, group) for group in groups]
        boxes = [box for box in boxes if box is not None]
        if boxes:
            hit["caption"] = (
                min(box[0] for box in boxes),
                min(box[1] for box in boxes),
                max(box[2] for box in boxes),
                max(box[3] for box in boxes),
            )

    def _draw_caption_text(self, canvas, x, y, text, font, color, anchor, justify, width) -> int:
        return canvas.create_text(
            x, y, text=text, fill=color, font=font, anchor=anchor, justify=justify, width=width,
        )

    def _draw_caption_group(
        self, canvas, x, y, text, font, style, outline, shadow, anchor, justify, width,
        font_size, line_spacing,
    ) -> list[int]:
        lines = [line for line in (text or "").split("\n") if line.strip()]
        if not lines:
            return []
        step = font_size + line_spacing + outline * 2 + shadow
        if anchor in {"nw", "n", "ne"}:
            row = 2
        elif anchor in {"w", "center", "e"}:
            row = 1
        else:
            row = 0
        count = len(lines)
        item_ids: list[int] = []
        for index, line in enumerate(lines):
            if row == 2:
                line_y = y + index * step
            elif row == 1:
                line_y = y + (index - (count - 1) / 2.0) * step
            else:
                line_y = y - (count - 1 - index) * step
            line_ids: list[int] = []
            if shadow:
                shadow_color = style.box_color if style.box else style.outline_color
                line_ids.append(self._draw_caption_text(
                    canvas, x + shadow, line_y + shadow, line, font, shadow_color, anchor, justify, width,
                ))
            if outline and not style.box:
                for dx, dy in (
                    (-outline, 0), (outline, 0), (0, -outline), (0, outline),
                    (-outline, -outline), (-outline, outline), (outline, -outline), (outline, outline),
                ):
                    line_ids.append(self._draw_caption_text(
                        canvas, x + dx, line_y + dy, line, font, style.outline_color, anchor, justify, width,
                    ))
            line_ids.append(self._draw_caption_text(
                canvas, x, line_y, line, font, style.primary_color, anchor, justify, width,
            ))
            if style.box:
                box = self._items_bbox(canvas, line_ids)
                if box is not None:
                    pad = max(outline, 4)
                    rect = canvas.create_rectangle(
                        box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad,
                        fill=style.box_color, outline="",
                    )
                    canvas.tag_lower(rect, line_ids[0])
                    line_ids.insert(0, rect)
            item_ids.extend(line_ids)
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
        self._drag = None
        self._redraw_host()

    def _paint_delete_icon(self, canvas, width, height, fg) -> None:
        cx, cy = width / 2, height / 2
        canvas.create_line(cx - 7, cy - 5, cx + 7, cy - 5, fill=fg, width=2)
        canvas.create_line(cx - 3, cy - 8, cx + 3, cy - 8, fill=fg, width=2)
        canvas.create_line(cx - 3, cy - 8, cx - 3, cy - 5, fill=fg, width=2)
        canvas.create_line(cx + 3, cy - 8, cx + 3, cy - 5, fill=fg, width=2)
        canvas.create_rectangle(cx - 6, cy - 4, cx + 6, cy + 8, outline=fg, width=2)
        canvas.create_line(cx - 2, cy - 1, cx - 2, cy + 5, fill=fg, width=1)
        canvas.create_line(cx + 2, cy - 1, cx + 2, cy + 5, fill=fg, width=1)

    def _sync_preset_delete_size(self) -> None:
        combo = getattr(self, "preset_combo", None)
        slot = getattr(self, "delete_preset_slot", None)
        button = getattr(self, "delete_preset_btn", None)
        if combo is None or slot is None or button is None:
            return
        try:
            height = int(combo.winfo_height())
        except tk.TclError:
            return
        if height <= 1:
            return
        if int(slot.winfo_width()) != height or int(slot.winfo_height()) != height:
            slot.configure(width=height, height=height)
        if int(getattr(button, "_size", 0) or 0) != height:
            button.set_size(height)

    def _preset_styles(self) -> dict[str, dict]:
        return {item["name"]: item["style"] for item in self._preset_rows}

    def _selected_preset_name(self) -> str:
        name = self.preset_name.get().strip()
        if not name or name == _PRESET_PLACEHOLDER or name not in self._preset_styles():
            return ""
        return name

    def _styles_equal(self, left: SubtitleStyle, right: SubtitleStyle) -> bool:
        return left.to_dict() == right.to_dict()

    def _matching_preset_name(self) -> str:
        current = self.current_style()
        for name, style in self._preset_styles().items():
            if self._styles_equal(current, SubtitleStyle.from_dict(style)):
                return name
        return ""

    def _preset_action_mode(self) -> str:
        name = self._selected_preset_name()
        if not name:
            return "new"
        stored = self._preset_styles().get(name)
        if stored is not None and self._styles_equal(self.current_style(), SubtitleStyle.from_dict(stored)):
            return "same"
        return "dirty"

    def _refresh_preset_actions(self) -> None:
        if self._closed:
            return
        name = self._selected_preset_name()
        mode = self._preset_action_mode()
        show_delete = bool(name)
        signature = (mode, show_delete)
        if signature == self._preset_action_signature:
            return
        self._preset_action_signature = signature
        if show_delete:
            if not self.delete_preset_btn.winfo_ismapped():
                self.delete_preset_btn.pack(fill="both", expand=True)
        else:
            self.delete_preset_btn.pack_forget()
        for button in (
            self.update_preset_btn, self.save_preset_btn, self.save_as_preset_btn, self.restore_preset_btn,
        ):
            button.pack_forget()
        if mode == "dirty":
            self.update_preset_btn.pack(side="left")
            self.save_as_preset_btn.pack(side="left", padx=(8, 0))
        elif mode == "same":
            self.save_as_preset_btn.pack(side="left")
        else:
            self.save_preset_btn.pack(side="left")
        self.restore_preset_btn.pack(side="left", padx=(8, 0))

    def _refresh_presets(self) -> None:
        self._preset_rows = list_subtitle_presets()
        names = [item["name"] for item in self._preset_rows]
        self.preset_combo.configure(values=names)
        current = self._selected_preset_name()
        if current not in names:
            current = self._matching_preset_name()
        self.preset_name.set(current or _PRESET_PLACEHOLDER)
        self._preset_action_signature = None
        self._refresh_preset_actions()

    def _on_preset_selected(self, _event=None) -> None:
        if self._syncing or self._closed:
            return
        name = self.preset_name.get().strip()
        style = self._preset_styles().get(name)
        if style is None:
            return
        self._begin_style_gesture()
        self._apply_style_to_form(SubtitleStyle.from_dict(style))
        self._end_style_gesture()
        self._refresh_preset_actions()
        self._refresh_dirty()
        self._set_status(f'已套用「{name}」。')

    def _save_as_preset(self) -> None:
        current = self._selected_preset_name()
        title = "另存組合" if current else "儲存組合"
        name = simpledialog.askstring(
            title, "請輸入組合名稱：", parent=self.win, initialvalue=current,
        )
        if name is None:
            return
        label = name.strip()
        if label and label in self._preset_styles():
            if not messagebox.askyesno("覆蓋組合", f"已有組合「{label}」，要覆蓋嗎？", parent=self.win):
                return
        self._store_preset(label, updated=False)

    def _update_preset(self) -> None:
        name = self._selected_preset_name()
        if not name:
            return
        self._store_preset(name, updated=True)

    def _store_preset(self, name: str, updated: bool) -> None:
        try:
            self._preset_rows = save_subtitle_preset(name, self.current_style())
        except RuntimeError as exc:
            messagebox.showwarning("提示", str(exc), parent=self.win)
            return
        self.preset_name.set(name.strip())
        self._refresh_presets()
        verb = "更新" if updated else "儲存"
        self._set_status(f'已{verb}組合「{name.strip()}」。')

    def _delete_preset(self) -> None:
        name = self._selected_preset_name()
        if not name:
            return
        if not messagebox.askyesno("刪除組合", f"要刪除「{name}」嗎？", parent=self.win):
            return
        self._preset_rows = delete_subtitle_preset(name)
        self.preset_name.set(_PRESET_PLACEHOLDER)
        self._refresh_presets()
        self._set_status(f'已刪除組合「{name}」。')

    def _restore_saved(self) -> None:
        self._begin_style_gesture()
        self._apply_style_to_form(load_subtitle_style())
        self._end_style_gesture()
        matched = self._matching_preset_name()
        self.preset_name.set(matched or _PRESET_PLACEHOLDER)
        self._preset_action_signature = None
        self._refresh_preset_actions()
        self._last_style = self.current_style()
        self._refresh_dirty()
        self._set_status("已還原設定。")

    def _save_default(self) -> None:
        saved = save_subtitle_style(self.current_style())
        self.style = saved
        self._saved_style = saved
        self._last_style = saved
        self.on_saved(saved)
        self._refresh_dirty()
        self._set_status('已儲存並套用。')

    def _set_status(self, text: str) -> None:
        status = getattr(self.host, "status", None)
        if status is not None:
            status.set(text)

    def _hit_info(self, canvas) -> dict | None:
        return self._preview_hits.get(id(canvas))

    def _edge_hit(self, info: dict, x: float, y: float) -> str:
        safe = info.get("safe")
        if not safe or not self.show_safe_mask.get():
            return ""
        x1, y1, x2, y2 = safe
        slop = 8
        left = abs(x - x1) <= slop and y1 - slop <= y <= y2 + slop
        right = abs(x - x2) <= slop and y1 - slop <= y <= y2 + slop
        top = abs(y - y1) <= slop and x1 - slop <= x <= x2 + slop
        bottom = abs(y - y2) <= slop and x1 - slop <= x <= x2 + slop
        vertical = "n" if top else ("s" if bottom else "")
        horizontal = "w" if left else ("e" if right else "")
        return f"{vertical}{horizontal}"

    def _caption_hit(self, info: dict, x: float, y: float) -> bool:
        box = info.get("caption")
        if not box:
            return False
        x1, y1, x2, y2 = box
        pad = 6
        return x1 - pad <= x <= x2 + pad and y1 - pad <= y <= y2 + pad

    def preview_cursor(self, canvas, x: float, y: float) -> str:
        info = self._hit_info(canvas)
        if info is None:
            return ""
        edge = self._edge_hit(info, x, y)
        if edge in {"w", "e"}:
            return "sb_h_double_arrow"
        if edge in {"n", "s"}:
            return "sb_v_double_arrow"
        if edge:
            return "sizing"
        if self._caption_hit(info, x, y):
            return "fleur"
        return ""

    def preview_press(self, canvas, x: float, y: float) -> bool:
        info = self._hit_info(canvas)
        if info is None:
            return False
        edge = self._edge_hit(info, x, y)
        caption = self._caption_hit(info, x, y)
        if not edge and not caption:
            return False
        style = self.current_style()
        self._begin_style_gesture()
        self._drag = {
            "mode": edge or "caption",
            "x": float(x),
            "y": float(y),
            "offset_x": style.offset_x,
            "offset_y": style.offset_y,
            "pad_left": style.pad_left,
            "pad_right": style.pad_right,
            "pad_v": style.pad_v,
            "canvas": canvas,
        }
        return True

    def preview_drag(self, canvas, x: float, y: float) -> bool:
        drag = self._drag
        info = self._hit_info(canvas)
        if drag is None or info is None:
            return False
        scale_x = max(info["video_w"] / _PLAY_RES_X, 0.001)
        scale_y = max(info["video_h"] / _PLAY_RES_Y, 0.001)
        dx = (float(x) - drag["x"]) / scale_x
        dy = (float(y) - drag["y"]) / scale_y
        mode = str(drag["mode"])
        self._syncing = True
        try:
            if mode == "caption":
                self.offset_x.set(int(round(max(-400, min(400, drag["offset_x"] + dx)))))
                self.offset_y.set(int(round(max(-300, min(300, drag["offset_y"] + dy)))))
            else:
                if "w" in mode:
                    self.pad_left.set(int(round(max(0, min(400, drag["pad_left"] + dx)))))
                if "e" in mode:
                    self.pad_right.set(int(round(max(0, min(400, drag["pad_right"] - dx)))))
                if "n" in mode:
                    self.pad_v.set(int(round(max(0, min(240, drag["pad_v"] + dy)))))
                if "s" in mode:
                    self.pad_v.set(int(round(max(0, min(240, drag["pad_v"] - dy)))))
        finally:
            self._syncing = False
        self._sync_wrap_hint()
        self._redraw_host()
        self._refresh_preset_actions()
        self._refresh_dirty()
        self._arm_gesture_end()
        return True

    def preview_release(self) -> bool:
        if self._drag is None:
            return False
        self._drag = None
        self._end_style_gesture()
        return True

    def close(self) -> None:
        self._closed = True
        self._hover_font_name = None
        self._drag = None
        if self._gesture_job is not None:
            try:
                self.win.after_cancel(self._gesture_job)
            except tk.TclError:
                pass
            self._gesture_job = None
