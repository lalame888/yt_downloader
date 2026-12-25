"""視窗元件：按鈕、勾選、輸入框、捲動與配色。"""

from __future__ import annotations

import ctypes
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

FONT = "Microsoft JhengHei UI"
PRIMARY = "#2563EB"
BG = "#F4F6FB"
SURFACE = "#FFFFFF"
BORDER = "#E6E8EE"
LINE = "#E5E7EB"
TEXT = "#111827"
MUTED = "#6B7280"
FIELD_BORDER = "#D0D5DD"

ED_BG = "#10151C"
ED_BAR = "#171E27"
ED_RAIL = "#0C1016"
ED_CARD = "#1B2430"
ED_FIELD = "#121820"
ED_LINE = "#2A3340"
ED_TEXT = "#E5E7EB"
ED_MUTED = "#94A3B8"
ED_TAB = "#1B2430"
ED_HOVER = "#243041"
_TOOLTIP_DELAY_MS = 180

STEPS = (
    ("download", "1", "下載"),
    ("whisper", "2", "轉字幕"),
    ("translate", "3", "翻譯"),
    ("edit", "4", "剪輯輸出"),
)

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

_BTN_SPEC_DARK = {
    "primary": {
        "bg": "#3B82F6", "fg": "#FFFFFF", "hover": "#2563EB", "press": "#1D4ED8",
        "disabled_bg": "#1E3A5F", "disabled_fg": "#93C5FD", "border": None,
    },
    "secondary": {
        "bg": "#243041", "fg": ED_TEXT, "hover": "#314156", "press": "#1B2533",
        "disabled_bg": "#1A2230", "disabled_fg": "#64748B", "border": "#3A4658",
    },
    "danger": {
        "bg": "#243041", "fg": "#FCA5A5", "hover": "#3F1D24", "press": "#4C1D24",
        "disabled_bg": "#1A2230", "disabled_fg": "#7F1D1D", "border": "#7F1D1D",
    },
}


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
    apply_editor_theme(root)


