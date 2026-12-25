"""判斷字幕語言，並把字幕燒進影片。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import unicodedata
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from workbench.common import Cue, JobStopped, _check_stop, _emit, cue_covers, ffmpeg_exe, parse_srt, read_text, render_srt
from workbench.config import _GENERATED_SUFFIX, _NO_WINDOW
from workbench.ffmpeg_run import _probe_duration, _run_ffmpeg_progress
from workbench.runtime import runtime_dir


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


_SUB_LINE_WIDTH = 52
_BREAK_AFTER = frozenset("，。、！？；：,.!?;:…～~　 ")
_PLAY_RES_X = 1920
_PLAY_RES_Y = 1080
_SETTINGS_NAME = "settings.json"
_AUDIO_PREVIEW_SIZE = (1280, 720)

SUBTITLE_FONTS = (
    ("Microsoft JhengHei", "微軟正黑體"),
    ("Microsoft JhengHei UI", "微軟正黑體 UI"),
    ("Microsoft YaHei", "微軟雅黑"),
    ("Microsoft YaHei UI", "微軟雅黑 UI"),
    ("PMingLiU", "新細明體"),
    ("MingLiU", "細明體"),
    ("DFKai-SB", "標楷體"),
    ("KaiTi", "楷體"),
    ("Noto Sans TC", "Noto Sans TC"),
    ("Noto Serif TC", "Noto Serif TC"),
    ("Yu Gothic UI", "Yu Gothic UI"),
    ("Yu Gothic", "Yu Gothic"),
    ("Yu Mincho", "Yu Mincho"),
    ("Meiryo", "Meiryo"),
    ("MS Gothic", "MS Gothic"),
    ("MS PGothic", "MS PGothic"),
    ("MS Mincho", "MS Mincho"),
    ("Noto Sans JP", "Noto Sans JP"),
    ("Arial", "Arial"),
    ("Segoe UI", "Segoe UI"),
    ("Tahoma", "Tahoma"),
    ("Verdana", "Verdana"),
)

SUBTITLE_ALIGNMENTS = (
    (7, "上左"),
    (8, "上中"),
    (9, "上右"),
    (4, "中左"),
    (5, "正中"),
    (6, "中右"),
    (1, "下左"),
    (2, "下中"),
    (3, "下右"),
)

_ALIGNMENT_LABELS = {code: label for code, label in SUBTITLE_ALIGNMENTS}


@dataclass
class SubtitleStyle:
    """燒錄字幕的外觀。尺寸以 1920×1080 畫布為準，其他解析度由 libass 等比縮放。"""

    font_name: str = "Microsoft JhengHei"
    font_size: int = 42
    bold: bool = True
    italic: bool = False
    primary_color: str = "#FFFFFF"
    outline_color: str = "#000000"
    outline: float = 3.0
    shadow: float = 0.0
    alignment: int = 2
    offset_x: int = 0
    offset_y: int = 0
    pad_left: int = 80
    pad_right: int = 80
    pad_v: int = 42
    wrap_width: int = 52
    wrap_auto: bool = False
    line_spacing: int = 8
    box: bool = False
    box_color: str = "#000000"

    def clamp(self) -> "SubtitleStyle":
        fonts = {name for name, _label in SUBTITLE_FONTS}
        font_name = self.font_name if self.font_name in fonts else "Microsoft JhengHei"
        alignment = int(self.alignment) if int(self.alignment) in _ALIGNMENT_LABELS else 2
        return SubtitleStyle(
            font_name=font_name,
            font_size=_clamp_int(self.font_size, 16, 96, 42),
            bold=bool(self.bold),
            italic=bool(self.italic),
            primary_color=_normalize_hex(self.primary_color, "#FFFFFF"),
            outline_color=_normalize_hex(self.outline_color, "#000000"),
            outline=_clamp_float(self.outline, 0.0, 8.0, 3.0),
            shadow=_clamp_float(self.shadow, 0.0, 8.0, 0.0),
            alignment=alignment,
            offset_x=_clamp_int(self.offset_x, -800, 800, 0),
            offset_y=_clamp_int(self.offset_y, -500, 500, 0),
            pad_left=_clamp_int(self.pad_left, 0, 600, 80),
            pad_right=_clamp_int(self.pad_right, 0, 600, 80),
            pad_v=_clamp_int(self.pad_v, 0, 400, 42),
            wrap_width=_clamp_int(self.wrap_width, 12, 120, 52),
            wrap_auto=bool(self.wrap_auto),
            line_spacing=_clamp_int(self.line_spacing, 0, 40, 8),
            box=bool(self.box),
            box_color=_normalize_hex(self.box_color, "#000000"),
        )

    def to_dict(self) -> dict:
        return asdict(self.clamp())

    @classmethod
    def from_dict(cls, data: dict | None) -> "SubtitleStyle":
        raw = data if isinstance(data, dict) else {}
        known = {item.name for item in fields(cls)}
        payload = {key: raw[key] for key in known if key in raw}
        try:
            return cls(**payload).clamp()
        except (TypeError, ValueError):
            return cls().clamp()

    def summary(self) -> str:
        style = self.clamp()
        font_label = dict(SUBTITLE_FONTS).get(style.font_name, style.font_name)
        align = _ALIGNMENT_LABELS.get(style.alignment, "下中")
        wrap = wrap_width_for_style(style)
        wrap_text = f"每行 {wrap}" if wrap == style.wrap_width else f"每行 {wrap}（安全區上限）"
        return (
            f"{font_label} {style.font_size} · {align} · "
            f"左右留白 {style.pad_left}/{style.pad_right} · {wrap_text}"
        )


def _clamp_int(value, low: int, high: int, fallback: int) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))


def _clamp_float(value, low: float, high: float, fallback: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))


def _normalize_hex(value: str, fallback: str) -> str:
    raw = str(value or "").strip().lstrip("#")
    if len(raw) == 3 and all(ch in "0123456789abcdefABCDEF" for ch in raw):
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in raw):
        return fallback
    return f"#{raw.upper()}"


def default_subtitle_style() -> SubtitleStyle:
    return SubtitleStyle().clamp()


def settings_path() -> Path:
    return runtime_dir() / _SETTINGS_NAME


def _read_settings() -> dict:
    path = settings_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_settings(data: dict) -> None:
    path = settings_path()
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def load_subtitle_style() -> SubtitleStyle:
    return SubtitleStyle.from_dict(_read_settings().get("subtitle_style"))


def save_subtitle_style(style: SubtitleStyle) -> SubtitleStyle:
    saved = style.clamp()
    data = _read_settings()
    data["subtitle_style"] = saved.to_dict()
    _write_settings(data)
    return saved


_RECENT_COLOR_LIMIT = 8


def _clean_recent_colors(rows) -> list[str]:
    colors: list[str] = []
    seen: set[str] = set()
    if not isinstance(rows, list):
        return colors
    for item in rows:
        color = _normalize_hex(str(item), "")
        if not color or color in seen:
            continue
        seen.add(color)
        colors.append(color)
        if len(colors) >= _RECENT_COLOR_LIMIT:
            break
    return colors


def load_recent_subtitle_colors() -> list[str]:
    return _clean_recent_colors(_read_settings().get("subtitle_recent_colors"))


def remember_subtitle_color(color: str) -> list[str]:
    normalized = _normalize_hex(color, "")
    current = load_recent_subtitle_colors()
    if not normalized:
        return current
    colors = [normalized] + [item for item in current if item != normalized]
    colors = colors[:_RECENT_COLOR_LIMIT]
    data = _read_settings()
    data["subtitle_recent_colors"] = colors
    _write_settings(data)
    return colors


def list_subtitle_presets() -> list[dict]:
    rows = _read_settings().get("subtitle_presets")
    if not isinstance(rows, list):
        return []
    presets: list[dict] = []
    seen: set[str] = set()
    for item in rows:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        presets.append({"name": name, "style": SubtitleStyle.from_dict(item.get("style")).to_dict()})
    return presets


def save_subtitle_preset(name: str, style: SubtitleStyle) -> list[dict]:
    label = str(name or "").strip()
    if not label:
        raise RuntimeError("請替這組字幕設定取一個名字。")
    if len(label) > 40:
        raise RuntimeError("組合名稱請不要超過 40 個字。")
    presets = [item for item in list_subtitle_presets() if item["name"] != label]
    presets.append({"name": label, "style": style.clamp().to_dict()})
    data = _read_settings()
    data["subtitle_presets"] = presets
    _write_settings(data)
    return presets


def delete_subtitle_preset(name: str) -> list[dict]:
    label = str(name or "").strip()
    presets = [item for item in list_subtitle_presets() if item["name"] != label]
    data = _read_settings()
    data["subtitle_presets"] = presets
    _write_settings(data)
    return presets


# libass 實際畫出來的中日文字寬，相對字級的比例。微軟正黑體這類字型會比字級窄。
_FONT_CJK_SCALE = {
    "Microsoft JhengHei": 0.76,
    "Microsoft JhengHei UI": 0.76,
    "Microsoft YaHei": 0.77,
    "Microsoft YaHei UI": 0.77,
    "PMingLiU": 1.0,
    "MingLiU": 1.0,
    "Yu Gothic UI": 0.76,
    "Yu Gothic": 0.76,
    "Yu Mincho": 1.0,
    "Meiryo": 0.68,
    "MS Gothic": 1.0,
    "MS PGothic": 1.0,
    "MS Mincho": 1.0,
    "DFKai-SB": 1.0,
    "KaiTi": 1.0,
    "Noto Sans TC": 0.92,
    "Noto Serif TC": 0.96,
    "Noto Sans JP": 0.92,
    "Arial": 1.0,
    "Segoe UI": 1.0,
    "Tahoma": 1.0,
    "Verdana": 1.0,
}


def _subtitle_unit_px(style: SubtitleStyle) -> float:
    """一個寬度單位的估計像素。中日文算 2 單位，寬度依實際燒錄字型估算。"""
    scale = _FONT_CJK_SCALE.get(style.font_name, 1.0)
    return max(style.font_size * scale / 2.0, 1.0)


def subtitle_safe_box_pixels(
    style: SubtitleStyle | None,
    frame_width: int,
    frame_height: int,
) -> tuple[float, float, float, float]:
    """把安全區換算成指定畫面寬高上的像素範圍。"""
    left, right, top, bottom = subtitle_safe_box(style)
    width = max(int(frame_width), 1)
    height = max(int(frame_height), 1)
    return (
        left * width / _PLAY_RES_X,
        right * width / _PLAY_RES_X,
        top * height / _PLAY_RES_Y,
        bottom * height / _PLAY_RES_Y,
    )


def subtitle_safe_box(style: SubtitleStyle | None = None) -> tuple[int, int, int, int]:
    """回傳字幕安全區的左、右、上、下邊界，座標以 1920×1080 為準。"""
    current = (style or default_subtitle_style()).clamp()
    left = current.pad_left
    right = _PLAY_RES_X - current.pad_right
    top = current.pad_v
    bottom = _PLAY_RES_Y - current.pad_v
    if right - left < 80:
        left, right = 0, _PLAY_RES_X
    if bottom - top < 40:
        top, bottom = 0, _PLAY_RES_Y
    return left, right, top, bottom


def wrap_capacity_for_style(style: SubtitleStyle | None = None) -> int:
    """安全區寬度大約能放下的換行單位，已扣掉外框和一點餘裕。"""
    current = (style or default_subtitle_style()).clamp()
    left, right, _top, _bottom = subtitle_safe_box(current)
    usable = (right - left) - (2 * current.outline) - 8
    units = int(usable / _subtitle_unit_px(current))
    return max(2, units)


def wrap_width_for_style(style: SubtitleStyle | None = None) -> int:
    """實際換行寬度：閱讀寬度和安全區容量取比較嚴的那個。"""
    current = (style or default_subtitle_style()).clamp()
    return max(2, min(current.wrap_width, wrap_capacity_for_style(current)))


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


def _prepare_subtitle(source: Path, dest: Path, style: SubtitleStyle | None = None) -> None:
    text = read_text(source).replace("\r\n", "\n").replace("\r", "\n")
    if "-->" not in text:
        raise RuntimeError("這個檔案不是字幕（找不到時間軸）。請選 .srt。")
    dest.write_text(text, encoding="utf-8", newline="\n")
    cues = parse_srt(dest)
    if not cues:
        raise RuntimeError("這個檔案不是字幕（找不到時間軸）。請選 .srt。")
    max_width = wrap_width_for_style(style)
    for cue in cues:
        cue.text = wrap_subtitle_text(cue.text, max_width)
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


def _hex_to_ass(color: str, alpha: str = "00") -> str:
    raw = _normalize_hex(color, "#FFFFFF").lstrip("#")
    red, green, blue = raw[0:2], raw[2:4], raw[4:6]
    return f"&H{alpha}{blue}{green}{red}"


def _ass_font_name(name: str) -> str:
    cleaned = re.sub(r"[,\\]", "", name or "").strip()
    return cleaned or "Microsoft JhengHei"


def _style_anchor(style: SubtitleStyle) -> tuple[int, int]:
    current = style.clamp()
    left, right, top, bottom = subtitle_safe_box(current)
    column = (current.alignment - 1) % 3
    row = (current.alignment - 1) // 3
    if column == 0:
        x = left
    elif column == 2:
        x = right
    else:
        x = (left + right) // 2
    if row == 0:
        y = bottom
    elif row == 2:
        y = top
    else:
        y = (top + bottom) // 2

    block_w = wrap_width_for_style(current) * _subtitle_unit_px(current) + (2 * current.outline)
    if column == 0:
        min_x, max_x = left, right - block_w
    elif column == 2:
        min_x, max_x = left + block_w, right
    else:
        half = block_w / 2.0
        min_x, max_x = left + half, right - half
    if min_x > max_x:
        min_x = max_x = float(x)
    x = int(round(min(max(x + current.offset_x, min_x), max_x)))
    y = int(round(min(max(y + current.offset_y, top), bottom)))
    return x, y


def _ass_style_line(style: SubtitleStyle) -> str:
    current = style.clamp()
    bold = -1 if current.bold else 0
    italic = -1 if current.italic else 0
    border = 3 if current.box else 1
    outline = current.outline if current.outline > 0 else (4.0 if current.box else 0.0)
    outline_color = current.box_color if current.box else current.outline_color
    back_color = current.box_color if current.box else "#000000"
    back_alpha = "00" if current.box else "64"
    return (
        f"Style: Default,{_ass_font_name(current.font_name)},{current.font_size},"
        f"{_hex_to_ass(current.primary_color)},&H000000FF,{_hex_to_ass(outline_color)},{_hex_to_ass(back_color, back_alpha)},"
        f"{bold},{italic},0,0,100,100,0,0,{border},{outline:g},{current.shadow:g},"
        f"{current.alignment},{current.pad_left},{current.pad_right},{current.pad_v},1"
    )


def _cues_overlap(left: Cue, right: Cue) -> bool:
    return left.start < right.end and right.start < left.end


def count_subtitle_overlaps(cues: list[Cue]) -> int:
    """回傳時間軸互相重疊的字幕對數。前後相接不算重疊。"""
    ordered = sorted(cues, key=lambda cue: (cue.start, cue.end))
    count = 0
    for index, cue in enumerate(ordered):
        for other in ordered[index + 1 :]:
            if other.start >= cue.end:
                break
            if _cues_overlap(cue, other):
                count += 1
    return count


def _effective_outline(style: SubtitleStyle) -> float:
    current = style.clamp()
    if current.outline > 0:
        return current.outline
    return 4.0 if current.box else 0.0


def _cue_block_height(style: SubtitleStyle, text: str) -> float:
    """依字級、行數、外框和陰影估算一句字幕實際佔的高度，再留出錯開空隙。"""
    current = style.clamp()
    lines = max(1, len([line for line in (text or "").split("\n") if line.strip()]))
    outline = _effective_outline(current)
    shadow = max(current.shadow, 0.0)
    line_h = current.font_size + outline * 2 + shadow
    leading = float(current.line_spacing)
    gap = max(10.0, current.font_size * 0.32)
    return lines * line_h + max(0, lines - 1) * leading + gap


def _stack_direction(alignment: int) -> int:
    """靠上的字幕往下錯開，其餘往上錯開。"""
    return 1 if ((int(alignment) - 1) // 3) == 2 else -1


def _stacked_y(style: SubtitleStyle, cues: list[Cue], cue_index: int, stamp: float, base_y: int) -> int:
    active = [index for index, cue in enumerate(cues) if cue_covers(cues[index], stamp)]
    if cue_index not in active:
        return base_y
    ordered = sorted(active, key=lambda index: (cues[index].start, index))
    direction = _stack_direction(style.alignment)
    positions: dict[int, float] = {}
    shift = 0.0
    for index in ordered:
        positions[index] = base_y + direction * shift
        shift += _cue_block_height(style, cues[index].text)
    _left, _right, top, bottom = subtitle_safe_box(style)
    heights = {index: _cue_block_height(style, cues[index].text) for index in ordered}
    if direction < 0:
        stack_top = min(positions[index] - heights[index] for index in ordered)
        stack_bottom = max(positions[index] for index in ordered)
    else:
        stack_top = min(positions[index] for index in ordered)
        stack_bottom = max(positions[index] + heights[index] for index in ordered)
    group_dy = 0.0
    if stack_bottom - stack_top > bottom - top:
        group_dy = top - stack_top
    elif stack_top < top:
        group_dy = top - stack_top
    elif stack_bottom > bottom:
        group_dy = bottom - stack_bottom
    y = positions[cue_index] + group_dy
    return int(round(min(max(y, 8), _PLAY_RES_Y - 8)))


def _dialogue_line(style: SubtitleStyle, start: float, end: float, pos_x: int, pos_y: int, body: str) -> str:
    tagged = f"{{\\an{style.alignment}\\pos({pos_x},{pos_y})}}{body}"
    return f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Default,,0,0,0,,{tagged}"


def _line_step(style: SubtitleStyle) -> float:
    current = style.clamp()
    return current.font_size + current.line_spacing + _effective_outline(current) * 2 + current.shadow


def _dialogue_lines(
    style: SubtitleStyle, start: float, end: float, pos_x: int, pos_y: int, text: str,
) -> list[str]:
    current = style.clamp()
    lines = [line for line in (text or "").split("\n") if line.strip()]
    if not lines:
        return []
    if len(lines) == 1:
        return [_dialogue_line(current, start, end, pos_x, pos_y, _ass_text(lines[0]))]
    step = _line_step(current)
    row = (current.alignment - 1) // 3
    count = len(lines)
    events: list[str] = []
    for index, line in enumerate(lines):
        if row == 2:
            y = pos_y + index * step
        elif row == 1:
            y = pos_y + (index - (count - 1) / 2.0) * step
        else:
            y = pos_y - (count - 1 - index) * step
        y = int(round(min(max(y, 8), _PLAY_RES_Y - 8)))
        events.append(_dialogue_line(current, start, end, pos_x, y, _ass_text(line)))
    return events


def _stacked_dialogues(cues: list[Cue], style: SubtitleStyle) -> list[str]:
    current = style.clamp()
    pos_x, pos_y = _style_anchor(current)
    events: list[str] = []
    for index, cue in enumerate(cues):
        body = _ass_text(cue.text)
        if not body or cue.end <= cue.start:
            continue
        points = {cue.start, cue.end}
        for other in cues:
            if other is cue:
                continue
            if cue.start < other.start < cue.end:
                points.add(other.start)
            if cue.start < other.end < cue.end:
                points.add(other.end)
        ordered = sorted(points)
        for start, end in zip(ordered, ordered[1:]):
            if end - start < 0.01:
                continue
            stamp = (start + end) / 2
            y = _stacked_y(current, cues, index, stamp, pos_y)
            events.extend(_dialogue_lines(current, start, end, pos_x, y, cue.text))
    return events


def _preview_dialogues(cues: list[Cue], style: SubtitleStyle, stamp: float) -> list[str]:
    current = style.clamp()
    pos_x, pos_y = _style_anchor(current)
    events: list[str] = []
    for index, cue in enumerate(cues):
        if not cue_covers(cue, stamp):
            continue
        body = _ass_text(cue.text)
        if not body:
            continue
        y = _stacked_y(current, cues, index, stamp, pos_y)
        events.extend(_dialogue_lines(current, 0.0, 5.0, pos_x, y, cue.text))
    return events


def preview_stamp_for_cue(cues: list[Cue], index: int) -> float:
    cue = cues[index]
    for other_index, other in enumerate(cues):
        if other_index == index or not _cues_overlap(cue, other):
            continue
        start = max(cue.start, other.start)
        end = min(cue.end, other.end)
        if end > start:
            return start + (end - start) * 0.5
    return cue.start + max(0.0, (cue.end - cue.start) * 0.35)


def _write_ass(
    srt_path: Path,
    ass_path: Path,
    style: SubtitleStyle | None = None,
    *,
    preview_stamp: float | None = None,
) -> None:
    current = (style or default_subtitle_style()).clamp()
    cues = parse_srt(srt_path)
    max_width = wrap_width_for_style(current)
    wrapped = [Cue(cue.start, cue.end, wrap_subtitle_text(cue.text, max_width)) for cue in cues]
    if preview_stamp is None:
        events = _stacked_dialogues(wrapped, current)
    else:
        events = _preview_dialogues(wrapped, current, preview_stamp)
    content = "\n".join([
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {_PLAY_RES_X}",
        f"PlayResY: {_PLAY_RES_Y}",
        "WrapStyle: 2",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        _ass_style_line(current),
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


def probe_video_size(path: Path) -> tuple[int, int] | None:
    proc = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=_NO_WINDOW,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    for line in (proc.stderr or "").splitlines():
        if "Video:" not in line:
            continue
        match = re.search(r"(\d{2,5})x(\d{2,5})", line)
        if match:
            width, height = int(match.group(1)), int(match.group(2))
            if width > 0 and height > 0:
                return width, height
    return None


def load_preview_cues(subtitle: Path, style: SubtitleStyle | None = None) -> list[Cue]:
    path = Path(subtitle)
    if not path.is_file():
        raise RuntimeError(f"找不到字幕檔：{path}")
    cues = parse_srt(path)
    if not cues:
        raise RuntimeError("這個檔案不是字幕（找不到時間軸）。請選 .srt。")
    max_width = wrap_width_for_style(style)
    wrapped: list[Cue] = []
    for cue in cues:
        wrapped.append(Cue(cue.start, cue.end, wrap_subtitle_text(cue.text, max_width)))
    return wrapped


def cue_char_count(text: str) -> int:
    return len((text or "").replace("\n", "").replace("\r", "").strip())


def default_preview_cue_index(cues: list[Cue]) -> int:
    """回傳字數最多的句子。字數相同時取比較前面的那一句。"""
    best = 0
    best_score = -1
    for index, cue in enumerate(cues):
        score = cue_char_count(cue.text)
        if score > best_score:
            best = index
            best_score = score
    return best


def _run_ffmpeg_still(cmd: list[str]) -> None:
    proc = subprocess.run(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=_NO_WINDOW,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        raise RuntimeError(detail[-1] if detail else "無法產生預覽畫面。")


def _extract_preview_frame(media: Path, stamp: float, dest: Path) -> tuple[int, int]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    suffix = media.suffix.lower()
    if suffix in _AUDIO_EXTS or suffix not in _VIDEO_EXTS:
        width, height = _AUDIO_PREVIEW_SIZE
        _run_ffmpeg_still([
            ffmpeg_exe(), "-y", "-hide_banner",
            "-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:d=1",
            "-frames:v", "1", str(dest),
        ])
        return width, height
    seek = max(0.0, float(stamp))
    try:
        _run_ffmpeg_still([
            ffmpeg_exe(), "-y", "-hide_banner",
            "-ss", f"{seek:.3f}", "-i", str(media),
            "-frames:v", "1", str(dest),
        ])
    except RuntimeError:
        _run_ffmpeg_still([
            ffmpeg_exe(), "-y", "-hide_banner",
            "-i", str(media), "-frames:v", "1", str(dest),
        ])
    size = probe_video_size(media) or probe_video_size(dest)
    if size:
        return size
    return _AUDIO_PREVIEW_SIZE


def render_subtitle_preview(
    media: Path,
    subtitle: Path,
    style: SubtitleStyle,
    cue_index: int,
    dest: Path,
    frame_path: Path | None = None,
) -> dict:
    """把指定字幕句燒到單張畫面上，供設定視窗預覽。"""
    media = Path(media)
    subtitle = Path(subtitle)
    dest = Path(dest)
    if not media.exists():
        raise RuntimeError(f"找不到影片或聲音檔：{media}")
    current = style.clamp()
    cues = load_preview_cues(subtitle, current)
    index = max(0, min(int(cue_index), len(cues) - 1))
    cue = cues[index]
    work = dest.parent
    work.mkdir(parents=True, exist_ok=True)
    frame = Path(frame_path) if frame_path else work / "preview_frame.png"
    stamp = preview_stamp_for_cue(cues, index)
    if frame_path and frame.is_file() and frame.stat().st_size > 0:
        size = probe_video_size(media) or probe_video_size(frame)
        width, height = size if size else _AUDIO_PREVIEW_SIZE
    else:
        width, height = _extract_preview_frame(media, stamp, frame)
    srt_path = work / "preview.srt"
    ass_path = work / "preview.ass"
    srt_path.write_text(render_srt(cues, "original"), encoding="utf-8", newline="\n")
    _write_ass(srt_path, ass_path, current, preview_stamp=stamp)
    overlap_here = any(
        other_index != index and _cues_overlap(cue, other)
        for other_index, other in enumerate(cues)
    )
    dest.unlink(missing_ok=True)
    _run_ffmpeg_still([
        ffmpeg_exe(), "-y", "-hide_banner",
        "-i", str(frame),
        "-vf", f"{_ass_filter(ass_path)},scale='min(960,iw)':-2",
        "-frames:v", "1",
        str(dest),
    ])
    if not dest.is_file() or dest.stat().st_size == 0:
        raise RuntimeError("預覽畫面沒有產出。")
    return {
        "index": index,
        "count": len(cues),
        "start": cue.start,
        "end": cue.end,
        "text": cue.text,
        "width": width,
        "height": height,
        "wrap_width": wrap_width_for_style(current),
        "overlap_here": overlap_here,
        "overlap_count": count_subtitle_overlaps(cues),
    }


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


def _burn_video(media: Path, srt_path: Path, dest: Path, on_progress, stop_event, duration: float | None, log_path: Path, progress_path: Path, size: str = "source", style: SubtitleStyle | None = None) -> None:
    ass_path = Path(os.environ.get("TEMP", ".")) / "yt_downloader_burn.ass"
    _write_ass(srt_path, ass_path, style)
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
    style: SubtitleStyle | None = None,
    dest: Path | None = None,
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
    if dest is None:
        stem = safe_output_stem(output_stem or "") or mux_output_stem(media, subtitle)
        dest = media.with_name(stem + ".mp4")
    else:
        dest = Path(dest)
        if dest.suffix.lower() != ".mp4":
            dest = dest.with_suffix(".mp4")
        dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.resolve() == media.resolve():
        raise RuntimeError("輸出檔名和來源檔相同，請改一個名字。")
    work = dest.with_name(dest.stem + ".part.mp4")
    srt_path = dest.with_name(dest.stem + ".tmp.srt")
    log_path = dest.with_name(dest.stem + ".ffmpeg.log")
    progress_path = dest.with_name(dest.stem + ".progress.txt")
    _check_stop(stop_event)
    burn_style = (style or load_subtitle_style()).clamp()
    _emit(on_progress, f"字幕樣式：{burn_style.summary()}")
    _prepare_subtitle(subtitle, srt_path, burn_style)
    overlap_count = count_subtitle_overlaps(parse_srt(srt_path))
    if overlap_count:
        _emit(on_progress, f"這份字幕有 {overlap_count} 處時間重疊，畫面會把同時出現的句子錯開顯示。")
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
                    style=burn_style,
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
