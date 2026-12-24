"""版本、語言、模型，以及 Transcribe 切字幕用的常數。"""

from __future__ import annotations

import re
import subprocess
import threading
from pathlib import Path


APP_VERSION = "1.0.5"
APP_DIR = Path(__file__).resolve().parent.parent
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