def apply_editor_theme(root: tk.Misc) -> None:
    style = ttk.Style(root)
    style.configure(
        "Editor.TCombobox",
        padding=(8, 6),
        relief="flat",
        borderwidth=0,
        arrowsize=18,
        arrowcolor=ED_TEXT,
        fieldbackground=ED_FIELD,
        background=ED_FIELD,
        foreground=ED_TEXT,
        bordercolor=ED_FIELD,
        lightcolor=ED_FIELD,
        darkcolor=ED_FIELD,
        troughcolor=ED_FIELD,
        insertcolor=ED_TEXT,
    )
    style.map(
        "Editor.TCombobox",
        fieldbackground=[("readonly", ED_FIELD), ("!disabled", ED_FIELD), ("disabled", ED_CARD)],
        foreground=[("readonly", ED_TEXT), ("!disabled", ED_TEXT), ("disabled", ED_MUTED)],
        selectbackground=[("readonly", ED_FIELD), ("!disabled", ED_FIELD)],
        selectforeground=[("readonly", ED_TEXT), ("!disabled", ED_TEXT)],
        background=[("readonly", ED_FIELD), ("active", "#243041"), ("pressed", "#1B2533")],
        bordercolor=[("readonly", ED_FIELD), ("focus", ED_FIELD), ("!focus", ED_FIELD)],
        lightcolor=[("readonly", ED_FIELD), ("focus", ED_FIELD)],
        darkcolor=[("readonly", ED_FIELD), ("focus", ED_FIELD)],
        arrowcolor=[("readonly", ED_TEXT), ("active", "#FFFFFF")],
    )
    try:
        style.layout(
            "Editor.TCombobox",
            [
                (
                    "Combobox.field",
                    {
                        "sticky": "nswe",
                        "children": [
                            (
                                "Combobox.padding",
                                {
                                    "expand": "1",
                                    "sticky": "nswe",
                                    "children": [("Combobox.textarea", {"sticky": "nswe"})],
                                },
                            ),
                            ("Combobox.downarrow", {"side": "right", "sticky": "ns"}),
                        ],
                    },
                )
            ],
        )
    except tk.TclError:
        pass
    style.configure(
        "Editor.Vertical.TScrollbar",
        background=ED_LINE,
        troughcolor=ED_BG,
        borderwidth=0,
        arrowsize=12,
        arrowcolor=ED_MUTED,
    )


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

    def __init__(
        self, parent, text, command=None, variant="secondary", compact=False, state="normal",
        tooltip=None, theme="light",
    ):
        self._theme = "dark" if theme == "dark" else "light"
        specs = _BTN_SPEC_DARK if self._theme == "dark" else _BTN_SPEC
        self._spec = specs[variant]
        self._command = command
        self._state = "normal"
        self._hover = False
        self._pressed = False
        self._tooltip = str(tooltip).strip() if tooltip else ""
        self._tip_win = None
        self._tip_job = None
        font = (FONT, 9 if compact else (11 if variant == "primary" else 10))
        if variant == "primary":
            font = font + ("bold",)
        super().__init__(
            parent,
            text=text,
            font=font,
            padx=12 if compact else 16,
            pady=6 if compact else 8,
            highlightthickness=0 if self._spec["border"] is None else 1,
            cursor="hand2",
        )
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Destroy>", self._on_destroy, add="+")
        if state != "normal":
            self._state = str(state)
        self._paint()

    def set_tooltip(self, text: str | None) -> None:
        self._tooltip = str(text).strip() if text else ""
        if not self._tooltip:
            self._hide_tooltip()

    def _on_enter(self, _event=None):
        self._hover = True
        self._paint()
        self._schedule_tooltip()

    def _on_leave(self, _event=None):
        self._hover = False
        self._pressed = False
        self._paint()
        self._hide_tooltip()

    def _on_press(self, _event=None):
        if self._state == "disabled":
            return
        self._pressed = True
        self._paint()
        self._hide_tooltip()

    def _on_destroy(self, _event=None):
        self._hide_tooltip()

    def _schedule_tooltip(self) -> None:
        self._cancel_tooltip_job()
        if not self._tooltip:
            return
        self._tip_job = self.after(_TOOLTIP_DELAY_MS, self._show_tooltip)

    def _cancel_tooltip_job(self) -> None:
        if self._tip_job is None:
            return
        try:
            self.after_cancel(self._tip_job)
        except tk.TclError:
            pass
        self._tip_job = None

    def _show_tooltip(self) -> None:
        self._tip_job = None
        if not self._tooltip or not self._hover:
            return
        self._hide_tooltip()
        tip = tk.Toplevel(self)
        tip.withdraw()
        tip.overrideredirect(True)
        tip.configure(bg="#111827")
        try:
            tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        tk.Label(
            tip, text=self._tooltip, font=(FONT, 8), bg="#111827", fg="#F8FAFC",
            padx=8, pady=4,
        ).pack()
        tip.update_idletasks()
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height() + 6
        tip.geometry(f"+{x}+{y}")
        tip.deiconify()
        self._tip_win = tip

    def _hide_tooltip(self) -> None:
        self._cancel_tooltip_job()
        win = self._tip_win
        self._tip_win = None
        if win is None:
            return
        try:
            win.destroy()
        except tk.TclError:
            pass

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
        if "tooltip" in kw:
            self.set_tooltip(kw.pop("tooltip"))
        state = kw.pop("state", None)
        if kw:
            super().configure(**kw)
        if state is not None:
            self._state = str(state)
            self._paint()
        return None

    config = configure


