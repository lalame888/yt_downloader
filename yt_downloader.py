"""YouTube 下載、語音轉字幕、字幕翻譯、字幕封入影片。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import re
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from auth_sync import (
    SITE_YOUTUBE,
    SYNC_PORT,
    AuthRecord,
    CookieSyncServer,
    browser_extension_dir,
    clear_site_cookies,
    format_auth_summary,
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
    SUBTITLE_ALIGNMENTS,
    SUBTITLE_FONTS,
    VIDEO_QUALITY_CHOICES,
    SubtitleStyle,
    cue_char_count,
    default_preview_cue_index,
    delete_subtitle_preset,
    list_subtitle_presets,
    load_preview_cues,
    load_subtitle_style,
    match_burn_size,
    match_code,
    match_model,
    match_video_quality,
    merge_subtitle_files,
    mux_output_stem,
    safe_output_stem,
    mux_subtitle,
    open_folder,
    render_subtitle_preview,
    save_subtitle_preset,
    save_subtitle_style,
    subtitle_prefix_info,
    subtitle_safe_box_pixels,
    transcribe_source,
    translate_subtitle,
    wrap_capacity_for_style,
    wrap_width_for_style,
    word_subtitle_path,
)
from updater import (
    UpdateInfo,
    check_for_update,
    is_frozen_app,
    prepare_and_launch_frozen_update,
    update_git_checkout,
)

from ai_prompts import (
    _SOURCE_PROMPT_PROFILES,
    _prompt_video_name,
    _resolve_target_prompt,
    ai_subtitle_prompt,
    transcribe_word_prompt,
)
from ui_widgets import (
    BG,
    BORDER,
    FIELD_BORDER,
    FONT,
    LINE,
    MUTED,
    PRIMARY,
    SURFACE,
    TEXT,
    Btn,
    Check,
    Field,
    ScrollArea,
    STEPS,
    StepBar,
    apply_theme,
    caption,
    center_window,
    choice_chips,
    dropdown_matches,
    enable_dpi,
    enable_keyword_dropdown,
    method_choice,
    section,
    toggle_card,
    work_area,
)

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

def code_of(label: str, pairs: list[tuple[str, str]]) -> str:
    for code, text in pairs:
        if text == label:
            return code
    return pairs[0][0]


def _browser_exe(kind: str) -> str | None:
    local = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    program_files_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
    if kind == "chrome":
        candidates = [
            Path(program_files) / "Google/Chrome/Application/chrome.exe",
            Path(program_files_x86) / "Google/Chrome/Application/chrome.exe",
            Path(local) / "Google/Chrome/Application/chrome.exe",
        ]
    else:
        candidates = [
            Path(program_files_x86) / "Microsoft/Edge/Application/msedge.exe",
            Path(program_files) / "Microsoft/Edge/Application/msedge.exe",
            Path(local) / "Microsoft/Edge/Application/msedge.exe",
        ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_KEYEVENTF_KEYUP = 0x0002
_VK_CONTROL = 0x11
_VK_L = 0x4C
_VK_V = 0x56
_VK_RETURN = 0x0D


def _process_exe(pid: int) -> str:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _browser_windows(exe_name: str) -> list[tuple[int, str]]:
    user32 = ctypes.windll.user32
    found: list[tuple[int, str]] = []
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if _process_exe(pid.value).lower().endswith(exe_name) and title.value:
            found.append((int(hwnd), title.value))
        return True

    user32.EnumWindows(callback_type(callback), 0)
    return found


def _focus_window(hwnd: int) -> bool:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    foreground = user32.GetForegroundWindow()
    foreground_tid = user32.GetWindowThreadProcessId(foreground, None)
    target_tid = user32.GetWindowThreadProcessId(hwnd, None)
    current_tid = kernel32.GetCurrentThreadId()
    user32.AttachThreadInput(current_tid, foreground_tid, True)
    user32.AttachThreadInput(current_tid, target_tid, True)
    user32.ShowWindow(hwnd, 9)
    user32.BringWindowToTop(hwnd)
    focused = bool(user32.SetForegroundWindow(hwnd))
    user32.AttachThreadInput(current_tid, target_tid, False)
    user32.AttachThreadInput(current_tid, foreground_tid, False)
    return focused and int(user32.GetForegroundWindow()) == int(hwnd)


def _foreground_exe() -> str:
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return _process_exe(pid.value).lower()


def _tap_key(vk: int, ctrl: bool = False) -> None:
    user32 = ctypes.windll.user32
    if ctrl:
        user32.keybd_event(_VK_CONTROL, 0, 0, 0)
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
    if ctrl:
        user32.keybd_event(_VK_CONTROL, 0, _KEYEVENTF_KEYUP, 0)


def _paste_extensions_url(exe_name: str) -> bool:
    windows = _browser_windows(exe_name)
    if not windows:
        return False
    target = None
    for hwnd, title in windows:
        if title.lower().startswith("about:blank"):
            target = hwnd
            break
    if target is None:
        foreground = int(ctypes.windll.user32.GetForegroundWindow())
        for hwnd, _title in windows:
            if hwnd == foreground:
                target = hwnd
                break
    if target is None:
        target = windows[0][0]
    if not _focus_window(target):
        return False
    if not _foreground_exe().endswith(exe_name):
        return False
    _tap_key(_VK_L, ctrl=True)
    time.sleep(0.2)
    _tap_key(_VK_V, ctrl=True)
    time.sleep(0.2)
    _tap_key(_VK_RETURN)
    return True


def _extensions_page_visible(exe_name: str) -> bool:
    for _hwnd, title in _browser_windows(exe_name):
        lowered = title.lower()
        if "擴充功能" in title or "extensions" in lowered:
            return True
    return False


def _is_auth_problem(text: str) -> bool:
    lowered = text or ""
    keys = (
        "管理登入憑證",
        "登入憑證",
        "需要登入",
        "會員限定",
        "同步 YouTube",
        "同步 X",
        "同步 TwitCasting",
        "重新同步",
    )
    return any(key in lowered for key in keys)


class AuthDialog:
    """下載分頁附屬的登入憑證管理視窗。只提供瀏覽器擴充同步。"""

    def __init__(self, parent: tk.Tk, on_changed):
        self.parent = parent
        self.on_changed = on_changed
        self.win = tk.Toplevel(parent)
        self.win.title("管理登入憑證")
        self.win.minsize(720, 680)
        self.win.configure(bg=BG)
        self.win.transient(parent)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self.server = CookieSyncServer(on_synced=self._handle_synced_from_thread)
        self._row_widgets: dict[str, dict[str, object]] = {}
        self.sync_status = tk.StringVar(value="正在準備接收瀏覽器同步…")
        self.feedback = tk.StringVar(value="")

        self._build_ui()
        self.refresh_records()
        self._start_sync_server()
        center_window(self.win, 880, 920)

    def _build_ui(self) -> None:
        bottom = tk.Frame(self.win, bg="#F8FAFC", highlightbackground=BORDER, highlightthickness=1)
        bottom.pack(fill="x", side="bottom")
        self.feedback_bar = bottom
        inner = tk.Frame(bottom, bg="#F8FAFC")
        inner.pack(fill="x", padx=18, pady=10)
        self.feedback_lbl = tk.Label(
            inner, textvariable=self.feedback, font=(FONT, 9), fg=TEXT, bg="#F8FAFC",
            anchor="w", justify="left", wraplength=680,
        )
        self.feedback_lbl.pack(side="left", fill="x", expand=True)
        Btn(inner, "關閉", command=self.close, compact=True).pack(side="right", padx=(12, 0))

        scroll = ScrollArea(self.win)
        scroll.pack(fill="both", expand=True)
        shell = tk.Frame(scroll.body, bg=BG)
        shell.pack(fill="x", padx=18, pady=(16, 12))
        self._auth_scroll = scroll

        tk.Label(shell, text="管理登入憑證", font=(FONT, 16, "bold"), bg=BG, fg=TEXT, anchor="w").pack(
            anchor="w", pady=(0, 6)
        )
        tk.Label(
            shell,
            text="請讓這個視窗保持開著。同步時不要關，關掉後瀏覽器就傳不進來。",
            font=(FONT, 10), bg=BG, fg=TEXT, anchor="w", justify="left", wraplength=820,
        ).pack(anchor="w", pady=(0, 12))

        saved = section(shell, "已儲存的資料", "同步成功後，這裡會顯示每個網站目前有沒有存到登入。")
        header = tk.Frame(saved, bg=SURFACE)
        header.pack(fill="x", pady=(10, 2))
        for text, width in (("網站", 14), ("狀態", 16), ("上次更新", 20)):
            tk.Label(header, text=text, font=(FONT, 8), bg=SURFACE, fg=MUTED, width=width, anchor="w").pack(side="left")
        tk.Label(header, text="來源", font=(FONT, 8), bg=SURFACE, fg=MUTED, anchor="w").pack(side="left")
        self.rows_frame = tk.Frame(saved, bg=SURFACE)
        self.rows_frame.pack(fill="x")

        ext = section(shell, "用瀏覽器同步", "只要照下面步驟做。第一次要先安裝擴充功能，之後每次只要登入網站再按同步。")
        self.sync_status_lbl = tk.Label(
            ext, textvariable=self.sync_status, font=(FONT, 10, "bold"), fg="#166534", bg=SURFACE,
            anchor="w", justify="left", wraplength=800,
        )
        self.sync_status_lbl.pack(fill="x", pady=(10, 4))
        ext_btns = tk.Frame(ext, bg=SURFACE)
        ext_btns.pack(fill="x", pady=(10, 0))
        Btn(ext_btns, "開啟擴充資料夾", command=self._open_extension_folder, variant="primary").pack(side="left")
        Btn(ext_btns, "開啟 Chrome 擴充功能頁", command=lambda: self._open_extensions_page("chrome")).pack(
            side="left", padx=(8, 0)
        )
        Btn(ext_btns, "開啟 Edge 擴充功能頁", command=lambda: self._open_extensions_page("edge")).pack(
            side="left", padx=(8, 0)
        )
        self.retry_sync_btn = Btn(ext_btns, "重試啟動接收", command=self._start_sync_server)

        self._add_steps(
            ext,
            "第一次安裝擴充功能（只做一次）",
            (
                "1. 讓這個「管理登入憑證」視窗保持開著，先不要關。",
                "2. 按上面的「開啟擴充資料夾」。畫面會跳出一個資料夾，裡面看得到 popup.html 這類檔案。這個資料夾先不要關。",
                "3. 打開你平常登入 YouTube、TwitCasting 或 X 的那個瀏覽器。Chrome 和 Edge 都可以，但後面同步時要用同一個。",
                "4. 如果用 Chrome：按「開啟 Chrome 擴充功能頁」。程式會複製 chrome://extensions 並打開擴充功能頁。如果沒打開，請在網址列貼上後按 Enter。",
                "5. 如果用 Edge：按「開啟 Edge 擴充功能頁」。程式會複製 edge://extensions 並打開擴充功能頁。如果沒打開，請在網址列貼上後按 Enter。",
                "6. Chrome 請看畫面右上角，把「開發人員模式」打開。Edge 請看畫面左邊，把「開發人員模式」打開。",
                "7. 打開後會多出「載入未封裝項目」（Edge 寫「載入解壓縮的擴充功能」），按它。",
                "8. 選第 2 步打開的那個資料夾。資料夾名稱是 browser_extension。選好後按「選取資料夾」。",
                "9. 清單裡會出現「影片下載工具 — 登入同步」。如果瀏覽器右上角沒看到它的圖示，按拼圖形狀的擴充功能按鈕，再按這個工具旁邊的圖釘，把它釘選出來。",
            ),
        )
        self._add_steps(
            ext,
            "之後每次要同步時",
            (
                "1. 先打開這個「管理登入憑證」視窗，並讓它保持開著。上面如果寫「可以同步」，就可以繼續。",
                "2. 用剛剛安裝擴充功能的那個瀏覽器，打開並登入要下載的網站。YouTube 會員影片請用有加入該頻道會員的帳號。",
                "3. 按瀏覽器右上角的「影片下載工具 — 登入同步」圖示。",
                "4. 確認小視窗上寫「已連線到本機下載工具」。如果寫尚未連線，請回到這個視窗，確認它還開著，再按一次擴充圖示。",
                "5. 依網站按下「同步 YouTube」、「同步 TwitCasting」或「同步 X」。如果目前打開的分頁就是那個網站，也可以按「同步目前分頁」。",
                "6. 等到小視窗寫同步成功。再看上面「已儲存的資料」，該網站要變成「已儲存」，並出現剛剛的時間。",
                "7. YouTube 同步完成後，請立刻回到下載畫面按「開始下載」。不要隔太久，瀏覽器可能會自動更換登入資料。",
            ),
        )

        scroll.bind_wheel()

    def _add_steps(self, parent, title: str, lines: tuple[str, ...]) -> None:
        tk.Label(parent, text=title, font=(FONT, 10, "bold"), bg=SURFACE, fg=TEXT, anchor="w").pack(
            anchor="w", pady=(14, 4)
        )
        for line in lines:
            tk.Label(
                parent, text=line, font=(FONT, 9), bg=SURFACE, fg=TEXT,
                anchor="w", justify="left", wraplength=800,
            ).pack(anchor="w", pady=(0, 4))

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
            self.sync_status.set("可以同步。請讓這個視窗保持開著，再到瀏覽器按擴充圖示。")
            self.sync_status_lbl.config(fg="#166534")
            self.retry_sync_btn.pack_forget()
        except OSError as exc:
            self.sync_status.set(f"目前無法接收同步（埠口 {SYNC_PORT} 可能被佔用）：{exc}。請按「重試啟動接收」。")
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

    def _open_extensions_page(self, kind: str) -> None:
        url = "chrome://extensions" if kind == "chrome" else "edge://extensions"
        label = "Chrome" if kind == "chrome" else "Edge"
        exe = _browser_exe(kind)
        self.win.clipboard_clear()
        self.win.clipboard_append(url)
        self.win.update()
        if not exe:
            self._set_feedback(f"已複製 {url}。找不到 {label}，請自行打開後在網址列貼上並按 Enter。", ok=False)
            return
        try:
            subprocess.Popen([exe, "--new-window", "about:blank"], close_fds=True)
        except Exception:
            self._set_feedback(f"已複製 {url}。無法打開 {label}，請自行打開後在網址列貼上並按 Enter。", ok=False)
            return
        self._set_feedback(f"已複製 {url}，正在打開 {label} 擴充功能頁…", ok=True)
        self.win.after(700, lambda: self._finish_open_extensions(kind, url, label, 0))

    def _finish_open_extensions(self, kind: str, url: str, label: str, attempt: int) -> None:
        if not self.win.winfo_exists():
            return
        exe_name = "chrome.exe" if kind == "chrome" else "msedge.exe"
        if not _browser_windows(exe_name):
            if attempt < 10:
                self.win.after(400, lambda: self._finish_open_extensions(kind, url, label, attempt + 1))
                return
            self._set_feedback(f"已複製 {url}。請切到 {label}，在網址列貼上後按 Enter。", ok=True)
            return
        pasted = _paste_extensions_url(exe_name)
        self.win.after(800, lambda: self._confirm_extensions_page(exe_name, url, label, pasted))

    def _confirm_extensions_page(self, exe_name: str, url: str, label: str, pasted: bool) -> None:
        if not self.win.winfo_exists():
            return
        if pasted and _extensions_page_visible(exe_name):
            self._set_feedback(f"已開啟 {label} 擴充功能頁。{url} 也已複製。", ok=True)
            return
        self._set_feedback(f"已複製 {url}。如果沒看到擴充功能頁，請在 {label} 網址列貼上後按 Enter。", ok=True)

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


class SubtitlePreviewDialog:
    """封入步驟的字幕樣式預覽與設定視窗。"""

    def __init__(self, parent: tk.Tk, media: Path, subtitle: Path, style: SubtitleStyle, on_saved):
        self.parent = parent
        self.media = Path(media)
        self.subtitle = Path(subtitle)
        self.on_saved = on_saved
        self.style = style.clamp()
        self.cues = load_preview_cues(self.subtitle, self.style)
        self.cue_index = default_preview_cue_index(self.cues)
        self._overlap_here = False
        self._photo = None
        self._src_photo = None
        self._job = 0
        self._after_id = None
        self._closed = False
        self._syncing = False
        self._frame_key = None
        self._render_lock = threading.Lock()
        self._work = Path(tempfile.mkdtemp(prefix="yt_sub_preview_"))
        self._preview_path = self._work / "preview.png"
        self._zoom = 1.0
        self._pan_x = 0
        self._pan_y = 0
        self._pan_drag = None

        self.win = tk.Toplevel(parent)
        self.win.title("字幕樣式預覽")
        self.win.minsize(980, 680)
        self.win.configure(bg=BG)
        self.win.resizable(True, True)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self.status = tk.StringVar(value="正在準備預覽…")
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
        self.show_safe_mask = tk.BooleanVar(value=False)
        self.wrap_hint = tk.StringVar(value="")
        self.cue_label = tk.StringVar(value="")
        self.zoom_label = tk.StringVar(value="100%")
        self._editing_entry = None
        self._entry_commits: dict[tk.Entry, object] = {}
        self._tip_index = None
        self._timeline_dragging = False

        self._build_ui()
        self.win.bind("<Button-1>", self._commit_entry_if_click_outside, add="+")
        self._refresh_presets()
        self._sync_wrap_hint()
        self._update_cue_label()
        self._paint_timeline()
        center_window(self.win, 1180, 780)
        self._enable_window_maximize()
        self._schedule_preview(immediate=True)

    def _build_ui(self) -> None:
        bottom = tk.Frame(self.win, bg="#F8FAFC", highlightbackground=BORDER, highlightthickness=1)
        bottom.pack(fill="x", side="bottom")
        inner = tk.Frame(bottom, bg="#F8FAFC")
        inner.pack(fill="x", padx=18, pady=10)
        tk.Label(
            inner, textvariable=self.status, font=(FONT, 9), fg=TEXT, bg="#F8FAFC",
            anchor="w", justify="left", wraplength=620,
        ).pack(side="left", fill="x", expand=True)
        Btn(inner, "關閉", command=self.close, compact=True).pack(side="right", padx=(8, 0))
        Btn(inner, "儲存並套用", command=self._save_default, variant="primary", compact=True).pack(side="right")

        body = tk.Frame(self.win, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=(14, 8))
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(0, weight=1)

        left = tk.Frame(body, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        tk.Label(left, text="加上字幕後的樣子", font=(FONT, 14, "bold"), bg=BG, fg=TEXT, anchor="w").pack(anchor="w")
        tk.Label(
            left,
            text="預覽會用目前參數把字幕燒到畫面上。尺寸以 1920×1080 為準，其他解析度會等比縮放。",
            font=(FONT, 9), bg=BG, fg=MUTED, anchor="w", justify="left", wraplength=640,
        ).pack(anchor="w", pady=(4, 8))
        preview_box = tk.Frame(left, bg="#111827", highlightbackground=BORDER, highlightthickness=1)
        preview_box.pack(fill="both", expand=True)
        self.timeline = tk.Canvas(
            preview_box, height=34, bg="#111827", highlightthickness=0, bd=0, cursor="hand2",
        )
        self.timeline.pack(fill="x", side="top", padx=10, pady=(8, 0))
        self.timeline.bind("<Configure>", lambda _e: self._paint_timeline())
        self.timeline.bind("<Button-1>", self._on_timeline_press)
        self.timeline.bind("<B1-Motion>", self._on_timeline_drag)
        self.timeline.bind("<ButtonRelease-1>", self._on_timeline_release)
        self.timeline.bind("<Motion>", self._on_timeline_hover)
        self.timeline.bind("<Leave>", self._hide_timeline_tip)
        self._tip_win = None
        self._tip_label = None
        self.canvas = tk.Canvas(preview_box, bg="#111827", highlightthickness=0, bd=0, cursor="fleur")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._draw_preview())
        self.canvas.bind("<MouseWheel>", self._on_preview_wheel)
        self.canvas.bind("<ButtonPress-1>", self._on_preview_pan_start)
        self.canvas.bind("<B1-Motion>", self._on_preview_pan_move)
        self.canvas.bind("<ButtonRelease-1>", self._on_preview_pan_end)

        nav = tk.Frame(left, bg=BG)
        nav.pack(fill="x", pady=(8, 0))
        Btn(nav, "上一句", command=lambda: self._shift_cue(-1), compact=True).pack(side="left")
        Btn(nav, "下一句", command=lambda: self._shift_cue(1), compact=True).pack(side="left", padx=(8, 0))
        tk.Label(nav, textvariable=self.cue_label, font=(FONT, 9), bg=BG, fg=MUTED, anchor="w").pack(
            side="left", padx=(12, 0)
        )
        Btn(nav, "最長句", command=self._jump_longest_cue, compact=True).pack(side="right")
        Btn(nav, "符合", command=self._reset_preview_zoom, compact=True).pack(side="right", padx=(0, 8))
        tk.Label(nav, textvariable=self.zoom_label, font=(FONT, 9), bg=BG, fg=MUTED, width=5, anchor="e").pack(
            side="right", padx=(0, 6)
        )
        Btn(nav, "放大", command=lambda: self._nudge_preview_zoom(1), compact=True).pack(side="right", padx=(0, 6))
        Btn(nav, "縮小", command=lambda: self._nudge_preview_zoom(-1), compact=True).pack(side="right", padx=(0, 6))

        right_wrap = tk.Frame(body, bg=BG)
        right_wrap.grid(row=0, column=1, sticky="nsew")
        scroll = ScrollArea(right_wrap)
        scroll.pack(fill="both", expand=True)
        form = tk.Frame(scroll.body, bg=BG)
        form.pack(fill="x", padx=(0, 8), pady=(0, 8))
        self._build_form(form)
        scroll.bind_wheel()

        for variable in (
            self.font_label, self.font_size, self.bold, self.italic, self.primary_color, self.outline_color,
            self.outline, self.shadow, self.alignment, self.offset_x, self.offset_y, self.pad_left,
            self.pad_right, self.pad_v, self.wrap_width,
        ):
            variable.trace_add("write", self._on_style_changed)

    def _build_form(self, form: tk.Frame) -> None:
        presets = section(form, "設定組合", "可把常用參數存成命名組合，之後一鍵套用。")
        row = tk.Frame(presets, bg=SURFACE)
        row.pack(fill="x", pady=(8, 0))
        self.preset_combo = ttk.Combobox(row, textvariable=self.preset_name, state="readonly", font=(FONT, 10))
        self.preset_combo.pack(side="left", fill="x", expand=True)
        Btn(row, "套用", command=self._apply_preset, compact=True).pack(side="left", padx=(8, 0))
        preset_btns = tk.Frame(presets, bg=SURFACE)
        preset_btns.pack(fill="x", pady=(8, 0))
        Btn(preset_btns, "儲存成組合", command=self._save_preset, compact=True).pack(side="left")
        Btn(preset_btns, "刪除組合", command=self._delete_preset, compact=True).pack(side="left", padx=(8, 0))
        Btn(preset_btns, "還原成目前預設", command=self._restore_saved, compact=True).pack(side="left", padx=(8, 0))

        font = section(form, "字體與樣式")
        tk.Label(font, text="字體", font=(FONT, 9), bg=SURFACE, fg=MUTED, anchor="w").pack(anchor="w", pady=(8, 0))
        ttk.Combobox(
            font, textvariable=self.font_label, state="readonly", font=(FONT, 10),
            values=[label for _name, label in SUBTITLE_FONTS],
        ).pack(fill="x", pady=(4, 0))
        self._scale_row(font, "字體大小", self.font_size, 16, 96)
        flags = tk.Frame(font, bg=SURFACE)
        flags.pack(fill="x", pady=(8, 0))
        Check(flags, text="粗體", variable=self.bold).pack(side="left", padx=(0, 16))
        Check(flags, text="斜體", variable=self.italic).pack(side="left")
        self._color_row(font, "文字顏色", self.primary_color)
        self._color_row(font, "外框顏色", self.outline_color)
        self._scale_row(font, "外框粗細", self.outline, 0, 8, resolution=0.5)
        self._scale_row(font, "陰影", self.shadow, 0, 8, resolution=0.5)

        place = section(
            form, "位置",
            "先選字幕靠哪一邊，再用偏移微調。水平正值往右、負值往左；垂直正值往下、負值往上。",
        )
        grid = tk.Frame(place, bg=SURFACE)
        grid.pack(anchor="w", pady=(8, 0))
        self._align_btns: dict[int, tk.Label] = {}
        for r, codes in enumerate(_ALIGN_GRID):
            for c, code in enumerate(codes):
                btn = tk.Label(
                    grid, text=_ALIGN_LABELS[code], font=(FONT, 9), width=6, pady=6, cursor="hand2",
                )
                btn.grid(row=r, column=c, padx=3, pady=3)
                btn.bind("<Button-1>", lambda _e, value=code: self.alignment.set(value))
                self._align_btns[code] = btn
        self.alignment.trace_add("write", lambda *_: self._paint_alignment())
        self._paint_alignment()
        self._scale_row(place, "水平偏移", self.offset_x, -400, 400)
        self._scale_row(place, "垂直偏移", self.offset_y, -300, 300)

        pad = section(
            form, "留白與換行",
            "留白決定字幕可以出現的範圍，對齊會貼齊這個範圍的邊緣或在範圍內置中。"
            "每行最大寬度用來控制一行不要太長；若安全區放不下，會自動改短。中日文字算 2、英數算 1。",
        )
        self._scale_row(pad, "左邊留白", self.pad_left, 0, 400)
        self._scale_row(pad, "右邊留白", self.pad_right, 0, 400)
        self._scale_row(pad, "上下留白", self.pad_v, 0, 240)
        Check(
            pad, text="顯示留白範圍", variable=self.show_safe_mask, command=self._draw_preview,
        ).pack(anchor="w", pady=(10, 0))
        self._scale_row(pad, "每行最大寬度", self.wrap_width, 12, 120)
        tk.Label(pad, textvariable=self.wrap_hint, font=(FONT, 9), bg=SURFACE, fg=MUTED, anchor="w", justify="left").pack(
            anchor="w", pady=(6, 0)
        )

    def _scale_row(self, parent, title: str, variable, low, high, resolution=1) -> None:
        row = tk.Frame(parent, bg=SURFACE)
        row.pack(fill="x", pady=(8, 0))
        tk.Label(row, text=title, font=(FONT, 9), bg=SURFACE, fg=MUTED, width=12, anchor="w").pack(side="left")
        scale = tk.Scale(
            row, from_=low, to=high, orient="horizontal", variable=variable, resolution=resolution,
            showvalue=False, bg=SURFACE, highlightthickness=0, troughcolor="#E5E7EB", bd=0,
        )
        scale.pack(side="left", fill="x", expand=True, padx=(4, 8))
        shown = tk.StringVar()
        box = tk.Frame(row, bg=SURFACE, highlightbackground=FIELD_BORDER, highlightthickness=1)
        box.pack(side="right")
        entry = tk.Entry(
            box, textvariable=shown, font=("Consolas", 10), width=6, justify="right",
            relief="flat", bd=0, bg=SURFACE, fg=TEXT, insertbackground=TEXT, highlightthickness=0,
        )
        entry.pack(padx=6, pady=3)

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
            box.configure(highlightbackground=FIELD_BORDER)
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
        row = tk.Frame(parent, bg=SURFACE)
        row.pack(fill="x", pady=(8, 0))
        tk.Label(row, text=title, font=(FONT, 9), bg=SURFACE, fg=MUTED, width=12, anchor="w").pack(side="left")
        swatch = tk.Label(row, width=3, bg=variable.get(), highlightbackground=FIELD_BORDER, highlightthickness=1)
        swatch.pack(side="left", padx=(0, 8))
        Field(row, variable, font=("Consolas", 10)).pack(side="left", fill="x", expand=True)
        chips = tk.Frame(parent, bg=SURFACE)
        chips.pack(fill="x", pady=(4, 0))
        tk.Label(chips, text="", font=(FONT, 9), bg=SURFACE, width=12).pack(side="left")
        for color, label in _COLOR_CHIPS:
            chip = tk.Label(chips, text=label, font=(FONT, 8), bg=color, fg="#111827" if color != "#000000" else "#FFFFFF",
                            padx=8, pady=2, cursor="hand2", highlightbackground=FIELD_BORDER, highlightthickness=1)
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

    def _paint_alignment(self) -> None:
        current = int(self.alignment.get() or 2)
        for code, btn in self._align_btns.items():
            on = code == current
            btn.configure(bg=PRIMARY if on else "#F3F4F6", fg="#FFFFFF" if on else TEXT)

    def _commit_entry_if_click_outside(self, event) -> None:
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

    def _current_style(self) -> SubtitleStyle:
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
        self._schedule_preview()

    def _sync_wrap_hint(self) -> None:
        style = self._current_style()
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
        self._schedule_preview()

    def _cue_time_text(self, seconds: float) -> str:
        total = max(0, int(seconds))
        minutes, secs = divmod(total, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"

    def _update_cue_label(self) -> None:
        if not self.cues:
            self.cue_label.set("")
            return
        cue = self.cues[self.cue_index]
        extra = "    時間重疊，已錯開顯示" if getattr(self, "_overlap_here", False) else ""
        self.cue_label.set(
            f"第 {self.cue_index + 1} / {len(self.cues)} 句    {self._cue_time_text(cue.start)}"
            f"    {cue_char_count(cue.text)} 字{extra}"
        )

    def _goto_cue(self, index: int, *, immediate: bool = True) -> None:
        if not self.cues:
            return
        index = max(0, min(len(self.cues) - 1, int(index)))
        changed = index != self.cue_index
        self.cue_index = index
        self._update_cue_label()
        self._paint_timeline()
        if not changed:
            if immediate:
                self._schedule_preview(immediate=True)
            return
        self._frame_key = None
        self._schedule_preview(immediate=immediate)

    def _shift_cue(self, delta: int) -> None:
        self._goto_cue(self.cue_index + delta)

    def _jump_longest_cue(self) -> None:
        self._goto_cue(default_preview_cue_index(self.cues))

    def _timeline_bounds(self) -> tuple[float, float, float]:
        width = max(self.timeline.winfo_width(), 1)
        pad = 10
        usable = max(width - pad * 2, 1)
        return pad, usable, width

    def _timeline_span(self) -> tuple[float, float]:
        if not self.cues:
            return 0.0, 1.0
        start = min(cue.start for cue in self.cues)
        end = max(cue.end for cue in self.cues)
        if end <= start:
            end = start + 1.0
        return start, end

    def _cue_time_x(self, index: int) -> float:
        pad, usable, _width = self._timeline_bounds()
        start, end = self._timeline_span()
        cue = self.cues[index]
        ratio = (cue.start - start) / (end - start)
        return pad + max(0.0, min(1.0, ratio)) * usable

    def _cue_at_timeline_x(self, x: float) -> int:
        if not self.cues:
            return 0
        pad, usable, _width = self._timeline_bounds()
        start, end = self._timeline_span()
        ratio = (float(x) - pad) / usable
        stamp = start + max(0.0, min(1.0, ratio)) * (end - start)
        best = 0
        best_dist = abs(self.cues[0].start - stamp)
        for index, cue in enumerate(self.cues):
            dist = abs(cue.start - stamp)
            if cue.start <= stamp <= cue.end:
                dist = 0.0
            if dist < best_dist:
                best = index
                best_dist = dist
        return best

    def _paint_timeline(self) -> None:
        if self._closed or not hasattr(self, "timeline"):
            return
        canvas = self.timeline
        canvas.delete("all")
        pad, usable, width = self._timeline_bounds()
        height = max(canvas.winfo_height(), 34)
        mid = height // 2
        canvas.create_line(pad, mid, pad + usable, mid, fill="#4B5563", width=4, capstyle="round")
        if not self.cues:
            return
        current_x = self._cue_time_x(self.cue_index)
        canvas.create_line(pad, mid, current_x, mid, fill=PRIMARY, width=4, capstyle="round")
        if len(self.cues) <= 240:
            for index in range(len(self.cues)):
                x = self._cue_time_x(index)
                canvas.create_line(x, mid - 5, x, mid + 5, fill="#9CA3AF")
        canvas.create_oval(current_x - 6, mid - 6, current_x + 6, mid + 6, fill="#FFFFFF", outline=PRIMARY, width=2)
        canvas.create_text(
            pad, height - 2, text=self._cue_time_text(self._timeline_span()[0]),
            fill="#9CA3AF", font=(FONT, 7), anchor="sw",
        )
        canvas.create_text(
            pad + usable, height - 2, text=self._cue_time_text(self._timeline_span()[1]),
            fill="#9CA3AF", font=(FONT, 7), anchor="se",
        )

    def _ensure_tip_win(self) -> None:
        if self._tip_win is not None:
            try:
                if self._tip_win.winfo_exists():
                    return
            except tk.TclError:
                pass
        tip = tk.Toplevel(self.win)
        tip.withdraw()
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        label = tk.Label(
            tip, text="", font=(FONT, 8), bg="#111827", fg="#F9FAFB",
            padx=8, pady=3, highlightbackground="#4B5563", highlightthickness=1,
        )
        label.pack()
        self._tip_win = tip
        self._tip_label = label

    def _show_timeline_tip(self, event, index: int) -> None:
        if not self.cues:
            return
        cue = self.cues[index]
        text = f"第 {index + 1} 句  {self._cue_time_text(cue.start)} – {self._cue_time_text(cue.end)}"
        self._ensure_tip_win()
        self._tip_label.configure(text=text)
        x = self.timeline.winfo_rootx() + int(event.x) + 12
        y = self.timeline.winfo_rooty() + int(event.y) + 18
        self._tip_win.geometry(f"+{x}+{y}")
        self._tip_win.deiconify()
        self._tip_win.lift()
        self._tip_index = index

    def _hide_timeline_tip(self, _event=None) -> None:
        if self._timeline_dragging:
            return
        if self._tip_win is not None:
            try:
                self._tip_win.withdraw()
            except tk.TclError:
                pass
        self._tip_index = None

    def _on_timeline_hover(self, event) -> None:
        if not self.cues:
            return
        self._show_timeline_tip(event, self._cue_at_timeline_x(event.x))

    def _on_timeline_press(self, event) -> None:
        if not self.cues:
            return
        self._timeline_dragging = True
        index = self._cue_at_timeline_x(event.x)
        self._show_timeline_tip(event, index)
        self._goto_cue(index, immediate=False)

    def _on_timeline_drag(self, event) -> None:
        if not self.cues:
            return
        index = self._cue_at_timeline_x(event.x)
        self._show_timeline_tip(event, index)
        self._goto_cue(index, immediate=False)

    def _on_timeline_release(self, event) -> None:
        self._timeline_dragging = False
        if self.cues:
            index = self._cue_at_timeline_x(event.x)
            self._goto_cue(index, immediate=True)
            self._show_timeline_tip(event, index)

    def _schedule_preview(self, immediate: bool = False) -> None:
        if self._closed:
            return
        if self._after_id is not None:
            try:
                self.win.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        delay = 40 if immediate else 280
        self._after_id = self.win.after(delay, self._start_preview)

    def _start_preview(self) -> None:
        self._after_id = None
        if self._closed:
            return
        self._job += 1
        job = self._job
        style = self._current_style()
        cue_index = self.cue_index
        frame_key = (str(self.media), cue_index)
        frame_path = self._work / f"frame_{cue_index}.png"
        self.status.set("正在更新預覽…")

        dest = self._work / f"preview_{job}.png"

        def worker():
            try:
                with self._render_lock:
                    info = render_subtitle_preview(
                        self.media, self.subtitle, style, cue_index, dest, frame_path=frame_path,
                    )
                error = None
            except Exception as exc:
                info = None
                error = str(exc)

            def apply():
                if self._closed or job != self._job:
                    return
                if error:
                    self.status.set(f"預覽失敗：{error}")
                    return
                self._frame_key = frame_key
                self._preview_path = dest
                self.cues = load_preview_cues(self.subtitle, style)
                self.cue_index = info["index"]
                self._overlap_here = bool(info.get("overlap_here"))
                self._update_cue_label()
                self._paint_timeline()
                self._draw_preview()
                if self._overlap_here:
                    self.status.set("這句和另一句時間重疊，預覽會把同時出現的句子錯開顯示。")
                else:
                    self.status.set("調整參數後會自動更新預覽。儲存並套用後，下次開啟仍會沿用。")

            try:
                self.win.after(0, apply)
            except tk.TclError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _enable_window_maximize(self) -> None:
        self.win.resizable(True, True)
        self.win.update_idletasks()
        try:
            hwnd = ctypes.windll.user32.GetParent(self.win.winfo_id()) or self.win.winfo_id()
            gwl_style = -16
            style = ctypes.windll.user32.GetWindowLongW(hwnd, gwl_style)
            style |= 0x00010000 | 0x00020000 | 0x00040000  # maximize, minimize, thick frame
            ctypes.windll.user32.SetWindowLongW(hwnd, gwl_style, style)
            ctypes.windll.user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0,
                0x0001 | 0x0002 | 0x0004 | 0x0020,  # nosize, nomove, nozorder, framechanged
            )
        except Exception:
            pass

    def _preview_fit_scale(self, image: tk.PhotoImage) -> float:
        canvas_w = max(self.canvas.winfo_width(), 1)
        canvas_h = max(self.canvas.winfo_height(), 1)
        return min(canvas_w / max(image.width(), 1), canvas_h / max(image.height(), 1))

    def _scale_photo(self, image: tk.PhotoImage, scale: float) -> tk.PhotoImage:
        if abs(scale - 1.0) < 0.02:
            return image
        best_z, best_s, best_err = 1, 1, abs(scale - 1.0)
        for denom in range(1, 9):
            numer = max(1, int(round(scale * denom)))
            err = abs(scale - numer / denom)
            if err < best_err - 1e-6 or (abs(err - best_err) < 1e-6 and numer + denom < best_z + best_s):
                best_z, best_s, best_err = numer, denom, err
        scaled = image
        if best_z != 1:
            scaled = scaled.zoom(best_z, best_z)
        if best_s != 1:
            scaled = scaled.subsample(best_s, best_s)
        return scaled

    def _clamp_preview_pan(self, image_w: int, image_h: int) -> None:
        canvas_w = max(self.canvas.winfo_width(), 1)
        canvas_h = max(self.canvas.winfo_height(), 1)
        max_x = max(0, (image_w - canvas_w) // 2)
        max_y = max(0, (image_h - canvas_h) // 2)
        self._pan_x = max(-max_x, min(max_x, self._pan_x))
        self._pan_y = max(-max_y, min(max_y, self._pan_y))

    def _nudge_preview_zoom(self, direction: int) -> None:
        step = 0.25
        self._zoom = max(0.5, min(4.0, round((self._zoom + direction * step) * 100) / 100))
        if self._zoom <= 1.0:
            self._pan_x = 0
            self._pan_y = 0
        self._draw_preview()

    def _reset_preview_zoom(self) -> None:
        self._zoom = 1.0
        self._pan_x = 0
        self._pan_y = 0
        self._draw_preview()

    def _on_preview_wheel(self, event) -> str:
        self._nudge_preview_zoom(1 if event.delta > 0 else -1)
        return "break"

    def _on_preview_pan_start(self, event) -> None:
        self._pan_drag = (event.x, event.y, self._pan_x, self._pan_y)

    def _on_preview_pan_move(self, event) -> None:
        if self._pan_drag is None or self._zoom <= 1.0:
            return
        start_x, start_y, pan_x, pan_y = self._pan_drag
        self._pan_x = pan_x + (event.x - start_x)
        self._pan_y = pan_y + (event.y - start_y)
        self._draw_preview()

    def _on_preview_pan_end(self, _event=None) -> None:
        self._pan_drag = None

    def _draw_preview(self) -> None:
        if self._closed or not self._preview_path.is_file():
            return
        try:
            source = tk.PhotoImage(file=str(self._preview_path))
        except tk.TclError:
            return
        self._src_photo = source
        canvas_w = max(self.canvas.winfo_width(), 1)
        canvas_h = max(self.canvas.winfo_height(), 1)
        scale = self._preview_fit_scale(source) * self._zoom
        if source.width() * scale > 3840:
            scale = 3840 / source.width()
        image = self._scale_photo(source, scale)
        self._photo = image
        self._clamp_preview_pan(image.width(), image.height())
        self.zoom_label.set(f"{int(round(self._zoom * 100))}%")
        self.canvas.delete("all")
        self.canvas.create_image(
            canvas_w // 2 + self._pan_x,
            canvas_h // 2 + self._pan_y,
            image=image,
        )
        self._draw_safe_mask(image)

    def _draw_safe_mask(self, image: tk.PhotoImage) -> None:
        if not self.show_safe_mask.get():
            return
        canvas_w = max(self.canvas.winfo_width(), 1)
        canvas_h = max(self.canvas.winfo_height(), 1)
        image_w = max(image.width(), 1)
        image_h = max(image.height(), 1)
        origin_x = canvas_w // 2 + self._pan_x - image_w // 2
        origin_y = canvas_h // 2 + self._pan_y - image_h // 2
        left, right, top, bottom = subtitle_safe_box_pixels(self._current_style(), image_w, image_h)
        x1 = origin_x + left
        x2 = origin_x + right
        y1 = origin_y + top
        y2 = origin_y + bottom
        image_right = origin_x + image_w
        image_bottom = origin_y + image_h
        shade = {"fill": "#020617", "stipple": "gray50", "outline": "", "width": 0}
        self.canvas.create_rectangle(origin_x, origin_y, image_right, y1, **shade)
        self.canvas.create_rectangle(origin_x, y2, image_right, image_bottom, **shade)
        self.canvas.create_rectangle(origin_x, y1, x1, y2, **shade)
        self.canvas.create_rectangle(x2, y1, image_right, y2, **shade)
        self.canvas.create_rectangle(x1, y1, x2, y2, outline="#FDE68A", width=2)

    def _refresh_presets(self) -> None:
        names = [item["name"] for item in list_subtitle_presets()]
        self.preset_combo.configure(values=names)
        if self.preset_name.get() not in names:
            self.preset_name.set(names[0] if names else "")

    def _apply_preset(self) -> None:
        name = self.preset_name.get().strip()
        for item in list_subtitle_presets():
            if item["name"] == name:
                self._apply_style_to_form(SubtitleStyle.from_dict(item["style"]))
                self.status.set(f"已套用組合「{name}」。若要下次開啟也用這組，請再按「儲存並套用」。")
                return
        messagebox.showinfo("提示", "請先選擇一組已儲存的設定。", parent=self.win)

    def _save_preset(self) -> None:
        name = simpledialog.askstring("儲存成組合", "請輸入這組字幕設定的名稱：", parent=self.win)
        if name is None:
            return
        try:
            save_subtitle_preset(name, self._current_style())
        except RuntimeError as exc:
            messagebox.showwarning("提示", str(exc), parent=self.win)
            return
        self.preset_name.set(name.strip())
        self._refresh_presets()
        self.status.set(f"已儲存組合「{name.strip()}」。")

    def _delete_preset(self) -> None:
        name = self.preset_name.get().strip()
        if not name:
            messagebox.showinfo("提示", "目前沒有可刪除的組合。", parent=self.win)
            return
        if not messagebox.askyesno("刪除組合", f"要刪除「{name}」嗎？", parent=self.win):
            return
        delete_subtitle_preset(name)
        self._refresh_presets()
        self.status.set(f"已刪除組合「{name}」。")

    def _restore_saved(self) -> None:
        self._apply_style_to_form(load_subtitle_style())
        self.status.set("已還原成目前儲存的預設。")

    def _save_default(self) -> None:
        saved = save_subtitle_style(self._current_style())
        self.on_saved(saved)
        self.status.set("已儲存並套用。下次開啟程式會沿用這組字幕設定。")

    def focus(self) -> None:
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
        except tk.TclError:
            pass

    def close(self) -> None:
        self._closed = True
        if self._tip_win is not None:
            try:
                self._tip_win.destroy()
            except tk.TclError:
                pass
            self._tip_win = None
        if self._after_id is not None:
            try:
                self.win.after_cancel(self._after_id)
            except tk.TclError:
                pass
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        for path in self._work.glob("*"):
            path.unlink(missing_ok=True)
        try:
            self._work.rmdir()
        except OSError:
            pass


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title(f"影片工作台 v{APP_VERSION}")
        root.minsize(920, 700)
        apply_theme(root)
        DEFAULT_DOWNLOADS.mkdir(parents=True, exist_ok=True)
        self.mux_style = load_subtitle_style()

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
        self._subtitle_dialog: SubtitlePreviewDialog | None = None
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
        if self._subtitle_dialog is not None:
            self._subtitle_dialog.close()
            self._subtitle_dialog = None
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

    def _linked_line(self, parent, pieces, *, bg=SURFACE, fg=TEXT) -> None:
        row = tk.Frame(parent, bg=bg)
        row.pack(anchor="w", fill="x", pady=(6, 0))
        font = (FONT, 9)
        box = tk.Text(
            row, font=font, bg=bg, fg=fg, wrap="word", relief="flat", bd=0,
            highlightthickness=0, padx=0, pady=0, height=1, cursor="arrow",
            takefocus=0, spacing1=0, spacing3=0,
        )
        box.pack(fill="x")
        for text, url in pieces:
            if url:
                tag = f"url:{url}"
                box.insert("end", text, tag)
                box.tag_configure(tag, foreground=PRIMARY, underline=True)
                box.tag_bind(tag, "<Button-1>", lambda _event, target=url: webbrowser.open(target))
                box.tag_bind(tag, "<Enter>", lambda _event, widget=box: widget.configure(cursor="hand2"))
                box.tag_bind(tag, "<Leave>", lambda _event, widget=box: widget.configure(cursor="arrow"))
            else:
                box.insert("end", text)
        box.configure(state="disabled")

        def fit(_event=None):
            if not box.winfo_exists():
                return
            width = max(row.winfo_width(), 200)
            char_w = max(tkfont.Font(font=font).measure("字"), 1)
            box.configure(width=max(width // char_w, 20))
            box.configure(state="normal")
            lines = int(box.tk.call(box._w, "count", "-update", "-displaylines", "1.0", "end") or 1)
            box.configure(height=max(lines, 1), state="disabled")

        row.bind("<Configure>", fit)
        box.after_idle(fit)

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

    def _finish_error(self, message: str, open_auth: bool = False):
        def show():
            messagebox.showerror("錯誤", message)
            if open_auth:
                self._open_auth_dialog()

        self.root.after(0, show)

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
        shown = text if len(text) < 900 else text[:900] + "..."
        self._finish_error(shown, open_auth=_is_auth_problem(text))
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
        Btn(login_row, "管理登入憑證", command=self._open_auth_dialog, variant="primary").pack(side="right", padx=(12, 0))
        tk.Label(
            source,
            text="會員限定、需要登入，或同步失敗時，請按右邊的「管理登入憑證」。",
            font=(FONT, 9), bg=SURFACE, fg=MUTED, anchor="w", justify="left", wraplength=860,
        ).pack(anchor="w", pady=(6, 0))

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
        self.overwrite_srt = tk.BooleanVar(value=False)
        self.transcribe_clean = tk.BooleanVar(value=False)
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
        self.tr_mode_hint = tk.StringVar()
        tk.Label(
            form,
            textvariable=self.tr_mode_hint,
            font=(FONT, 10), bg=BG, fg="#4B5563", anchor="w", justify="left", wraplength=860,
        ).pack(anchor="w", pady=(0, 8))
        self.tr_ai_guide = tk.Frame(form, bg=BG)
        guide = section(
            self.tr_ai_guide,
            "接下來怎麼做",
            "左下角的按鈕只會複製提示，不會開始翻譯。請依這個順序：",
        )
        tk.Label(
            guide, text="1. 確認下面已選好原文字幕，並選好原文和譯文語言。",
            font=(FONT, 9), bg=SURFACE, fg=TEXT, anchor="w", justify="left", wraplength=820,
        ).pack(anchor="w", pady=(6, 0))
        self._linked_line(
            guide,
            (
                ("2. 按左下角「複製提示給其他 AI」。打開 ", None),
                ("Gemini", "https://gemini.google.com/"),
                ("、", None),
                ("ChatGPT", "https://chatgpt.com/"),
                (" 或 ", None),
                ("Claude", "https://claude.ai/"),
                ("，貼上提示，並把這份原文字幕一起附上。", None),
            ),
        )
        for line in (
            "3. 等 AI 交出雙語字幕後，把檔案存下來。若它拆成多個檔，再回到這裡合併。",
            "4. 存好或合併後的字幕，再到第四步封入影片。",
        ):
            tk.Label(
                guide, text=line, font=(FONT, 9), bg=SURFACE, fg=TEXT,
                anchor="w", justify="left", wraplength=820,
            ).pack(anchor="w", pady=(6, 0))
        source = section(form, "純原文字幕檔")
        self.tr_source_box = source.master.master
        self.tr_path = tk.StringVar()
        self._entry_row(source, self.tr_path, "選擇檔案", self._choose_subtitle, font=("Consolas", 11))
        self.tr_source_hint = tk.StringVar()
        tk.Label(
            source, textvariable=self.tr_source_hint, font=(FONT, 9), bg=SURFACE, fg=MUTED,
            anchor="w", justify="left", wraplength=820,
        ).pack(anchor="w", pady=(6, 0))

        self.tr_mode = tk.StringVar(value="ai")
        method_choice(
            form,
            self.tr_mode,
            [
                (
                    "ai",
                    "交給其他 AI",
                    "推薦",
                    "這個程式不會自己翻譯。複製提示後，把提示和原文字幕交給 Gemini、ChatGPT 或 Claude。",
                ),
                ("google", "Google 翻譯", "", "按左下角「開始翻譯」後，由這個程式直接產出譯文。效果較差。"),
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
        self.tr_word_prompt_hint = tk.Label(
            self.tr_ai_extra,
            text="這份來源是 Transcribe 逐詞稿。若要讓 AI 自己斷句，改按「複製逐詞版本提示」，並附上這份逐詞檔。",
            font=(FONT, 9), bg=BG, fg=MUTED, anchor="w", justify="left", wraplength=860,
        )
        self.tr_word_prompt_btn = Btn(
            self.tr_ai_extra, "複製逐詞版本提示", command=self._copy_word_prompt, compact=True,
        )
        merge = section(
            self.tr_ai_extra,
            "AI 若拆成多個檔",
            "只有 AI 一次交出好幾個字幕檔時才需要合併。只有一個檔就不用按。",
        )
        self.tr_merge_box = merge.master.master
        Btn(merge, "合併多個檔案成 SRT", command=self._merge_ai_subtitles, compact=True).pack(
            anchor="w", pady=(8, 0)
        )
        self.tr_path.trace_add("write", lambda *_: self._sync_word_prompt_button())
        self.tr_google_extra = tk.Frame(extra, bg=BG)
        self._callout(self.tr_google_extra, self.tr_preview)

        self.tr_status, self.tr_log = self._log_box(form)
        self.tr_start, self.tr_stop_btn, _pause = self._actions(
            page, "複製提示給其他 AI", self._copy_translate_prompt, self._stop_translate,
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

        style_box = section(
            form, "字幕樣式",
            "可預覽字體、位置、留白與換行。儲存後會成為下次開啟的預設。",
        )
        self.mux_style_summary = tk.StringVar(value="")
        style_row = tk.Frame(style_box, bg=SURFACE)
        style_row.pack(fill="x", pady=(8, 0))
        tk.Label(
            style_row, textvariable=self.mux_style_summary, font=(FONT, 9), bg=SURFACE, fg=TEXT,
            anchor="w", justify="left", wraplength=680,
        ).pack(side="left", fill="x", expand=True)
        Btn(style_row, "預覽與設定字幕", command=self._open_subtitle_preview, compact=True).pack(side="right", padx=(8, 0))
        self._refresh_mux_style_summary()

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


    def _refresh_mux_style_summary(self) -> None:
        if hasattr(self, "mux_style_summary"):
            self.mux_style_summary.set(self.mux_style.summary())

    def _on_subtitle_style_saved(self, style: SubtitleStyle) -> None:
        self.mux_style = style.clamp()
        self._refresh_mux_style_summary()

    def _open_subtitle_preview(self) -> None:
        media_raw = self.mux_media.get().strip().strip('"')
        srt_raw = self.mux_srt.get().strip().strip('"')
        if not media_raw or not srt_raw:
            messagebox.showwarning("提示", "請先選擇影片（或 MP3）和字幕檔，才能預覽字幕樣式。")
            return
        media = Path(media_raw)
        subtitle = Path(srt_raw)
        if not media.exists():
            messagebox.showwarning("提示", f"找不到影片或聲音檔：\n{media}")
            return
        if not subtitle.exists():
            messagebox.showwarning("提示", f"找不到字幕檔：\n{subtitle}")
            return
        if self._subtitle_dialog is not None:
            try:
                if self._subtitle_dialog.win.winfo_exists():
                    self._subtitle_dialog.focus()
                    return
            except tk.TclError:
                pass
            self._subtitle_dialog = None
        try:
            self._subtitle_dialog = SubtitlePreviewDialog(
                self.root, media, subtitle, self.mux_style, self._on_subtitle_style_saved,
            )
        except Exception as exc:
            self._subtitle_dialog = None
            messagebox.showwarning("提示", str(exc))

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
            self.tr_ai_guide.pack(fill="x", before=self.tr_source_box)
            self.tr_ai_extra.pack(fill="x")
            self.tr_mode_hint.set("這個步驟不會在程式裡翻譯。請複製提示，連同原文字幕交給其他 AI，再把對方產出的字幕拿回來。")
            self.tr_source_hint.set("複製提示後，要把這份檔案一起附給其他 AI。")
        else:
            self.tr_ai_guide.pack_forget()
            self.tr_ai_extra.pack_forget()
            self.tr_google_extra.pack(fill="x")
            self.tr_mode_hint.set("這個步驟會用 Google 翻譯，直接產出譯文檔和雙語對照檔。")
            self.tr_source_hint.set("選好字幕後，按左下角「開始翻譯」。")
        if getattr(self, "_busy", {}).get("translate"):
            return
        if use_ai:
            self.tr_start.config(text="複製提示給其他 AI", command=self._copy_translate_prompt, state="normal")
            self.tr_stop_btn.pack_forget()
            if self.tr_status.get() in {"", "準備就緒", "請先按「開始翻譯」"}:
                self.tr_status.set("請先複製提示")
        else:
            self.tr_start.config(text="開始翻譯", command=self.start_translate, state="normal")
            if not self.tr_stop_btn.winfo_ismapped():
                self.tr_stop_btn.pack(side="left", padx=(8, 0), after=self.tr_start)
            if self.tr_status.get() in {"", "準備就緒", "請先複製提示"}:
                self.tr_status.set("請先按「開始翻譯」")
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
        hint = getattr(self, "tr_word_prompt_hint", None)
        before = getattr(self, "tr_merge_box", None)
        if self.tr_mode.get() != "google" and self._subtitle_names_transcribe():
            if hint is not None:
                hint.pack(anchor="w", pady=(0, 4), before=before)
            button.pack(anchor="w", pady=(0, 8), before=before)
        else:
            if hint is not None:
                hint.pack_forget()
            button.pack_forget()

    def _require_translate_source(self) -> Path | None:
        raw = self.tr_path.get().strip().strip('"')
        if not raw:
            messagebox.showwarning("提示", "請先選擇原文字幕，再複製提示。")
            return None
        path = Path(raw)
        if not path.exists():
            messagebox.showwarning("提示", f"找不到字幕檔：\n{path}")
            return None
        self.translate_last = path.parent
        return path

    def _copy_prompt(self, builder, kind: str):
        path = self._require_translate_source()
        if path is None:
            return
        source = self.tr_lang.get()
        target = self.tr_target.get()
        subtitle_raw = str(path)
        text = builder(source, target, subtitle_raw)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update()
        src_name = _SOURCE_PROMPT_PROFILES.get(match_code(source, TRANSLATE_LANGS) or "ja", _SOURCE_PROMPT_PROFILES["auto"])["name"]
        tgt_name = _resolve_target_prompt(target)["display"]
        video_name = _prompt_video_name(subtitle_raw)
        copied = f"已複製{kind}（{src_name} → {tgt_name}，{video_name}）" if video_name else f"已複製{kind}（{src_name} → {tgt_name}）"
        next_step = (
            f"下一步：打開其他 AI，貼上這段{kind}，並附上「{path.name}」。"
            "AI 交出字幕後，若拆成多個檔，再按「合併多個檔案成 SRT」。"
        )
        self.tr_status.set("提示已複製。請到其他 AI 貼上，並附上原文字幕。")
        self.tr_log.insert("end", copied + "\n" + next_step + "\n")
        self.tr_log.see("end")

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
        overwrite_srt = bool(self.overwrite_srt.get())
        transcript_mode = "clean" if self.transcribe_clean.get() and is_cohere_transcribe(model_size) else "verbatim"
        report = self._report(self.whisper_status, self.whisper_log)

        def worker():
            try:
                ok, force_cpu = self._ensure_whisper_ready(report, model_size)
                if not ok:
                    return
                srt_path = transcribe_source(
                    source, is_url, base, language, model_size, prompt, overwrite_srt, report, self.whisper_stop,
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
        style = self.mux_style.clamp()
        report = self._report(self.mux_status, self.mux_log)

        def worker():
            try:
                output = mux_subtitle(
                    media, subtitle, report, self.mux_stop, size=size, output_stem=output_stem, style=style,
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
