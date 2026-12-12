"""YouTube 下載、語音轉字幕、字幕翻譯、字幕封入影片。"""

from __future__ import annotations

import ctypes
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from media_tools import (
    DEFAULT_DOWNLOADS,
    TARGET_LANGS,
    TRANSLATE_LANGS,
    WHISPER_LANGS,
    WHISPER_MODELS,
    JobStopped,
    check_speech_environment,
    is_cohere_transcribe,
    download_media,
    install_requirements,
    is_stopped,
    BURN_SIZE_CHOICES,
    LOGIN_CHOICES,
    VIDEO_QUALITY_CHOICES,
    match_burn_size,
    match_login,
    open_login_browser,
    match_code,
    match_model,
    match_video_quality,
    mux_output_stem,
    mux_subtitle,
    open_folder,
    transcribe_source,
    translate_subtitle,
)

FONT = "Microsoft JhengHei"
PRIMARY = "#2563EB"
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


def enable_dpi() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def ai_subtitle_prompt(source_label: str, target_label: str) -> str:
    source = source_label.strip() or "日文"
    target = target_label.strip() or "繁體中文"
    return (
        f"我附上了一份 SRT 字幕，是語音辨識得到的{source}口語。請翻成自然的{target}。\n"
        "\n"
        "請把完整結果寫成一個可下載的 .srt 檔，檔名用翻譯結果.srt。\n"
        "檔案裡只能有 SRT 本文。對話裡不要貼出全文，也不要加說明。\n"
        "如果這個環境不能提供下載，再把完整 SRT 放進一個程式碼區塊，方便一次複製。\n"
        "\n"
        "必須遵守：\n"
        "1. 序號與時間軸原樣保留，不要合併、刪除、拆開或改時間。\n"
        f"2. 每一段兩行：第一行維持原文，第二行是{target}譯文。\n"
        "3. 譯文用口語，像聽直播的人在說話，不要書面腔，也不要逐字硬翻。\n"
        "4. 辨識錯的地方依上下文修正意思，不要補上原文沒有的內容。\n"
        "5. 人名、歌名、平台名稱可保留原文；必要時在譯文裡用聽得懂的說法。\n"
        "6. 語氣詞和拉長音保留語氣即可。\n"
        "7. 每一段都要翻完，不可以摘要、省略，或只做前面一部分。\n"
    )