class DarkBtn(tk.Canvas):
    """剪輯視窗用的圓角按鈕。"""

    def __init__(
        self, parent, text, command=None, variant="secondary", compact=True, state="normal",
        tooltip=None, size=None, painter=None,
    ):
        self._parent_bg = _widget_bg(parent)
        super().__init__(parent, highlightthickness=0, bd=0, bg=self._parent_bg, cursor="hand2")
        self._spec = _BTN_SPEC_DARK[variant]
        self._command = command
        self._state = "normal"
        self._hover = False
        self._pressed = False
        self._tooltip = str(tooltip).strip() if tooltip else ""
        self._tip_win = None
        self._tip_job = None
        self._text = str(text)
        self._compact = bool(compact)
        self._size = int(size) if size else None
        self._painter = painter
        weight = "bold" if variant == "primary" else "normal"
        self._font = (FONT, 9 if compact else 10, weight)
        self._radius = 8
        self._painting = False
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.bind("<Configure>", lambda _e: self._paint())
        if state != "normal":
            self._state = str(state)
        self._resize()

    def set_tooltip(self, text: str | None) -> None:
        self._tooltip = str(text).strip() if text else ""
        if not self._tooltip:
            self._hide_tooltip()

    def set_size(self, size: int | None) -> None:
        self._size = int(size) if size else None
        self._resize()

    def _measure(self) -> tuple[int, int]:
        if self._size:
            side = max(int(self._size), 24)
            return side, side
        font = tkfont.Font(font=self._font)
        pad_x = 12 if self._compact else 16
        pad_y = 7 if self._compact else 8
        width = font.measure(self._text) + pad_x * 2
        height = font.metrics("linespace") + pad_y * 2
        return max(width, 36), max(height, 28)

    def _resize(self) -> None:
        width, height = self._measure()
        super().configure(width=width, height=height)
        self._paint()

    def _on_enter(self, _event=None):
        self._hover = True
        self._paint()
        self._schedule_tooltip()

    def _on_leave(self, _event=None):
        self._hover = False
        self._pressed = False
        self._paint()
        self._hide_tooltip()

    def _on_press(self, _event=None):
        if self._state == "disabled":
            return
        self._pressed = True
        self._paint()
        self._hide_tooltip()

    def _on_destroy(self, _event=None):
        self._hide_tooltip()

    def _schedule_tooltip(self) -> None:
        self._cancel_tooltip_job()
        if not self._tooltip:
            return
        self._tip_job = self.after(_TOOLTIP_DELAY_MS, self._show_tooltip)

    def _cancel_tooltip_job(self) -> None:
        if self._tip_job is None:
            return
        try:
            self.after_cancel(self._tip_job)
        except tk.TclError:
            pass
        self._tip_job = None

    def _show_tooltip(self) -> None:
        self._tip_job = None
        if not self._tooltip or not self._hover:
            return
        self._hide_tooltip()
        tip = tk.Toplevel(self)
        tip.withdraw()
        tip.overrideredirect(True)
        tip.configure(bg="#111827")
        try:
            tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        tk.Label(
            tip, text=self._tooltip, font=(FONT, 8), bg="#111827", fg="#F8FAFC",
            padx=8, pady=4,
        ).pack()
        tip.update_idletasks()
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height() + 6
        tip.geometry(f"+{x}+{y}")
        tip.deiconify()
        self._tip_win = tip

    def _hide_tooltip(self) -> None:
        self._cancel_tooltip_job()
        win = self._tip_win
        self._tip_win = None
        if win is None:
            return
        try:
            win.destroy()
        except tk.TclError:
            pass

    def _on_release(self, event):
        pressed = self._pressed
        self._pressed = False
        self._paint()
        if not pressed or self._state == "disabled" or self._command is None:
            return
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self._command()

    def _paint(self, _event=None):
        if self._painting or not self.winfo_exists():
            return
        self._painting = True
        try:
            self._paint_body()
        finally:
            self._painting = False

    def _paint_body(self) -> None:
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
        super().configure(cursor=cursor, bg=self._parent_bg)
        self.delete("all")
        width = max(self.winfo_width(), 1)
        height = max(self.winfo_height(), 1)
        self.create_polygon(
            _round_points(1, 1, width - 2, height - 2, self._radius),
            fill=bg, outline=border, width=1, smooth=True,
        )
        if callable(self._painter):
            self._painter(self, width, height, fg)
        else:
            self.create_text(width / 2, height / 2, text=self._text, fill=fg, font=self._font)

    def configure(self, cnf=None, **kw):
        if cnf is None and not kw:
            return super().configure()
        if isinstance(cnf, dict):
            kw = {**cnf, **kw}
        if "command" in kw:
            self._command = kw.pop("command")
        if "tooltip" in kw:
            self.set_tooltip(kw.pop("tooltip"))
        if "painter" in kw:
            self._painter = kw.pop("painter")
        if "variant" in kw:
            variant = str(kw.pop("variant") or "secondary")
            self._spec = _BTN_SPEC_DARK.get(variant, _BTN_SPEC_DARK["secondary"])
        if "size" in kw:
            size = kw.pop("size")
            self._size = int(size) if size else None
        text = kw.pop("text", None)
        state = kw.pop("state", None)
        if kw:
            super().configure(**kw)
        if text is not None:
            self._text = str(text)
        if text is not None or self._size:
            self._resize()
        if state is not None:
            self._state = str(state)
            self._paint()
        elif text is None:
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

    def __init__(self, parent, text="", variable=None, command=None, state="normal", dark=False):
        bg = _widget_bg(parent)
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0)
        self._bg = bg
        self._dark = bool(dark)
        self._variable = variable if variable is not None else tk.BooleanVar(value=False)
        self._command = command
        self._state = "normal"
        self._hover = False
        self._pressed = False
        scale = max(1.0, self.winfo_fpixels("1i") / 96.0)
        self._box = max(18, round(18 * scale))
        self.mark = tk.Canvas(
            self, width=self._box, height=self._box, bg=bg,
            highlightthickness=0, bd=0,
        )
        self.mark.pack(side="left")
        self.caption = tk.Label(
            self, text=text, font=(FONT, 10), bg=bg, fg=ED_TEXT if self._dark else TEXT, anchor="w",
        )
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
        if self._dark:
            if self._state == "disabled":
                if on:
                    return "#1E3A5F", "#1E3A5F", "#93C5FD"
                return ED_CARD, ED_LINE, ""
            if on and self._pressed:
                return "#1D4ED8", "#1D4ED8", "#FFFFFF"
            if on and self._hover:
                return "#2563EB", "#2563EB", "#FFFFFF"
            if on:
                return "#3B82F6", "#3B82F6", "#FFFFFF"
            if self._pressed:
                return "#1B2533", "#3B82F6", ""
            if self._hover:
                return ED_HOVER, "#3B82F6", ""
            return ED_FIELD, "#3A4658", ""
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
        fg = "#64748B" if disabled and self._dark else ("#9CA3AF" if disabled else (ED_TEXT if self._dark else TEXT))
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


