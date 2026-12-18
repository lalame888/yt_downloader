"""判斷字幕語言，並把字幕燒進影片。"""

from __future__ import annotations

import os
import re
import subprocess
import unicodedata
from pathlib import Path

from workbench.common import JobStopped, _check_stop, _emit, ffmpeg_exe, parse_srt, read_text, render_srt
from workbench.config import _GENERATED_SUFFIX, _NO_WINDOW
from workbench.ffmpeg_run import _probe_duration, _run_ffmpeg_progress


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