def code_of(label: str, pairs: list[tuple[str, str]]) -> str:
    for code, text in pairs:
        if text == label:
            return code
    return pairs[0][0]


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("YouTube 下載與字幕工具")
        root.geometry("880x760")
        root.minsize(760, 640)
        DEFAULT_DOWNLOADS.mkdir(parents=True, exist_ok=True)

        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure(".", font=(FONT, 10))
        style.configure("TNotebook.Tab", font=(FONT, 10), padding=(12, 6))
        style.configure("TCheckbutton", font=(FONT, 10))
        style.configure("TRadiobutton", font=(FONT, 10))

        notebook = ttk.Notebook(root)
        notebook.pack(fill="both", expand=True, padx=12, pady=12)
        download_tab = ttk.Frame(notebook)
        whisper_tab = ttk.Frame(notebook)
        translate_tab = ttk.Frame(notebook)
        mux_tab = ttk.Frame(notebook)
        notebook.add(download_tab, text="  1. 下載影片  ")
        notebook.add(whisper_tab, text="  2. 語音轉字幕  ")
        notebook.add(translate_tab, text="  3. 字幕翻譯  ")
        notebook.add(mux_tab, text="  4. 封入字幕  ")

        self._build_download(download_tab)
        self._build_whisper(whisper_tab)
        self._build_translate(translate_tab)
        self._build_mux(mux_tab)

        self.dl_stop = threading.Event()
        self.whisper_stop = threading.Event()
        self.translate_stop = threading.Event()
        self.mux_stop = threading.Event()
        self.dl_last = DEFAULT_DOWNLOADS
        self.whisper_last = DEFAULT_DOWNLOADS
        self.translate_last = DEFAULT_DOWNLOADS
        self.mux_last = DEFAULT_DOWNLOADS
        self._busy = {"dl": False, "whisper": False, "translate": False, "mux": False}

    def _label(self, parent, text, pady=(12, 4)):
        tk.Label(parent, text=text, font=(FONT, 10, "bold"), anchor="w").pack(anchor="w", padx=16, pady=pady)

    def _hint(self, parent, text):
        tk.Label(parent, text=text, font=(FONT, 9), fg="#6B7280", anchor="w", justify="left").pack(
            anchor="w", padx=16, pady=(0, 2)
        )

    def _log_box(self, parent):
        status = tk.StringVar(value="準備就緒")
        tk.Label(parent, textvariable=status, font=(FONT, 9), fg="#374151", anchor="w").pack(
            anchor="w", padx=16, pady=(8, 4)
        )
        frame = tk.Frame(parent)
        frame.pack(fill="both", expand=True, padx=16, pady=(0, 14))
        scroll = tk.Scrollbar(frame)
        box = tk.Text(
            frame,
            height=12,
            font=(FONT, 9),
            wrap="word",
            bg="#F8FAFC",
            relief="flat",
            yscrollcommand=scroll.set,
        )
        scroll.config(command=box.yview)
        scroll.pack(side="right", fill="y")
        box.pack(side="left", fill="both", expand=True)
        return status, box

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

    def _run(self, key: str, worker, start_btn, stop_btn, stop_event: threading.Event, busy: str, idle: str):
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

    def _build_download(self, tab):
        self._label(tab, "YouTube 網址", (16, 4))
        self._hint(tab, "可同時勾選 MP4 與 MP3。兩個都勾時，會先下載影片，再從影片轉出 MP3。")
        row = tk.Frame(tab)
        row.pack(fill="x", padx=16)
        self.dl_url = tk.StringVar()
        tk.Entry(row, textvariable=self.dl_url, font=("Consolas", 10)).pack(side="left", fill="x", expand=True, ipady=4)
        tk.Button(row, text="貼上網址", font=(FONT, 9), command=self._paste(self.dl_url)).pack(side="left", padx=(8, 0))

        self._label(tab, "下載格式")
        checks = tk.Frame(tab)
        checks.pack(anchor="w", padx=16)
        self.want_mp4 = tk.BooleanVar(value=True)
        self.want_mp3 = tk.BooleanVar(value=True)
        ttk.Checkbutton(checks, text="MP4（影片）", variable=self.want_mp4).pack(side="left", padx=(0, 18))
        ttk.Checkbutton(checks, text="MP3（聲音）", variable=self.want_mp3).pack(side="left")

        self._label(tab, "MP4 畫質")
        self._hint(tab, "只影響 MP4。沒有這個畫質時，會改抓最接近的較低畫質。")
        self.dl_quality = tk.StringVar(value=dict(VIDEO_QUALITY_CHOICES)["best"])
        ttk.Combobox(
            tab, textvariable=self.dl_quality, state="readonly", width=18,
            values=[label for _, label in VIDEO_QUALITY_CHOICES],
        ).pack(anchor="w", padx=16)

        self._label(tab, "帳號權限")
        self._hint(tab, "按按鈕會在你正在使用的 Chrome 或 Edge 加一個分頁。要帶著登入下載，請改選 Firefox。程式不接收密碼。")
        self.dl_login = tk.StringVar(value=dict(LOGIN_CHOICES)["none"])
        self.dl_login.trace_add("write", lambda *_: self._sync_cookie_row())
        self.login_combo = ttk.Combobox(
            tab, textvariable=self.dl_login, state="readonly", width=18,
            values=[label for _, label in LOGIN_CHOICES],
        )
        self.login_combo.pack(anchor="w", padx=16)
        self.login_btn = tk.Button(tab, text="在目前的瀏覽器開分頁", font=(FONT, 9), command=self._open_login_browser)
        self.dl_cookie = tk.StringVar()
        self.cookie_row = tk.Frame(tab)
        tk.Entry(self.cookie_row, textvariable=self.dl_cookie, font=("Consolas", 10)).pack(
            side="left", fill="x", expand=True, ipady=4
        )
        tk.Button(self.cookie_row, text="選擇 cookies", font=(FONT, 9), command=self._choose_cookies).pack(
            side="left", padx=(8, 0)
        )

        self._label(tab, "輸出位置")
        self._hint(tab, "資料夾和檔名是「上傳日＋影片名稱-頻道名稱」。來源網址會寫進詳細資料的註解。")
        self.dl_path = tk.StringVar(value=str(DEFAULT_DOWNLOADS))
        self._path_row(tab, self.dl_path, lambda: self._choose_dir(self.dl_path))

        buttons = tk.Frame(tab)
        buttons.pack(anchor="w", padx=16, pady=(16, 0))
        self.dl_start = tk.Button(
            buttons, text="開始下載", command=self.start_download, bg=PRIMARY, fg="white",
            font=(FONT, 11, "bold"), cursor="hand2",
        )
        self.dl_start.pack(side="left", ipadx=18, ipady=4)
        self.dl_stop_btn = tk.Button(buttons, text="停止", font=(FONT, 10), command=self._stop_download, state="disabled")
        self.dl_stop_btn.pack(side="left", padx=(8, 0), ipadx=10, ipady=3)
        tk.Button(buttons, text="開啟資料夾", font=(FONT, 10), command=lambda: self._open(self.dl_last)).pack(
            side="left", padx=(8, 0), ipady=3
        )
        self.dl_status, self.dl_log = self._log_box(tab)

    def _build_whisper(self, tab):
        self._label(tab, "聲音來源", (16, 4))
        self._hint(tab, "選網址時，會先用下載分頁的方式取得 MP3，再做成原文字幕。")
        mode_row = tk.Frame(tab)
        mode_row.pack(anchor="w", padx=16, pady=(0, 6))
        self.whisper_mode = tk.StringVar(value="file")
        ttk.Radiobutton(mode_row, text="本機檔案", variable=self.whisper_mode, value="file", command=self._sync_whisper_mode).pack(
            side="left", padx=(0, 16)
        )
        ttk.Radiobutton(mode_row, text="網址", variable=self.whisper_mode, value="url", command=self._sync_whisper_mode).pack(
            side="left"
        )
        source_row = tk.Frame(tab)
        source_row.pack(fill="x", padx=16)
        self.whisper_source = tk.StringVar()
        tk.Entry(source_row, textvariable=self.whisper_source, font=("Consolas", 10)).pack(
            side="left", fill="x", expand=True, ipady=4
        )
        self.whisper_pick = tk.Button(source_row, text="選擇檔案", font=(FONT, 9), command=self._choose_media)
        self.whisper_pick.pack(side="left", padx=(8, 0))

        options = tk.Frame(tab)
        options.pack(fill="x", padx=16, pady=(12, 0))
        tk.Label(options, text="語言", font=(FONT, 10, "bold")).grid(row=0, column=0, sticky="w")
        tk.Label(options, text="模型", font=(FONT, 10, "bold")).grid(row=0, column=1, sticky="w", padx=(16, 0))
        self.whisper_lang = tk.StringVar(value=WHISPER_LANGS[0][1])
        self.whisper_model = tk.StringVar(value=WHISPER_MODELS[0][1])
        ttk.Combobox(options, textvariable=self.whisper_lang, state="readonly", width=18, values=[item[1] for item in WHISPER_LANGS]).grid(
            row=1, column=0, sticky="w", pady=(4, 0)
        )
        ttk.Combobox(options, textvariable=self.whisper_model, width=36, values=[item[1] for item in WHISPER_MODELS]).grid(
            row=1, column=1, sticky="w", padx=(16, 0), pady=(4, 0)
        )
        self._hint(tab, "可選 Whisper，或選 Cohere Transcribe 2。Whisper 也可直接填模型名稱，例如 distil-large-v3。")

        self._label(tab, "提示語（可空白）", (10, 4))
        self.whisper_prompt = tk.StringVar()
        self.whisper_prompt_entry = tk.Entry(tab, textvariable=self.whisper_prompt, font=(FONT, 10))
        self.whisper_prompt_entry.pack(fill="x", padx=16, ipady=3)
        self._hint(tab, "只給 Whisper 用。日文通常留空。若辨識中文卻變成簡體，可填「以下是繁體中文的句子。」")

        flags = tk.Frame(tab)
        flags.pack(anchor="w", padx=16, pady=(8, 0))
        self.reuse_mp3 = tk.BooleanVar(value=True)
        self.skip_srt = tk.BooleanVar(value=False)
        self.transcribe_clean = tk.BooleanVar(value=False)
        ttk.Checkbutton(flags, text="已有 MP3 時直接使用", variable=self.reuse_mp3).pack(side="left", padx=(0, 16))
        ttk.Checkbutton(flags, text="已有字幕時略過", variable=self.skip_srt).pack(side="left", padx=(0, 16))
        self.transcribe_clean_btn = ttk.Checkbutton(
            flags, text="去除口語贅詞（Transcribe 2）", variable=self.transcribe_clean,
        )
        self.transcribe_clean_btn.pack(side="left")
        self.whisper_model.trace_add("write", self._sync_speech_model)
        self._sync_speech_model()

        self._label(tab, "輸出位置")
        self._hint(tab, "網址會存到「這個資料夾/上傳日＋影片名稱-頻道名稱/」。本機檔案若已在此資料夾裡，字幕會寫在檔案旁邊。")
        self.whisper_path = tk.StringVar(value=str(DEFAULT_DOWNLOADS))
        self._path_row(tab, self.whisper_path, lambda: self._choose_dir(self.whisper_path))

        buttons = tk.Frame(tab)
        buttons.pack(anchor="w", padx=16, pady=(16, 0))
        self.whisper_start = tk.Button(
            buttons, text="開始轉字幕", command=self.start_whisper, bg=PRIMARY, fg="white",
            font=(FONT, 11, "bold"), cursor="hand2",
        )
        self.whisper_start.pack(side="left", ipadx=18, ipady=4)
        self.whisper_stop_btn = tk.Button(buttons, text="停止", font=(FONT, 10), command=self._stop_whisper, state="disabled")
        self.whisper_stop_btn.pack(side="left", padx=(8, 0), ipadx=10, ipady=3)
        tk.Button(buttons, text="開啟資料夾", font=(FONT, 10), command=lambda: self._open(self.whisper_last)).pack(
            side="left", padx=(8, 0), ipady=3
        )
        self.whisper_status, self.whisper_log = self._log_box(tab)

    def _build_translate(self, tab):
        self._label(tab, "字幕或文字檔", (16, 4))
        self._hint(tab, "使用 Google 翻譯（免金鑰，需要網路）。譯文可選常見語言，或直接填語言代碼，例如 th、vi、pt-BR。")
        row = tk.Frame(tab)
        row.pack(fill="x", padx=16)
        self.tr_path = tk.StringVar()
        tk.Entry(row, textvariable=self.tr_path, font=("Consolas", 10)).pack(side="left", fill="x", expand=True, ipady=4)
        tk.Button(row, text="選擇檔案", font=(FONT, 9), command=self._choose_subtitle).pack(side="left", padx=(8, 0))

        lang_row = tk.Frame(tab)
        lang_row.pack(fill="x", padx=16)
        tk.Label(lang_row, text="原文語言", font=(FONT, 10, "bold")).grid(row=0, column=0, sticky="w")
        tk.Label(lang_row, text="譯文語言", font=(FONT, 10, "bold")).grid(row=0, column=1, sticky="w", padx=(16, 0))
        self.tr_lang = tk.StringVar(value=TRANSLATE_LANGS[0][1])
        self.tr_target = tk.StringVar(value=TARGET_LANGS[0][1])
        ttk.Combobox(
            lang_row, textvariable=self.tr_lang, state="readonly", width=18, values=[item[1] for item in TRANSLATE_LANGS]
        ).grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Combobox(
            lang_row, textvariable=self.tr_target, width=18, values=[item[1] for item in TARGET_LANGS]
        ).grid(row=1, column=1, sticky="w", padx=(16, 0), pady=(4, 0))
        self.tr_preview = tk.StringVar()
        self.tr_lang.trace_add("write", lambda *_: self._sync_translate_preview())
        self.tr_target.trace_add("write", lambda *_: self._sync_translate_preview())
        self._sync_translate_preview()
        tk.Label(tab, textvariable=self.tr_preview, font=(FONT, 9), fg="#6B7280", anchor="w", justify="left").pack(
            anchor="w", padx=16, pady=(8, 0)
        )
        self._hint(tab, "兩個檔案都會放在來源檔的同一資料夾。對照檔是原文在上、譯文在下。")
        self._label(tab, "交給其他 AI", (12, 4))
        self._hint(tab, "內建翻譯品質有限。複製提示後，把第二步產出的原文 SRT 附上，一起貼給 Gemini 或其他 AI。對方會給可下載的 SRT；不能下載時，會改放進程式碼區塊。")
        tk.Button(tab, text="複製提示", font=(FONT, 9), command=self._copy_translate_prompt).pack(
            anchor="w", padx=16, pady=(6, 0)
        )

        buttons = tk.Frame(tab)
        buttons.pack(anchor="w", padx=16, pady=(16, 0))
        self.tr_start = tk.Button(
            buttons, text="開始翻譯", command=self.start_translate, bg=PRIMARY, fg="white",
            font=(FONT, 11, "bold"), cursor="hand2",
        )
        self.tr_start.pack(side="left", ipadx=18, ipady=4)
        self.tr_stop_btn = tk.Button(buttons, text="停止", font=(FONT, 10), command=self._stop_translate, state="disabled")
        self.tr_stop_btn.pack(side="left", padx=(8, 0), ipadx=10, ipady=3)
        tk.Button(buttons, text="開啟資料夾", font=(FONT, 10), command=lambda: self._open(self.translate_last)).pack(
            side="left", padx=(8, 0), ipady=3
        )
        self.tr_status, self.tr_log = self._log_box(tab)

    def _build_mux(self, tab):
        self._label(tab, "影片或聲音檔", (16, 4))
        self._hint(tab, "字幕會燒進畫面並自動換行，Windows 內建播放器和 KMPlayer 都看得到。需要重新編碼。MP3 沒有畫面，會做成黑底 MP4。")
        row = tk.Frame(tab)
        row.pack(fill="x", padx=16)
        self.mux_media = tk.StringVar()
        self.mux_media.trace_add("write", lambda *_: self._sync_mux_preview())
        tk.Entry(row, textvariable=self.mux_media, font=("Consolas", 10)).pack(side="left", fill="x", expand=True, ipady=4)
        tk.Button(row, text="選擇檔案", font=(FONT, 9), command=self._choose_mux_media).pack(side="left", padx=(8, 0))

        self._label(tab, "字幕檔")
        self._hint(tab, "選中文字幕或中日對照字幕。若和影片同名，選好影片後會自動帶入。")
        srt_row = tk.Frame(tab)
        srt_row.pack(fill="x", padx=16)
        self.mux_srt = tk.StringVar()
        tk.Entry(srt_row, textvariable=self.mux_srt, font=("Consolas", 10)).pack(side="left", fill="x", expand=True, ipady=4)
        tk.Button(srt_row, text="選擇字幕", font=(FONT, 9), command=self._choose_mux_srt).pack(side="left", padx=(8, 0))

        self._label(tab, "檔案大小")
        self._hint(tab, "燒進畫面會重新編碼。預設把位元率限制在原片附近。選較小會再壓低，畫質會差一點；選較清晰會用更高的位元率。")
        self.mux_size = tk.StringVar(value=dict(BURN_SIZE_CHOICES)["source"])
        ttk.Combobox(
            tab, textvariable=self.mux_size, state="readonly", width=18,
            values=[label for _, label in BURN_SIZE_CHOICES],
        ).pack(anchor="w", padx=16)

        self.mux_preview = tk.StringVar(value="產出檔名：【中日字幕】原檔名.mp4，放在來源旁邊。")
        tk.Label(tab, textvariable=self.mux_preview, font=(FONT, 9), fg="#6B7280", anchor="w", justify="left", wraplength=820).pack(
            anchor="w", padx=16, pady=(10, 0)
        )

        buttons = tk.Frame(tab)
        buttons.pack(anchor="w", padx=16, pady=(16, 0))
        self.mux_start = tk.Button(
            buttons, text="開始封入", command=self.start_mux, bg=PRIMARY, fg="white",
            font=(FONT, 11, "bold"), cursor="hand2",
        )
        self.mux_start.pack(side="left", ipadx=18, ipady=4)
        self.mux_stop_btn = tk.Button(buttons, text="停止", font=(FONT, 10), command=self._stop_mux, state="disabled")
        self.mux_stop_btn.pack(side="left", padx=(8, 0), ipadx=10, ipady=3)
        tk.Button(buttons, text="開啟資料夾", font=(FONT, 10), command=lambda: self._open(self.mux_last)).pack(
            side="left", padx=(8, 0), ipady=3
        )
        self.mux_status, self.mux_log = self._log_box(tab)

    def _path_row(self, parent, variable, command):
        row = tk.Frame(parent)
        row.pack(fill="x", padx=16)
        tk.Entry(row, textvariable=variable, state="readonly", font=("Consolas", 9)).pack(
            side="left", fill="x", expand=True, ipady=3
        )
        tk.Button(row, text="變更路徑", font=(FONT, 9), command=command).pack(side="left", padx=(8, 0))

    def _paste(self, variable: tk.StringVar):
        def paste():
            try:
                variable.set(self.root.clipboard_get().strip())
            except tk.TclError:
                pass

        return paste

    def _sync_cookie_row(self):
        key = match_login(self.dl_login.get())
        if key == "file":
            self.cookie_row.pack(fill="x", padx=16, pady=(6, 0), after=self.login_combo)
        else:
            self.cookie_row.pack_forget()
        if key in ("chrome", "edge"):
            self.login_btn.pack(anchor="w", padx=16, pady=(6, 0), after=self.login_combo)
        else:
            self.login_btn.pack_forget()

    def _open_login_browser(self):
        try:
            open_login_browser(self.dl_login.get(), self.dl_url.get())
        except Exception as exc:
            messagebox.showerror("錯誤", str(exc))
            return
        self.dl_status.set("已在目前的瀏覽器加上分頁。")

    def _choose_cookies(self):
        selected = filedialog.askopenfilename(
            filetypes=[("cookies", "*.txt"), ("所有檔案", "*.*")],
        )
        if selected:
            self.dl_cookie.set(selected)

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
        if not raw:
            self.mux_preview.set("產出檔名：【中日字幕】原檔名.mp4，放在來源旁邊。")
            return
        path = Path(raw)
        name = mux_output_stem(path) + ".mp4"
        if path.suffix.lower() in {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma"}:
            note = "聲音檔會做成黑底 MP4"
        else:
            note = "字幕封進原影片"
        self.mux_preview.set(f"產出：{name}（{note}，放在來源旁邊）")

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

    def _sync_translate_preview(self):
        source = match_code(self.tr_lang.get(), TRANSLATE_LANGS) or "ja"
        target = match_code(self.tr_target.get(), TARGET_LANGS, allow_custom=True)
        source_name = {"ja": "ja", "en": "en", "ko": "ko", "zh-CN": "zh-CN", "auto": "src"}.get(source, source)
        target_name = target or "語言代碼"
        self.tr_preview.set(
            f"產出：譯文 .{target_name}.srt（或 .txt），以及原文＋譯文 .{source_name}+{target_name}.srt（或 .txt）"
        )

    def _copy_translate_prompt(self):
        text = ai_subtitle_prompt(self.tr_lang.get(), self.tr_target.get())
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update()
        self.tr_status.set("已複製提示。請附上第二步的原文 SRT，一起貼給 AI。")

    def _open(self, path: Path):
        try:
            open_folder(path)
        except Exception as exc:
            messagebox.showerror("錯誤", f"無法開啟資料夾：\n{exc}")

    def _stop_download(self):
        self.dl_stop.set()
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
        login = match_login(self.dl_login.get())
        cookie_file = self.dl_cookie.get().strip().strip('"')
        if login == "file" and not Path(cookie_file).is_file():
            messagebox.showwarning("提示", "請選擇從瀏覽器匯出的 cookies.txt。")
            return
        report = self._report(self.dl_status, self.dl_log)

        def worker():
            try:
                result = download_media(
                    url, base, want_mp4, want_mp3, report, self.dl_stop,
                    video_quality=match_video_quality(self.dl_quality.get()),
                    login=login,
                    cookie_file=cookie_file,
                )
                self.dl_last = result.folder
                names = [path.name for path in (result.mp4, result.mp3) if path]
                report("完成：" + "、".join(names))
                self._finish_ok("完成", "已儲存到：\n" + str(result.folder))
            except Exception as exc:
                self._watch_stop(exc, report)

        self._run("dl", worker, self.dl_start, self.dl_stop_btn, self.dl_stop, "下載中...", "開始下載")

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
            messagebox.showwarning("提示", "請選擇模型，或填入模型名稱，例如 large-v3、distil-large-v3。")
            return
        prompt = self.whisper_prompt.get()
        reuse_mp3 = bool(self.reuse_mp3.get())
        skip_srt = bool(self.skip_srt.get())
        transcript_mode = "clean" if self.transcribe_clean.get() and is_cohere_transcribe(model_size) else "verbatim"
        report = self._report(self.whisper_status, self.whisper_log)

        def worker():
            try:
                ok, force_cpu = self._ensure_whisper_ready(report, model_size)
                if not ok:
                    return
                srt_path = transcribe_source(
                    source, is_url, base, language, model_size, prompt, reuse_mp3, skip_srt, report, self.whisper_stop,
                    skip_env_check=True,
                    transcript_mode=transcript_mode,
                    force_cpu=force_cpu,
                )
                self.whisper_last = srt_path.parent
                report(f"完成：{srt_path.name}")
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

        self._run("translate", worker, self.tr_start, self.tr_stop_btn, self.translate_stop, "翻譯中...", "開始翻譯")

    def start_mux(self):
        media_raw = self.mux_media.get().strip().strip('"')
        srt_raw = self.mux_srt.get().strip().strip('"')
        if not media_raw or not srt_raw:
            messagebox.showwarning("提示", "請先選擇影片（或 MP3）和字幕檔。")
            return
        media = Path(media_raw)
        subtitle = Path(srt_raw)
        size = match_burn_size(self.mux_size.get())
        report = self._report(self.mux_status, self.mux_log)

        def worker():
            try:
                output = mux_subtitle(media, subtitle, report, self.mux_stop, size=size)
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