class DarkCombo(tk.Frame):
    """深色下拉選單。外框自己畫，避免系統主題留下淺色邊。"""

    def __init__(self, parent, **kwargs):
        super().__init__(parent, bg=ED_FIELD, highlightbackground=ED_LINE, highlightthickness=1)
        kwargs.setdefault("style", "Editor.TCombobox")
        kwargs.setdefault("font", (FONT, 10))
        self.combo = ttk.Combobox(self, **kwargs)
        self.combo.pack(fill="both", expand=True, padx=1, pady=1)
        self.combo.bind("<FocusIn>", lambda _e: self.configure(highlightbackground="#3B82F6"), add="+")
        self.combo.bind("<FocusOut>", lambda _e: self.configure(highlightbackground=ED_LINE), add="+")
        self._item_hover = None
        self._hover_listbox = None
        self._hover_popdown = None
        self._hover_label = None
        self._hover_bound = False

    def configure(self, cnf=None, **kw):
        if cnf is None and not kw:
            return super().configure()
        if isinstance(cnf, dict):
            kw = {**cnf, **kw}
        combo_kw = {}
        for key in ("values", "state", "textvariable", "height"):
            if key in kw:
                combo_kw[key] = kw.pop(key)
        if combo_kw:
            self.combo.configure(**combo_kw)
        if kw:
            return super().configure(**kw)
        return None

    config = configure

    def get(self):
        return self.combo.get()

    def set(self, value):
        self.combo.set(value)

    def bind(self, sequence=None, func=None, add=None):
        return self.combo.bind(sequence, func, add)

    def set_item_hover(self, callback) -> None:
        self._item_hover = callback
        if callback is None:
            return
        for sequence in ("<ButtonPress-1>", "<ButtonRelease-1>", "<Down>", "<Alt-Down>", "<F4>", "<space>"):
            self.combo.bind(sequence, self._schedule_popdown_hover, add="+")

    def _schedule_popdown_hover(self, _event=None) -> None:
        if self._item_hover is None:
            return
        self.after(1, self._bind_popdown_hover)
        self.after(40, self._bind_popdown_hover)

    def _wrap_popdown_widget(self, master, path: str, cls):
        try:
            return master.nametowidget(path)
        except KeyError:
            widget = object.__new__(cls)
            widget.master = master
            widget.tk = master.tk
            widget._w = str(path)
            widget.children = {}
            widget._name = str(path).rsplit(".", 1)[-1]
            widget._tclCommands = []
            master.children[widget._name] = widget
            return widget

    def _bind_popdown_hover(self) -> None:
        if self._item_hover is None or not self.winfo_exists():
            return
        combo = self.combo
        try:
            popdown_name = str(combo.tk.call("ttk::combobox::PopdownWindow", combo._w))
            if not int(combo.tk.call("winfo", "exists", popdown_name)):
                return
            if not int(combo.tk.call("winfo", "ismapped", popdown_name)):
                return
            popdown = self._wrap_popdown_widget(combo, popdown_name, tk.Toplevel)
            frame = self._wrap_popdown_widget(popdown, f"{popdown_name}.f", tk.Frame)
            listbox = self._wrap_popdown_widget(frame, f"{popdown_name}.f.l", tk.Listbox)
        except (tk.TclError, KeyError, TypeError, ValueError):
            return
        self._hover_popdown = popdown
        if getattr(self._hover_listbox, "_w", None) == getattr(listbox, "_w", None) and getattr(self, "_hover_bound", False):
            return
        self._hover_listbox = listbox
        self._hover_bound = True
        listbox.bind("<Motion>", self._on_list_motion, add="+")
        listbox.bind("<Leave>", self._on_list_leave, add="+")
        for sequence in ("<Up>", "<Down>", "<Prior>", "<Next>", "<Home>", "<End>"):
            listbox.bind(sequence, self._on_list_key, add="+")
        popdown.bind("<Unmap>", self._on_popdown_unmap, add="+")

    def _on_list_motion(self, event) -> None:
        if self._item_hover is None:
            return
        listbox = event.widget if hasattr(event.widget, "nearest") else self._hover_listbox
        if listbox is None:
            return
        try:
            index = int(listbox.nearest(event.y))
            box = listbox.bbox(index)
            label = listbox.get(index)
        except (tk.TclError, TypeError, ValueError):
            return
        if not box:
            return
        _x, y, _w, height = box
        if event.y < y or event.y > y + height:
            return
        if label == self._hover_label:
            return
        self._hover_label = label
        self._item_hover(label)

    def _on_list_leave(self, _event=None) -> None:
        popdown = self._hover_popdown
        if popdown is not None:
            try:
                px, py = popdown.winfo_pointerxy()
                left, top = popdown.winfo_rootx(), popdown.winfo_rooty()
                right = left + popdown.winfo_width()
                bottom = top + popdown.winfo_height()
                if left <= px <= right and top <= py <= bottom:
                    return
            except tk.TclError:
                pass
        self._end_item_hover()

    def _on_list_key(self, _event=None) -> None:
        self.after_idle(self._preview_active_item)

    def _preview_active_item(self) -> None:
        if self._item_hover is None:
            return
        listbox = self._hover_listbox
        if listbox is None:
            return
        try:
            if not listbox.winfo_ismapped():
                return
            index = int(listbox.index("active"))
            label = listbox.get(index)
        except (tk.TclError, TypeError, ValueError):
            return
        if label == self._hover_label:
            return
        self._hover_label = label
        self._item_hover(label)

    def _on_popdown_unmap(self, _event=None) -> None:
        self.after_idle(self._end_item_hover)

    def _end_item_hover(self) -> None:
        self._hover_label = None
        if self._item_hover is not None:
            self._item_hover(None)


