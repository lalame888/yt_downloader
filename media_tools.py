"""下載、語音轉字幕、字幕翻譯。供視窗程式呼叫。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

APP_VERSION = "1.0.3"
APP_DIR = Path(__file__).resolve().parent
DEFAULT_DOWNLOADS = APP_DIR / "downloads"

WHISPER_LANGS = [
    ("ja", "日文"),
    ("zh", "中文"),
    ("en", "英文"),
    ("ko", "韓文"),
    ("", "自動判斷"),
]

WHISPER_MODELS = [
    ("large-v3", "large-v3（建議，效果最好）"),
    ("large-v3-turbo", "turbo（效果好，速度較快）"),
    ("cohere-transcribe-2.0", "Transcribe 2（效果好）"),
    ("medium", "medium"),
    ("cohere-transcribe-2.0-nano", "Transcribe 2 Nano（效果較差）"),
    ("small", "small（效果較差）"),
]

_TRANSCRIBE_REPOS = {
    "cohere-transcribe-2.0": "CohereLabs/cohere-transcribe-2.0",
    "cohere-transcribe-2.0-nano": "CohereLabs/cohere-transcribe-2.0-nano",
}
_TRANSCRIBE_LANGS = {"ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl", "pl", "pt", "vi", "zh"}
_SLICE_MAX = 30.0
_SLICE_ONE_SHOT = 32.0
# 下一段重聽上一段最後 1 秒，避免一句話正好被切在兩段中間。
_SLICE_OVERLAP = 1.0
# Transcribe 的字級時間貼著音節，句首、句尾各補一點。空隙不夠時按比例分配，不蓋到下一句。
_TRANSCRIBE_LEAD = 0.25
_TRANSCRIBE_TAIL = 1.0
_STICK_BEFORE = set(",.;:!?)]}，。、；：！？）】」』％%")
_STICK_AFTER = set("([{（【「『")
_SENTENCE_END = ("。", "！", "？", "!", "?", "…")
# 36 字是上限。滿了就往回找語氣斷點，不要把這一行寫滿才切。
_CUE_MAX_CHARS_CJK = 36
_CUE_MAX_CHARS_LATIN = 90
_CUE_CHAR_OVERFLOW = 12
_CUE_MIN_CLAUSE = 8
_FRAGMENT_GAP = 0.35
_SMALL_KANA = set("っッぁぃぅぇぉゃゅょゎァィゥェォャュョヮ")
_CLAUSE_SUFFIXES = ("けれども", "けれど", "けども", "けど", "から", "ので", "のに", "たら", "なら", "ても", "では", "とか")
_BACKCHANNELS = {
    "うん", "ええ", "ああ", "あっ", "あー", "へえ", "へー", "へ", "おー", "おお", "おっ",
    "そう", "はい", "いや", "えっ", "えー", "うーん", "ふむ", "ほう", "わあ", "わー",
    "なるほど", "オッケー", "ok", "OK",
}
_cohere_lock = threading.Lock()
_cohere_loaded: dict = {}

TRANSLATE_LANGS = [
    ("ja", "日文"),
    ("en", "英文"),
    ("ko", "韓文"),
    ("zh-CN", "簡體中文"),
    ("auto", "自動判斷"),
]

TARGET_LANGS = [
    ("zh-TW", "繁體中文"),
    ("zh-CN", "簡體中文"),
    ("en", "英文"),
    ("ja", "日文"),
    ("ko", "韓文"),
    ("es", "西班牙文"),
    ("fr", "法文"),
    ("de", "德文"),
    ("th", "泰文"),
    ("vi", "越南文"),
    ("id", "印尼文"),
    ("pt", "葡萄牙文"),
]

_LANG_CODE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,80})?$")
_GENERATED_SUFFIX = re.compile(
    r"\.[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?(?:\+[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?)?$"
)

_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_TS = re.compile(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class JobStopped(Exception):
    def __init__(self, message: str = "已停止", output: Path | None = None):
        super().__init__(message)
        self.output = output


class LiveEnded(Exception):
    """直播平台回報已結束，錄製可以收尾。"""


def is_stopped(err: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = err
    while current is not None and id(current) not in seen:
        if isinstance(current, JobStopped):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


@dataclass
class Cue:
    start: float
    end: float
    text: str
    translated: str = ""


@dataclass
class EnvReport:
    ok: bool
    lines: list[str]
    fix: str = ""
    requirement: str = ""
    can_fallback_cpu: bool = False

    @property
    def summary(self) -> str:
        body = "\n".join(self.lines)
        if self.fix:
            return f"{body}\n\n{self.fix}"
        return body


def match_code(text: str, pairs: list[tuple[str, str]], *, allow_custom: bool = False) -> str | None:
    raw = (text or "").strip()
    if not raw:
        return None
    for code, label in pairs:
        if raw == label or raw.lower() == code.lower():
            return code
    if allow_custom and _LANG_CODE.fullmatch(raw):
        return raw
    return None


def model_file_tag(model_size: str) -> str:
    """字幕檔名前綴用的模型短名，對應畫面上的選項。"""
    raw = (model_size or "").strip().strip('"')
    for code, label in WHISPER_MODELS:
        if raw == code or raw == label:
            short = label.split("（", 1)[0].strip()
            return short or code
    name = Path(raw).name or raw
    return name or "model"


def subtitle_output_name(stem: str, model_size: str) -> str:
    tag = model_file_tag(model_size)
    prefix = f"【{tag}】"
    base = (stem or "").strip()
    if base.startswith(prefix):
        return f"{base}.srt"
    return f"{prefix}{base}.srt"


def available_subtitle_path(path: Path, overwrite: bool) -> Path:
    """同名字幕已存在時，預設改存成檔名(1).srt、檔名(2).srt。勾選覆蓋才沿用原檔名。"""
    if overwrite or not path.exists():
        return path
    index = 1
    while True:
        candidate = path.with_name(f"{path.stem}({index}){path.suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def word_subtitle_path(path: Path) -> Path:
    """Transcribe 逐詞時間軸。【Transcribe 2】標題.srt → 【Transcribe 2-逐詞】標題.srt。"""
    stem = path.stem
    if stem.startswith("【") and "】" in stem:
        tag, rest = stem.split("】", 1)
        if not tag.endswith("-逐詞"):
            tag = f"{tag}-逐詞"
        stem = f"{tag}】{rest}"
    else:
        stem = f"【逐詞】{stem}"
    return path.with_name(f"{stem}{path.suffix}")


def available_transcribe_outputs(path: Path, overwrite: bool) -> tuple[Path, Path]:
    """斷句檔與逐詞檔使用同一組編號，避免只蓋到其中一個。"""
    if overwrite:
        return path, word_subtitle_path(path)
    index = 0
    while True:
        candidate = path if index == 0 else path.with_name(f"{path.stem}({index}){path.suffix}")
        words = word_subtitle_path(candidate)
        if not candidate.exists() and not words.exists():
            return candidate, words
        index += 1


def match_model(text: str) -> str | None:
    raw = (text or "").strip()
    if not raw:
        return None
    for code, label in WHISPER_MODELS:
        if raw == label or raw == code:
            return code
    candidate = Path(raw).expanduser()
    if candidate.exists():
        return str(candidate)
    if _MODEL_ID.fullmatch(raw):
        return raw
    return None


def transcribe_repo(model_size: str) -> str | None:
    """Whisper 以外的 Cohere Transcribe 2 模型。回傳 Hugging Face 名稱或本機資料夾。"""
    raw = (model_size or "").strip().strip('"')
    if not raw:
        return None
    path = Path(raw).expanduser()
    if path.exists() and path.name.lower().startswith("cohere-transcribe"):
        return str(path)
    key = raw.replace("\\", "/")
    leaf = key.split("/")[-1].lower()
    if leaf in _TRANSCRIBE_REPOS and "/" not in key:
        return _TRANSCRIBE_REPOS[leaf]
    if leaf.startswith("cohere-transcribe"):
        return key if "/" in key else "CohereLabs/" + leaf
    return None


def is_cohere_transcribe(model_size: str) -> bool:
    return transcribe_repo(model_size) is not None


def language_label(code: str, pairs: list[tuple[str, str]]) -> str:
    for item, label in pairs:
        if item.lower() == code.lower():
            return label
    return code


def _file_lang(code: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", code).strip("-")
    return cleaned or "lang"


@dataclass
class DownloadResult:
    title: str
    folder: Path
    mp4: Path | None = None
    mp3: Path | None = None


def safe_title(title: str, limit: int = 80) -> str:
    cleaned = _INVALID.sub(" ", title or "")
    cleaned = cleaned.replace("%", "％")
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(". ")
    if not cleaned:
        cleaned = "untitled"
    return cleaned[:limit].rstrip(". ") or "untitled"


def ffmpeg_exe() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def open_folder(path: Path) -> None:
    target = Path(path)
    if target.is_file():
        target = target.parent
    target.mkdir(parents=True, exist_ok=True)
    os.startfile(target)  # type: ignore[attr-defined]


def _check_stop(stop_event: threading.Event | None) -> None:
    if stop_event is not None and stop_event.is_set():
        raise JobStopped("已停止")


def _emit(on_progress, message: str, to_log: bool = True) -> None:
    if on_progress is None:
        return
    try:
        on_progress(message, to_log)
    except TypeError:
        on_progress(message)


def _require(module: str, pip_name: str, feature: str):
    try:
        return __import__(module)
    except ImportError as exc:
        raise RuntimeError(
            f"尚未安裝 {pip_name}，無法使用{feature}。\n"
            "請在專案資料夾執行：pip install -r requirements.txt"
        ) from exc


_YTDLP_LIVE_TITLE_STAMP = re.compile(r" \d{4}-\d{2}-\d{2} \d{2}:\d{2}$")


def _strip_ytdlp_live_stamp(title: str) -> str:
    """讀取直播資訊時，yt-dlp 會在標題後面加上當下時間。檔名不要跟著每次確認而改變。"""
    return _YTDLP_LIVE_TITLE_STAMP.sub("", title or "").strip()


_RECORD_SPAN = re.compile(r"^\d{2}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_")


def _clock_span(started: float, ended: float) -> str:
    start = time.strftime("%H-%M-%S", time.localtime(started))
    end = time.strftime("%H-%M-%S", time.localtime(ended))
    return f"{start}_{end}_"


def prefix_record_span(path: Path | None, started: float, ended: float) -> Path | None:
    """不是從頭錄的檔案，檔名前面加上開始時間_結束時間。"""
    if path is None or not path.is_file() or _RECORD_SPAN.match(path.name):
        return path
    dest = path.with_name(_clock_span(started, ended) + path.name)
    if dest.exists():
        number = 1
        while dest.with_name(f"{dest.stem}({number}){dest.suffix}").exists():
            number += 1
        dest = dest.with_name(f"{dest.stem}({number}){dest.suffix}")
    path.replace(dest)
    return dest


def media_basename(title: str, upload_date: str, channel: str) -> str:
    """YYYYMMDD影片名稱-頻道名稱。"""
    video = safe_title(title, limit=80)
    date = upload_date if re.fullmatch(r"\d{8}", upload_date or "") else ""
    channel_name = safe_title(channel, limit=40)
    suffix = f"-{channel_name}" if channel_name else ""
    if date and video.startswith(date) and (not suffix or video.endswith(suffix)):
        return video
    if date and not video.startswith(date):
        video = f"{date}{video}"
    if suffix and not video.endswith(suffix):
        video = f"{video}{suffix}"
    return video


SITE_YOUTUBE = "youtube"
SITE_TWITCASTING = "twitcasting"
SITE_X = "x"
SITE_OTHER = "other"

_SITE_LABELS = {
    SITE_YOUTUBE: "YouTube",
    SITE_TWITCASTING: "TwitCasting",
    SITE_X: "X",
    SITE_OTHER: "網站",
}
_SITE_COOKIE_DOMAINS = {
    SITE_YOUTUBE: ("youtube.com", "google.com", "youtu.be"),
    SITE_TWITCASTING: ("twitcasting.tv",),
    SITE_X: ("x.com", "twitter.com"),
}
_TWITCASTING_LOGIN_COOKIE_NAMES = {"tc_ss", "tc_id", "tc_u"}


def detect_source_site(url: str) -> str:
    from auth_sync import detect_site_from_url

    site = detect_site_from_url(url)
    if site in {SITE_YOUTUBE, SITE_TWITCASTING, SITE_X}:
        return site
    return SITE_OTHER


def site_label(site: str) -> str:
    return _SITE_LABELS.get(site, "網站")


def _validate_twitcasting_url(url: str, *, allow_channel: bool = False) -> None:
    parsed = urlparse((url or "").strip())
    parts = [part for part in parsed.path.split("/") if part]
    if not parts:
        raise RuntimeError(
            "請貼上 TwitCasting 的單場直播存檔網址（例如 https://twitcasting.tv/實況主/movie/編號）。"
        )
    if len(parts) >= 2 and parts[1].lower() in {"show", "archive"}:
        raise RuntimeError(
            "這是 TwitCasting 的直播清單頁。請先點進單場存檔（網址含 /movie/數字）再貼上網址。"
        )
    if len(parts) == 1:
        if allow_channel:
            return
        raise RuntimeError(
            "這是 TwitCasting 的直播首頁（對應正在開播中的直播）。"
            "目前僅支援下載已結束的直播存檔，請貼上單場存檔網址（含 /movie/數字）。"
        )
    if len(parts) < 3 or parts[1].lower() not in {"movie", "twplayer"} or not parts[2].isdigit():
        raise RuntimeError(
            "不支援這個 TwitCasting 網址格式。請貼上單場直播存檔網址（例如 https://twitcasting.tv/實況主/movie/編號）。"
        )


def _validate_x_url(url: str) -> None:
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if host in {"t.co", "www.t.co"} or host.endswith(".t.co"):
        return
    parts = [part for part in parsed.path.split("/") if part]
    lowered = [part.lower() for part in parts]
    if "spaces" in lowered[:3]:
        raise RuntimeError(
            "這是 X 的音訊 Space。目前只支援 X 影片直播與直播回放，請貼上 https://x.com/i/broadcasts/編號。"
        )
    if len(lowered) >= 3 and lowered[0] == "i" and lowered[1] == "broadcasts" and re.fullmatch(r"\w+", parts[2] or ""):
        return
    if len(lowered) >= 3 and lowered[0] == "i" and lowered[1] == "events" and parts[2].isdigit():
        return
    if len(lowered) >= 3 and lowered[1] in {"status", "statuses"} and parts[2].isdigit():
        return
    if len(lowered) >= 2 and lowered[0] in {"status", "statuses"} and parts[1].isdigit():
        return
    if len(lowered) >= 4 and lowered[0] == "i" and lowered[1] == "web" and lowered[2] == "status" and parts[3].isdigit():
        return
    raise RuntimeError(
        "不支援這個 X 網址。請貼上單場直播或回放（例如 https://x.com/i/broadcasts/編號），"
        "或含有這場直播的貼文網址。"
    )


@dataclass
class VideoInfo:
    title: str
    url: str
    site: str = SITE_OTHER
    is_live: bool = False
    live_status: str = ""
    is_multi_video: bool = False
    entry_count: int = 1
    release_timestamp: float | None = None


LOGIN_CHOICES = (
    ("none", "不使用"),
    ("saved", "已存登入憑證"),
    ("firefox", "Firefox"),
    ("chrome", "Chrome"),
    ("edge", "Edge"),
    ("file", "cookies 檔"),
)


def match_login(text: str) -> str:
    raw = (text or "").strip()
    for key, label in LOGIN_CHOICES:
        if raw == key or raw == label:
            return key
    return "none"


def login_label(login: str) -> str:
    key = match_login(login)
    return dict(LOGIN_CHOICES)[key]


_LOGIN_BROWSERS = {
    "chrome": {
        "process": "chrome.exe",
        "user_data": ("Google", "Chrome", "User Data"),
        "paths": (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ),
    },
    "edge": {
        "process": "msedge.exe",
        "user_data": ("Microsoft", "Edge", "User Data"),
        "paths": (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ),
    },
}
_LOGIN_COOKIE_NAMES = {"SID", "HSID", "SSID", "SAPISID", "APISID", "LOGIN_INFO", "__Secure-1PSID", "__Secure-3PSID"}


def _find_browser(key: str) -> Path:
    spec = _LOGIN_BROWSERS[key]
    candidates = [Path(path) for path in spec["paths"]]
    local = os.environ.get("LOCALAPPDATA", "")
    if key == "chrome" and local:
        candidates.insert(0, Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe")
    for path in candidates:
        if path.is_file():
            return path
    raise RuntimeError(f"找不到 {login_label(key)}。請先安裝，或改選另一個瀏覽器。")


def _browser_user_data(key: str) -> Path:
    local = os.environ.get("LOCALAPPDATA", "")
    return Path(local).joinpath(*_LOGIN_BROWSERS[key]["user_data"])


def _profile_directory(key: str) -> str:
    try:
        import json

        state = json.loads((_browser_user_data(key) / "Local State").read_text(encoding="utf-8"))
        name = str((state.get("profile") or {}).get("last_used") or "")
    except (OSError, ValueError):
        name = ""
    if name and "\\" not in name and "/" not in name and name not in {".", ".."}:
        return name
    return "Default"


def _cookie_matches_site(domain: str, site: str) -> bool:
    targets = _SITE_COOKIE_DOMAINS.get(site)
    if not targets:
        return True
    cleaned = (domain or "").strip().lower().lstrip(".")
    return any(cleaned == target or cleaned.endswith("." + target) for target in targets)


def _has_site_login(cookies: list[dict], site: str) -> bool:
    from auth_sync import has_site_login

    return has_site_login(cookies, site)


def _has_youtube_login(cookies: list[dict]) -> bool:
    return _has_site_login(cookies, SITE_YOUTUBE)


def _write_netscape(cookies: list[dict], path: Path, site: str = SITE_YOUTUBE) -> None:
    lines = ["# Netscape HTTP Cookie File", ""]
    for item in cookies:
        domain = str(item.get("domain") or "")
        if not _cookie_matches_site(domain, site):
            continue
        name = str(item.get("name") or "")
        value = str(item.get("value") or "")
        if not name or any(char in value or char in name for char in "\r\n\t"):
            continue
        host = f"#HttpOnly_{domain}" if item.get("httpOnly") else domain
        flag = "TRUE" if domain.startswith(".") else "FALSE"
        secure = "TRUE" if item.get("secure") else "FALSE"
        expires = item.get("expires") or 0
        expires = "0" if not isinstance(expires, (int, float)) or expires < 0 else str(int(expires))
        cookie_path = str(item.get("path") or "/")
        lines.append("\t".join((host, flag, cookie_path, secure, expires, name, value)))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _validate_cookie_file(path: Path, site: str) -> None:
    if site != SITE_TWITCASTING:
        return
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise RuntimeError(f"無法讀取 cookies 檔：{exc}") from exc
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        if text.startswith("#HttpOnly_"):
            text = text[len("#HttpOnly_"):]
        elif text.startswith("#"):
            continue
        parts = text.split("\t")
        if len(parts) < 7:
            continue
        if _cookie_matches_site(parts[0], SITE_TWITCASTING):
            return
    raise RuntimeError(
        "這份 cookies 檔裡沒有 TwitCasting 的登入資料。"
        "請先在瀏覽器登入 TwitCasting，再匯出包含 twitcasting.tv 的 cookies.txt。"
    )


def _browser_pids(process_name: str) -> set[int]:
    text = subprocess.check_output(
        ["tasklist", "/FI", f"IMAGENAME eq {process_name}", "/FO", "CSV", "/NH"],
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_NO_WINDOW,
    )
    pids = set()
    for line in text.splitlines():
        parts = line.strip().strip('"').split('","')
        if len(parts) >= 2 and parts[1].isdigit():
            pids.add(int(parts[1]))
    return pids


def _copy_open_sqlite(source: Path, dest: Path, process_name: str) -> None:
    """瀏覽器開著時，從它已開啟的資料庫把手複製一份。"""
    import ctypes
    from ctypes import wintypes

    ntdll = ctypes.WinDLL("ntdll")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll.NtQuerySystemInformation.restype = ctypes.c_ulong
    ntdll.NtQueryObject.restype = ctypes.c_ulong
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.DuplicateHandle.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.DuplicateHandle.restype = wintypes.BOOL
    pids = _browser_pids(process_name)
    if not pids:
        raise RuntimeError("瀏覽器目前沒有開著，也讀不到它的登入資料。")
    probe = Path(os.environ.get("TEMP", ".")) / "yt_type_probe.txt"
    probe.write_text("probe", encoding="utf-8")
    probe_handle = int(kernel32.CreateFileW(str(probe), 0x80000000, 7, None, 3, 0, None))
    status = 0xC0000004
    length = 1 << 20
    raw = None
    count = 0
    while status == 0xC0000004 and length < 256 << 20:
        buf = ctypes.create_string_buffer(length)
        needed = ctypes.c_ulong(0)
        status = ntdll.NtQuerySystemInformation(64, buf, length, ctypes.byref(needed))
        if status == 0xC0000004:
            length = max(length * 2, int(needed.value) + 65536)
            continue
        if status != 0:
            kernel32.CloseHandle(probe_handle)
            probe.unlink(missing_ok=True)
            raise RuntimeError("讀不到瀏覽器目前開啟的登入資料。")
        count = int.from_bytes(buf.raw[:8], "little")
        raw = memoryview(buf.raw)
        break
    if raw is None:
        kernel32.CloseHandle(probe_handle)
        probe.unlink(missing_ok=True)
        raise RuntimeError("讀不到瀏覽器目前開啟的登入資料。")
    kind = None
    mine = os.getpid()
    needle = ""
    parts = [part.lower() for part in source.parts]
    for index, part in enumerate(parts):
        if part == "user data":
            needle = "\\".join(parts[index:])
            break
    processes: dict[int, int] = {}
    try:
        for index in range(count):
            off = 16 + index * 40
            pid = int.from_bytes(raw[off + 8 : off + 16], "little")
            handle = int.from_bytes(raw[off + 16 : off + 24], "little")
            if pid == mine and handle == probe_handle:
                kind = int.from_bytes(raw[off + 30 : off + 32], "little")
                break
        if kind is None:
            raise RuntimeError("讀不到瀏覽器目前開啟的登入資料。")
        found = b""
        for index in range(count):
            off = 16 + index * 40
            pid = int.from_bytes(raw[off + 8 : off + 16], "little")
            if pid not in pids:
                continue
            if int.from_bytes(raw[off + 30 : off + 32], "little") != kind:
                continue
            handle_value = int.from_bytes(raw[off + 16 : off + 24], "little")
            if pid not in processes or processes[pid] == 0:
                processes[pid] = int(kernel32.OpenProcess(0x0040, False, pid) or 0)
            process = processes[pid]
            if not process:
                continue
            dup = wintypes.HANDLE()
            ok = kernel32.DuplicateHandle(
                process,
                wintypes.HANDLE(handle_value),
                kernel32.GetCurrentProcess(),
                ctypes.byref(dup),
                0,
                False,
                0x00000002,
            )
            if not ok or not dup.value:
                continue
            size = ctypes.c_ulong(0)
            ntdll.NtQueryObject(dup, 1, None, 0, ctypes.byref(size))
            name = ""
            if size.value:
                name_buf = ctypes.create_string_buffer(size.value + 64)
                if ntdll.NtQueryObject(dup, 1, name_buf, len(name_buf), ctypes.byref(size)) == 0:
                    name_len = int.from_bytes(name_buf.raw[0:2], "little")
                    ptr = int.from_bytes(name_buf.raw[8:16], "little")
                    if ptr and name_len:
                        name = ctypes.wstring_at(ptr, name_len // 2)
            lowered = name.lower()
            if not needle or needle not in lowered or not lowered.endswith("\\cookies"):
                kernel32.CloseHandle(dup)
                continue
            kernel32.SetFilePointer(dup, 0, None, 0)
            chunks = []
            total = 0
            while total < 80 * 1024 * 1024:
                block = ctypes.create_string_buffer(1024 * 1024)
                read = wintypes.DWORD(0)
                good = kernel32.ReadFile(dup, block, len(block), ctypes.byref(read), None)
                if not good or read.value == 0:
                    break
                chunks.append(block.raw[: read.value])
                total += read.value
            kernel32.CloseHandle(dup)
            found = b"".join(chunks)
            break
        if not found.startswith(b"SQLite format 3"):
            raise RuntimeError("讀不到瀏覽器目前開啟的登入資料。")
        dest.write_bytes(found)
    finally:
        kernel32.CloseHandle(probe_handle)
        probe.unlink(missing_ok=True)
        for handle in processes.values():
            if handle:
                kernel32.CloseHandle(handle)


def _copy_sqlite(source: Path, dest: Path, process_name: str) -> None:
    import shutil

    try:
        shutil.copy(source, dest)
    except PermissionError:
        _copy_open_sqlite(source, dest, process_name)


def open_login_browser(login: str, url: str | None = None) -> None:
    """在目前已登入的瀏覽器加一個分頁。"""
    key = match_login(login)
    if key not in _LOGIN_BROWSERS:
        raise RuntimeError("請選擇 Chrome 或 Edge。")
    target = (url or "").strip()
    if not target.startswith(("http://", "https://")):
        target = "https://www.youtube.com/"
    exe = _find_browser(key)
    subprocess.Popen(
        [str(exe), f"--profile-directory={_profile_directory(key)}", target],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _login_stays_in_browser(key: str) -> bool:
    try:
        import json

        state = json.loads((_browser_user_data(key) / "Local State").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool((state.get("os_crypt") or {}).get("app_bound_encrypted_key"))


def _login_unavailable(key: str) -> RuntimeError:
    label = login_label(key)
    return RuntimeError(f"{label} 把登入留在瀏覽器裡，下載程式拿不到這份登入。請改選 Firefox，它可以直接用目前的登入。")


def _chromium_cookie_file(key: str, site: str = SITE_YOUTUBE) -> Path:
    import sqlite3
    import tempfile

    import yt_dlp.cookies as cookies

    spec = _LOGIN_BROWSERS[key]
    if _login_stays_in_browser(key):
        raise _login_unavailable(key)
    original = cookies._open_database_copy

    def opener(database_path, tmpdir):
        database_copy_path = os.path.join(tmpdir, "temporary.sqlite")
        _copy_sqlite(Path(database_path), Path(database_copy_path), spec["process"])
        return sqlite3.connect(database_copy_path).cursor()

    cookies._open_database_copy = opener
    try:
        try:
            jar = cookies.extract_cookies_from_browser(key)
        except Exception as exc:
            raise _login_unavailable(key) from exc
    finally:
        cookies._open_database_copy = original
    rows = [
        {
            "domain": cookie.domain,
            "name": cookie.name,
            "value": cookie.value or "",
            "path": cookie.path,
            "secure": cookie.secure,
            "expires": cookie.expires or 0,
            "httpOnly": bool(getattr(cookie, "has_nonstandard_attr", lambda _name: False)("HttpOnly")),
        }
        for cookie in jar
    ]
    if not _has_site_login(rows, site):
        raise _login_unavailable(key)
    handle, name = tempfile.mkstemp(prefix="yt_login_", suffix=".txt")
    os.close(handle)
    path = Path(name)
    try:
        _write_netscape(rows, path, site=site)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path


def _reraise_download(
    exc: Exception,
    site: str = SITE_OTHER,
    login: str = "none",
    cookie_invalid: bool = False,
) -> None:
    if is_stopped(exc):
        raise
    msg = str(exc)
    lowered = msg.lower()
    if "Could not copy Chrome cookie database" in msg:
        raise RuntimeError("讀不到瀏覽器的登入狀態。請完全關閉瀏覽器後再試。") from exc
    if site == SITE_TWITCASTING:
        if "protected by a password" in lowered:
            raise RuntimeError(
                "這場 TwitCasting 存檔設有合言葉／密碼保護，目前版本尚未支援密碼輸入。"
            ) from exc
        if "is not currently live" in lowered or "usernotlive" in lowered:
            raise RuntimeError(
                "這位實況主目前沒有在直播，或請貼上已結束的單場存檔網址（含 /movie/數字）。"
            ) from exc
        if (
            "failed to get m3u8 playlist" in lowered
            or "login" in lowered
            or "sign in" in lowered
            or "authentication" in lowered
        ):
            login_key = match_login(login)
            if login_key == "saved":
                from auth_sync import saved_cookie_path

                if saved_cookie_path(site) is None:
                    raise RuntimeError(
                        "TwitCasting 直播存檔需要登入才能下載。"
                        "請點「管理登入憑證」同步或匯入 TwitCasting 登入。"
                    ) from exc
                raise RuntimeError(
                    "抓不到 TwitCasting 影片串流。已存的 TwitCasting 登入憑證可能已過期，或該帳號沒有觀看權限。"
                    "請點「管理登入憑證」重新同步或匯入一次。"
                ) from exc
            if login_key == "none":
                raise RuntimeError(
                    "TwitCasting 直播存檔需要登入才能下載。"
                    "請點「管理登入憑證」同步或匯入 TwitCasting 登入。"
                ) from exc
            raise RuntimeError(
                "抓不到 TwitCasting 影片串流。目前的登入狀態可能已過期、尚未登入 TwitCasting，或該帳號沒有觀看此存檔的權限。"
                "請點「管理登入憑證」更新登入憑證。"
            ) from exc
        if "http error 403" in lowered or "http error 401" in lowered:
            raise RuntimeError(
                "TwitCasting 拒絕存取（401/403）。請確認登入憑證有效且該帳號有觀看權限，或點「管理登入憑證」重新同步。"
            ) from exc
    if site == SITE_X:
        if "broadcast is no longer available" in lowered:
            raise RuntimeError("這場 X 直播已結束，而且沒有開放回放。") from exc
        if "has not yet started" in lowered or "scheduled to start" in lowered:
            raise RuntimeError("這場 X 直播還沒開始。請等開播後再貼上同一個網址。") from exc
        if "not available from your location" in lowered or "geo restricted" in lowered:
            raise RuntimeError("這場 X 直播在你的地區無法觀看。") from exc
        if "unsupported url" in lowered:
            raise RuntimeError(
                "不支援這個 X 網址。請貼上單場直播或回放（例如 https://x.com/i/broadcasts/編號）。"
            ) from exc
        if "guest token" in lowered or "rate limit" in lowered or "http error 429" in lowered:
            raise RuntimeError(
                "X 暫時拒絕訪客存取。請稍後再試，或點「管理憑證」同步 X 登入後再下載。"
            ) from exc
        if (
            "sign in" in lowered
            or "not authorized" in lowered
            or "login required" in lowered
            or "http error 401" in lowered
            or "http error 403" in lowered
        ):
            from auth_sync import saved_cookie_path

            has_saved = match_login(login) == "saved" and saved_cookie_path(SITE_X) is not None
            if has_saved:
                raise RuntimeError(
                    "X 拒絕存取這場直播。已存的 X 登入可能已過期，或這個帳號沒有觀看權限。"
                    "請點「管理憑證」重新同步 X 登入。"
                ) from exc
            raise RuntimeError(
                "X 拒絕存取這場直播。若這是限定觀看，請點「管理憑證」同步 X（Twitter）登入後再試。"
            ) from exc
    if site == SITE_YOUTUBE:
        if (
            cookie_invalid
            or "members-only" in lowered
            or "join this channel" in lowered
            or "channel's members" in lowered
            or "members on level" in lowered
            or "sign in to confirm" in lowered
            or "private video" in lowered
            or "cookies are no longer valid" in lowered
        ):
            login_key = match_login(login)
            has_saved = False
            if login_key == "saved":
                from auth_sync import saved_cookie_path

                has_saved = saved_cookie_path(SITE_YOUTUBE) is not None
            if login_key == "none" or (login_key == "saved" and not has_saved):
                raise RuntimeError(
                    "這是 YouTube 會員限定或需要登入的影片。"
                    "請點「管理登入憑證」同步已加入該頻道會員的瀏覽器 YouTube 登入狀態。"
                ) from exc
            raise RuntimeError(
                "無法存取這部 YouTube 會員限定／需登入影片。\n"
                "可能原因：已存的 YouTube 憑證已被瀏覽器自動輪換失效（或是舊版擴充同步缺少完整 Cookie），"
                "或該帳號沒有對應的頻道會員等級權限。\n"
                "請點「管理登入憑證」→ 確認擴充已更新為最新版 → 回到瀏覽器按一次「同步 YouTube」，同步完後立刻按「開始下載」。"
            ) from exc
    raise


class _YdlLogger:
    """靜音接收 yt-dlp 訊息，只攔截關鍵登入失效警告回報給介面。"""

    def __init__(self, on_progress=None, site: str = SITE_OTHER):
        self.on_progress = on_progress
        self.site = site
        self.cookie_invalid = False

    def debug(self, msg: str) -> None:
        return

    def info(self, msg: str) -> None:
        return

    def warning(self, msg: str) -> None:
        lowered = (msg or "").lower()
        if "cookies are no longer valid" in lowered and not self.cookie_invalid:
            self.cookie_invalid = True
            if self.on_progress is not None and self.site == SITE_YOUTUBE:
                _emit(
                    self.on_progress,
                    "提示：已存的 YouTube 憑證已被瀏覽器自動輪換失效；若要下載會員限定影片，請點「管理登入憑證」重新同步一次 YouTube。",
                )

    def error(self, msg: str) -> None:
        return


def _apply_js_runtime(opts: dict, site: str) -> None:
    if site in {SITE_TWITCASTING, SITE_X}:
        return
    runtimes: dict[str, dict[str, str]] = {}
    for name, binary in (("deno", "deno"), ("node", "node"), ("bun", "bun"), ("quickjs", "qjs")):
        found = shutil.which(binary)
        if found:
            runtimes[name] = {"path": found}
    if runtimes:
        opts["js_runtimes"] = runtimes
        opts["remote_components"] = {"ejs:github"}


def _use_login(opts: dict, login: str, cookie_file: str | None, url: str = "") -> Path | None:
    key = match_login(login)
    if key == "none":
        return None
    site = detect_source_site(url) if url else SITE_YOUTUBE
    if key == "saved":
        import tempfile
        from auth_sync import saved_cookie_path

        path = saved_cookie_path(site)
        if path is None:
            return None
        # 複製到暫存檔再交給 yt-dlp，避免 yt-dlp 結束時覆寫原始憑證檔
        handle, temp_name = tempfile.mkstemp(prefix=f"saved_{site}_", suffix=".txt")
        os.close(handle)
        temp_path = Path(temp_name)
        try:
            shutil.copy2(path, temp_path)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
        opts["cookiefile"] = str(temp_path)
        return temp_path
    if key == "file":
        path = Path((cookie_file or "").strip().strip('"'))
        if not path.is_file():
            raise RuntimeError("找不到 cookies 檔。請選擇從瀏覽器匯出的 cookies.txt。")
        _validate_cookie_file(path, site)
        opts["cookiefile"] = str(path)
        return None
    if key in _LOGIN_BROWSERS:
        path = _chromium_cookie_file(key, site=site)
        opts["cookiefile"] = str(path)
        return path
    opts["cookiesfrombrowser"] = (key,)
    return None


def _is_waiting_live_error(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    return (
        "usernotlive" in name
        or "has not yet started" in msg
        or "scheduled to start" in msg
        or "is not currently live" in msg
        or "usernotlive" in msg
    )


def live_phase(info: VideoInfo) -> str:
    """waiting：還沒開播。live：正在播。ended：已結束。vod：一般影片。"""
    status = (info.live_status or "").lower()
    if info.is_live or status == "is_live":
        return "live"
    if status in {"is_upcoming", "upcoming"}:
        return "waiting"
    if status in {"was_live", "post_live"}:
        return "ended"
    return "vod"


def probe_video(
    url: str,
    login: str = "none",
    cookie_file: str | None = None,
    on_progress=None,
    *,
    for_record: bool = False,
) -> VideoInfo:
    import yt_dlp

    site = detect_source_site(url)
    if site == SITE_TWITCASTING:
        _validate_twitcasting_url(url, allow_channel=for_record)
    elif site == SITE_X:
        _validate_x_url(url)

    ydl_logger = _YdlLogger(on_progress, site=site)
    opts = {
        "quiet": True,
        "no_warnings": False,
        "logger": ydl_logger,
        "ffmpeg_location": ffmpeg_exe(),
        "noplaylist": True,
        "socket_timeout": 30,
        "skip_download": True,
        "ignore_no_formats_error": True,
    }
    if site != SITE_TWITCASTING:
        opts["playlist_items"] = "1"
    _apply_js_runtime(opts, site)
    cookie_tmp = _use_login(opts, login, cookie_file, url=url)
    try:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            if for_record and _is_waiting_live_error(exc):
                return VideoInfo(title="", url=url, site=site, is_live=False, live_status="is_upcoming")
            _reraise_download(exc, site=site, login=login, cookie_invalid=ydl_logger.cookie_invalid)
        if not isinstance(info, dict):
            raise RuntimeError("無法取得影片資訊。")
        is_multi_video = False
        entry_count = 1
        info_type = info.get("_type")
        if info_type == "multi_video":
            entries = [item for item in (info.get("entries") or []) if item]
            if not entries:
                raise RuntimeError("這場直播存檔沒有可下載的分段影片。")
            entry_count = len(entries)
            is_multi_video = entry_count > 1
            if not info.get("title"):
                info = entries[0]
        elif info_type == "playlist":
            entries = [item for item in (info.get("entries") or []) if item]
            if not entries:
                raise RuntimeError("這個清單裡沒有可下載的影片。")
            info = entries[0]
        live_status = str(info.get("live_status") or "")
        is_live = bool(info.get("is_live")) or live_status == "is_live"
        if not for_record and site == SITE_X and live_status == "is_upcoming":
            raise RuntimeError("這場 X 直播還沒開始。請等開播後再貼上同一個網址。")
        if not for_record and site == SITE_TWITCASTING and is_live:
            raise RuntimeError(
                "這場 TwitCasting 目前正在直播中。現階段僅支援下載已結束的直播存檔，請等直播結束並轉為存檔後再試。"
            )
        release_at = info.get("release_timestamp")
        try:
            release_timestamp = float(release_at) if release_at else None
        except (TypeError, ValueError):
            release_timestamp = None
        upload_date = str(info.get("upload_date") or "")
        if not re.fullmatch(r"\d{8}", upload_date):
            timestamp = info.get("timestamp") or info.get("release_timestamp")
            upload_date = time.strftime("%Y%m%d", time.localtime(timestamp)) if timestamp else ""
        channel = (
            info.get("channel")
            or info.get("uploader")
            or info.get("creator")
            or info.get("uploader_id")
            or ""
        )
        title = media_basename(_strip_ytdlp_live_stamp(str(info.get("title") or "video")), upload_date, str(channel))
        webpage = str(info.get("webpage_url") or url).strip()
        return VideoInfo(
            title=title,
            url=webpage,
            site=site,
            is_live=is_live,
            live_status=live_status,
            is_multi_video=is_multi_video,
            entry_count=entry_count,
            release_timestamp=release_timestamp,
        )
    finally:
        if cookie_tmp is not None:
            cookie_tmp.unlink(missing_ok=True)


def probe_title(url: str) -> str:
    return probe_video(url).title


def _output_folder(base_dir: Path, title: str) -> Path:
    folder = Path(base_dir) / safe_title(title, limit=140)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _find_fresh(folder: Path, ext: str, started_at: float) -> Path | None:
    files = [
        path
        for path in folder.glob(f"*{ext}")
        if path.is_file() and not path.name.endswith(".part") and path.stat().st_mtime >= started_at - 2
    ]
    if not files:
        return None
    return max(files, key=lambda path: path.stat().st_mtime)


VIDEO_QUALITY_CHOICES = (
    ("best", "最高"),
    ("1080", "1080p"),
    ("720", "720p"),
    ("480", "480p"),
)


def match_video_quality(text: str) -> str:
    raw = (text or "").strip()
    for key, label in VIDEO_QUALITY_CHOICES:
        if raw == key or raw == label:
            return key
    return "best"


def _mp4_format(quality: str) -> str:
    height = {"1080": 1080, "720": 720, "480": 480}.get(quality)
    if not height:
        return (
            "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
            "bestvideo+bestaudio/"
            "best[ext=mp4]/"
            "best/"
            "bestvideo*+bestaudio/"
            "best*"
        )
    cap = f"[height<={height}]"
    return (
        f"bestvideo[ext=mp4]{cap}+bestaudio[ext=m4a]/"
        f"bestvideo{cap}+bestaudio/"
        f"best[ext=mp4]{cap}/"
        f"best{cap}/"
        f"bestvideo+bestaudio/"
        f"best/"
        f"bestvideo*+bestaudio/"
        f"best*"
    )


def _start_ffmpeg_hls_watcher(
    watch_dir: Path,
    started: float,
    kind: str,
    on_progress,
) -> threading.Event:
    done = threading.Event()

    def watch():
        last_bytes = -1
        while not done.wait(1.5):
            total = 0
            try:
                for path in watch_dir.iterdir():
                    if not path.is_file():
                        continue
                    if not (path.name.endswith(".part") or path.name.endswith(".mp4")):
                        continue
                    stat = path.stat()
                    if stat.st_mtime >= started - 2:
                        total += stat.st_size
            except OSError:
                continue
            if total > 0 and total != last_bytes:
                last_bytes = total
                mb = total / (1024 * 1024)
                _emit(on_progress, f"{kind} 下載中（ffmpeg 串流，已寫入 {mb:.1f} MB）", False)

    threading.Thread(target=watch, daemon=True).start()
    return done


def _is_ffmpeg_process(name: str) -> bool:
    """imageio 內附的執行檔叫 ffmpeg-win-x86_64-v9.0.2.exe，不是 ffmpeg.exe。"""
    stem = Path(name).name.lower()
    if stem.endswith(".exe"):
        stem = stem[:-4]
    return stem == "ffmpeg" or stem.startswith("ffmpeg-")


def _ffmpeg_descendant_pids() -> list[int]:
    """目前這個程式底下的 ffmpeg。暫停錄製時要把串流程序一起停住。"""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap == wintypes.HANDLE(-1).value:
        return []
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    children: dict[int, list[tuple[int, str]]] = {}
    try:
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            children.setdefault(int(entry.th32ParentProcessID), []).append(
                (int(entry.th32ProcessID), entry.szExeFile)
            )
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    found: list[int] = []
    pending = [os.getpid()]
    seen = set(pending)
    while pending:
        parent = pending.pop()
        for pid, name in children.get(parent, []):
            if pid in seen:
                continue
            seen.add(pid)
            pending.append(pid)
            if _is_ffmpeg_process(name):
                found.append(pid)
    return found


def _set_process_suspended(pid: int, suspended: bool) -> bool:
    if os.name != "nt":
        return False
    import ctypes

    kernel32 = ctypes.windll.kernel32
    ntdll = ctypes.windll.ntdll
    handle = kernel32.OpenProcess(0x0800, False, pid)
    if not handle:
        return False
    try:
        status = ntdll.NtSuspendProcess(handle) if suspended else ntdll.NtResumeProcess(handle)
        return int(status) == 0
    finally:
        kernel32.CloseHandle(handle)


def _resume_pids(pids: set[int]) -> None:
    for pid in list(pids):
        _set_process_suspended(pid, False)


def _watch_record_stop(stop_event, folder: Path, started: float, on_progress, release_stop: threading.Event, settled: threading.Event) -> None:
    """停止錄製時結束 yt-dlp 叫起來的 ffmpeg，並持續回報等待進度。"""
    announced = False
    noticed = 0.0
    try:
        while not release_stop.is_set():
            if stop_event is not None and stop_event.is_set():
                if not announced:
                    announced = True
                    noticed = time.time()
                    _emit(on_progress, "正在停止錄製。會先結束下載程式，再把已錄的內容合成可播放的 MP4。")
                if not release_stop.is_set():
                    _terminate_ffmpeg_children()
                    size = _folder_media_size(folder, started)
                    waited = max(0, int(time.time() - noticed))
                    _emit(
                        on_progress,
                        f"正在結束下載程式…已錄 {size / (1024 * 1024):.1f} MB，已等待 {waited} 秒",
                        False,
                    )
            if release_stop.wait(0.4):
                break
    finally:
        settled.set()


def _terminate_ffmpeg_children() -> None:
    if os.name != "nt":
        return
    import ctypes

    kernel32 = ctypes.windll.kernel32
    for pid in _ffmpeg_descendant_pids():
        _set_process_suspended(pid, False)
        handle = kernel32.OpenProcess(0x0001, False, pid)
        if handle:
            kernel32.TerminateProcess(handle, 1)
            kernel32.CloseHandle(handle)


def _start_pause_watcher(pause_event: threading.Event | None, stop_event) -> threading.Event:
    done = threading.Event()
    if pause_event is None:
        return done
    suspended: set[int] = set()

    def run() -> None:
        while not done.wait(0.4):
            if stop_event is not None and stop_event.is_set():
                _resume_pids(suspended)
                suspended.clear()
                continue
            if pause_event.is_set():
                for pid in _ffmpeg_descendant_pids():
                    if pid not in suspended and _set_process_suspended(pid, True):
                        suspended.add(pid)
            elif suspended:
                _resume_pids(suspended)
                suspended.clear()
        _resume_pids(suspended)

    threading.Thread(target=run, daemon=True).start()
    return done


def _stream_kinds(path: Path) -> set[str]:
    try:
        proc = subprocess.run(
            [ffmpeg_exe(), "-hide_banner", "-i", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=_NO_WINDOW,
            timeout=20,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return set()
    text = proc.stderr.decode("utf-8", errors="replace")
    kinds: set[str] = set()
    if re.search(r"Stream #\d+:\d+.*: Video:", text):
        kinds.add("video")
    if re.search(r"Stream #\d+:\d+.*: Audio:", text):
        kinds.add("audio")
    return kinds


def _recording_parts(folder: Path, title: str) -> list[Path]:
    found: list[Path] = []
    try:
        paths = list(folder.iterdir())
    except OSError:
        return found
    for path in paths:
        if not path.is_file():
            continue
        name = path.name
        if ".part-Frag" in name or name.endswith(".ytdl"):
            continue
        if not name.endswith(".part"):
            continue
        try:
            if path.stat().st_size <= 0:
                continue
        except OSError:
            continue
        if title and not name.startswith(title):
            continue
        found.append(path)
    return found


def _spare_name(path: Path) -> Path:
    if not path.exists():
        return path
    number = 1
    while True:
        candidate = path.with_name(f"{path.stem}({number}){path.suffix}")
        if not candidate.exists():
            return candidate
        number += 1


def _finalize_recording(folder: Path, title: str, on_progress, started: float | None = None) -> Path | None:
    """把直播中途停止留下的分段，合成一支可以播放的 MP4。"""
    dest = folder / f"{title}.mp4"
    parts = _recording_parts(folder, title)
    if dest.is_file() and dest.stat().st_size > 0:
        fresh = started is None or dest.stat().st_mtime >= started - 2
        if fresh:
            _remove_recording_leftovers(folder, title, dest)
            return dest
        dest = _spare_name(dest)
    if not parts:
        return None
    _emit(on_progress, "正在確認已錄的影像和聲音...")
    video: Path | None = None
    audio: Path | None = None
    both: Path | None = None
    for path in parts:
        try:
            size = path.stat().st_size
        except OSError:
            continue
        _emit(on_progress, f"正在確認片段（{size / (1024 * 1024):.1f} MB）...", False)
        kinds = _stream_kinds(path)
        if "video" in kinds and "audio" in kinds:
            if both is None or size > both.stat().st_size:
                both = path
        elif "video" in kinds:
            if video is None or size > video.stat().st_size:
                video = path
        elif "audio" in kinds:
            if audio is None or size > audio.stat().st_size:
                audio = path
    if video is not None and audio is not None:
        inputs = [video, audio]
    elif both is not None:
        inputs = [both]
    elif video is not None:
        inputs = [video]
    elif audio is not None:
        inputs = [audio]
    else:
        _emit(on_progress, "已錄的片段裡沒有可合成的影像或聲音。")
        return None
    total_bytes = 0
    for item in inputs:
        try:
            total_bytes += item.stat().st_size
        except OSError:
            pass
    _emit(on_progress, "正在把已錄的內容合成可播放的 MP4...")
    cmd = [ffmpeg_exe(), "-y"]
    for item in inputs:
        cmd += ["-i", str(item)]
    cmd += ["-c", "copy", "-movflags", "+faststart", str(dest)]
    log_path = folder / ".finalize.ffmpeg.log"
    try:
        _run_ffmpeg_growing(cmd, dest, total_bytes, on_progress, log_path)
    except Exception as exc:
        dest.unlink(missing_ok=True)
        _emit(on_progress, f"合成 MP4 失敗：{exc}")
        return None
    if not dest.is_file() or dest.stat().st_size <= 0:
        return None
    _remove_recording_leftovers(folder, title, dest)
    _emit(on_progress, f"已合成可播放的 MP4：{dest.name}")
    return dest


def _remove_recording_leftovers(folder: Path, title: str, dest: Path) -> None:
    try:
        paths = list(folder.iterdir())
    except OSError:
        return
    for path in paths:
        if path == dest or not path.is_file():
            continue
        name = path.name
        if title and not name.startswith(title):
            continue
        if name.endswith(".ytdl") or name.endswith(".part") or ".part-Frag" in name:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def _folder_media_size(folder: Path, started: float) -> int:
    total = 0
    try:
        for path in folder.iterdir():
            if not path.is_file():
                continue
            if path.suffix.lower() not in {".mp4", ".mp3", ".part", ".ts", ".mkv", ".m4a"} and not path.name.endswith(".part"):
                continue
            stat = path.stat()
            if stat.st_mtime >= started - 2:
                total += stat.st_size
    except OSError:
        return total
    return total


def _download_one(
    url: str,
    folder: Path,
    title: str,
    kind: str,
    on_progress,
    stop_event,
    quality: str = "best",
    login: str = "none",
    cookie_file: str | None = None,
    is_live: bool = False,
    *,
    recording: bool = False,
    from_start: bool = False,
    pause_event: threading.Event | None = None,
    end_event: threading.Event | None = None,
    assembling: threading.Event | None = None,
    capture_ended: list[float] | None = None,
    started_late: list[bool] | None = None,
) -> Path:
    import yt_dlp

    site = detect_source_site(url)
    started = time.time()
    last_ui = {"t": 0.0}

    def hook(data):
        _check_stop(stop_event)
        if end_event is not None and end_event.is_set():
            raise LiveEnded("直播已結束")
        if pause_event is not None and pause_event.is_set():
            if not last_ui.get("paused"):
                last_ui["paused"] = True
                _emit(on_progress, "已暫停。按繼續會接著錄。")
            while pause_event.is_set():
                _check_stop(stop_event)
                if end_event is not None and end_event.is_set():
                    raise LiveEnded("直播已結束")
                time.sleep(0.3)
            last_ui["paused"] = False
            _emit(on_progress, "繼續錄製。")
        status = data.get("status")
        if status == "downloading":
            now = time.monotonic()
            if now - last_ui["t"] < 0.3:
                return
            last_ui["t"] = now
            percent = (data.get("_percent_str") or "").strip()
            speed = (data.get("_speed_str") or "").strip()
            verb = "錄製中" if recording else "下載中"
            _emit(on_progress, f"{kind} {verb} {percent}  速度 {speed}".strip(), False)
        elif status == "finished":
            _emit(on_progress, f"{kind} 串流下載完成，正在處理檔案...")

    ydl_logger = _YdlLogger(on_progress, site=site)
    opts = {
        "outtmpl": str(folder / f"{title}.%(ext)s"),
        "ffmpeg_location": ffmpeg_exe(),
        "noplaylist": True,
        "windowsfilenames": True,
        "overwrites": True,
        "retries": 10,
        "fragment_retries": 10,
        "socket_timeout": 30,
        "quiet": True,
        "no_warnings": False,
        "logger": ydl_logger,
        "progress_hooks": [hook],
    }
    if from_start:
        opts["live_from_start"] = True
    _apply_js_runtime(opts, site)
    if site == SITE_TWITCASTING:
        # TwitCasting fMP4 HLS 串流中途常有新的 #EXT-X-MAP，需交給 ffmpeg 處理
        opts["hls_prefer_native"] = False
    if site == SITE_X:
        opts["http_headers"] = {"Referer": "https://x.com/", "Origin": "https://x.com"}
        if is_live:
            opts["retries"] = 20
            opts["fragment_retries"] = 20
        else:
            opts["concurrent_fragment_downloads"] = 4
    cookie_tmp = _use_login(opts, login, cookie_file, url=url)
    metadata = {"key": "FFmpegMetadata", "add_metadata": True, "add_chapters": False}
    if kind == "MP4":
        quality = match_video_quality(quality)
        opts["format"] = _mp4_format(quality)
        opts["merge_output_format"] = "mp4"
        opts["postprocessors"] = [metadata]
        ext = ".mp4"
        label = dict(VIDEO_QUALITY_CHOICES)[quality]
    else:
        opts["format"] = "bestaudio/best/bestaudio*"
        opts["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"},
            metadata,
        ]
        ext = ".mp3"

    if recording:
        if kind == "MP4":
            _emit(on_progress, f"開始錄製 MP4（{label}）。直播結束會自動停止。")
        else:
            _emit(on_progress, f"開始錄製 {kind}。直播結束會自動停止。")
    elif kind == "MP4":
        _emit(on_progress, f"開始下載 MP4（{label}）...")
    else:
        _emit(on_progress, f"開始下載 {kind}...")
    watcher_done = None
    if site == SITE_X and is_live and not recording:
        _emit(on_progress, "這場 X 直播正在進行，會從現在錄到結束。要提早結束請按停止。")
    if site == SITE_TWITCASTING and not recording:
        _emit(on_progress, "TwitCasting 串流使用 ffmpeg 下載，長影片需要幾分鐘，請稍候...")
        watcher_done = _start_ffmpeg_hls_watcher(folder, started, kind, on_progress)
    elif site == SITE_TWITCASTING and recording:
        watcher_done = _start_ffmpeg_hls_watcher(folder, started, kind, on_progress)
    pause_done = _start_pause_watcher(pause_event, stop_event)
    release_stop = threading.Event()
    stop_settled = threading.Event()
    if recording:
        threading.Thread(
            target=_watch_record_stop,
            args=(stop_event, folder, started, on_progress, release_stop, stop_settled),
            daemon=True,
        ).start()
    else:
        stop_settled.set()

    def locate() -> Path | None:
        exact = folder / f"{title}{ext}"
        if exact.is_file() and exact.stat().st_size > 0:
            return exact
        fresh = _find_fresh(folder, ext, started)
        if fresh is not None and fresh.stat().st_size > 0:
            return fresh
        candidates: list[Path] = []
        try:
            for path in folder.iterdir():
                if not path.is_file():
                    continue
                stat = path.stat()
                if stat.st_mtime < started - 2 or stat.st_size <= 0:
                    continue
                name = path.name.lower()
                if ext not in name and not name.endswith(".part"):
                    continue
                candidates.append(path)
        except OSError:
            return None
        if not candidates:
            return None
        return max(candidates, key=lambda path: path.stat().st_size)

    def attempt(options) -> None:
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([url])
        except LiveEnded:
            if stop_event is not None and stop_event.is_set():
                raise JobStopped("已停止")
            return
        except Exception as exc:
            user_stopped = stop_event is not None and stop_event.is_set()
            if end_event is not None and end_event.is_set() and not user_stopped:
                return
            if is_stopped(exc) or (recording and user_stopped):
                raise JobStopped("已停止") from exc
            raise

    def finish_recording() -> Path | None:
        if capture_ended is not None and not capture_ended:
            capture_ended.append(time.time())
        release_stop.set()
        stop_settled.wait(timeout=3)
        if assembling is not None:
            assembling.set()
        try:
            return _finalize_recording(folder, title, on_progress, started=started)
        finally:
            if assembling is not None:
                assembling.clear()

    try:
        try:
            attempt(opts)
        except JobStopped:
            raise
        except Exception as exc:
            if from_start and "live-from-start" in str(exc).lower():
                if started_late is not None:
                    started_late.append(True)
                _emit(on_progress, "無法從開頭補錄，改從現在開始錄。檔名會加上開始時間和結束時間。")
                retry_opts = dict(opts)
                retry_opts["live_from_start"] = False
                try:
                    attempt(retry_opts)
                except JobStopped:
                    raise
                except Exception as retry_exc:
                    _reraise_download(retry_exc, site=site, login=login, cookie_invalid=ydl_logger.cookie_invalid)
            elif (
                site == SITE_YOUTUBE
                and "requested format is not available" in str(exc).lower()
            ):
                _emit(on_progress, "預設來源找不到可用格式，改用備用 YouTube 串流來源重試...")
                retry_opts = dict(opts)
                retry_opts["extractor_args"] = {
                    "youtube": {"player_client": ["web_safari", "tv", "tv_downgraded", "mweb", "web"]},
                }
                try:
                    attempt(retry_opts)
                except JobStopped:
                    raise
                except Exception as retry_exc:
                    _reraise_download(retry_exc, site=site, login=login, cookie_invalid=ydl_logger.cookie_invalid)
            else:
                _reraise_download(exc, site=site, login=login, cookie_invalid=ydl_logger.cookie_invalid)

        if recording and stop_event is not None and stop_event.is_set():
            raise JobStopped("已停止")
        found = finish_recording() if recording else locate()
        if found is None or not found.exists():
            found = locate()
        if found is None or not found.exists():
            raise RuntimeError(f"下載結束，但找不到 {kind} 檔案。")
        if recording and end_event is not None and end_event.is_set():
            _emit(on_progress, f"直播已結束，{kind} 完成：{found.name}")
        else:
            _emit(on_progress, f"{kind} 完成：{found.name}")
        return found
    except JobStopped as exc:
        saved = finish_recording() if recording else locate()
        raise JobStopped("已停止", saved) from exc
    finally:
        release_stop.set()
        stop_settled.set()
        pause_done.set()
        if watcher_done is not None:
            watcher_done.set()
        if cookie_tmp is not None:
            cookie_tmp.unlink(missing_ok=True)


def _announce_login(site: str, login: str, on_progress, *, verb: str = "下載") -> None:
    login = match_login(login)
    target_site_label = site_label(site)
    if login == "saved":
        from auth_sync import get_auth_record

        rec = get_auth_record(site)
        if rec.exists:
            suffix = f"（上次更新：{rec.updated_at}）" if rec.updated_at else ""
            _emit(on_progress, f"使用已存的 {target_site_label} 登入憑證{suffix}。")
        else:
            _emit(on_progress, f"尚未儲存 {target_site_label} 登入憑證，將以未登入狀態{verb}。")
    elif login == "file":
        _emit(on_progress, f"使用 cookies 檔的 {target_site_label} 登入狀態。")
    elif login in _LOGIN_BROWSERS:
        _emit(on_progress, f"讀取目前 {login_label(login)} 的登入狀態。")
    elif login != "none":
        _emit(on_progress, f"使用 {login_label(login)} 的 {target_site_label} 登入狀態。")


def _wait_record_controls(stop_event, pause_event, on_progress, hold: dict) -> None:
    _check_stop(stop_event)
    if pause_event is None or not pause_event.is_set():
        if hold.get("paused"):
            hold["paused"] = False
            _emit(on_progress, "繼續錄製。")
        return
    if not hold.get("paused"):
        hold["paused"] = True
        _emit(on_progress, "已暫停。按繼續會接著錄。")
    while pause_event.is_set():
        _check_stop(stop_event)
        time.sleep(0.3)
    hold["paused"] = False
    _emit(on_progress, "繼續錄製。")


def _sleep_record_controls(seconds: float, stop_event, pause_event, on_progress, hold: dict) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        _wait_record_controls(stop_event, pause_event, on_progress, hold)
        time.sleep(0.25)


def _watch_live_end(
    url: str,
    login: str,
    cookie_file: str | None,
    folder: Path,
    started: float,
    end_event: threading.Event,
    stop_event,
    pause_event,
    on_progress,
    done: threading.Event,
    assembling: threading.Event | None = None,
) -> None:
    last_size = -1
    stalled = 0
    announced = False
    while not done.wait(15):
        if stop_event is not None and stop_event.is_set():
            return
        if pause_event is not None and pause_event.is_set():
            stalled = 0
            continue
        try:
            info = probe_video(url, login, cookie_file, for_record=True)
            phase = live_phase(info)
        except Exception as exc:
            msg = str(exc).lower()
            if "no longer available" in msg or "has ended" in msg:
                phase = "ended"
            else:
                continue
        size = _folder_media_size(folder, started)
        if phase == "live":
            stalled = 0
            last_size = size
            continue
        if not announced:
            announced = True
            _emit(on_progress, "偵測到直播已結束，正在把最後一段寫進檔案。")
        if size == last_size:
            stalled += 15
        else:
            stalled = 0
        last_size = size
        if stalled >= 45:
            if assembling is not None and assembling.is_set():
                stalled = 0
                continue
            _emit(on_progress, "直播已結束，停止錄製。")
            end_event.set()
            _terminate_ffmpeg_children()
            return


def record_livestream(
    url: str,
    base_dir: Path,
    want_mp4: bool,
    want_mp3: bool,
    on_progress,
    stop_event: threading.Event | None = None,
    pause_event: threading.Event | None = None,
    video_quality: str = "best",
    login: str = "none",
    cookie_file: str | None = None,
    *,
    from_now: bool = False,
) -> DownloadResult:
    """錄直播。預設從開頭補錄；from_now 為真時只錄按下之後的內容。"""
    if not want_mp4 and not want_mp3:
        raise RuntimeError("請至少勾選 MP4 或 MP3。")
    _check_stop(stop_event)
    site = detect_source_site((url or "").strip())
    login = match_login(login)
    _announce_login(site, login, on_progress, verb="錄製")
    _emit(on_progress, "正在確認直播狀態。若還沒開播，會等到開播才開始寫檔。")

    hold: dict = {}
    noted = ""
    probed: VideoInfo | None = None
    while True:
        _wait_record_controls(stop_event, pause_event, on_progress, hold)
        probed = probe_video(url, login, cookie_file, on_progress=on_progress, for_record=True)
        phase = live_phase(probed)
        if phase == "vod":
            raise RuntimeError("這不是直播網址。一般影片請改用一般下載。")
        if phase == "ended":
            _emit(on_progress, "這場直播已經結束，改下載完整回放。")
            return download_media(
                url,
                base_dir,
                want_mp4,
                want_mp3,
                on_progress,
                stop_event,
                title=probed.title or None,
                source_url=probed.url,
                video_quality=video_quality,
                login=login,
                cookie_file=cookie_file,
                is_multi_video=probed.is_multi_video,
                entry_count=probed.entry_count,
                is_live=False,
                live_status=probed.live_status,
            )
        if phase == "live":
            break
        when = ""
        if probed.release_timestamp and probed.release_timestamp > time.time():
            when = time.strftime("%m/%d %H:%M", time.localtime(probed.release_timestamp))
        message = f"直播還沒開始{f'（預計 {when}）' if when else ''}。開播後才會寫進檔案。"
        if message != noted:
            _emit(on_progress, message)
            noted = message
        else:
            _emit(on_progress, message, False)
        _sleep_record_controls(8, stop_event, pause_event, on_progress, hold)

    assert probed is not None
    title = safe_title(probed.title or "直播", limit=140)
    folder = _output_folder(base_dir, title)
    page_url = probed.url or url.strip()
    _emit(on_progress, f"輸出資料夾：{folder}")
    from_start = site == SITE_YOUTUBE and not from_now
    if from_now and site == SITE_YOUTUBE:
        _emit(on_progress, "直播已開始。只錄從這一刻開始的內容，直到直播結束。檔名會加上開始時間和結束時間。")
    elif from_start:
        _emit(on_progress, "直播已開始。檔案會從這場直播的開頭錄到結束。")
    else:
        _emit(on_progress, "這個網站不能從已經播出的部分補錄。只錄從現在開始的內容，檔名會加上開始時間和結束時間。")

    started = time.time()
    end_event = threading.Event()
    watch_done = threading.Event()
    assembling = threading.Event()
    threading.Thread(
        target=_watch_live_end,
        args=(page_url, login, cookie_file, folder, started, end_event, stop_event, pause_event, on_progress, watch_done, assembling),
        daemon=True,
    ).start()
    result = DownloadResult(title=title, folder=folder)
    capture_ended: list[float] = []
    started_late: list[bool] = []

    def stamp_partial(path: Path | None) -> Path | None:
        if from_start and not started_late:
            return path
        ended = capture_ended[-1] if capture_ended else time.time()
        renamed = prefix_record_span(path, started, ended)
        if renamed is not None and path is not None and renamed != path:
            _emit(on_progress, f"檔名已加上錄製時間：{renamed.name}")
        return renamed

    try:
        try:
            if want_mp4 or want_mp3:
                captured = _download_one(
                    page_url,
                    folder,
                    title,
                    "MP4" if want_mp4 else "MP3",
                    on_progress,
                    stop_event,
                    quality=match_video_quality(video_quality),
                    login=login,
                    cookie_file=cookie_file,
                    is_live=True,
                    recording=True,
                    from_start=from_start,
                    pause_event=pause_event,
                    end_event=end_event,
                    assembling=assembling,
                    capture_ended=capture_ended,
                    started_late=started_late,
                )
                captured = stamp_partial(captured)
                if want_mp4:
                    result.mp4 = captured
                else:
                    result.mp3 = captured
                if stop_event is not None and stop_event.is_set():
                    raise JobStopped("已停止", result.mp4 or result.mp3)
            if want_mp3 and result.mp4 and result.mp4.exists():
                mp3_path = folder / f"{result.mp4.stem}.mp3"
                try:
                    extract_mp3(result.mp4, mp3_path, on_progress, stop_event)
                    result.mp3 = mp3_path
                except JobStopped as exc:
                    raise JobStopped("已停止", result.mp4) from exc
                except Exception as exc:
                    _emit(on_progress, f"影片已錄好，但轉 MP3 失敗：{exc}")
        except JobStopped as exc:
            saved = stamp_partial(exc.output)
            raise JobStopped("已停止", saved) from exc
        if result.mp3 and page_url:
            try:
                write_mp3_comment(result.mp3, page_url)
                _emit(on_progress, "已把來源網址寫進 MP3 詳細資料的註解")
            except Exception as exc:
                _emit(on_progress, f"MP3 已完成，但註解沒寫成：{exc}")
        if result.mp4 and page_url:
            _emit(on_progress, "已把來源網址寫進 MP4 詳細資料的註解")
    finally:
        watch_done.set()
    return result


def _concat_media_files(
    parts: list[Path],
    dest: Path,
    kind: str,
    page_url: str,
    on_progress,
    stop_event,
) -> Path:
    _check_stop(stop_event)
    list_path = dest.parent / f".concat_{os.getpid()}_{int(time.time())}.txt"
    log_path = dest.with_suffix(".concat.ffmpeg.log")
    lines = []
    for part in parts:
        escaped = part.resolve().as_posix().replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    meta_args = ["-metadata", f"comment={page_url}"] if page_url else []
    try:
        if kind == "MP4":
            _emit(on_progress, f"正在合併 {len(parts)} 個分段成完整 MP4...")
            copy_cmd = [
                ffmpeg_exe(), "-y",
                "-f", "concat", "-safe", "0",
                "-i", str(list_path),
                "-c", "copy",
                "-movflags", "+faststart",
                *meta_args,
                str(dest),
            ]
            try:
                _run_ffmpeg(copy_cmd, stop_event, log_path)
            except JobStopped:
                dest.unlink(missing_ok=True)
                raise
            except Exception:
                _emit(on_progress, "分段串流規格不同，改用重新編碼合併 MP4...")
                reencode_cmd = [
                    ffmpeg_exe(), "-y",
                    "-f", "concat", "-safe", "0",
                    "-i", str(list_path),
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                    "-c:a", "aac", "-b:a", "192k",
                    "-movflags", "+faststart",
                    *meta_args,
                    str(dest),
                ]
                try:
                    _run_ffmpeg(reencode_cmd, stop_event, log_path)
                except JobStopped:
                    dest.unlink(missing_ok=True)
                    raise
        else:
            _emit(on_progress, f"正在合併 {len(parts)} 個分段並轉出完整 MP3...")
            base = [
                ffmpeg_exe(), "-y",
                "-f", "concat", "-safe", "0",
                "-i", str(list_path),
                "-vn",
                "-id3v2_version", "3",
                *meta_args,
            ]
            try:
                try:
                    _run_ffmpeg(base + ["-acodec", "libmp3lame", "-q:a", "2", str(dest)], stop_event, log_path)
                except JobStopped:
                    raise
                except Exception:
                    _emit(on_progress, "改用一般 MP3 編碼再試一次...")
                    _run_ffmpeg(base + ["-acodec", "mp3", "-q:a", "2", str(dest)], stop_event, log_path)
            except JobStopped:
                dest.unlink(missing_ok=True)
                raise
        if not dest.exists() or dest.stat().st_size == 0:
            raise RuntimeError(f"分段合併失敗，沒有產生 {kind} 檔案。")
        _emit(on_progress, f"{kind} 完成：{dest.name}")
        return dest
    finally:
        list_path.unlink(missing_ok=True)


def _download_multi(
    url: str,
    folder: Path,
    title: str,
    kind: str,
    on_progress,
    stop_event,
    quality: str = "best",
    login: str = "none",
    cookie_file: str | None = None,
    page_url: str = "",
    expected_count: int = 0,
) -> Path:
    import yt_dlp

    site = detect_source_site(url)
    started = time.time()
    last_ui = {"t": 0.0}
    parts_dir = folder / f".parts_{int(started)}_{os.getpid()}"
    parts_dir.mkdir(parents=True, exist_ok=True)

    def hook(data):
        _check_stop(stop_event)
        info_dict = data.get("info_dict") or {}
        idx = info_dict.get("playlist_index") or info_dict.get("autonumber")
        total = info_dict.get("n_entries") or expected_count
        part_tag = f"（第 {idx}/{total} 段）" if idx and total else (f"（第 {idx} 段）" if idx else "")
        status = data.get("status")
        if status == "downloading":
            now = time.monotonic()
            if now - last_ui["t"] < 0.3:
                return
            last_ui["t"] = now
            percent = (data.get("_percent_str") or "").strip()
            speed = (data.get("_speed_str") or "").strip()
            _emit(on_progress, f"{kind} 分段下載中{part_tag} {percent}  速度 {speed}".strip(), False)
        elif status == "finished":
            _emit(on_progress, f"{kind} 分段下載完成{part_tag}")

    ydl_logger = _YdlLogger(on_progress, site=site)
    opts = {
        "outtmpl": str(parts_dir / "part_%(autonumber)03d.%(ext)s"),
        "ffmpeg_location": ffmpeg_exe(),
        "noplaylist": False,
        "windowsfilenames": True,
        "overwrites": True,
        "retries": 10,
        "fragment_retries": 10,
        "socket_timeout": 30,
        "quiet": True,
        "no_warnings": False,
        "logger": ydl_logger,
        "progress_hooks": [hook],
    }
    _apply_js_runtime(opts, site)
    if site == SITE_TWITCASTING:
        opts["hls_prefer_native"] = False
    cookie_tmp = _use_login(opts, login, cookie_file, url=url)
    if kind == "MP4":
        quality = match_video_quality(quality)
        opts["format"] = _mp4_format(quality)
        opts["merge_output_format"] = "mp4"
        ext = ".mp4"
        label = dict(VIDEO_QUALITY_CHOICES)[quality]
        _emit(on_progress, f"開始逐段下載 MP4（{label}）...")
    else:
        opts["format"] = "bestaudio/best"
        ext = ".mp3"
        _emit(on_progress, "開始逐段下載聲音串流...")

    watcher_done = None
    if site == SITE_TWITCASTING:
        _emit(on_progress, "TwitCasting 串流使用 ffmpeg 下載，長影片需要幾分鐘，請稍候...")
        watcher_done = _start_ffmpeg_hls_watcher(parts_dir, started, kind, on_progress)
    try:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
        except Exception as exc:
            _reraise_download(exc, site=site, login=login, cookie_invalid=ydl_logger.cookie_invalid)

        parts = sorted(
            path
            for path in parts_dir.glob("part_*.*")
            if path.is_file()
            and not path.name.endswith((".part", ".ytdl", ".temp"))
            and path.stat().st_size > 0
        )
        if not parts:
            raise RuntimeError(f"分段下載結束，但找不到任何 {kind} 分段檔案。")

        dest = folder / f"{title}{ext}"
        return _concat_media_files(parts, dest, kind, page_url, on_progress, stop_event)
    finally:
        if watcher_done is not None:
            watcher_done.set()
        if cookie_tmp is not None:
            cookie_tmp.unlink(missing_ok=True)
        shutil.rmtree(parts_dir, ignore_errors=True)


def _run_ffmpeg_growing(cmd: list[str], dest: Path, total_bytes: int, on_progress, log_path: Path) -> None:
    """合成時持續回報已寫入的大小。這個步驟不能被停止訊號中斷。"""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    err = log_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err, creationflags=_NO_WINDOW)
    code = 1
    last_ui = 0.0
    last_size = -1
    still_since = time.monotonic()
    started = time.monotonic()
    try:
        while True:
            try:
                code = proc.wait(timeout=0.4)
                break
            except subprocess.TimeoutExpired:
                pass
            now = time.monotonic()
            try:
                written = dest.stat().st_size if dest.is_file() else 0
            except OSError:
                written = 0
            if written != last_size:
                last_size = written
                still_since = now
            if now - last_ui < 0.8:
                continue
            last_ui = now
            mb = written / (1024 * 1024)
            waited = max(1, int(now - started))
            if total_bytes > 0 and 0 < written < total_bytes:
                pct = max(1, min(99, int(written * 100 / total_bytes)))
                _emit(
                    on_progress,
                    f"正在合成 MP4…{pct}%（{mb:.1f} / {total_bytes / (1024 * 1024):.1f} MB）",
                    False,
                )
            elif written > 0 and now - still_since >= 2:
                _emit(on_progress, f"正在整理 MP4，讓它可以立刻播放…已寫入 {mb:.1f} MB，已進行 {waited} 秒", False)
            else:
                _emit(on_progress, f"正在合成 MP4…已寫入 {mb:.1f} MB，已進行 {waited} 秒", False)
        if code != 0:
            err.flush()
            detail = ""
            try:
                detail = log_path.read_text(encoding="utf-8", errors="replace")[-600:].strip()
            except OSError:
                detail = ""
            raise RuntimeError(detail or f"ffmpeg 結束代碼 {code}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        err.close()
        log_path.unlink(missing_ok=True)


def _run_ffmpeg(cmd: list[str], stop_event, log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    err = log_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err, creationflags=_NO_WINDOW)
    code = 1
    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                proc.kill()
                proc.wait(timeout=10)
                raise JobStopped("已停止")
            try:
                code = proc.wait(timeout=0.4)
            except subprocess.TimeoutExpired:
                continue
            break
        if code != 0:
            err.flush()
            detail = ""
            try:
                detail = log_path.read_text(encoding="utf-8", errors="replace")[-600:].strip()
            except OSError:
                detail = ""
            raise RuntimeError(detail or f"ffmpeg 結束代碼 {code}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        err.close()
        log_path.unlink(missing_ok=True)


def extract_mp3(src: Path, dest: Path, on_progress, stop_event) -> None:
    _emit(on_progress, "正在從 MP4 轉出 MP3...")
    _check_stop(stop_event)
    log_path = dest.with_suffix(".ffmpeg.log")
    base = [ffmpeg_exe(), "-y", "-i", str(src), "-vn", "-map_metadata", "0", "-id3v2_version", "3"]
    try:
        try:
            _run_ffmpeg(base + ["-acodec", "libmp3lame", "-q:a", "2", str(dest)], stop_event, log_path)
        except JobStopped:
            raise
        except Exception:
            _emit(on_progress, "改用一般 MP3 編碼再試一次...")
            _run_ffmpeg(base + ["-acodec", "mp3", "-q:a", "2", str(dest)], stop_event, log_path)
    except JobStopped:
        dest.unlink(missing_ok=True)
        raise
    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError("MP3 轉檔失敗。")
    _emit(on_progress, f"MP3 完成：{dest.name}")


def _synchsafe(size: int) -> bytes:
    return bytes(((size >> 21) & 0x7F, (size >> 14) & 0x7F, (size >> 7) & 0x7F, size & 0x7F))


def _synchsafe_decode(raw: bytes) -> int:
    return (raw[0] << 21) | (raw[1] << 14) | (raw[2] << 7) | raw[3]


def _split_id3(data: bytes) -> tuple[int, list[bytes], bytes]:
    if not data.startswith(b"ID3") or len(data) < 10:
        return 3, [], data
    version = data[3]
    tag_size = _synchsafe_decode(data[6:10])
    tag = data[10:10 + tag_size]
    audio = data[10 + tag_size:]
    synch = version >= 4
    frames: list[bytes] = []
    index = 0
    while index + 10 <= len(tag):
        frame_id = tag[index:index + 4]
        if frame_id == b"\x00\x00\x00\x00":
            break
        if not all(48 <= byte <= 57 or 65 <= byte <= 90 for byte in frame_id):
            break
        raw_size = tag[index + 4:index + 8]
        frame_size = _synchsafe_decode(raw_size) if synch else int.from_bytes(raw_size, "big")
        if frame_size < 0 or index + 10 + frame_size > len(tag):
            break
        frames.append(tag[index:index + 10 + frame_size])
        index += 10 + frame_size
    return version, frames, audio


def _as_id3v23(frame: bytes, version: int) -> bytes:
    if version < 4:
        return frame
    frame_size = _synchsafe_decode(frame[4:8])
    return frame[:4] + frame_size.to_bytes(4, "big") + b"\x00\x00" + frame[10:10 + frame_size]


def write_mp3_comment(path: Path, url: str) -> None:
    """把網址寫進 ID3 的 COMM，Windows 詳細資料的註解才讀得到。"""
    data = path.read_bytes()
    version, frames, audio = _split_id3(data)
    kept = []
    for frame in frames:
        frame_id = frame[:4]
        if frame_id == b"COMM":
            continue
        if frame_id == b"TXXX" and b"comment\x00" in frame:
            continue
        kept.append(_as_id3v23(frame, version))
    # 語言碼用 xxx，Windows 詳細資料才會顯示這則註解。
    payload = b"\x01xxx\xff\xfe\x00\x00" + url.encode("utf-16-le")
    comment = b"COMM" + len(payload).to_bytes(4, "big") + b"\x00\x00" + payload
    body = b"".join(kept) + comment
    blob = b"ID3\x03\x00\x00" + _synchsafe(len(body)) + body + audio
    temp = path.with_suffix(path.suffix + ".tag")
    temp.write_bytes(blob)
    temp.replace(path)


def download_media(
    url: str,
    base_dir: Path,
    want_mp4: bool,
    want_mp3: bool,
    on_progress,
    stop_event: threading.Event | None = None,
    reuse_mp3: bool = False,
    title: str | None = None,
    source_url: str | None = None,
    video_quality: str = "best",
    login: str = "none",
    cookie_file: str | None = None,
    is_multi_video: bool = False,
    entry_count: int = 1,
    is_live: bool = False,
    live_status: str = "",
) -> DownloadResult:
    if not want_mp4 and not want_mp3:
        raise RuntimeError("請至少勾選 MP4 或 MP3。")

    _check_stop(stop_event)
    page_url = (source_url or url).strip()
    site = detect_source_site(url)
    login = match_login(login)
    _announce_login(site, login, on_progress)
    if not title:
        _emit(on_progress, "正在讀取影片標題...")
        probed = probe_video(url, login, cookie_file, on_progress=on_progress)
        title = probed.title
        page_url = probed.url
        is_multi_video = probed.is_multi_video
        entry_count = probed.entry_count
        is_live = probed.is_live
        live_status = probed.live_status
    title = safe_title(title, limit=140)
    folder = _output_folder(base_dir, title)
    _emit(on_progress, f"輸出資料夾：{folder}")
    if is_multi_video:
        _emit(on_progress, f"偵測到多段直播存檔（共 {entry_count} 段），將逐段下載並自動合併。")
    if site == SITE_X and not is_live and live_status == "was_live":
        _emit(on_progress, "這是 X 直播回放，將下載完整存檔。")
    result = DownloadResult(title=title, folder=folder)

    if want_mp4:
        if is_multi_video:
            result.mp4 = _download_multi(
                url, folder, title, "MP4", on_progress, stop_event,
                quality=match_video_quality(video_quality), login=login, cookie_file=cookie_file,
                page_url=page_url, expected_count=entry_count,
            )
        else:
            result.mp4 = _download_one(
                url, folder, title, "MP4", on_progress, stop_event,
                quality=match_video_quality(video_quality), login=login, cookie_file=cookie_file,
                is_live=is_live,
            )

    if want_mp3:
        mp3_path = folder / f"{title}.mp3"
        if reuse_mp3 and mp3_path.exists() and mp3_path.stat().st_size > 0:
            _emit(on_progress, f"已有 MP3，直接使用：{mp3_path.name}")
            result.mp3 = mp3_path
        elif result.mp4 and result.mp4.exists():
            try:
                extract_mp3(result.mp4, mp3_path, on_progress, stop_event)
                result.mp3 = mp3_path
            except JobStopped:
                raise
            except Exception as exc:
                _emit(on_progress, f"從影片轉 MP3 失敗，改為另外下載聲音（{exc}）")
                if is_multi_video:
                    result.mp3 = _download_multi(
                        url, folder, title, "MP3", on_progress, stop_event,
                        login=login, cookie_file=cookie_file,
                        page_url=page_url, expected_count=entry_count,
                    )
                else:
                    result.mp3 = _download_one(
                        url, folder, title, "MP3", on_progress, stop_event, login=login, cookie_file=cookie_file,
                        is_live=is_live,
                    )
        else:
            if is_multi_video:
                result.mp3 = _download_multi(
                    url, folder, title, "MP3", on_progress, stop_event,
                    login=login, cookie_file=cookie_file,
                    page_url=page_url, expected_count=entry_count,
                )
            else:
                result.mp3 = _download_one(
                    url, folder, title, "MP3", on_progress, stop_event, login=login, cookie_file=cookie_file,
                    is_live=is_live,
                )
        if result.mp3 and page_url:
            try:
                write_mp3_comment(result.mp3, page_url)
                _emit(on_progress, "已把來源網址寫進 MP3 詳細資料的註解")
            except Exception as exc:
                _emit(on_progress, f"MP3 已下載，但註解沒寫成：{exc}")

    if result.mp4 and page_url:
        _emit(on_progress, "已把來源網址寫進 MP4 詳細資料的註解")
    return result


def format_ts(seconds: float) -> str:
    if seconds < 0:
        seconds = 0
    total_ms = int(round(seconds * 1000))
    hours, total_ms = divmod(total_ms, 3_600_000)
    minutes, total_ms = divmod(total_ms, 60_000)
    secs, millis = divmod(total_ms, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def parse_ts(raw: str) -> float:
    match = _TS.search(raw)
    if not match:
        raise ValueError(raw)
    hours, minutes, secs, millis = (int(part) for part in match.groups())
    return hours * 3600 + minutes * 60 + secs + millis / 1000


def read_text(path: Path) -> str:
    data = Path(path).read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp950", errors="replace")


def parse_srt(path: Path) -> list[Cue]:
    raw = read_text(path).replace("\r\n", "\n").replace("\r", "\n")
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", raw.strip()):
        lines = block.split("\n")
        if not lines or not any(line.strip() for line in lines):
            continue
        if re.fullmatch(r"\d+", lines[0].strip()) and len(lines) >= 2 and "-->" in lines[1]:
            timing = lines[1]
            body = lines[2:]
        elif "-->" in lines[0]:
            timing = lines[0]
            body = lines[1:]
        else:
            continue
        pieces = timing.split("-->")
        if len(pieces) < 2:
            continue
        try:
            start = parse_ts(pieces[0])
            end = parse_ts(pieces[1])
        except ValueError:
            continue
        text = "\n".join(body).strip()
        if not text:
            continue
        if end <= start:
            end = start + 0.2
        cues.append(Cue(start, end, text))
    return cues


def render_srt(cues: list[Cue], mode: str) -> str:
    blocks: list[str] = []
    for index, cue in enumerate(cues, 1):
        original = cue.text.strip()
        translated = cue.translated.strip()
        if mode == "zh":
            body = translated or original
        elif mode == "bi":
            body = f"{original}\n{translated}" if translated else original
        else:
            body = original
        start = cue.start
        end = cue.end if cue.end > cue.start else cue.start + 0.2
        blocks.append(f"{index}\n{format_ts(start)} --> {format_ts(end)}\n{body}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def write_srt(path: Path, cues: list[Cue], mode: str = "original") -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(render_srt(cues, mode), encoding="utf-8-sig", newline="\r\n")
    temp.replace(path)


def runtime_dir() -> Path:
    import sys

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(name: str) -> Path:
    import sys

    bases = [Path(__file__).resolve().parent, runtime_dir()]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bases.insert(0, Path(meipass))
    for base in bases:
        candidate = base / name
        if candidate.is_file():
            return candidate
    return bases[0] / name


def local_packages_dir() -> Path | None:
    import sys

    if not getattr(sys, "frozen", False):
        return None
    return runtime_dir() / "py_packages"


def _activate_local_packages() -> None:
    import sys

    folder = local_packages_dir()
    if folder is None or not folder.is_dir():
        return
    text = str(folder)
    if text not in sys.path:
        sys.path.insert(0, text)


_DLL_DIR_HANDLES: dict[str, object] = {}


def _register_dll_dir(folder_s: str) -> None:
    key = folder_s.lower()
    if key in _DLL_DIR_HANDLES:
        return
    try:
        handle = os.add_dll_directory(folder_s)
        _DLL_DIR_HANDLES[key] = handle
    except (OSError, AttributeError):
        pass


def _enable_cuda_dlls() -> None:
    """把安裝的 CUDA 程式庫加進搜尋路徑，否則 ctranslate2 找不到 cublas。"""
    import sys

    _activate_local_packages()
    path = os.environ.get("PATH", "")
    known = {item.lower() for item in path.split(os.pathsep) if item}
    for entry in list(sys.path):
        nvidia = Path(entry) / "nvidia"
        if not nvidia.is_dir():
            continue
        for folder in nvidia.glob("*/bin"):
            if not folder.is_dir() or not any(folder.glob("*.dll")):
                continue
            folder_s = str(folder)
            _register_dll_dir(folder_s)
            if folder_s.lower() not in known:
                path = folder_s + os.pathsep + path
                known.add(folder_s.lower())
    os.environ["PATH"] = path


def _enable_torch_dlls() -> None:
    """打包後用 pip --target 安裝的 PyTorch，要先把 torch\\lib 加進 DLL 搜尋路徑。"""
    import sys

    _activate_local_packages()
    path = os.environ.get("PATH", "")
    known = {item.lower() for item in path.split(os.pathsep) if item}
    for entry in list(sys.path):
        folder = Path(entry) / "torch" / "lib"
        if not folder.is_dir():
            continue
        folder_s = str(folder)
        _register_dll_dir(folder_s)
        if folder_s.lower() not in known:
            path = folder_s + os.pathsep + path
            known.add(folder_s.lower())
    os.environ["PATH"] = path


def _whisper_runtime(*, force_cpu: bool = False) -> tuple[str, str]:
    if force_cpu:
        return "cpu", "int8"
    _enable_cuda_dlls()
    if _missing_cuda_libraries():
        return "cpu", "int8"
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0 and ctranslate2.get_supported_compute_types("cuda"):
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", "int8"


def _patch_pyav_open() -> None:
    """faster-whisper 會把 metadata_errors 傳進 av.open；PyAV 19 不收這個參數。"""
    try:
        import av
    except Exception:
        return
    if getattr(av.open, "_yt_metadata_compat", False):
        return
    original = av.open

    def open_compat(*args, **kwargs):
        try:
            return original(*args, **kwargs)
        except TypeError as exc:
            if "metadata_errors" not in kwargs or "metadata_errors" not in str(exc):
                raise
            kwargs.pop("metadata_errors", None)
            return original(*args, **kwargs)

    open_compat._yt_metadata_compat = True
    av.open = open_compat


def _missing_cuda_libraries() -> list[str]:
    import ctypes
    import sys

    if sys.platform != "win32":
        return []
    missing = []
    for name in ("cublas64_12.dll", "cublasLt64_12.dll", "cudnn64_9.dll"):
        try:
            ctypes.WinDLL(name)
        except OSError:
            missing.append(name)
    return missing


def _probe_pip_command(cmd: list[str]) -> bool:
    """實際執行 `--version`，排除 Windows 內建的 Microsoft Store 假捷徑（結束代碼 9009）。"""
    try:
        proc = subprocess.run(
            [*cmd, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and "pip " in (proc.stdout or "").lower()


def _iter_path_executables(name: str) -> list[Path]:
    found: list[Path] = []
    seen: set[str] = set()
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder:
            continue
        candidate = Path(folder.strip('"')) / name
        key = str(candidate).lower()
        if key in seen or not candidate.is_file():
            continue
        seen.add(key)
        found.append(candidate)
    return found


def _pip_command() -> list[str]:
    import sys

    if not getattr(sys, "frozen", False):
        return [sys.executable, "-m", "pip"]

    self_exe = Path(sys.executable).resolve()
    major, minor = sys.version_info[:2]
    candidates: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()

    def add(cmd: list[str]) -> None:
        try:
            if Path(cmd[0]).resolve() == self_exe:
                return
        except OSError:
            pass
        key = tuple(part.lower() for part in cmd)
        if key not in seen:
            seen.add(key)
            candidates.append(cmd)

    # 優先找與打包版同次版本的 Python，避免 C 擴充套件（.pyd）版本不合
    for py_exe in _iter_path_executables("py.exe"):
        add([str(py_exe), f"-{major}.{minor}", "-m", "pip"])

    local_roots = [
        Path(base) / sub
        for base, sub in (
            (os.environ.get("LOCALAPPDATA", ""), Path("Programs") / "Python"),
            (os.environ.get("ProgramFiles", ""), Path(".")),
        )
        if base
    ]
    preferred_dir = f"Python{major}{minor}"
    for root in local_roots:
        exact = root / preferred_dir / "python.exe"
        if exact.is_file():
            add([str(exact), "-m", "pip"])

    for py_exe in _iter_path_executables("py.exe"):
        add([str(py_exe), "-3", "-m", "pip"])

    for exe_name in ("python.exe", "python3.exe"):
        for py_exe in _iter_path_executables(exe_name):
            add([str(py_exe), "-m", "pip"])

    for root in local_roots:
        if not root.is_dir():
            continue
        for folder in sorted(root.glob("Python3*"), reverse=True):
            exe = folder / "python.exe"
            if exe.is_file():
                add([str(exe), "-m", "pip"])

    for cmd in candidates:
        if _probe_pip_command(cmd):
            return cmd

    raise RuntimeError(
        f"找不到可用的 Python（Windows 內建的 Microsoft Store 假捷徑無法使用）。\n"
        f"請先從 python.org 安裝 Python {major}.{minor}（安裝時勾選 Add python.exe to PATH），重開程式後再試。"
    )


def _parse_release_version(text: str) -> tuple[int, ...] | None:
    """只接受純數字正式版號（例如 12.9.2.10），略過 pre-release。"""
    raw = (text or "").strip()
    if not raw:
        return None
    parts: list[int] = []
    for piece in raw.split("."):
        if not piece.isdigit():
            return None
        parts.append(int(piece))
    return tuple(parts)


def _version_ge(found: tuple[int, ...], minimum: tuple[int, ...]) -> bool:
    width = max(len(found), len(minimum))
    return found + (0,) * (width - len(found)) >= minimum + (0,) * (width - len(minimum))


def _resolve_pypi_wheel(package: str, minimum: tuple[int, ...]) -> tuple[str, str, str, int, str]:
    """從 PyPI 挑選符合最低版本需求的最新 Windows 64-bit wheel。"""
    import requests

    url = f"https://pypi.org/pypi/{package}/json"
    try:
        resp = requests.get(url, timeout=(15, 30), headers={"Accept": "application/json"})
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        raise RuntimeError(f"無法連線到 PyPI 查詢 {package}：{exc}") from exc

    releases = data.get("releases") or {}
    best: tuple[tuple[int, ...], str, dict] | None = None
    for ver_str, files in releases.items():
        ver_tuple = _parse_release_version(ver_str)
        if ver_tuple is None or not _version_ge(ver_tuple, minimum):
            continue
        for item in files or ():
            if item.get("yanked"):
                continue
            if item.get("packagetype") != "bdist_wheel":
                continue
            filename = str(item.get("filename") or "")
            if not filename.lower().endswith("win_amd64.whl"):
                continue
            if best is None or ver_tuple > best[0]:
                best = (ver_tuple, ver_str, item)
            break

    if best is None:
        min_text = ".".join(str(part) for part in minimum)
        raise RuntimeError(f"在 PyPI 找不到 {package} >= {min_text} 的 Windows 程式庫。")

    _, ver_str, item = best
    filename = str(item["filename"])
    dl_url = str(item["url"])
    size = int(item.get("size") or 0)
    sha256 = str((item.get("digests") or {}).get("sha256") or "").lower()
    return ver_str, filename, dl_url, size, sha256


def _extract_wheel(wheel_path: Path, target: Path, stop_event: threading.Event | None = None) -> None:
    import shutil
    import zipfile

    target_root = target.resolve()
    with zipfile.ZipFile(wheel_path, "r") as zf:
        for info in zf.infolist():
            _check_stop(stop_event)
            if info.is_dir():
                continue
            dest = (target_root / info.filename).resolve()
            try:
                dest.relative_to(target_root)
            except ValueError as exc:
                raise RuntimeError(f"套件檔案路徑異常：{info.filename}") from exc
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info, "r") as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
            except PermissionError:
                # 若該 DLL 剛好已被載入且檔案存在，沿用既有檔案
                if not dest.exists():
                    raise


def _download_and_install_wheel(
    package: str,
    minimum: tuple[int, ...],
    target: Path,
    on_progress,
    stop_event: threading.Event | None = None,
) -> None:
    import hashlib
    import requests

    _check_stop(stop_event)
    _emit(on_progress, f"正在查詢 {package} ...")
    ver_str, filename, dl_url, expected_size, expected_sha256 = _resolve_pypi_wheel(package, minimum)
    size_mb = expected_size / (1024 * 1024) if expected_size > 0 else 0.0
    if size_mb > 0:
        _emit(on_progress, f"開始下載 {package} {ver_str}（約 {size_mb:.0f} MB）...")
    else:
        _emit(on_progress, f"開始下載 {package} {ver_str}...")

    target.mkdir(parents=True, exist_ok=True)
    part = target / f".{filename}.part"
    hasher = hashlib.sha256()
    downloaded = 0
    last_report = 0.0
    try:
        with requests.get(dl_url, stream=True, timeout=(15, 60)) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length") or expected_size or 0)
            with open(part, "wb") as handle:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    _check_stop(stop_event)
                    if not chunk:
                        continue
                    handle.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    now = time.monotonic()
                    if now - last_report >= 1.0:
                        last_report = now
                        done_mb = downloaded / (1024 * 1024)
                        if total > 0:
                            total_mb = total / (1024 * 1024)
                            pct = min(100, int(downloaded * 100 / total))
                            _emit(on_progress, f"下載 {package}：{done_mb:.0f} / {total_mb:.0f} MB（{pct}%）", False)
                        else:
                            _emit(on_progress, f"下載 {package}：{done_mb:.0f} MB", False)

        _check_stop(stop_event)
        if expected_sha256 and hasher.hexdigest().lower() != expected_sha256:
            raise RuntimeError(f"{filename} 檔案驗證失敗，下載可能不完整，請重試。")

        _emit(on_progress, f"正在解壓縮 {package} {ver_str} ...")
        _extract_wheel(part, target, stop_event)
        _emit(on_progress, f"已完成 {package} {ver_str}。")
    except JobStopped:
        raise
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"下載或安裝 {package} 失敗：{exc}") from exc
    finally:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass


def _cuda_wheel_specs() -> list[tuple[str, tuple[int, ...]]]:
    missing = set(_missing_cuda_libraries())
    specs: list[tuple[str, tuple[int, ...]]] = []
    need_cublas = not missing or "cublas64_12.dll" in missing or "cublasLt64_12.dll" in missing
    need_cudnn = not missing or "cudnn64_9.dll" in missing
    if need_cublas:
        specs.append(("nvidia-cublas-cu12", (12, 4)))
        specs.append(("nvidia-cuda-nvrtc-cu12", (12, 0)))
    if need_cudnn:
        specs.append(("nvidia-cudnn-cu12", (9, 1)))
    return specs


def _install_cuda_wheels(target: Path, on_progress, stop_event: threading.Event | None = None) -> None:
    """打包版專用：直接從 PyPI 下載 CUDA DLL wheel 解壓到 py_packages，免安裝 Python。"""
    specs = _cuda_wheel_specs()
    names = "、".join(pkg for pkg, _ in specs)
    _emit(on_progress, f"直接下載顯示卡程式庫（免安裝 Python）：{names}")
    for package, minimum in specs:
        _download_and_install_wheel(package, minimum, target, on_progress, stop_event)
    _activate_local_packages()
    _enable_cuda_dlls()


def ensure_runtime() -> int:
    """啟動器使用。缺套件或顯示卡程式庫時直接安裝，成功回傳 0。"""

    def log(message: str, to_log: bool = True):
        print(message, flush=True)

    try:
        for _ in range(2):
            ready = check_whisper_environment()
            for line in ready.lines:
                print(line, flush=True)
            if ready.ok:
                print("環境已就緒。", flush=True)
                return 0
            if not ready.requirement:
                if ready.fix:
                    print(ready.fix, flush=True)
                return 1
            print(f"需要安裝 {ready.requirement}", flush=True)
            install_requirements(ready.requirement, log)
        ready = check_whisper_environment()
        for line in ready.lines:
            print(line, flush=True)
        if ready.ok:
            print("環境已就緒。", flush=True)
            return 0
        if ready.fix:
            print(ready.fix, flush=True)
        return 1
    except Exception as exc:
        print(f"安裝失敗：{exc}", flush=True)
        return 1


def _run_pip(arguments: list[str], on_progress, stop_event: threading.Event | None = None) -> None:
    _check_stop(stop_event)
    cmd = _pip_command() + ["install", "--disable-pip-version-check", *arguments]
    target = local_packages_dir()
    if target is not None:
        target.mkdir(parents=True, exist_ok=True)
        insert_at = cmd.index("install") + 1
        cmd[insert_at:insert_at] = ["--target", str(target)]
    _emit(on_progress, "開始安裝：" + " ".join(cmd))
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=_NO_WINDOW,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    keep = ("collecting", "downloading", "installing", "successfully", "error", "requirement already")
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            _check_stop(stop_event)
            text = line.strip()
            if not text:
                continue
            _emit(on_progress, text, text.lower().startswith(keep) or "error" in text.lower())
        code = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    if stop_event is not None and stop_event.is_set():
        raise JobStopped("已停止")
    if code != 0:
        raise RuntimeError(f"安裝沒有完成（結束代碼 {code}）。請看上面的訊息。")
    _activate_local_packages()
    _enable_cuda_dlls()
    _enable_torch_dlls()


def _install_transcribe_torch(on_progress, stop_event: threading.Event | None = None) -> None:
    """Windows 上 PyPI 的 PyTorch 是 CPU 版。有 NVIDIA 顯示卡時改從 CUDA 12.8 的套件庫安裝。"""
    if _has_nvidia_gpu():
        _emit(on_progress, "偵測到 NVIDIA 顯示卡，安裝可使用顯示卡的 PyTorch。檔案約數 GB。")
        try:
            _run_pip(
                ["--upgrade", "torch", "torchaudio", "--index-url", "https://download.pytorch.org/whl/cu128"],
                on_progress,
                stop_event,
            )
            return
        except RuntimeError as exc:
            _emit(on_progress, f"顯示卡版 PyTorch 沒裝成，改裝 CPU 版。辨識會慢很多。（{exc}）")
    else:
        _emit(on_progress, "沒有偵測到 NVIDIA 顯示卡，安裝 CPU 版 PyTorch。")
    _run_pip(["torch", "torchaudio"], on_progress, stop_event)


def install_requirements(filename: str, on_progress, stop_event: threading.Event | None = None) -> None:
    """安裝 requirements.txt、requirements-gpu.txt 或 requirements-transcribe.txt。打包後的程式會裝到執行檔旁邊的 py_packages。"""
    import sys

    if filename not in {"requirements.txt", "requirements-gpu.txt", "requirements-transcribe.txt"}:
        raise RuntimeError(f"無法安裝這個檔案：{filename}")
    target = local_packages_dir()
    if filename == "requirements-gpu.txt" and target is not None and sys.platform == "win32":
        _install_cuda_wheels(target, on_progress, stop_event)
        _emit(on_progress, "安裝完成。")
        return
    req = resource_path(filename)
    if not req.is_file():
        raise RuntimeError(f"找不到 {filename}")
    _run_pip(["-r", str(req)], on_progress, stop_event)
    if filename == "requirements-transcribe.txt":
        _install_transcribe_torch(on_progress, stop_event)
    _emit(on_progress, "安裝完成。")


def check_whisper_environment() -> EnvReport:
    """辨識開始前確認套件、聲音解碼和顯示卡程式庫。不下載模型。"""
    _activate_local_packages()
    lines: list[str] = []
    missing_packages: list[str] = []
    for module, pip_name in (
        ("faster_whisper", "faster-whisper"),
        ("ctranslate2", "ctranslate2"),
        ("av", "av"),
        ("imageio_ffmpeg", "imageio-ffmpeg"),
    ):
        try:
            __import__(module)
        except ImportError:
            missing_packages.append(pip_name)
    if missing_packages:
        names = "、".join(missing_packages)
        return EnvReport(
            False,
            [f"缺少套件：{names}"],
            "開始轉字幕時可以選擇現在安裝，或在專案資料夾執行：\npip install -r requirements.txt",
            "requirements.txt",
        )

    _patch_pyav_open()
    import av

    try:
        av.open("__yt_env_check_missing__.wav", mode="r", metadata_errors="ignore")
    except TypeError as exc:
        if "metadata_errors" in str(exc):
            return EnvReport(
                False,
                ["PyAV 無法開啟聲音檔。"],
                "開始轉字幕時可以選擇現在安裝，或在專案資料夾執行：\npip install -U faster-whisper av",
                "requirements.txt",
            )
    except Exception:
        pass
    lines.append("聲音解碼：可用")

    try:
        ffmpeg_exe()
        lines.append("ffmpeg：可用")
    except Exception as exc:
        return EnvReport(
            False,
            lines + [f"找不到 ffmpeg：{exc}"],
            "開始轉字幕時可以選擇現在安裝，或在專案資料夾執行：\npip install -r requirements.txt",
            "requirements.txt",
        )

    import ctranslate2

    _enable_cuda_dlls()
    try:
        gpu_count = int(ctranslate2.get_cuda_device_count() or 0)
    except Exception as exc:
        gpu_count = 0
        lines.append(f"無法確認顯示卡（{exc}），辨識會改用 CPU。")

    if gpu_count <= 0:
        lines.append("沒有 NVIDIA 顯示卡，辨識會使用 CPU，長影片會慢很多。")
        lines.append("環境檢查通過。第一次辨識才會下載你選的模型。")
        return EnvReport(True, lines)

    lines.append(f"NVIDIA 顯示卡：{gpu_count} 張")
    missing_dll = _missing_cuda_libraries()
    if missing_dll:
        names = "、".join(missing_dll)
        lines.append(f"顯示卡程式庫缺少：{names}")
        return EnvReport(
            False,
            lines,
            "這台電腦有 NVIDIA 顯示卡，但 CUDA 程式庫還沒裝好，辨識一開始就會失敗。\n"
            "開始轉字幕時可以選擇現在安裝。顯示卡程式庫約 1GB，需要一些時間。",
            "requirements-gpu.txt",
            can_fallback_cpu=True,
        )
    try:
        kinds = ctranslate2.get_supported_compute_types("cuda")
        lines.append("顯示卡計算：" + "、".join(sorted(kinds)))
    except Exception as exc:
        lines.append(f"顯示卡無法使用：{exc}")
        return EnvReport(
            False,
            lines,
            "開始轉字幕時可以選擇現在安裝顯示卡程式庫。",
            "requirements-gpu.txt",
            can_fallback_cpu=True,
        )
    lines.append("環境檢查通過。第一次辨識才會下載你選的模型。")
    return EnvReport(True, lines)


def _package_version(name: str) -> tuple[int, ...]:
    from importlib.metadata import PackageNotFoundError, version

    try:
        raw = version(name)
    except PackageNotFoundError:
        return ()
    parts: list[int] = []
    for piece in raw.split("."):
        digits = ""
        for char in piece:
            if char.isdigit():
                digits += char
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def _version_at_least(name: str, minimum: tuple[int, ...]) -> bool:
    found = _package_version(name)
    if not found:
        return False
    width = max(len(found), len(minimum))
    padded = found + (0,) * (width - len(found))
    needed = minimum + (0,) * (width - len(minimum))
    return padded >= needed


def _has_nvidia_gpu() -> bool:
    try:
        import ctranslate2

        if int(ctranslate2.get_cuda_device_count() or 0) > 0:
            return True
    except Exception:
        pass
    try:
        proc = subprocess.run(
            ["nvidia-smi", "-L"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and "GPU" in (proc.stdout or "")


_TRANSCRIBE_FIX = (
    "Transcribe 2 需要 PyTorch、torchaudio，以及 transformers 5.27.0 以上。\n"
    "開始轉字幕時可以選擇現在安裝。有 NVIDIA 顯示卡時會安裝顯示卡版 PyTorch，檔案約數 GB。"
)


def check_transcribe_environment() -> EnvReport:
    """Transcribe 2 開始前確認 PyTorch 與 transformers。不下載模型。"""
    _activate_local_packages()
    _enable_torch_dlls()
    missing: list[str] = []
    for module, pip_name in (
        ("torch", "torch"),
        ("torchaudio", "torchaudio"),
        ("transformers", "transformers"),
        ("imageio_ffmpeg", "imageio-ffmpeg"),
    ):
        try:
            __import__(module)
        except (ImportError, OSError):
            missing.append(pip_name)
    if missing:
        return EnvReport(
            False,
            [f"缺少套件：{'、'.join(missing)}"],
            _TRANSCRIBE_FIX,
            "requirements-transcribe.txt",
        )
    if not _version_at_least("transformers", (5, 27)):
        found = ".".join(str(part) for part in _package_version("transformers")) or "未知"
        return EnvReport(
            False,
            [f"transformers 版本為 {found}，Transcribe 2 需要 5.27.0 以上。"],
            _TRANSCRIBE_FIX,
            "requirements-transcribe.txt",
        )

    lines: list[str] = []
    try:
        ffmpeg_exe()
        lines.append("ffmpeg：可用")
    except Exception as exc:
        return EnvReport(
            False,
            [f"找不到 ffmpeg：{exc}"],
            "開始轉字幕時可以選擇現在安裝，或在專案資料夾執行：\npip install -r requirements.txt",
            "requirements.txt",
        )

    import torch

    if torch.cuda.is_available():
        try:
            gpu_name = torch.cuda.get_device_name(0)
        except Exception:
            gpu_name = ""
        lines.append("PyTorch 顯示卡：" + (gpu_name or "可用"))
    else:
        lines.append("PyTorch 會使用 CPU。長影片會慢很多，可優先選 Transcribe 2 Nano。")
        if _has_nvidia_gpu():
            lines.append("這台電腦有 NVIDIA 顯示卡，但目前的 PyTorch 用不到它。")
    lines.append("環境檢查通過。第一次辨識才會下載你選的 Transcribe 2 模型。")
    return EnvReport(True, lines)


def check_speech_environment(model_size: str) -> EnvReport:
    if is_cohere_transcribe(model_size):
        return check_transcribe_environment()
    return check_whisper_environment()


def _load_whisper(model_size: str, on_progress, *, force_cpu: bool = False):
    whisper_mod = _require("faster_whisper", "faster-whisper", "語音轉字幕")
    _patch_pyav_open()
    device, compute = _whisper_runtime(force_cpu=force_cpu)
    attempts = [(device, compute)]
    if device == "cuda":
        attempts.append(("cuda", "int8_float16"))
        attempts.append(("cpu", "int8"))
    last_error: Exception | None = None
    for dev, comp in attempts:
        _emit(on_progress, f"載入模型 {model_size}（{dev} / {comp}）。第一次使用會下載模型，請稍候...")
        try:
            model = whisper_mod.WhisperModel(model_size, device=dev, compute_type=comp)
            return model, dev
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"無法載入 Whisper 模型：{last_error}")


def transcribe_file(
    audio_path: Path,
    srt_path: Path,
    language: str,
    model_size: str,
    initial_prompt: str,
    on_progress,
    stop_event: threading.Event | None = None,
    *,
    force_cpu: bool = False,
) -> Path:
    audio_path = Path(audio_path)
    srt_path = Path(srt_path)
    if not audio_path.exists():
        raise RuntimeError(f"找不到聲音檔：{audio_path}")

    model, device = _load_whisper(model_size, on_progress, force_cpu=force_cpu)
    _check_stop(stop_event)
    _emit(on_progress, "開始辨識。長影片會很久，畫面會跟著目前時間更新。")
    beam_size = 5 if device == "cuda" else 1
    kwargs = {
        "language": language or None,
        "initial_prompt": initial_prompt.strip() or None,
        "vad_filter": True,
        "beam_size": beam_size,
        "condition_on_previous_text": False,
    }
    try:
        segments, info = model.transcribe(str(audio_path), **kwargs)
    except Exception as exc:
        _emit(on_progress, f"語音活動偵測無法使用，改為直接辨識（{exc}）")
        kwargs["vad_filter"] = False
        segments, info = model.transcribe(str(audio_path), **kwargs)

    cues: list[Cue] = []
    announced = False
    try:
        for segment in segments:
            _check_stop(stop_event)
            if not announced:
                probability = getattr(info, "language_probability", 0) or 0
                duration = getattr(info, "duration", 0) or 0
                _emit(
                    on_progress,
                    f"語言：{getattr(info, 'language', language) or '自動'}（信心 {probability:.0%}），"
                    f"長度約 {duration / 60:.1f} 分鐘",
                )
                announced = True
            text = (segment.text or "").strip()
            if not text:
                continue
            end = segment.end if segment.end > segment.start else segment.start + 0.2
            cues.append(Cue(segment.start, end, text))
            _emit(on_progress, f"{format_ts(end)}  {text}", False)
            if len(cues) == 1 or len(cues) % 20 == 0:
                write_srt(srt_path, cues)
                _emit(on_progress, f"已寫入 {len(cues)} 句到 {srt_path.name}")
    except JobStopped:
        raise JobStopped("已停止", srt_path if cues else None) from None
    finally:
        if cues:
            write_srt(srt_path, cues)
    if not cues:
        raise RuntimeError("沒有辨識到任何文字。")
    _emit(on_progress, f"字幕完成：{srt_path}")
    return srt_path


def _mostly_cjk(text: str) -> bool:
    letters = [
        char
        for char in text
        if not char.isspace() and char not in _STICK_BEFORE and char not in _STICK_AFTER
    ]
    if not letters:
        return False
    cjk = 0
    for char in letters:
        code = ord(char)
        if 0x3040 <= code <= 0x30FF or 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
            cjk += 1
    return cjk * 2 >= len(letters)


def _use_cjk_join(language: str | None, sample: str) -> bool:
    if language in {"zh", "ja"}:
        return True
    if language:
        return False
    return _mostly_cjk(sample)


def _join_tokens(tokens: list[str], cjk: bool) -> str:
    cleaned = [token.strip() for token in tokens if token and token.strip()]
    if not cleaned:
        return ""
    if cjk:
        return "".join(cleaned)
    pieces: list[str] = []
    for token in cleaned:
        if pieces and (token[0] in _STICK_BEFORE or pieces[-1][-1] in _STICK_AFTER):
            pieces[-1] += token
        else:
            pieces.append(token)
    return " ".join(pieces)


def _ends_sentence(token: str) -> bool:
    return token.strip().endswith(_SENTENCE_END)


def _is_only_punct(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    for char in stripped:
        code = ord(char)
        if char.isalnum() or 0x3040 <= code <= 0x30FF or 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
            return False
    return True


def _hiragana_token(text: str) -> bool:
    if not text:
        return False
    saw = False
    for char in text:
        if char in "ー〜～":
            continue
        code = ord(char)
        if 0x3040 <= code <= 0x309F:
            saw = True
            continue
        return False
    return saw


def _katakana_char(char: str) -> bool:
    code = ord(char)
    return 0x30A0 <= code <= 0x30FF or char == "ー"


def _cjk_ideograph(char: str) -> bool:
    code = ord(char)
    return 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF


def _token_continues(previous: str, nxt: str) -> bool:
    """下一個詞還黏在上一個詞上。字數滿了也不要從這裡切開。"""
    prev = previous.strip()
    cur = nxt.strip()
    if not prev or not cur or _is_only_punct(prev) or _is_only_punct(cur):
        return False
    if cur[0] in _SMALL_KANA:
        return True
    if _katakana_char(prev[-1]) and _katakana_char(cur[0]) and len(cur) <= _CUE_CHAR_OVERFLOW:
        return True
    last = prev[-1]
    last_code = ord(last)
    if _hiragana_token(cur) and len(cur) <= 8 and (
        _cjk_ideograph(last) or _katakana_char(last) or 0x3040 <= last_code <= 0x309F
    ):
        return True
    return False


def _ends_clause(token: str) -> bool:
    text = token.strip()
    if not text or _is_only_punct(text):
        return False
    if text[-1] in _SENTENCE_END or text.endswith(("、", "，", ",")):
        return True
    if text.endswith(("ってる", "てる", "てた", "ていた", "でいる", "でいた")):
        return False
    if text.endswith(_CLAUSE_SUFFIXES):
        return True
    return text.endswith("て") or text.endswith("で")


def _is_backchannel(text: str) -> bool:
    cleaned = text.strip().strip("。！？!?…、，. ")
    if cleaned in _BACKCHANNELS or cleaned.lower() in _BACKCHANNELS:
        return True
    core = cleaned.replace("ー", "").replace("〜", "").replace("～", "")
    return bool(core) and len(core) <= 6 and set(core) <= set("あいうえおんっ")


def _clause_split(tokens: list[tuple[str, float | None, float | None]], max_chars: int, cjk: bool) -> int | None:
    """往回找最後一個語氣斷點。回傳要先送出的詞數。"""
    best: int | None = None
    for index in range(1, len(tokens)):
        if not _ends_clause(tokens[index - 1][0]):
            continue
        left = _join_tokens([item[0] for item in tokens[:index]], cjk)
        if _CUE_MIN_CLAUSE <= len(left) <= max_chars:
            best = index
    return best


def _peel_continuation(tokens: list[tuple[str, float | None, float | None]], nxt: str) -> int:
    """還黏在下一個詞上的部分留到下一句。0 代表整段都分不開。"""
    index = len(tokens)
    current = nxt
    while index > 0 and _token_continues(tokens[index - 1][0], current):
        current = tokens[index - 1][0]
        index -= 1
    return index


def _dangling_kana(token: str, nxt: str) -> bool:
    text = token.strip()
    cur = nxt.strip()
    if len(text) != 1 or not cur or _is_backchannel(text):
        return False
    kana = _katakana_char(text) or 0x3040 <= ord(text) <= 0x309F
    nxt_kana = _katakana_char(cur[0]) or 0x3040 <= ord(cur[0]) <= 0x309F or cur[0] in _SMALL_KANA
    return kana and nxt_kana


def _split_overflow(
    tokens: list[tuple[str, float | None, float | None]],
    nxt: str,
    max_chars: int,
    cjk: bool,
    force: bool,
) -> int:
    clause = _clause_split(tokens, max_chars, cjk)
    if clause:
        return clause
    peel = _peel_continuation(tokens, nxt)
    if 0 < peel < len(tokens):
        return peel
    if peel == 0 and not force:
        return 0
    if len(tokens) >= 2 and _dangling_kana(tokens[-1][0], nxt):
        return len(tokens) - 1
    return len(tokens)


def _ordered_words(result: dict) -> list[dict]:
    chunks = [item for item in (result.get("chunks") or []) if isinstance(item, dict)]
    extras = [item for item in (result.get("unaligned_words") or []) if isinstance(item, dict)]
    if not extras:
        return chunks
    total = len(chunks) + len(extras)
    slots: list[dict | None] = [None] * total
    for item in extras:
        try:
            index = int(item.get("index"))
        except (TypeError, ValueError):
            index = -1
        if index < 0 or index >= total or slots[index] is not None:
            continue
        slots[index] = {"text": item.get("text") or "", "timestamp": None}
    pending = iter(chunks)
    ordered: list[dict] = []
    for slot in slots:
        if slot is None:
            slot = next(pending, None)
        if slot is not None:
            ordered.append(slot)
    ordered.extend(pending)
    return ordered


def _cues_from_words(words: list[dict], offset: float, language: str | None) -> list[Cue]:
    sample = "".join(str(word.get("text") or "") for word in words)
    cjk = _use_cjk_join(language, sample)
    max_chars = _CUE_MAX_CHARS_CJK if cjk else _CUE_MAX_CHARS_LATIN
    cues: list[Cue] = []
    buf: list[tuple[str, float | None, float | None]] = []

    def flush(count: int | None = None) -> None:
        nonlocal buf
        if count is None:
            count = len(buf)
        chunk = buf[:count]
        buf = buf[count:]
        if not chunk:
            return
        text = _join_tokens([item[0] for item in chunk], cjk)
        start = next((item[1] for item in chunk if item[1] is not None), None)
        end = next((item[2] for item in reversed(chunk) if item[2] is not None), None)
        if not text:
            return
        if start is None:
            start = 0.0
        if end is None or end <= start:
            end = start + 0.2
        if _is_only_punct(text):
            if cues:
                cues[-1].text += text
                cues[-1].end = max(cues[-1].end, offset + end)
            return
        cues.append(Cue(offset + start, offset + end, text))

    for word in words:
        text = str(word.get("text") or "").strip()
        if not text:
            continue
        stamp = word.get("timestamp")
        span: tuple[float, float] | None = None
        if stamp and len(stamp) >= 2:
            try:
                start = float(stamp[0])
                end = float(stamp[1])
            except (TypeError, ValueError):
                start = end = 0.0
            else:
                if end < start:
                    end = start
                span = (start, end)
        if buf:
            buf_end = next((item[2] for item in reversed(buf) if item[2] is not None), None)
            buf_start = next((item[1] for item in buf if item[1] is not None), None)
            gap = span[0] - buf_end if span and buf_end is not None else 0.0
            duration = span[1] - buf_start if span and buf_start is not None else 0.0
            pieces = [item[0] for item in buf]
            prospective = _join_tokens(pieces + [text], cjk)
            hard = False
            if span and buf_end is not None and gap >= 0.8:
                hard = True
            if _ends_sentence(buf[-1][0]) and not _is_only_punct(_join_tokens(pieces, cjk)):
                hard = True
            over_time = duration >= 7.0
            over_chars = len(prospective) > max_chars
            if (
                over_chars
                and cjk
                and _token_continues(buf[-1][0], text)
                and len(prospective) <= max_chars + _CUE_CHAR_OVERFLOW
                and not hard
                and not over_time
            ):
                over_chars = False
            if hard:
                flush()
            elif over_chars or over_time:
                split = _split_overflow(buf, text, max_chars, cjk, force=over_time)
                if split <= 0:
                    pass
                elif split >= len(buf):
                    flush()
                else:
                    flush(split)
        start_t = span[0] if span else None
        end_t = span[1] if span else None
        buf.append((text, start_t, end_t))
    flush()
    return cues


def _slice_end(pos: float, duration: float, quiet_at) -> float:
    remaining = duration - pos
    if remaining <= _SLICE_ONE_SHOT:
        return duration
    region_end = min(duration, pos + _SLICE_MAX)
    region_start = min(pos + 22.0, region_end)
    try:
        cut = float(quiet_at(region_start, region_end))
    except (TypeError, ValueError):
        cut = region_end
    if cut <= pos + 8.0 or cut > pos + _SLICE_MAX + 0.05:
        cut = min(duration, pos + _SLICE_MAX)
    if cut <= pos:
        cut = min(duration, pos + _SLICE_MAX)
    return min(duration, cut)


def _as_text_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(item) for item in value]


def _as_dicts(value) -> list[dict]:
    if isinstance(value, dict):
        return [value]
    if value is None:
        return []
    return [item for item in value if isinstance(item, dict)]


def _batch_get(batch, key: str):
    try:
        return batch[key]
    except Exception:
        return getattr(batch, key, None)


def _cohere_language(language: str, on_progress) -> str | None:
    code = (language or "").strip().lower().replace("_", "-")
    if code.startswith("zh"):
        return "zh"
    if code in _TRANSCRIBE_LANGS:
        return code
    if code and code not in {"auto", "none"}:
        _emit(on_progress, f"Transcribe 2 沒有「{code}」，改為自動判斷語言。")
    return None


def _transcribe_label(repo: str) -> str:
    leaf = repo.replace("\\", "/").split("/")[-1].lower()
    if leaf == "cohere-transcribe-2.0":
        return "Transcribe 2"
    if leaf == "cohere-transcribe-2.0-nano":
        return "Transcribe 2 Nano"
    return leaf


def _is_oom(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "out of memory" in text or ("cuda" in text and "memory" in text)


def _release_cohere() -> None:
    model = _cohere_loaded.pop("model", None)
    _cohere_loaded.pop("processor", None)
    _cohere_loaded.pop("key", None)
    if model is not None:
        del model
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _cuda_dtype(torch_mod):
    try:
        if torch_mod.cuda.is_bf16_supported():
            return torch_mod.bfloat16
    except Exception:
        pass
    return torch_mod.float16


def _load_pretrained(factory, repo: str, dtype):
    try:
        return factory.from_pretrained(repo, dtype=dtype, low_cpu_mem_usage=True)
    except TypeError:
        return factory.from_pretrained(repo, torch_dtype=dtype, low_cpu_mem_usage=True)


def _load_cohere(repo: str, on_progress, *, prefer_cuda: bool = True):
    _enable_torch_dlls()
    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

    attempts: list[tuple[str, object]] = []
    if prefer_cuda and torch.cuda.is_available():
        attempts.append(("cuda", _cuda_dtype(torch)))
    attempts.append(("cpu", torch.float32))
    label = _transcribe_label(repo)
    last_error: Exception | None = None
    with _cohere_lock:
        for device, dtype in attempts:
            key = (repo, device, str(dtype))
            if _cohere_loaded.get("key") == key:
                _emit(on_progress, f"使用已載入的 {label}（{device}）。")
                return _cohere_loaded["model"], _cohere_loaded["processor"], device
            _emit(on_progress, f"載入 {label}（{device}）。第一次使用會下載模型，請稍候...")
            try:
                _release_cohere()
                processor = AutoProcessor.from_pretrained(repo)
                model = _load_pretrained(AutoModelForSpeechSeq2Seq, repo, dtype)
                model = model.to(device)
                model.eval()
                model.requires_grad_(False)
                _cohere_loaded["key"] = key
                _cohere_loaded["model"] = model
                _cohere_loaded["processor"] = processor
                return model, processor, device
            except Exception as exc:
                last_error = exc
                _release_cohere()
                if device == "cuda":
                    _emit(on_progress, f"顯示卡載入失敗，改用 CPU（{exc}）")
                    continue
                break
    raise RuntimeError(f"無法載入 Transcribe 2：{last_error}")


def _wav_duration(path: Path) -> float:
    import wave

    with wave.open(str(path), "rb") as handle:
        if handle.getnchannels() != 1 or handle.getsampwidth() != 2 or handle.getframerate() != 16000:
            raise RuntimeError("轉檔後的 WAV 不是 16 kHz、16-bit 單聲道。")
        frames = handle.getnframes()
    if frames <= 0:
        raise RuntimeError("轉檔後的 WAV 沒有聲音。")
    return frames / 16000.0


def _read_wav_slice(path: Path, start: float, end: float):
    import numpy as np
    import wave

    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate() or 16000
        total = handle.getnframes()
        start_frame = min(total, max(0, int(start * rate)))
        end_frame = min(total, max(start_frame, int(end * rate)))
        handle.setpos(start_frame)
        raw = handle.readframes(end_frame - start_frame)
    if len(raw) < 2:
        return np.zeros(0, dtype=np.float32)
    if len(raw) % 2:
        raw = raw[:-1]
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    return np.ascontiguousarray(data)


def _quietest_time(path: Path, start: float, end: float) -> float:
    import numpy as np

    samples = _read_wav_slice(path, start, end)
    if samples.size < 16:
        return end
    hop = 320
    usable = (samples.size // hop) * hop
    if usable <= 0:
        return end
    frames = samples[:usable].reshape(-1, hop)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    return start + (int(np.argmin(rms)) * hop) / 16000.0


def _render_transcribe_wav(src: Path, dest: Path, on_progress, stop_event) -> None:
    _emit(on_progress, "正在轉成 16 kHz 單聲道，供 Transcribe 2 使用...")
    _check_stop(stop_event)
    log_path = dest.with_suffix(".ffmpeg.log")
    cmd = [
        ffmpeg_exe(),
        "-y",
        "-i",
        str(src),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(dest),
    ]
    try:
        _run_ffmpeg(cmd, stop_event, log_path)
    except JobStopped:
        dest.unlink(missing_ok=True)
        raise
    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError("無法把聲音轉成 WAV。")


def _fallback_cue(texts: list[str], start: float, end: float, language: str | None) -> list[Cue]:
    sample = "".join(texts)
    text = _join_tokens([part.strip() for part in texts if part and part.strip()], _use_cjk_join(language, sample))
    if not text or _is_only_punct(text):
        return []
    if end <= start:
        end = start + 0.2
    return [Cue(start, end, text)]


def _generate_cohere(model, inputs):
    import torch

    moved = inputs.to(model.device, dtype=model.dtype)
    try:
        with torch.inference_mode():
            outputs = model.generate(**moved, return_alignment_logits=True)
    except TypeError as exc:
        if "audio_chunk_index" not in str(exc):
            raise
        payload = {key: moved[key] for key in moved.keys() if key != "audio_chunk_index"}
        with torch.inference_mode():
            outputs = model.generate(**payload, return_alignment_logits=True)
    return outputs, moved


def _words_as_cues(words: list[dict], offset: float) -> list[Cue]:
    """模型給出的每個詞和它自己的時間，不再斷句、也不補前後空白。"""
    cues: list[Cue] = []
    for word in words:
        text = str(word.get("text") or "").strip()
        if not text:
            continue
        stamp = word.get("timestamp")
        if not stamp or len(stamp) < 2:
            if cues:
                cues[-1].text = _append_joined_text(cues[-1].text, text) if not _is_only_punct(text) else cues[-1].text + text
            continue
        try:
            start = float(stamp[0])
            end = float(stamp[1])
        except (TypeError, ValueError):
            continue
        if end < start:
            end = start
        if end <= start:
            end = start + 0.02
        cues.append(Cue(offset + start, offset + end, text))
    return cues


def _cues_for_slice(
    processor, outputs, moved, language: str | None, start: float, end: float,
) -> tuple[list[Cue], list[Cue]]:
    sequences = outputs.sequences if hasattr(outputs, "sequences") else outputs
    texts = _as_text_list(processor.decode(sequences, skip_special_tokens=True))
    alignment = getattr(outputs, "alignment_logits", None)
    if alignment is None:
        return _fallback_cue(texts, start, end, language), []
    try:
        timestamps = processor.align_word_timestamps(
            texts,
            alignment,
            _batch_get(moved, "attention_mask"),
            language=language,
            audio_chunk_index=_batch_get(moved, "audio_chunk_index"),
        )
    except Exception:
        return _fallback_cue(texts, start, end, language), []
    results = _as_dicts(timestamps)
    if len(results) != 1:
        return _fallback_cue(texts, start, end, language), []
    words = _ordered_words(results[0])
    raw = _words_as_cues(words, start) if words else []
    cues = _cues_from_words(words, start, language) if words else []
    if cues:
        return cues, raw
    transcript = str(results[0].get("text") or "").strip()
    return _fallback_cue([transcript] if transcript else texts, start, end, language), raw


def _pad_transcribe_cues(cues: list[Cue], duration: float) -> list[Cue]:
    """只給 Transcribe 系列。Whisper 的段落時間本來就偏長，不要套用。"""
    if not cues:
        return []
    lead_max = _TRANSCRIBE_LEAD
    tail_max = _TRANSCRIBE_TAIL
    share = lead_max + tail_max
    raw = [(max(0.0, cue.start), max(cue.start, cue.end)) for cue in cues]
    padded: list[Cue] = []
    last = len(cues) - 1
    for index, cue in enumerate(cues):
        start, end = raw[index]
        if index == 0:
            lead = min(lead_max, start)
        else:
            gap = start - raw[index - 1][1]
            if gap >= share:
                lead = lead_max
            elif gap <= 0:
                lead = 0.0
            else:
                lead = gap * lead_max / share
        if index == last:
            room = max(0.0, duration - end) if duration > 0 else tail_max
            tail = min(tail_max, room)
        else:
            gap = raw[index + 1][0] - end
            if gap >= share:
                tail = tail_max
            elif gap <= 0:
                tail = 0.0
            else:
                tail = gap * tail_max / share
        new_start = max(0.0, start - lead)
        if padded and new_start < padded[-1].end:
            new_start = padded[-1].end
        new_end = end + tail
        if duration > 0:
            new_end = min(new_end, duration)
        if new_end <= new_start:
            new_end = new_start + 0.2
            if duration > new_start:
                new_end = min(new_end, duration)
        padded.append(Cue(new_start, new_end, cue.text, cue.translated))
    return padded


def _append_joined_text(base: str, extra: str) -> str:
    if _use_cjk_join(None, base + extra):
        return base + extra
    if base[-1:] in _STICK_AFTER or extra[:1] in _STICK_BEFORE:
        return base + extra
    return f"{base} {extra}"


def _is_fragment_tail(previous: str, nxt: str) -> bool:
    """被字數切開的詞尾。應聲和獨立短句不要併。"""
    cur = nxt.strip()
    if not cur or _is_backchannel(cur) or _is_backchannel(previous):
        return False
    # 下一段重聽時，新句子會連同上一個字一起出現，不要再黏一次。
    if cur[0] not in _SMALL_KANA and previous.endswith(cur[0]):
        return False
    if _is_only_punct(cur):
        return True
    if not _token_continues(previous, cur):
        return False
    if cur[0] in _SMALL_KANA:
        return True
    return len(cur) <= 4


def _merge_fragment_tails(cues: list[Cue]) -> None:
    if len(cues) < 2:
        return
    merged: list[Cue] = [cues[0]]
    for cue in cues[1:]:
        prev = merged[-1]
        gap = cue.start - prev.end
        if gap <= _FRAGMENT_GAP and _is_fragment_tail(prev.text, cue.text):
            prev.text = _append_joined_text(prev.text, cue.text.strip())
            prev.end = max(prev.end, cue.end)
            continue
        merged.append(cue)
    cues[:] = merged


def _separate_cues(cues: list[Cue]) -> None:
    for index, cue in enumerate(cues):
        if index and cue.start < cues[index - 1].end:
            cue.start = cues[index - 1].end
        if cue.end <= cue.start:
            cue.end = cue.start + 0.2


def _absorb_slice(
    cues: list[Cue],
    hold: list[Cue],
    new_cues: list[Cue],
    overlap_start: float,
    slice_end: float,
    is_last: bool,
) -> None:
    """用下一段重聽的結果換掉上一段最後 1 秒裡還沒定案的句子。"""
    incoming: list[Cue] = []
    for cue in new_cues:
        text = cue.text.strip()
        if not text or cue.end <= overlap_start + 0.05:
            continue
        cue.text = text
        if slice_end > 0 and cue.end > slice_end:
            cue.end = slice_end
        incoming.append(cue)
    if hold:
        first = incoming[0].start if incoming else slice_end
        kept: list[Cue] = []
        for cue in hold:
            # 這句在重聽區間之前就開始，新的一段不會再聽到它的開頭。
            if cue.start < overlap_start - 0.05 and cue.start < first:
                if cue.end > first:
                    cue.end = first
                if cue.end > cue.start:
                    kept.append(cue)
                continue
            if cue.end <= first + 0.05:
                kept.append(cue)
        cues.extend(kept)
        hold.clear()
    if is_last:
        cues.extend(incoming)
        return
    cutoff = max(overlap_start, slice_end - _SLICE_OVERLAP)
    for cue in incoming:
        if cue.end <= cutoff + 0.05:
            cues.append(cue)
        else:
            hold.append(cue)


def _prepare_transcribe_cues(cues: list[Cue], hold: list[Cue], duration: float) -> list[Cue]:
    combined = [Cue(cue.start, cue.end, cue.text, cue.translated) for cue in [*cues, *hold]]
    _separate_cues(combined)
    _merge_fragment_tails(combined)
    _separate_cues(combined)
    return _pad_transcribe_cues(combined, duration)


def _append_cues(cues: list[Cue], new_cues: list[Cue], limit: float) -> None:
    for cue in new_cues:
        text = cue.text.strip()
        if not text:
            continue
        cue.text = text
        if cues and cue.start < cues[-1].end:
            cue.start = cues[-1].end
        if cue.start < 0:
            cue.start = 0.0
        if limit > 0 and cue.end > limit:
            cue.end = limit
        if cue.end <= cue.start:
            cue.end = cue.start + 0.2
        cues.append(cue)


def transcribe_cohere_file(
    audio_path: Path,
    srt_path: Path,
    language: str,
    model_size: str,
    transcript_mode: str,
    on_progress,
    stop_event: threading.Event | None = None,
    *,
    word_srt_path: Path | None = None,
) -> Path:
    import numpy as np

    audio_path = Path(audio_path)
    srt_path = Path(srt_path)
    if not audio_path.exists():
        raise RuntimeError(f"找不到聲音檔：{audio_path}")
    repo = transcribe_repo(model_size)
    if repo is None:
        raise RuntimeError(f"無法辨識這個 Transcribe 模型：{model_size}")
    mode = "clean" if transcript_mode == "clean" else "verbatim"
    spoken = _cohere_language(language, on_progress)
    if mode == "clean":
        _emit(on_progress, "逐字稿會去掉口語贅詞。")
    else:
        _emit(on_progress, "逐字稿會保留口語，包含贅詞。")

    wav_path = srt_path.with_name(srt_path.stem + ".16k.tmp.wav")
    cues: list[Cue] = []
    hold: list[Cue] = []
    word_cues: list[Cue] = []
    duration = 0.0
    try:
        _render_transcribe_wav(audio_path, wav_path, on_progress, stop_event)
        duration = _wav_duration(wav_path)
        _emit(on_progress, f"聲音長度約 {duration / 60:.1f} 分鐘。長影片會分段辨識。")
        model, processor, device = _load_cohere(repo, on_progress)
        _check_stop(stop_event)
        _emit(on_progress, "開始辨識。長影片會很久，畫面會跟著目前時間更新。")
        pos = 0.0
        steps = 0
        while duration - pos > 0.05:
            _check_stop(stop_event)
            end = _slice_end(pos, duration, lambda start, stop: _quietest_time(wav_path, start, stop))
            if end <= pos + 0.05:
                break
            steps += 1
            if steps > 100000:
                raise RuntimeError("聲音切片沒有前進。")
            _emit(
                on_progress,
                f"辨識 {format_ts(pos)[:8]} / {format_ts(duration)[:8]}",
                False,
            )
            samples = _read_wav_slice(wav_path, pos, end)
            is_last = end >= duration - 0.05
            if samples.size == 0 or float(np.max(np.abs(samples))) < 0.01:
                cues.extend(hold)
                hold.clear()
                pos = end
                continue
            retried = False
            while True:
                _check_stop(stop_event)
                try:
                    inputs = processor.apply_transcription_request(
                        samples,
                        language=spoken,
                        transcript_mode=mode,
                    )
                    outputs, moved = _generate_cohere(model, inputs)
                    new_cues, new_words = _cues_for_slice(processor, outputs, moved, spoken, pos, end)
                    del inputs, outputs, moved
                    break
                except RuntimeError as exc:
                    if retried or device != "cuda" or not _is_oom(exc):
                        if _is_oom(exc):
                            raise RuntimeError(
                                "記憶體不足。可改選 Transcribe 2 Nano，或關閉其他占用記憶體的程式。"
                            ) from exc
                        raise
                    retried = True
                    _emit(on_progress, "顯示卡記憶體不足，這段改用 CPU 繼續。")
                    inputs = outputs = moved = model = processor = None
                    model, processor, device = _load_cohere(repo, on_progress, prefer_cuda=False)
            _absorb_slice(cues, hold, new_cues, pos, end, is_last)
            _separate_cues(cues)
            if pos > 0.05:
                word_cues = [word for word in word_cues if word.start < pos - 0.02]
            word_cues.extend(new_words)
            shown = [*cues, *hold]
            for cue in new_cues:
                _emit(on_progress, f"{format_ts(cue.end)}  {cue.text}", False)
            if shown and (len(shown) == 1 or len(shown) % 20 == 0):
                write_srt(srt_path, _prepare_transcribe_cues(cues, hold, duration))
                if word_srt_path is not None and word_cues:
                    write_srt(word_srt_path, sorted(word_cues, key=lambda cue: (cue.start, cue.end)))
                _emit(on_progress, f"已寫入 {len(shown)} 句到 {srt_path.name}")
            if is_last:
                break
            nxt = end - _SLICE_OVERLAP
            if nxt < pos + 1.0:
                nxt = min(duration, pos + 1.0)
            pos = nxt
        if hold:
            cues.extend(hold)
            hold.clear()
            _separate_cues(cues)
    except JobStopped:
        raise JobStopped("已停止", srt_path if cues or hold else None) from None
    finally:
        wav_path.unlink(missing_ok=True)
        if cues or hold:
            write_srt(srt_path, _prepare_transcribe_cues(cues, hold, duration))
        if word_srt_path is not None and word_cues:
            write_srt(word_srt_path, sorted(word_cues, key=lambda cue: (cue.start, cue.end)))
    if not cues:
        raise RuntimeError("沒有辨識到任何文字。")
    _emit(on_progress, f"字幕完成：{srt_path}")
    if word_srt_path is not None and word_cues:
        _emit(on_progress, f"逐詞時間軸完成：{word_srt_path}")
    return srt_path


def output_dir_for_local(base_dir: Path, media: Path) -> Path:
    base = Path(base_dir).resolve()
    media = Path(media).resolve()
    try:
        media.relative_to(base)
        return media.parent
    except ValueError:
        folder = base / safe_title(media.stem)
        folder.mkdir(parents=True, exist_ok=True)
        return folder


def transcribe_source(
    source: str,
    is_url: bool,
    base_dir: Path,
    language: str,
    model_size: str,
    initial_prompt: str,
    reuse_mp3: bool,
    overwrite: bool,
    on_progress,
    stop_event: threading.Event | None = None,
    *,
    skip_env_check: bool = False,
    transcript_mode: str = "verbatim",
    force_cpu: bool = False,
) -> Path:
    if not skip_env_check:
        _emit(on_progress, "正在檢查語音辨識環境...")
        ready = check_speech_environment(model_size)
        for line in ready.lines:
            _emit(on_progress, line)
        if not ready.ok:
            raise RuntimeError(ready.summary)
    if is_url:
        _emit(on_progress, "正在讀取影片標題...")
        _check_stop(stop_event)
        probed = probe_video(source.strip())
        title = probed.title
        result = download_media(
            source.strip(),
            base_dir,
            want_mp4=False,
            want_mp3=True,
            on_progress=on_progress,
            stop_event=stop_event,
            reuse_mp3=reuse_mp3,
            title=title,
            source_url=probed.url,
            is_multi_video=probed.is_multi_video,
            entry_count=probed.entry_count,
            is_live=probed.is_live,
            live_status=probed.live_status,
        )
        if result.mp3 is None:
            raise RuntimeError("沒有取得 MP3，無法辨識。")
        audio = result.mp3
        srt_path = result.folder / subtitle_output_name(result.title, model_size)
    else:
        audio = Path(source.strip().strip('"'))
        if not audio.exists():
            raise RuntimeError(f"找不到檔案：{audio}")
        folder = output_dir_for_local(base_dir, audio)
        srt_path = folder / subtitle_output_name(audio.stem, model_size)
        _emit(on_progress, f"輸出資料夾：{folder}")

    word_path: Path | None = None
    if is_cohere_transcribe(model_size):
        original = srt_path
        srt_path, word_path = available_transcribe_outputs(srt_path, overwrite)
        if srt_path != original:
            _emit(on_progress, f"同名字幕已存在，改存成 {srt_path.name}")
    else:
        chosen = available_subtitle_path(srt_path, overwrite)
        if chosen != srt_path:
            _emit(on_progress, f"同名字幕已存在，改存成 {chosen.name}")
        srt_path = chosen

    if is_cohere_transcribe(model_size):
        if initial_prompt.strip():
            _emit(on_progress, "Transcribe 2 不使用提示語，已略過。")
        if word_path is not None:
            _emit(on_progress, f"另存模型逐詞時間軸：{word_path.name}")
        return transcribe_cohere_file(
            audio,
            srt_path,
            language,
            model_size,
            "clean" if transcript_mode == "clean" else "verbatim",
            on_progress,
            stop_event,
            word_srt_path=word_path,
        )
    if transcript_mode == "clean":
        _emit(on_progress, "去除口語贅詞只適用 Transcribe 2，這次仍用 Whisper。")
    return transcribe_file(
        audio,
        srt_path,
        language,
        model_size,
        initial_prompt,
        on_progress,
        stop_event,
        force_cpu=force_cpu,
    )


def _flatten(text: str) -> str:
    return re.sub(r"\s*\n\s*", " ", text).strip()


def _normalize_markers(text: str) -> str:
    return text.translate(str.maketrans({"【": "[", "】": "]", "［": "[", "］": "]"}))


def _unpack_marked(translated: str, count: int) -> list[str] | None:
    pieces = re.split(r"\[(\d{1,4})\]", _normalize_markers(translated))
    found: dict[int, str] = {}
    pairs = pieces[1:]
    for number, text in zip(pairs[0::2], pairs[1::2]):
        found[int(number)] = text.strip()
    if len(found) != count or any(index not in found for index in range(1, count + 1)):
        return None
    return [found[index] for index in range(1, count + 1)]


def _translate_request(text: str, source: str, target: str) -> str:
    """免金鑰的 Google 翻譯。網頁版爬蟲常被擋，改走同一套翻譯的 JSON 介面。"""
    requests = _require("requests", "requests", "字幕翻譯")
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            response = requests.get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": source or "auto", "tl": target or "zh-TW", "dt": "t", "q": text},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=30,
            )
            if response.status_code == 429:
                raise RuntimeError("翻譯服務暫時忙碌，稍後再試")
            response.raise_for_status()
            data = response.json()
            parts = data[0] if isinstance(data, list) and data else None
            if not parts:
                raise RuntimeError("翻譯服務沒有回傳內容")
            joined = "".join(part[0] for part in parts if part and part[0]).strip()
            if not joined:
                raise RuntimeError("翻譯服務沒有回傳內容")
            return joined
        except Exception as exc:
            last_error = exc
            time.sleep(1.2 * (attempt + 1))
    raise RuntimeError(f"翻譯失敗：{last_error}")


def _translate_chunk(lines: list[str], source: str, target: str) -> list[str]:
    """lines 皆為非空白句子。對不齊時改成較小批次，避免字幕整段錯位。"""
    if not lines:
        return []
    if len(lines) == 1:
        return [_translate_request(lines[0], source, target)]
    if sum(len(line) + 8 for line in lines) > 4200:
        mid = max(1, len(lines) // 2)
        return _translate_chunk(lines[:mid], source, target) + _translate_chunk(lines[mid:], source, target)

    packed = "\n".join(f"[{index:04d}] {line}" for index, line in enumerate(lines, 1))
    unpacked = _unpack_marked(_translate_request(packed, source, target), len(lines))
    if unpacked is None:
        mid = max(1, len(lines) // 2)
        return _translate_chunk(lines[:mid], source, target) + _translate_chunk(lines[mid:], source, target)
    return unpacked


def translate_texts(
    lines: list[str],
    source: str,
    on_progress,
    stop_event: threading.Event | None = None,
    target: str = "zh-TW",
) -> list[str]:
    source = source or "auto"
    flattened = [_flatten(line) for line in lines]
    pending_indexes = [index for index, line in enumerate(flattened) if line]
    pending = [flattened[index] for index in pending_indexes]
    translated_pending: list[str] = []
    total = len(pending)
    batch: list[str] = []
    batch_chars = 0

    def flush():
        nonlocal batch, batch_chars
        if not batch:
            return
        _check_stop(stop_event)
        done = len(translated_pending) + len(batch)
        _emit(on_progress, f"翻譯中 {len(translated_pending) + 1}–{done} / {total}")
        translated_pending.extend(_translate_chunk(batch, source, target))
        batch = []
        batch_chars = 0
        time.sleep(0.35)

    for line in pending:
        if batch and batch_chars + len(line) + 8 > 2800:
            flush()
        batch.append(line)
        batch_chars += len(line) + 8
        if len(batch) >= 20:
            flush()
    flush()
    if len(translated_pending) != len(pending):
        raise RuntimeError("翻譯句數和原字幕不一致，已中止，沒有覆蓋舊檔。")

    output = list(flattened)
    for index, text in zip(pending_indexes, translated_pending):
        output[index] = text
    return output


def _bilingual_code(source: str) -> str:
    return {"ja": "ja", "en": "en", "ko": "ko", "zh-CN": "zh-CN", "auto": "src"}.get(source, _file_lang(source))


def _plain_stem(path: Path) -> str:
    stem = _GENERATED_SUFFIX.sub("", path.stem)
    return stem or path.stem


_MERGE_CODEBLOCK_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
_MERGE_TIMING_RE = re.compile(
    r"^\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})(\s+.*)?$"
)
_MERGE_MD_NOISE_RE = re.compile(r"^\s*(?:```.*|[-*_]{3,})\s*$")


def _parse_merge_timing(match: re.Match[str]) -> tuple[float, str, str]:
    h1, m1, s1, ms1, h2, m2, s2, ms2, tail = match.groups()
    ms1 = ms1.ljust(3, "0")[:3]
    ms2 = ms2.ljust(3, "0")[:3]
    start_sec = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(ms1) / 1000.0
    start_label = f"{int(h1):02d}:{m1}:{s1}"
    extra = (tail or "").rstrip()
    timing = f"{int(h1):02d}:{m1}:{s1},{ms1} --> {int(h2):02d}:{m2}:{s2},{ms2}{extra}"
    return start_sec, start_label, timing


def _extract_srt_entries(raw: str) -> list[tuple[float, int | None, str, str, list[str]]]:
    """抽取 SRT 段落，回傳 [(起始秒數, 原序號或None, 起始時間字串, 標準化時間軸, 字幕行清單), ...]。"""
    text = raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = _MERGE_CODEBLOCK_RE.findall(text)
    srt_blocks = [blk for blk in blocks if "-->" in blk]
    if srt_blocks:
        text = "\n\n".join(srt_blocks)

    lines = text.split("\n")
    entries: list[tuple[float, int | None, str, str, list[str]]] = []
    i = 0
    total = len(lines)
    while i < total:
        m = _MERGE_TIMING_RE.match(lines[i])
        if not m:
            i += 1
            continue
        orig_index: int | None = None
        if i > 0:
            prev = lines[i - 1].strip()
            if prev.isdigit():
                orig_index = int(prev)
        start_sec, start_label, timing = _parse_merge_timing(m)
        i += 1
        body: list[str] = []
        while i < total:
            line = lines[i]
            stripped = line.strip()
            if not stripped:
                i += 1
                break
            if _MERGE_MD_NOISE_RE.match(line):
                i += 1
                break
            if _MERGE_TIMING_RE.match(line):
                break
            if stripped.isdigit() and i + 1 < total and _MERGE_TIMING_RE.match(lines[i + 1]):
                break
            body.append(stripped)
            i += 1
        if body:
            entries.append((start_sec, orig_index, start_label, timing, body))
    return entries


def _unique_merged_srt_path(folder: Path, base_name: str) -> Path:
    stem = _INVALID.sub("_", base_name).strip(" .") or "merged"
    candidate = folder / f"{stem}.merged.srt"
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        alt = folder / f"{stem}.merged({idx}).srt"
        if not alt.exists():
            return alt
        idx += 1


def merge_subtitle_files(
    files: list[Path | str],
    reference: Path | str | None = None,
) -> tuple[Path, list[tuple[Path, str, int]], int]:
    """讀取多個 .md/.txt/.srt 內的 SRT 時間軸與序號排序，合併為單一標準 .srt 檔。

    回傳：(輸出 SRT 路徑, [(排序後檔案路徑, 首段起始時間字串, 該檔段落數), ...], 總段落數)
    """
    paths = [Path(f) for f in files if str(f).strip()]
    if not paths:
        raise RuntimeError("請至少選擇一個要合併的字幕檔案。")
    missing = [p for p in paths if not p.is_file()]
    if missing:
        raise RuntimeError(f"找不到檔案：{missing[0]}")

    parsed_files: list[tuple[tuple[int, float, int, str], Path, list[tuple[float, int | None, str, str, list[str]]]]] = []
    for path in paths:
        raw = read_text(path)
        entries = _extract_srt_entries(raw)
        if entries:
            first_start, first_idx, _label, _timing, _body = entries[0]
            sort_key = (0, first_start, first_idx if first_idx is not None else 10**9, path.name.lower())
        else:
            sort_key = (1, float("inf"), 10**9, path.name.lower())
        parsed_files.append((sort_key, path, entries))

    parsed_files.sort(key=lambda item: item[0])

    all_entries: list[tuple[str, list[str]]] = []
    ordered_details: list[tuple[Path, str, int]] = []
    for _key, path, entries in parsed_files:
        start_label = entries[0][2] if entries else ""
        ordered_details.append((path, start_label, len(entries)))
        for _start_sec, _orig_idx, _lbl, timing, body in entries:
            all_entries.append((timing, body))

    if not all_entries:
        raise RuntimeError(
            "所選檔案中找不到標準 SRT 時間軸（例如 00:00:01,000 --> 00:00:03,000），請確認檔案內容為 SRT 格式。"
        )

    target_dir: Path | None = None
    base_name = ""
    ref_raw = str(reference or "").strip().strip('"')
    if ref_raw:
        ref_path = Path(ref_raw)
        if ref_path.is_dir():
            target_dir = ref_path
        elif ref_path.parent.exists():
            target_dir = ref_path.parent
            base_name = _plain_stem(ref_path)
    if target_dir is None:
        target_dir = parsed_files[0][1].parent
    if not base_name:
        base_name = "merged"

    out_path = _unique_merged_srt_path(target_dir, base_name)
    rendered = [
        f"{idx}\n{timing}\n" + "\n".join(body)
        for idx, (timing, body) in enumerate(all_entries, 1)
    ]
    out_path.write_text("\n\n".join(rendered) + "\n", encoding="utf-8")
    return out_path, ordered_details, len(all_entries)


def translate_subtitle(
    path: Path,
    source: str,
    on_progress,
    stop_event: threading.Event | None = None,
    target: str = "zh-TW",
) -> tuple[Path, Path]:
    path = Path(path)
    if not path.exists():
        raise RuntimeError(f"找不到字幕檔：{path}")

    cues = parse_srt(path) if "-->" in read_text(path) else []
    stem = _plain_stem(path)
    source_code = _bilingual_code(source)
    target_code = _file_lang(target or "zh-TW")
    target_name = language_label(target or "zh-TW", TARGET_LANGS)
    folder = path.parent
    pair = f"{source_code}+{target_code}"

    if cues:
        _emit(on_progress, f"讀到 {len(cues)} 句字幕，準備翻成{target_name}。")
        translated = translate_texts(
            [cue.text for cue in cues], source, on_progress, stop_event, target=target or "zh-TW"
        )
        for cue, text in zip(cues, translated):
            cue.translated = text
        zh_path = folder / f"{stem}.{target_code}.srt"
        bi_path = folder / f"{stem}.{pair}.srt"
        _check_stop(stop_event)
        write_srt(zh_path, cues, "zh")
        write_srt(bi_path, cues, "bi")
        _emit(on_progress, f"譯文：{zh_path.name}")
        _emit(on_progress, f"對照字幕：{bi_path.name}（原文在上、譯文在下）")
        return zh_path, bi_path

    raw_lines = [line.strip() for line in read_text(path).replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    lines = [line for line in raw_lines if line]
    if not lines:
        raise RuntimeError("這個檔案沒有可翻譯的文字。")
    _emit(on_progress, f"這不是字幕格式，改以純文字翻譯，共 {len(lines)} 行。")
    translated = translate_texts(lines, source, on_progress, stop_event, target=target or "zh-TW")
    zh_path = folder / f"{stem}.{target_code}.txt"
    bi_path = folder / f"{stem}.{pair}.txt"
    zh_body = "\n".join(text.strip() for text in translated) + "\n"
    bi_body = "\n\n".join(
        f"{original}\n{text.strip()}" for original, text in zip(lines, translated)
    ) + "\n"
    zh_path.write_text(zh_body, encoding="utf-8-sig", newline="\r\n")
    bi_path.write_text(bi_body, encoding="utf-8-sig", newline="\r\n")
    _emit(on_progress, f"譯文：{zh_path.name}")
    _emit(on_progress, f"對照文字：{bi_path.name}")
    return zh_path, bi_path


_VIDEO_EXTS = {".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi"}
_AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma"}
_COPYABLE_AUDIO = {".mp3", ".m4a", ".aac"}


_BURNED_PREFIX = "【中日字幕】"
_BURNED_PREFIX_RE = re.compile(r"^【[^】]{1,8}字幕】")
_BURNED_SUFFIX = "(中文字幕)"

_SUBTITLE_LANG_META = {
    "zh": ("中", "中文"),
    "ja": ("日", "日文"),
    "en": ("英", "英文"),
    "ko": ("韓", "韓文"),
    "es": ("西", "西班牙文"),
    "fr": ("法", "法文"),
    "de": ("德", "德文"),
    "th": ("泰", "泰文"),
    "vi": ("越", "越南文"),
    "id": ("印", "印尼文"),
    "pt": ("葡", "葡萄牙文"),
    "ru": ("俄", "俄文"),
}
_LATIN_STOPWORDS = {
    "en": {"the", "and", "is", "to", "of", "in", "that", "it", "you", "for", "this", "are", "with", "have", "not", "but", "what", "just"},
    "es": {"que", "los", "las", "una", "por", "con", "para", "pero", "como", "muy", "eso", "esta", "estoy", "hola", "gracias"},
    "fr": {"les", "des", "est", "une", "pas", "pour", "dans", "mais", "avec", "vous", "nous", "cest", "tout", "bien"},
    "de": {"der", "die", "das", "und", "ist", "nicht", "ich", "ein", "eine", "mit", "auf", "auch", "aber", "wir"},
    "pt": {"não", "nao", "uma", "com", "para", "por", "isso", "mas", "como", "você", "voce", "muito", "está", "esta"},
    "id": {"yang", "dan", "ini", "itu", "tidak", "saya", "aku", "dengan", "untuk", "ada", "bisa", "dari", "juga"},
}
_SUB_TAG_RE = re.compile(r"<[^>]+>|\{[^}]+\}")
_VI_CHARS = set("ăâđêôơưĂÂĐÊÔƠƯ")


def _detect_text_language(text: str) -> str | None:
    cleaned = _SUB_TAG_RE.sub(" ", text or "")
    kana = hangul = cjk = thai = cyrillic = vi_cnt = latin = 0
    for ch in cleaned:
        code = ord(ch)
        if 0x3040 <= code <= 0x30FF or 0xFF66 <= code <= 0xFF9F:
            kana += 1
        elif 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF or 0x3130 <= code <= 0x318F:
            hangul += 1
        elif 0x4E00 <= code <= 0x9FFF:
            cjk += 1
        elif 0x0E00 <= code <= 0x0E7F:
            thai += 1
        elif 0x0400 <= code <= 0x04FF:
            cyrillic += 1
        elif ch in _VI_CHARS or 0x1EA0 <= code <= 0x1EF9:
            vi_cnt += 1
            latin += 1
        elif ("A" <= ch <= "Z") or ("a" <= ch <= "z") or (0x00C0 <= code <= 0x024F):
            latin += 1

    total = kana + hangul + cjk + thai + cyrillic + latin
    if total == 0:
        return None
    if hangul >= 3 and hangul / total >= 0.15:
        return "ko"
    if thai >= 3 and thai / total >= 0.15:
        return "th"
    if cyrillic >= 3 and cyrillic / total >= 0.15:
        return "ru"
    if (kana + cjk) / total >= 0.25:
        if kana >= 3 and kana / max(kana + cjk, 1) >= 0.12:
            return "ja"
        return "zh"
    if latin / total >= 0.35:
        if vi_cnt >= 3 and vi_cnt / max(latin, 1) >= 0.04:
            return "vi"
        words = re.findall(r"[a-zA-ZÀ-ÿ]+", cleaned.lower())
        if words:
            scores = {
                lang: sum(1 for w in words if w in stop)
                for lang, stop in _LATIN_STOPWORDS.items()
            }
            best_lang, best_score = max(scores.items(), key=lambda kv: kv[1])
            if best_score >= 2:
                return best_lang
        return "en"
    if kana >= 2:
        return "ja"
    if cjk >= 2:
        return "zh"
    return None


def _normalize_lang_tag(code: str) -> str | None:
    key = (code or "").strip().lower().split("-", 1)[0]
    return key if key in _SUBTITLE_LANG_META else None


def detect_subtitle_languages(subtitle: Path | str | None) -> tuple[str | None, str | None]:
    """回傳 (原文語言代碼, 譯文語言代碼)。單語字幕時原文為 None、譯文為該語言代碼。"""
    if not subtitle:
        return None, None
    path = Path(subtitle)
    if not path.is_file():
        return None, None

    try:
        cues = parse_srt(path)
    except Exception:
        cues = []

    blocks: list[list[str]] = []
    if cues:
        for cue in cues[:150]:
            lines = [
                _SUB_TAG_RE.sub("", line).strip()
                for line in cue.text.splitlines()
                if _SUB_TAG_RE.sub("", line).strip()
            ]
            if lines:
                blocks.append(lines)
    else:
        try:
            raw = read_text(path)
        except Exception:
            raw = ""
        for chunk in re.split(r"\r?\n\s*\r?\n", raw.strip())[:150]:
            lines = [
                _SUB_TAG_RE.sub("", line).strip()
                for line in chunk.splitlines()
                if _SUB_TAG_RE.sub("", line).strip()
            ]
            if lines:
                blocks.append(lines)

    if blocks:
        multi = [b for b in blocks if len(b) >= 2]
        min_multi = 1 if len(blocks) == 1 else 2
        if len(multi) >= min_multi and (len(multi) / len(blocks)) >= 0.3:
            top_lang = _detect_text_language("\n".join(b[0] for b in multi))
            bottom_lang = _detect_text_language("\n".join(b[-1] for b in multi))
            if top_lang and bottom_lang:
                if top_lang == bottom_lang:
                    return None, bottom_lang
                return top_lang, bottom_lang
            if bottom_lang or top_lang:
                return None, bottom_lang or top_lang
        single_lang = _detect_text_language("\n".join(" ".join(b) for b in blocks))
        if single_lang:
            return None, single_lang

    # 內文無法判斷時，再參考檔名後綴（例如 .ja+zh-TW.srt 或 .zh-TW.srt）
    suffix_match = _GENERATED_SUFFIX.search(path.stem)
    if suffix_match:
        tag = suffix_match.group(0).lstrip(".")
        if "+" in tag:
            src_raw, dst_raw = tag.split("+", 1)
            src = _normalize_lang_tag(src_raw)
            dst = _normalize_lang_tag(dst_raw)
            if src and dst and src != dst:
                return src, dst
            if dst or src:
                return None, dst or src
        else:
            only = _normalize_lang_tag(tag)
            if only:
                return None, only
    return None, None


def subtitle_prefix_info(subtitle: Path | str | None) -> tuple[str, str]:
    """回傳 (檔名前綴, 說明文字)。雙語時結果語言在前、原文語言在後（例：日→中 => 【中日字幕】）。"""
    src, dst = detect_subtitle_languages(subtitle)
    if src and dst and src != dst:
        src_short, src_full = _SUBTITLE_LANG_META[src]
        dst_short, dst_full = _SUBTITLE_LANG_META[dst]
        return f"【{dst_short}{src_short}字幕】", f"{src_full} → {dst_full}"
    if dst:
        _short, dst_full = _SUBTITLE_LANG_META[dst]
        return f"【{dst_full}字幕】", f"純{dst_full}"
    return _BURNED_PREFIX, ""


def safe_output_stem(text: str) -> str:
    """使用者輸入的輸出主檔名。去掉 .mp4 與 Windows 不能用的字元。"""
    stem = (text or "").strip().strip('"')
    if stem.lower().endswith(".mp4"):
        stem = stem[:-4].rstrip()
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", stem).strip().rstrip(". ")
    return stem


def mux_output_stem(media: Path, subtitle: Path | str | None = None) -> str:
    stem = Path(media).stem
    if stem.endswith(_BURNED_SUFFIX):
        stem = stem[: -len(_BURNED_SUFFIX)].rstrip()
    prefix, _desc = subtitle_prefix_info(subtitle)
    if _BURNED_PREFIX_RE.match(stem):
        stem = _BURNED_PREFIX_RE.sub("", stem, count=1).lstrip()
    return f"{prefix}{stem}"


def _probe_duration(path: Path) -> float | None:
    proc = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=_NO_WINDOW,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _clock_label(stamp: str, duration: float | None) -> str:
    parts = stamp.split(":")
    if len(parts) != 3:
        return f"封裝中 {stamp}"
    try:
        current = int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    except ValueError:
        return f"封裝中 {stamp}"
    shown = format_ts(current)[:8]
    if not duration:
        return f"封裝中 {shown}"
    total = format_ts(duration)[:8]
    percent = min(100, int(current / duration * 100))
    return f"封裝中 {shown} / {total}（{percent}%）"


def _latest_progress_time(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")[-4000:]
    except OSError:
        return None
    found = re.findall(r"out_time=(\d+:\d+:\d+(?:\.\d+)?)", text)
    return found[-1] if found else None


def _run_ffmpeg_progress(cmd: list[str], stop_event, on_progress, duration: float | None, log_path: Path, progress_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    err = log_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err, creationflags=_NO_WINDOW)
    code = 1
    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                proc.kill()
                proc.wait(timeout=10)
                raise JobStopped("已停止")
            stamp = _latest_progress_time(progress_path)
            if stamp:
                _emit(on_progress, _clock_label(stamp, duration), False)
            try:
                code = proc.wait(timeout=0.4)
            except subprocess.TimeoutExpired:
                continue
            break
        if code != 0:
            err.flush()
            detail = ""
            try:
                detail = log_path.read_text(encoding="utf-8", errors="replace")[-800:].strip()
            except OSError:
                detail = ""
            raise RuntimeError(detail or f"ffmpeg 結束代碼 {code}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        err.close()
        log_path.unlink(missing_ok=True)
        progress_path.unlink(missing_ok=True)


_SUB_LINE_WIDTH = 52
_BREAK_AFTER = frozenset("，。、！？；：,.!?;:…～~　 ")


def _char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1


def _text_width(text: str) -> int:
    return sum(_char_width(ch) for ch in text)


def _wrap_line(line: str, max_width: int) -> list[str]:
    line = line.strip()
    if not line:
        return []
    if _text_width(line) <= max_width:
        return [line]
    lines: list[str] = []
    start = 0
    while start < len(line):
        width = 0
        end = start
        last_break = -1
        while end < len(line):
            width_next = width + _char_width(line[end])
            if width_next > max_width and end > start:
                break
            width = width_next
            if line[end] in _BREAK_AFTER:
                last_break = end
            end += 1
        if end >= len(line):
            piece = line[start:].strip()
            if piece:
                lines.append(piece)
            break
        cut = end
        if last_break >= start and _text_width(line[start:last_break + 1]) >= max_width * 0.55:
            cut = last_break + 1
        piece = line[start:cut].strip()
        if piece:
            lines.append(piece)
        start = cut
        while start < len(line) and line[start] == " ":
            start += 1
    return lines


def wrap_subtitle_text(text: str, max_width: int = _SUB_LINE_WIDTH) -> str:
    lines: list[str] = []
    for raw in text.split("\n"):
        lines.extend(_wrap_line(raw, max_width))
    return "\n".join(lines)


def _prepare_subtitle(source: Path, dest: Path) -> None:
    text = read_text(source).replace("\r\n", "\n").replace("\r", "\n")
    if "-->" not in text:
        raise RuntimeError("這個檔案不是字幕（找不到時間軸）。請選 .srt。")
    dest.write_text(text, encoding="utf-8", newline="\n")
    cues = parse_srt(dest)
    if not cues:
        raise RuntimeError("這個檔案不是字幕（找不到時間軸）。請選 .srt。")
    for cue in cues:
        cue.text = wrap_subtitle_text(cue.text)
    dest.write_text(render_srt(cues, "original"), encoding="utf-8", newline="\n")


def _ass_time(seconds: float) -> str:
    centis = int(round(max(0.0, seconds) * 100))
    secs, centis = divmod(centis, 100)
    minutes, secs = divmod(secs, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"


def _ass_text(text: str) -> str:
    escaped = text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")
    return escaped.replace("\n", r"\N")


def _write_ass(srt_path: Path, ass_path: Path) -> None:
    cues = parse_srt(srt_path)
    events = []
    for cue in cues:
        body = _ass_text(wrap_subtitle_text(cue.text))
        if not body:
            continue
        events.append(
            f"Dialogue: 0,{_ass_time(cue.start)},{_ass_time(cue.end)},Default,,0,0,0,,{body}"
        )
    content = "\n".join([
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1920",
        "PlayResY: 1080",
        "WrapStyle: 2",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,Microsoft JhengHei,42,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,"
        "-1,0,0,0,100,100,0,0,1,3,0,2,80,80,42,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events,
        "",
    ])
    ass_path.write_text(content, encoding="utf-8", newline="\n")


def _ass_filter(path: Path) -> str:
    text = Path(path).resolve().as_posix().replace("'", r"\'").replace(":", r"\:")
    return f"ass='{text}'"


BURN_SIZE_CHOICES = (
    ("small", "較小"),
    ("source", "接近原檔"),
    ("clear", "較清晰"),
)

_BURN_SIZE = {
    "small": {"ratio": 0.6, "av1": 40, "h264": 32, "x264": 30},
    "source": {"ratio": 1.0, "av1": 32, "h264": 28, "x264": 26},
    "clear": {"ratio": 1.5, "av1": 26, "h264": 22, "x264": 21},
}


def match_burn_size(text: str) -> str:
    raw = (text or "").strip()
    for key, label in BURN_SIZE_CHOICES:
        if raw == key or raw == label:
            return key
    return "source"


def _kbps(bits_per_sec: int) -> str:
    return f"{max(bits_per_sec // 1000, 400)}k"


def _probe_video_bitrate(path: Path) -> int | None:
    proc = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=_NO_WINDOW,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    text = proc.stderr or ""
    for line in text.splitlines():
        if "Video:" not in line:
            continue
        match = re.search(r"(\d+(?:\.\d+)?)\s*kb/s", line)
        if match:
            return int(float(match.group(1)) * 1000)
    match = re.search(r"bitrate:\s*(\d+(?:\.\d+)?)\s*kb/s", text)
    if not match:
        return None
    total = int(float(match.group(1)) * 1000)
    return max(total - 160_000, int(total * 0.8))


def _burn_encoders(size: str, video_bps: int | None) -> tuple[list[list[str]], str]:
    spec = _BURN_SIZE.get(size, _BURN_SIZE["source"])
    label = dict(BURN_SIZE_CHOICES).get(size, "接近原檔")
    limit = ["-b:v", "0"]
    note = f"檔案大小：{label}。"
    x264_cap: list[str] = []
    if video_bps and video_bps > 0:
        target = max(int(video_bps * spec["ratio"] * 0.95), 400_000)
        limit = ["-b:v", _kbps(target), "-maxrate", _kbps(target), "-bufsize", _kbps(target * 2)]
        x264_cap = ["-maxrate", _kbps(target), "-bufsize", _kbps(target * 2)]
        note += f"畫面位元率約 {target / 1_000_000:.1f} Mbps，原片約 {video_bps / 1_000_000:.1f} Mbps。"
    else:
        note += "讀不到原片位元率，改以畫質參數控制。"
    encoders = [
        ["-c:v", "av1_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", str(spec["av1"]), *limit],
        ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", str(spec["h264"]), *limit],
        ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(spec["x264"]), *x264_cap],
    ]
    return encoders, note


def _burn_video(media: Path, srt_path: Path, dest: Path, on_progress, stop_event, duration: float | None, log_path: Path, progress_path: Path, size: str = "source") -> None:
    ass_path = Path(os.environ.get("TEMP", ".")) / "yt_downloader_burn.ass"
    _write_ass(srt_path, ass_path)
    vf = _ass_filter(ass_path)
    encoders, note = _burn_encoders(size, _probe_video_bitrate(media))
    _emit(on_progress, note)
    last_error: Exception | None = None
    for encoder in encoders:
        _emit(on_progress, f"使用 {encoder[1]} 把字幕燒進畫面。")
        cmd = _ffmpeg_base(progress_path) + [
            "-i", str(media),
            "-vf", vf,
            "-sn",
            *encoder,
            "-pix_fmt", "yuv420p",
            "-c:a", "copy",
            str(dest),
        ]
        try:
            _run_ffmpeg_progress(cmd, stop_event, on_progress, duration, log_path, progress_path)
            return
        except JobStopped:
            raise
        except Exception as exc:
            last_error = exc
            dest.unlink(missing_ok=True)
            _emit(on_progress, f"{encoder[1]} 無法完成（{exc}），改用下一種編碼。")
    raise RuntimeError(f"無法把字幕燒進影片：{last_error}")


def _ffmpeg_base(progress_path: Path) -> list[str]:
    return [ffmpeg_exe(), "-y", "-hide_banner", "-nostats", "-progress", str(progress_path)]


def _mux_video(media: Path, srt_path: Path, dest: Path, on_progress, stop_event, duration: float | None, log_path: Path, progress_path: Path) -> None:
    cmd = _ffmpeg_base(progress_path) + [
        "-i", str(media),
        "-i", str(srt_path),
        "-map", "0:v:0",
        "-map", "0:a?",
        "-map", "1:0",
        "-c:v", "copy",
        "-c:a", "copy",
        "-c:s", "mov_text",
        "-metadata:s:s:0", "language=chi",
        "-disposition:s:0", "default",
        str(dest),
    ]
    _run_ffmpeg_progress(cmd, stop_event, on_progress, duration, log_path, progress_path)


def _mux_video_mkv(media: Path, srt_path: Path, dest: Path, on_progress, stop_event, duration: float | None, log_path: Path, progress_path: Path) -> None:
    cmd = _ffmpeg_base(progress_path) + [
        "-i", str(media),
        "-i", str(srt_path),
        "-map", "0:v:0",
        "-map", "0:a?",
        "-map", "1:0",
        "-c", "copy",
        "-c:s", "srt",
        "-metadata:s:s:0", "language=chi",
        "-disposition:s:0", "default",
        str(dest),
    ]
    _run_ffmpeg_progress(cmd, stop_event, on_progress, duration, log_path, progress_path)


def _mux_audio(media: Path, srt_path: Path, dest: Path, on_progress, stop_event, duration: float | None, log_path: Path, progress_path: Path, copy_audio: bool) -> None:
    audio_args = ["-c:a", "copy"] if copy_audio else ["-c:a", "aac", "-b:a", "192k"]
    cmd = _ffmpeg_base(progress_path) + [
        "-f", "lavfi", "-i", "color=c=black:s=1280x720:r=5",
        "-i", str(media),
        "-i", str(srt_path),
        "-shortest",
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-map", "2:0",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-tune", "stillimage",
        "-pix_fmt", "yuv420p",
        *audio_args,
        "-c:s", "mov_text",
        "-metadata:s:s:0", "language=chi",
        "-disposition:s:0", "default",
        str(dest),
    ]
    _run_ffmpeg_progress(cmd, stop_event, on_progress, duration, log_path, progress_path)


def mux_subtitle(
    media: Path,
    subtitle: Path,
    on_progress,
    stop_event: threading.Event | None = None,
    size: str = "source",
    output_stem: str | None = None,
) -> Path:
    media = Path(media)
    subtitle = Path(subtitle)
    if not media.exists():
        raise RuntimeError(f"找不到影片或聲音檔：{media}")
    if not subtitle.exists():
        raise RuntimeError(f"找不到字幕檔：{subtitle}")
    suffix = media.suffix.lower()
    if suffix not in _VIDEO_EXTS and suffix not in _AUDIO_EXTS:
        raise RuntimeError("請選 MP4、MKV、WEBM，或 MP3 這類聲音檔。")

    prefix, lang_desc = subtitle_prefix_info(subtitle)
    if lang_desc:
        _emit(on_progress, f"偵測字幕語言：{lang_desc}，檔名前綴使用 {prefix}")
    stem = safe_output_stem(output_stem or "") or mux_output_stem(media, subtitle)
    dest = media.with_name(stem + ".mp4")
    if dest.resolve() == media.resolve():
        raise RuntimeError("輸出檔名和來源檔相同，請改一個名字。")
    work = dest.with_name(dest.stem + ".part.mp4")
    srt_path = dest.with_name(dest.stem + ".tmp.srt")
    log_path = dest.with_name(dest.stem + ".ffmpeg.log")
    progress_path = dest.with_name(dest.stem + ".progress.txt")
    _check_stop(stop_event)
    _prepare_subtitle(subtitle, srt_path)
    duration = _probe_duration(media)
    finished = False
    try:
        if suffix in _AUDIO_EXTS:
            _emit(on_progress, "MP3 這類聲音檔沒有畫面，不能直接掛字幕。會做成黑底 MP4，聲音和字幕都放進去。")
            try:
                _mux_audio(
                    media, srt_path, work, on_progress, stop_event, duration, log_path, progress_path,
                    copy_audio=suffix in _COPYABLE_AUDIO,
                )
            except JobStopped:
                raise
            except Exception:
                if suffix not in _COPYABLE_AUDIO:
                    raise
                _emit(on_progress, "聲音無法直接放進 MP4，改轉成 AAC 再試一次。")
                _mux_audio(
                    media, srt_path, work, on_progress, stop_event, duration, log_path, progress_path,
                    copy_audio=False,
                )
        else:
            _emit(on_progress, "正在把字幕燒進畫面。內建播放器不會顯示軟字幕，所以要重新編碼。")
            try:
                _burn_video(
                    media, srt_path, work, on_progress, stop_event, duration, log_path, progress_path,
                    size=match_burn_size(size),
                )
            except JobStopped:
                raise
            except Exception as exc:
                detail = str(exc).strip().splitlines()[-1] if str(exc).strip() else "編碼失敗"
                _emit(on_progress, f"無法燒進畫面（{detail}），改為封入軟字幕。內建播放器可能還是看不到。")
                _mux_video(media, srt_path, work, on_progress, stop_event, duration, log_path, progress_path)
        if not work.exists() or work.stat().st_size == 0:
            raise RuntimeError("封裝結束，但沒有產出檔案。")
        try:
            work.replace(dest)
        except OSError:
            dest = dest.with_name(dest.stem + "-新.mp4")
            work.replace(dest)
        media.with_name(mux_output_stem(media) + ".srt").unlink(missing_ok=True)
        finished = True
        _emit(on_progress, f"完成：{dest}")
        return dest
    except JobStopped:
        raise JobStopped("已停止") from None
    finally:
        srt_path.unlink(missing_ok=True)
        log_path.unlink(missing_ok=True)
        progress_path.unlink(missing_ok=True)
        if not finished:
            work.unlink(missing_ok=True)
