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
    SITE_YOUTUBE,
    SYNC_HOST,
    SYNC_PORT,
    AuthRecord,
    CookieSyncServer,
    browser_extension_dir,
    browser_extension_version,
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
    download_media,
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
    mux_subtitle,
    open_folder,
    subtitle_prefix_info,
    transcribe_source,
    translate_subtitle,
)
from updater import (
    UpdateInfo,
    check_for_update,
    is_frozen_app,
    prepare_and_launch_frozen_update,
    update_git_checkout,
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


def code_of(label: str, pairs: list[tuple[str, str]]) -> str:
    for code, text in pairs:
        if text == label:
            return code
    return pairs[0][0]


AUTH_SITE_CHOICES = [
    ("auto", "自動判斷"),
    (SITE_TWITCASTING, "TwitCasting"),
    (SITE_YOUTUBE, "YouTube"),
]


class AuthDialog:
    """下載分頁附屬的登入憑證管理視窗（瀏覽器擴充一鍵同步 + cURL / cookies.txt 匯入）。"""

    def __init__(self, parent: tk.Tk, on_changed):
        self.parent = parent
        self.on_changed = on_changed
        self.win = tk.Toplevel(parent)
        self.win.title("管理登入憑證")
        self.win.geometry("710x670")
        self.win.minsize(650, 620)
        self.win.transient(parent)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self.server = CookieSyncServer(on_synced=self._handle_synced_from_thread)
        self._row_widgets: dict[str, dict[str, object]] = {}
        self.sync_status = tk.StringVar(value="正在啟動本機同步接收器…")
        self.feedback = tk.StringVar(value="選擇下方任一方式更新憑證；完成後本工具會自動記住登入狀態。")
        self.site_choice = tk.StringVar(value=AUTH_SITE_CHOICES[0][1])

        self._build_ui()
        self.refresh_records()
        self._start_sync_server()

    def _build_ui(self) -> None:
        # 區塊 1：已存登入憑證狀態（顯示網站與上次更新時間）
        status_box = ttk.LabelFrame(self.win, text="  已儲存的登入憑證  ", padding=(12, 8))
        status_box.pack(fill="x", padx=14, pady=(12, 8))

        header = tk.Frame(status_box)
        header.pack(fill="x", pady=(0, 4))
        tk.Label(header, text="網站", font=(FONT, 9, "bold"), width=12, anchor="w").pack(side="left")
        tk.Label(header, text="狀態", font=(FONT, 9, "bold"), width=14, anchor="w").pack(side="left")
        tk.Label(header, text="上次更新時間", font=(FONT, 9, "bold"), width=20, anchor="w").pack(side="left")
        tk.Label(header, text="來源", font=(FONT, 9, "bold"), anchor="w").pack(side="left", fill="x", expand=True)

        self.rows_frame = tk.Frame(status_box)
        self.rows_frame.pack(fill="x")

        # 區塊 2：方法 A — Chrome / Edge 專屬擴充一鍵同步
        ext_ver = browser_extension_version()
        ext_box = ttk.LabelFrame(
            self.win,
            text=f"  方法 A：瀏覽器擴充一鍵同步（內建擴充版本：v{ext_ver}）  ",
            padding=(12, 10),
        )
        ext_box.pack(fill="x", padx=14, pady=8)

        self.sync_status_lbl = tk.Label(
            ext_box, textvariable=self.sync_status, font=(FONT, 9, "bold"), fg="#166534", anchor="w", justify="left"
        )
        self.sync_status_lbl.pack(fill="x", pady=(0, 6))

        tk.Label(
            ext_box,
            text=(
                f"內建擴充元件版本：v{ext_ver}（請確認瀏覽器擴充管理頁顯示相同版號）\n"
                "首次安裝：開啟 chrome://extensions 或 edge://extensions → 打開「開發人員模式」→ "
                "點「載入未封裝項目」選擇 browser_extension 資料夾。\n"
                "如何更新版本號：工具更新後，打開擴充管理頁找到「影片下載工具 — 登入同步」，"
                f"點卡片右下角的「重新載入（↻）」按鈕，確認版號更新為 v{ext_ver}"
                "（若因權限變更被停用，重新開啟開關；或先「移除」再重新載入資料夾即可）。"
            ),
            font=(FONT, 9),
            fg="#4B5563",
            anchor="w",
            justify="left",
            wraplength=650,
        ).pack(fill="x", pady=(0, 8))

        ext_btns = tk.Frame(ext_box)
        ext_btns.pack(fill="x")
        tk.Button(
            ext_btns, text="開啟擴充資料夾", font=(FONT, 9), command=self._open_extension_folder
        ).pack(side="left")
        tk.Button(
            ext_btns, text="複製 chrome://extensions", font=(FONT, 9),
            command=lambda: self._copy_text("chrome://extensions", "已複製 chrome://extensions，請貼到 Chrome 網址列開啟。"),
        ).pack(side="left", padx=(8, 0))
        tk.Button(
            ext_btns, text="複製 edge://extensions", font=(FONT, 9),
            command=lambda: self._copy_text("edge://extensions", "已複製 edge://extensions，請貼到 Edge 網址列開啟。"),
        ).pack(side="left", padx=(8, 0))
        self.retry_sync_btn = tk.Button(
            ext_btns, text="重試啟動接收", font=(FONT, 9), command=self._start_sync_server
        )

        # 區塊 3：方法 B — 免裝擴充快速匯入
        imp_box = ttk.LabelFrame(self.win, text="  方法 B：免裝擴充快速匯入（cURL / cookies.txt）  ", padding=(12, 10))
        imp_box.pack(fill="x", padx=14, pady=8)

        site_row = tk.Frame(imp_box)
        site_row.pack(fill="x", pady=(0, 8))
        tk.Label(site_row, text="目標網站：", font=(FONT, 9, "bold")).pack(side="left")
        ttk.Combobox(
            site_row,
            textvariable=self.site_choice,
            state="readonly",
            width=16,
            values=[label for _, label in AUTH_SITE_CHOICES],
        ).pack(side="left", padx=(4, 0))

        imp_btns = tk.Frame(imp_box)
        imp_btns.pack(fill="x", pady=(0, 6))
        tk.Button(
            imp_btns, text="從剪貼簿匯入 cURL", font=(FONT, 9, "bold"),
            bg=PRIMARY, fg="white", cursor="hand2", command=self._import_curl_clipboard,
        ).pack(side="left", ipadx=8, ipady=2)
        tk.Button(
            imp_btns, text="抓「下載」資料夾最新 cookies.txt", font=(FONT, 9),
            command=self._import_latest_downloads,
        ).pack(side="left", padx=(8, 0), ipady=2)
        tk.Button(
            imp_btns, text="選擇 cookies.txt 匯入", font=(FONT, 9),
            command=self._import_pick_file,
        ).pack(side="left", padx=(8, 0), ipady=2)

        tk.Label(
            imp_box,
            text=(
                "cURL 方式：在已登入的瀏覽器分頁按 F12 → Network → 重新整理或點一下頁面 → "
                "對任一請求按右鍵 →「複製」→「複製為 cURL」，再回來按「從剪貼簿匯入 cURL」。"
            ),
            font=(FONT, 9),
            fg="#4B5563",
            anchor="w",
            justify="left",
            wraplength=630,
        ).pack(fill="x")

        # 底部回饋與關閉列
        bottom = tk.Frame(self.win)
        bottom.pack(fill="x", padx=14, pady=(8, 12))
        self.feedback_lbl = tk.Label(
            bottom, textvariable=self.feedback, font=(FONT, 9), fg="#1F2937",
            anchor="w", justify="left", wraplength=560,
        )
        self.feedback_lbl.pack(side="left", fill="x", expand=True)
        tk.Button(bottom, text="關閉", font=(FONT, 9), width=10, command=self.close).pack(side="right", padx=(8, 0))

    def _selected_site_hint(self) -> str:
        return code_of(self.site_choice.get(), AUTH_SITE_CHOICES)

    def _set_feedback(self, text: str, ok: bool = True) -> None:
        self.feedback.set(text)
        try:
            self.feedback_lbl.config(fg="#166534" if ok else "#B91C1C")
        except tk.TclError:
            pass

    def _start_sync_server(self) -> None:
        try:
            self.server.start()
            self.sync_status.set(
                f"● 本機同步接收中（{SYNC_HOST}:{SYNC_PORT}）— 請到瀏覽器點擴充圖示按「同步」"
            )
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
            row = tk.Frame(self.rows_frame)
            row.pack(fill="x", pady=3)
            tk.Label(row, text=rec.label, font=(FONT, 9, "bold"), width=12, anchor="w").pack(side="left")
            if rec.exists:
                status_text = f"已儲存（{rec.cookie_count} 筆）" if rec.cookie_count else "已儲存"
                status_fg = "#166534"
                time_text = rec.updated_at or "—"
                source_text = rec.source or "—"
            else:
                status_text = "尚未設定"
                status_fg = "#6B7280"
                time_text = "—"
                source_text = "—"
            tk.Label(row, text=status_text, font=(FONT, 9), fg=status_fg, width=14, anchor="w").pack(side="left")
            tk.Label(row, text=time_text, font=("Consolas", 9), fg="#1F2937", width=20, anchor="w").pack(side="left")
            tk.Label(row, text=source_text, font=(FONT, 9), fg="#4B5563", anchor="w").pack(
                side="left", fill="x", expand=True
            )
            btn = tk.Button(
                row, text="清除", font=(FONT, 8), width=6,
                state="normal" if rec.exists else "disabled",
                command=lambda s=rec.site, lbl=rec.label: self._clear_site(s, lbl),
            )
            btn.pack(side="right")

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
        self.win.geometry("560x440")
        self.win.minsize(500, 380)
        self.win.transient(parent)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self.status_var = tk.StringVar(value=self._initial_hint())
        self._build_ui()

    def _initial_hint(self) -> str:
        if is_frozen_app():
            return "自動更新會保留 downloads、已存登入憑證與 py_packages，完成後自動重新啟動。"
        return "目前以 Python 原始碼執行，可使用 git pull 更新，或直接前往 GitHub 下載發行版。"

    def _build_ui(self) -> None:
        top = tk.Frame(self.win)
        top.pack(fill="x", padx=16, pady=(14, 6))
        size_text = f"（約 {self.info.asset_size / (1024 * 1024):.1f} MB）" if self.info.asset_size > 0 else ""
        tk.Label(
            top,
            text=f"有新版本可以更新：v{self.info.current_version} → {self.info.tag_name}{size_text}",
            font=(FONT, 11, "bold"),
            fg="#111827",
            anchor="w",
        ).pack(anchor="w")

        tk.Label(self.win, text="更新內容", font=(FONT, 9, "bold"), fg="#374151", anchor="w").pack(
            anchor="w", padx=16, pady=(6, 4)
        )
        notes_frame = tk.Frame(self.win)
        notes_frame.pack(fill="both", expand=True, padx=16)
        scroll = tk.Scrollbar(notes_frame)
        notes_box = tk.Text(
            notes_frame,
            height=10,
            font=(FONT, 9),
            wrap="word",
            bg="#F8FAFC",
            relief="flat",
            yscrollcommand=scroll.set,
        )
        scroll.config(command=notes_box.yview)
        scroll.pack(side="right", fill="y")
        notes_box.pack(side="left", fill="both", expand=True)
        notes_box.insert("1.0", self.info.notes or "（此版本未填寫更新說明，可點擊下方連結前往 GitHub 檢視。）")
        notes_box.config(state="disabled")

        self.progress = ttk.Progressbar(self.win, mode="determinate", maximum=100)
        self.progress.pack(fill="x", padx=16, pady=(12, 4))

        tk.Label(
            self.win,
            textvariable=self.status_var,
            font=(FONT, 9),
            fg="#374151",
            anchor="w",
            justify="left",
            wraplength=520,
        ).pack(fill="x", padx=16, pady=(0, 10))

        btns = tk.Frame(self.win)
        btns.pack(fill="x", padx=16, pady=(0, 14))
        action_label = "下載並自動更新" if is_frozen_app() else "更新原始碼（git pull）"
        self.action_btn = tk.Button(
            btns,
            text=action_label,
            command=self._start_update,
            bg=PRIMARY,
            fg="white",
            font=(FONT, 10, "bold"),
            cursor="hand2",
        )
        self.action_btn.pack(side="left", ipadx=12, ipady=3)

        link = tk.Label(
            btns,
            text="前往 GitHub Release 頁面 ↗",
            font=(FONT, 9, "underline"),
            fg="#1D4ED8",
            cursor="hand2",
        )
        link.pack(side="left", padx=(14, 0))
        link.bind("<Button-1>", lambda _e: webbrowser.open(self.info.release_url))
        link.bind("<Enter>", lambda _e: link.config(fg="#1E40AF"))
        link.bind("<Leave>", lambda _e: link.config(fg="#1D4ED8"))

        self.cancel_btn = tk.Button(btns, text="關閉", font=(FONT, 9), width=9, command=self.close)
        self.cancel_btn.pack(side="right")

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
        root.title(f"YouTube 下載與字幕工具 v{APP_VERSION}")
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

        self.update_info: UpdateInfo | None = None
        self._update_dialog: UpdateDialog | None = None
        self.update_bar = tk.Frame(
            root, bg="#EFF6FF", highlightbackground="#BFDBFE", highlightthickness=1
        )
        self.update_msg = tk.StringVar()
        tk.Label(
            self.update_bar,
            textvariable=self.update_msg,
            font=(FONT, 9),
            bg="#EFF6FF",
            fg="#1E3A8A",
            anchor="w",
        ).pack(side="left", padx=(10, 6), pady=5)
        self.update_link = tk.Label(
            self.update_bar,
            text="立即更新",
            font=(FONT, 9, "bold", "underline"),
            bg="#EFF6FF",
            fg="#1D4ED8",
            cursor="hand2",
        )
        self.update_link.pack(side="left", pady=5)
        self.update_link.bind("<Button-1>", lambda _e: self._open_update_dialog())
        self.update_link.bind("<Enter>", lambda _e: self.update_link.config(fg="#1E40AF"))
        self.update_link.bind("<Leave>", lambda _e: self.update_link.config(fg="#1D4ED8"))
        dismiss = tk.Label(
            self.update_bar,
            text="×",
            font=(FONT, 11),
            bg="#EFF6FF",
            fg="#64748B",
            cursor="hand2",
            padx=8,
        )
        dismiss.pack(side="right", pady=2)
        dismiss.bind("<Button-1>", lambda _e: self.update_bar.pack_forget())

        notebook = ttk.Notebook(root)
        self.notebook = notebook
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
            self.update_bar.pack(fill="x", padx=12, pady=(10, 0), before=self.notebook)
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
        self._label(tab, "影片網址（YouTube / TwitCasting 存檔）", (16, 4))
        self._hint(tab, "支援 YouTube 與 TwitCasting 已結束的直播存檔（/movie/編號）。同時勾選 MP4 與 MP3 時，會先下載影片再轉出 MP3。")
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

        self._label(tab, "登入憑證")
        self._hint(tab, "若已儲存對應網站的登入憑證會自動使用，沒有則直接以未登入狀態下載。程式不接收密碼。")
        self.login_row = tk.Frame(tab)
        self.login_row.pack(fill="x", padx=16)
        tk.Button(
            self.login_row, text="管理登入憑證", font=(FONT, 9), command=self._open_auth_dialog
        ).pack(side="left", ipadx=8)
        self.auth_summary = tk.StringVar(value=format_auth_summary())
        tk.Label(
            self.login_row, textvariable=self.auth_summary, font=(FONT, 9), fg="#374151", anchor="w", justify="left"
        ).pack(side="left", padx=(10, 0), fill="x", expand=True)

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
        self._hint(tab, "內建翻譯品質有限。複製提示後，把第二步產出的原文 SRT 附上，一起貼給 Gemini 或其他 AI。若 AI 分多段輸出（.md / .txt / .srt），可點旁邊按鈕，會自動依內容的 SRT 時間軸與序號排序合併為單一 SRT。")
        ai_row = tk.Frame(tab)
        ai_row.pack(anchor="w", padx=16, pady=(6, 0))
        tk.Button(ai_row, text="複製提示", font=(FONT, 9), command=self._copy_translate_prompt).pack(side="left")
        tk.Button(ai_row, text="合併多檔為 SRT", font=(FONT, 9), command=self._merge_ai_subtitles).pack(
            side="left", padx=(8, 0)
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
        self._hint(tab, "選字幕後會自動判斷語言組合並決定檔名前綴（譯文在前、原文在後，如日→中為【中日字幕】）。若和影片同名會自動帶入。")
        srt_row = tk.Frame(tab)
        srt_row.pack(fill="x", padx=16)
        self.mux_srt = tk.StringVar()
        self.mux_srt.trace_add("write", lambda *_: self._sync_mux_preview())
        tk.Entry(srt_row, textvariable=self.mux_srt, font=("Consolas", 10)).pack(side="left", fill="x", expand=True, ipady=4)
        tk.Button(srt_row, text="選擇字幕", font=(FONT, 9), command=self._choose_mux_srt).pack(side="left", padx=(8, 0))

        self._label(tab, "檔案大小")
        self._hint(tab, "燒進畫面會重新編碼。預設把位元率限制在原片附近。選較小會再壓低，畫質會差一點；選較清晰會用更高的位元率。")
        self.mux_size = tk.StringVar(value=dict(BURN_SIZE_CHOICES)["source"])
        ttk.Combobox(
            tab, textvariable=self.mux_size, state="readonly", width=18,
            values=[label for _, label in BURN_SIZE_CHOICES],
        ).pack(anchor="w", padx=16)

        self.mux_preview = tk.StringVar(value="產出檔名：依字幕語言自動命名（如【中日字幕】原檔名.mp4），放在來源旁邊。")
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
        if not raw:
            if srt_path and srt_path.is_file():
                prefix, lang_desc = subtitle_prefix_info(srt_path)
                lang_note = f"（偵測為 {lang_desc}）" if lang_desc else ""
                self.mux_preview.set(f"產出檔名：{prefix}原檔名.mp4{lang_note}，放在來源旁邊。")
            else:
                self.mux_preview.set("產出檔名：依字幕語言自動命名（如【中日字幕】原檔名.mp4），放在來源旁邊。")
            return
        path = Path(raw)
        name = mux_output_stem(path, srt_path) + ".mp4"
        _prefix, lang_desc = subtitle_prefix_info(srt_path)
        if path.suffix.lower() in {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma"}:
            note = "聲音檔會做成黑底 MP4"
        else:
            note = "字幕封進原影片"
        if lang_desc:
            note = f"偵測為 {lang_desc}，{note}"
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
        source = self.tr_lang.get()
        target = self.tr_target.get()
        subtitle_raw = self.tr_path.get()
        text = ai_subtitle_prompt(source, target, subtitle_raw)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update()
        src_name = _SOURCE_PROMPT_PROFILES.get(match_code(source, TRANSLATE_LANGS) or "ja", _SOURCE_PROMPT_PROFILES["auto"])["name"]
        tgt_name = _resolve_target_prompt(target)["display"]
        video_name = _prompt_video_name(subtitle_raw)
        if video_name:
            self.tr_status.set(f"已複製提示（{src_name} → {tgt_name}，已帶入：{video_name}）。請附上原文 SRT，一起貼給 AI。")
        else:
            self.tr_status.set(f"已複製提示（{src_name} → {tgt_name}）。請附上第二步的原文 SRT，一起貼給 AI。")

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
            + f"\n\n共 {cue_count} 段字幕（已自動重新連續編號）。\n\n已儲存到：\n{out_path}"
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
        report = self._report(self.dl_status, self.dl_log)

        def worker():
            try:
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
                    if whisper_media:
                        report(f"已自動帶入第二步（語音轉字幕）：{whisper_media.name}")
                    if mux_media:
                        report(f"已自動帶入第四步（封入字幕）：{mux_media.name}")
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
                try:
                    self.root.after(0, lambda p=srt_path: self._apply_transcribed_srt(p))
                except tk.TclError:
                    pass
                report(f"已自動帶入第三步（字幕翻譯）：{srt_path.name}")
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