class DarkScale(tk.Canvas):
    """深色拉桿，軌道和圓形滑塊都自己畫。"""

    def __init__(self, parent, variable, from_=0, to=100, resolution=1, command=None):
        bg = _widget_bg(parent)
        super().__init__(parent, height=22, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self._variable = variable
        self._from = float(from_)
        self._to = float(to)
        self._resolution = float(resolution) if float(resolution) else 1.0
        self._command = command
        self._hover = False
        self._dragging = False
        self._pad = 9
        self.bind("<Configure>", lambda _e: self._paint())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)
        self._variable.trace_add("write", self._on_var)
        self._paint()

    def _on_var(self, *_args):
        if self.winfo_exists():
            self._paint()

    def _on_enter(self, _event=None):
        self._hover = True
        self._paint()

    def _on_leave(self, _event=None):
        if self._dragging:
            return
        self._hover = False
        self._paint()

    def _value(self) -> float:
        try:
            return float(self._variable.get())
        except (tk.TclError, TypeError, ValueError):
            return self._from

    def _snap(self, value: float) -> float:
        low, high = (self._from, self._to) if self._from <= self._to else (self._to, self._from)
        value = max(low, min(high, value))
        steps = round((value - self._from) / self._resolution)
        snapped = self._from + steps * self._resolution
        return max(low, min(high, snapped))

    def _set_from_x(self, x: float) -> None:
        width = max(self.winfo_width(), 1)
        usable = max(width - self._pad * 2, 1)
        ratio = (x - self._pad) / usable
        ratio = max(0.0, min(1.0, ratio))
        value = self._snap(self._from + (self._to - self._from) * ratio)
        current = self._value()
        if abs(current - value) < 1e-9:
            return
        if isinstance(self._variable, tk.IntVar) or float(self._resolution).is_integer() and self._resolution >= 1:
            self._variable.set(int(round(value)))
        else:
            self._variable.set(value)
        if self._command is not None:
            self._command(value)

    def _on_press(self, event):
        self._dragging = True
        self._set_from_x(event.x)
        self._paint()

    def _on_drag(self, event):
        if not self._dragging:
            return
        self._set_from_x(event.x)

    def _on_release(self, _event=None):
        self._dragging = False
        self._hover = False
        self._paint()

    def _paint(self) -> None:
        if not self.winfo_exists():
            return
        self.delete("all")
        width = max(self.winfo_width(), 1)
        height = max(self.winfo_height(), 1)
        mid = height / 2
        left = self._pad
        right = width - self._pad
        span = max(self._to - self._from, 1e-9)
        ratio = (self._value() - self._from) / span
        ratio = max(0.0, min(1.0, ratio))
        thumb_x = left + (right - left) * ratio
        trough = 6
        self.create_polygon(
            _round_points(left, mid - trough / 2, right, mid + trough / 2, trough / 2),
            fill="#334155", outline="#334155", smooth=True,
        )
        if thumb_x > left + 1:
            self.create_polygon(
                _round_points(left, mid - trough / 2, thumb_x, mid + trough / 2, trough / 2),
                fill="#3B82F6", outline="#3B82F6", smooth=True,
            )
        radius = 8 if self._hover or self._dragging else 7
        fill = "#FFFFFF" if self._dragging else ("#DBEAFE" if self._hover else "#F8FAFC")
        self.create_oval(
            thumb_x - radius, mid - radius, thumb_x + radius, mid + radius,
            fill=fill, outline="#3B82F6", width=2,
        )


class Field(tk.Frame):
    def __init__(self, parent, variable, font=None, readonly=False, dark=False):
        self._dark = bool(dark)
        bg = ED_FIELD if self._dark else SURFACE
        fg = ED_TEXT if self._dark else TEXT
        self._border = ED_LINE if self._dark else FIELD_BORDER
        super().__init__(parent, bg=bg, highlightbackground=self._border, highlightthickness=1)
        self.entry = tk.Entry(
            self,
            textvariable=variable,
            font=font or (FONT, 10),
            relief="flat",
            bd=0,
            bg=bg,
            fg=fg,
            insertbackground=fg,
            readonlybackground=ED_CARD if self._dark else "#F8FAFC",
            disabledbackground=ED_CARD if self._dark else "#F3F4F6",
            disabledforeground="#64748B" if self._dark else "#9CA3AF",
            highlightthickness=0,
        )
        if readonly:
            self.entry.configure(state="readonly")
        self.entry.pack(fill="both", expand=True, padx=10, pady=6)
        self.entry.bind("<FocusIn>", self._focus_in, add="+")
        self.entry.bind("<FocusOut>", self._focus_out, add="+")

    def _focus_in(self, _event=None):
        if str(self.entry.cget("state")) != "disabled":
            self.configure(highlightbackground="#3B82F6" if self._dark else PRIMARY)

    def _focus_out(self, _event=None):
        self.configure(highlightbackground=self._border)


class ScrollArea(tk.Frame):
    def __init__(self, parent, bg=BG, dark=False):
        self._dark = bool(dark)
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0, height=1)
        scroll_style = "Editor.Vertical.TScrollbar" if self._dark else "Vertical.TScrollbar"
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview, style=scroll_style)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.vsb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._sync_region)
        self.canvas.bind("<Configure>", self._sync_region)
        self._wheel_bound = False
        self._bar_shown = True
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
            self.vsb.pack(side="right", fill="y", before=self.canvas)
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


def section(parent, title: str, hint: str = "", wraplength: int = 820, dark: bool = False) -> tk.Frame:
    page = ED_BG if dark else BG
    card = ED_CARD if dark else SURFACE
    line = ED_LINE if dark else BORDER
    title_fg = ED_TEXT if dark else TEXT
    hint_fg = ED_MUTED if dark else MUTED
    wrap = tk.Frame(parent, bg=page)
    wrap.pack(fill="x", pady=(0, 8))
    box = tk.Frame(wrap, bg=card, highlightbackground=line, highlightthickness=1)
    box.pack(fill="x")
    inner = tk.Frame(box, bg=card)
    inner.pack(fill="x", padx=14, pady=(8, 10))
    tk.Label(inner, text=title, font=(FONT, 11, "bold"), bg=card, fg=title_fg, anchor="w").pack(anchor="w")
    if hint:
        hint_label = tk.Label(
            inner, text=hint, font=(FONT, 9), bg=card, fg=hint_fg,
            anchor="w", justify="left", wraplength=wraplength,
        )
        hint_label.pack(anchor="w", pady=(3, 0))
        inner._hint_label = hint_label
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
