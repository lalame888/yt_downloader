"""簡單剪輯影片，並依剪輯結果調整字幕時間。"""

from __future__ import annotations

import re
import subprocess
import threading
from pathlib import Path

from workbench.common import Cue, JobStopped, _check_stop, _emit, _spare_name, ffmpeg_exe, format_ts, parse_srt, write_srt
from workbench.config import _NO_WINDOW
from workbench.ffmpeg_run import _probe_duration, _run_ffmpeg, _run_ffmpeg_progress

VIDEO_EXTS = {".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi"}
AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma"}
MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS

_TIME_HMS = re.compile(
    r"^(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:[,.](\d{1,3}))?$"
)
_SPARE_TAIL = re.compile(r"^(.*)\((\d+)\)$")
_TIME_SEC = re.compile(r"^(\d+)(?:[,.](\d{1,3}))?$")
_MIN_KEEP = 0.05
_MIN_CUE = 0.04


def parse_edit_time(raw: str) -> float:
    """讀剪輯欄位的時間。可用 12.5、1:02、01:02:03,500。"""
    text = (raw or "").strip().replace("，", ",").replace("．", ".")
    if not text:
        raise ValueError("請填時間。")
    match = _TIME_HMS.fullmatch(text)
    if match:
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2))
        seconds = int(match.group(3))
        frac = match.group(4) or "0"
        millis = int(frac.ljust(3, "0"))
        if minutes >= 60 or seconds >= 60:
            raise ValueError("時間格式不正確。")
        return hours * 3600 + minutes * 60 + seconds + millis / 1000
    match = _TIME_SEC.fullmatch(text.replace(",", "."))
    if match:
        whole = int(match.group(1))
        frac = match.group(2) or "0"
        return whole + int(frac.ljust(3, "0")) / 1000
    raise ValueError("時間請寫成 12.5、1:02 或 00:01:02,500。")


def format_edit_time(seconds: float) -> str:
    return format_ts(max(0.0, float(seconds)))


def probe_media(path: Path) -> dict:
    path = Path(path)
    if not path.is_file():
        raise RuntimeError(f"找不到影片或聲音檔：{path}")
    suffix = path.suffix.lower()
    if suffix not in MEDIA_EXTS:
        raise RuntimeError("請選 MP4、MKV、WEBM，或 MP3 這類聲音檔。")
    proc = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=_NO_WINDOW,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    info = proc.stderr or ""
    duration = _probe_duration(path)
    if not duration or duration <= 0:
        raise RuntimeError("讀不到這個檔案的長度。")
    has_video = "Video:" in info and suffix in VIDEO_EXTS
    has_audio = "Audio:" in info
    if not has_video and not has_audio:
        raise RuntimeError("這個檔案沒有畫面，也沒有聲音。")
    width = height = 0
    if has_video:
        for line in info.splitlines():
            if "Video:" not in line:
                continue
            match = re.search(r"(\d{2,5})x(\d{2,5})", line)
            if match:
                width, height = int(match.group(1)), int(match.group(2))
                break
    return {
        "duration": float(duration),
        "has_video": has_video,
        "has_audio": has_audio,
        "width": width,
        "height": height,
        "audio_only": not has_video,
    }


def extract_frame(media: Path, stamp: float, dest: Path) -> None:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    media = Path(media)
    seek = max(0.0, float(stamp))
    cmd = [
        ffmpeg_exe(), "-y", "-hide_banner",
        "-ss", f"{seek:.3f}", "-i", str(media),
        "-frames:v", "1", "-vf", "scale='min(960,iw)':-2",
        str(dest),
    ]
    proc = subprocess.run(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=_NO_WINDOW,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode == 0 and dest.is_file() and dest.stat().st_size > 0:
        return
    fallback = [
        ffmpeg_exe(), "-y", "-hide_banner",
        "-i", str(media), "-frames:v", "1", "-vf", "scale='min(960,iw)':-2",
        str(dest),
    ]
    proc = subprocess.run(
        fallback,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=_NO_WINDOW,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0 or not dest.is_file() or dest.stat().st_size == 0:
        detail = (proc.stderr or "").strip().splitlines()
        raise RuntimeError(detail[-1] if detail else "無法讀取這個時間的畫面。")


def extract_play_audio(media: Path, dest: Path, stop_event: threading.Event | None = None) -> Path:
    """抽出一份 MP3，給剪輯視窗播放。原檔是 MP3 時直接使用。"""
    media = Path(media)
    dest = Path(dest)
    if media.suffix.lower() == ".mp3":
        return media
    dest.parent.mkdir(parents=True, exist_ok=True)
    _check_stop(stop_event)
    log_path = dest.with_suffix(".ffmpeg.log")
    cmd = [
        ffmpeg_exe(), "-y", "-hide_banner", "-i", str(media),
        "-vn", "-acodec", "libmp3lame", "-q:a", "4", str(dest),
    ]
    try:
        _run_ffmpeg(cmd, stop_event, log_path)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    if not dest.is_file() or dest.stat().st_size == 0:
        raise RuntimeError("無法抽出聲音來播放。")
    return dest


def normalize_ranges(ranges: list[tuple[float, float]], duration: float) -> list[tuple[float, float]]:
    cleaned: list[tuple[float, float]] = []
    limit = max(0.0, float(duration))
    for start, end in ranges:
        left = max(0.0, min(limit, float(start)))
        right = max(0.0, min(limit, float(end)))
        if right - left < _MIN_KEEP:
            continue
        cleaned.append((left, right))
    cleaned.sort()
    merged: list[tuple[float, float]] = []
    for start, end in cleaned:
        if merged and start <= merged[-1][1] + 0.001:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def subtract_range(
    keeps: list[tuple[float, float]],
    cut_start: float,
    cut_end: float,
    duration: float,
) -> list[tuple[float, float]]:
    start, end = sorted((float(cut_start), float(cut_end)))
    if end - start < _MIN_KEEP:
        raise RuntimeError("要刪除的範圍太短。")
    next_keeps: list[tuple[float, float]] = []
    for left, right in normalize_ranges(keeps, duration):
        if end <= left or start >= right:
            next_keeps.append((left, right))
            continue
        if start > left:
            next_keeps.append((left, start))
        if end < right:
            next_keeps.append((end, right))
    result = normalize_ranges(next_keeps, duration)
    if not result:
        raise RuntimeError("不能把整支影片都刪掉。")
    return result


def keep_only_range(start: float, end: float, duration: float) -> list[tuple[float, float]]:
    result = normalize_ranges([(start, end)], duration)
    if not result:
        raise RuntimeError("要保留的範圍太短。")
    return result


def clip_index_at(clips: list[tuple[float, float]], stamp: float) -> int | None:
    stamp = float(stamp)
    last = len(clips) - 1
    for index, (start, end) in enumerate(clips):
        if start <= stamp < end or (index == last and start <= stamp <= end + 0.001):
            return index
    return None


def split_clip_at(
    clips: list[tuple[float, float]],
    stamp: float,
    duration: float,
) -> list[tuple[float, float]]:
    """在播放位置切一刀，把所在片段分成兩段。"""
    stamp = max(0.0, min(float(duration), float(stamp)))
    index = clip_index_at(clips, stamp)
    if index is None:
        raise RuntimeError("播放位置要落在保留的片段上，才能切開。")
    start, end = clips[index]
    if stamp - start < _MIN_KEEP or end - stamp < _MIN_KEEP:
        raise RuntimeError("太靠近這一段的邊緣，請把播放位置移到片段中間再切。")
    return clips[:index] + [(start, stamp), (stamp, end)] + clips[index + 1 :]


def delete_clip_at(clips: list[tuple[float, float]], index: int) -> list[tuple[float, float]]:
    if index < 0 or index >= len(clips):
        raise RuntimeError("請先在影軌上點選要刪除的那一段。")
    if len(clips) <= 1:
        raise RuntimeError("不能把整支影片都刪掉。")
    return clips[:index] + clips[index + 1 :]


def insert_range(
    ranges: list[tuple[float, float]],
    start: float,
    end: float,
) -> list[tuple[float, float]]:
    """把一段時間插回清單，並依開始時間排序。"""
    left, right = sorted((float(start), float(end)))
    if right - left < _MIN_KEEP:
        raise RuntimeError("這一段太短，無法復原。")
    next_ranges = list(ranges) + [(left, right)]
    next_ranges.sort()
    return next_ranges


def remove_range_at(
    ranges: list[tuple[float, float]],
    index: int,
    empty_message: str,
) -> list[tuple[float, float]]:
    if index < 0 or index >= len(ranges):
        raise RuntimeError(empty_message)
    return ranges[:index] + ranges[index + 1 :]


def ranges_duration(ranges: list[tuple[float, float]]) -> float:
    return sum(max(0.0, end - start) for start, end in ranges)


def is_full_keep(ranges: list[tuple[float, float]], duration: float) -> bool:
    cleaned = normalize_ranges(ranges, duration)
    return len(cleaned) == 1 and cleaned[0][0] <= 0.001 and cleaned[0][1] >= duration - 0.05


def remap_cues(cues: list[Cue], keeps: list[tuple[float, float]], duration: float) -> list[Cue]:
    """依保留片段重算字幕時間。被剪掉的句子會拿掉，跨過剪接點的句子會切開。"""
    ranges = normalize_ranges(keeps, duration)
    mapped: list[Cue] = []
    offset = 0.0
    for start, end in ranges:
        for cue in cues:
            overlap_start = max(cue.start, start)
            overlap_end = min(cue.end, end)
            if overlap_end - overlap_start < _MIN_CUE:
                continue
            mapped.append(
                Cue(
                    offset + (overlap_start - start),
                    offset + (overlap_end - start),
                    cue.text,
                    cue.translated,
                )
            )
        offset += end - start
    return _merge_touching_cues(mapped)


def _merge_touching_cues(cues: list[Cue]) -> list[Cue]:
    if not cues:
        return []
    ordered = sorted(cues, key=lambda cue: (cue.start, cue.end))
    merged = [ordered[0]]
    for cue in ordered[1:]:
        last = merged[-1]
        same = last.text == cue.text and last.translated == cue.translated
        if same and cue.start <= last.end + 0.02:
            last.end = max(last.end, cue.end)
        else:
            merged.append(cue)
    return merged


def shift_cues(cues: list[Cue], delta: float) -> list[Cue]:
    moved: list[Cue] = []
    for cue in cues:
        start = cue.start + delta
        end = cue.end + delta
        if end <= 0:
            continue
        if start < 0:
            start = 0.0
        if end <= start:
            end = start + 0.2
        moved.append(Cue(start, end, cue.text, cue.translated))
    return moved


def split_cue_at(cues: list[Cue], index: int, stamp: float) -> list[Cue]:
    if index < 0 or index >= len(cues):
        raise RuntimeError("請先選一句字幕。")
    cue = cues[index]
    cut = float(stamp)
    if cut <= cue.start + _MIN_CUE or cut >= cue.end - _MIN_CUE:
        raise RuntimeError("播放位置要落在這一句中間，才能拆開。")
    left = Cue(cue.start, cut, cue.text, cue.translated)
    right = Cue(cut, cue.end, cue.text, cue.translated)
    return cues[:index] + [left, right] + cues[index + 1 :]


def merge_cue_with_next(cues: list[Cue], index: int) -> list[Cue]:
    if index < 0 or index >= len(cues) - 1:
        raise RuntimeError("請選一句字幕，而且後面還要有下一句。")
    first = cues[index]
    second = cues[index + 1]
    text = first.text.strip()
    extra = second.text.strip()
    if extra and extra != text:
        text = f"{text}\n{extra}" if text else extra
    translated = first.translated.strip()
    extra_tr = second.translated.strip()
    if extra_tr and extra_tr != translated:
        translated = f"{translated}\n{extra_tr}" if translated else extra_tr
    merged = Cue(first.start, max(first.end, second.end), text, translated)
    return cues[:index] + [merged] + cues[index + 2 :]


def delete_cue(cues: list[Cue], index: int) -> list[Cue]:
    if index < 0 or index >= len(cues):
        raise RuntimeError("請先選一句字幕。")
    return cues[:index] + cues[index + 1 :]


def replace_cue(cues: list[Cue], index: int, start: float, end: float, text: str) -> list[Cue]:
    if index < 0 or index >= len(cues):
        raise RuntimeError("請先選一句字幕。")
    body = (text or "").strip()
    if not body:
        raise RuntimeError("字幕內容不能空白。若要拿掉這一句，請按刪除。")
    left = max(0.0, float(start))
    right = float(end)
    if right <= left:
        raise RuntimeError("結束時間要晚於開始時間。")
    updated = list(cues)
    updated[index] = Cue(left, right, body, cues[index].translated)
    return updated


def load_edit_cues(path: Path) -> list[Cue]:
    cues = parse_srt(path)
    if not cues:
        raise RuntimeError("這個檔案不是字幕（找不到時間軸）。請選 .srt。")
    return cues


def edited_media_suffix(media: Path, burn: bool = False) -> str:
    if burn:
        return ".mp4"
    media = Path(media)
    suffix = media.suffix if media.suffix.lower() in MEDIA_EXTS else ".mp4"
    if suffix.lower() not in AUDIO_EXTS:
        suffix = ".mp4"
    return suffix


def next_available_path(path: Path) -> Path:
    """同名檔已存在時，改成 檔名(1)、檔名(2)。"""
    path = Path(path)
    if not path.exists():
        return path
    match = _SPARE_TAIL.fullmatch(path.stem)
    base = match.group(1) if match else path.stem
    number = int(match.group(2)) + 1 if match else 1
    while True:
        candidate = path.with_name(f"{base}({number}){path.suffix}")
        if not candidate.exists():
            return candidate
        number += 1


def clean_export_filename(name: str, suffix: str) -> str:
    """整理使用者填的輸出檔名，並補上正確副檔名。"""
    text = Path((name or "").strip().strip('"')).name
    if not text:
        raise RuntimeError("請填輸出檔名。")
    if text.lower().endswith(suffix.lower()):
        stem = text[: -len(suffix)]
    else:
        stem = Path(text).stem if Path(text).suffix else text
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", stem).strip().rstrip(". ")
    if not stem:
        raise RuntimeError("請填輸出檔名。")
    return f"{stem}{suffix}"


def suggest_edited_media_path(media: Path, folder: Path | None = None, burn: bool = False) -> Path:
    """預設輸出路徑。同名檔已存在時改成 檔名(1)、檔名(2)。"""
    media = Path(media)
    folder = Path(folder) if folder else media.parent
    suffix = edited_media_suffix(media, burn=burn)
    return next_available_path(folder / f"{media.stem}-剪輯{suffix}")


def edited_media_path(media: Path) -> Path:
    return suggest_edited_media_path(media)


def edited_subtitle_path(subtitle: Path) -> Path:
    subtitle = Path(subtitle)
    return _spare_name(subtitle.with_name(f"{subtitle.stem}-剪輯.srt"))


def suggest_edited_subtitle_path(subtitle: Path, folder: Path | None = None) -> Path:
    """預設字幕儲存路徑。同名檔已存在時改成 檔名(1)、檔名(2)。"""
    subtitle = Path(subtitle)
    folder = Path(folder) if folder else subtitle.parent
    return next_available_path(folder / f"{subtitle.stem}-剪輯.srt")


def resolve_subtitle_save(folder: Path, filename: str, source: Path | None = None) -> Path:
    """依使用者選的資料夾和檔名，決定不會覆蓋原字幕的儲存路徑。"""
    folder = Path(folder)
    dest = next_available_path(folder / clean_export_filename(filename, ".srt"))
    if source is not None and dest.resolve() == Path(source).resolve():
        dest = next_available_path(folder / f"{Path(source).stem}-剪輯.srt")
    return dest


def resolve_edit_export(
    media: Path,
    folder: Path,
    filename: str,
    subtitle: Path | None = None,
    has_cues: bool = False,
    burn: bool = False,
) -> tuple[Path, Path | None]:
    """依使用者選的資料夾和檔名，決定不會覆蓋既有檔的輸出路徑。"""
    media = Path(media)
    folder = Path(folder)
    if not str(folder).strip():
        raise RuntimeError("請選輸出資料夾。")
    suffix = edited_media_suffix(media, burn=burn)
    dest = next_available_path(folder / clean_export_filename(filename, suffix))
    if dest.resolve() == media.resolve():
        dest = next_available_path(folder / f"{media.stem}-剪輯{suffix}")
    subtitle_dest = None
    if has_cues:
        subtitle_dest = next_available_path(folder / f"{dest.stem}.srt")
        if subtitle is not None and subtitle_dest.resolve() == Path(subtitle).resolve():
            subtitle_dest = next_available_path(folder / f"{dest.stem}-剪輯.srt")
    return dest, subtitle_dest


def save_edited_subtitle(path: Path, cues: list[Cue]) -> Path:
    path = Path(path)
    if not cues:
        raise RuntimeError("沒有字幕可以儲存。")
    write_srt(path, cues, "original")
    return path


def _concat_filters(keeps: list[tuple[float, float]], has_video: bool, has_audio: bool) -> tuple[str, list[str]]:
    parts: list[str] = []
    labels: list[str] = []
    for index, (start, end) in enumerate(keeps):
        if has_video:
            parts.append(
                f"[0:v]trim=start={start:.3f}:end={end:.3f},setpts=PTS-STARTPTS[v{index}]"
            )
            labels.append(f"[v{index}]")
        if has_audio:
            parts.append(
                f"[0:a]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS[a{index}]"
            )
            labels.append(f"[a{index}]")
    count = len(keeps)
    if has_video and has_audio:
        parts.append(f"{''.join(labels)}concat=n={count}:v=1:a=1[v][a]")
        maps = ["-map", "[v]", "-map", "[a]"]
    elif has_video:
        parts.append(f"{''.join(labels)}concat=n={count}:v=1:a=0[v]")
        maps = ["-map", "[v]"]
    else:
        parts.append(f"{''.join(labels)}concat=n={count}:v=0:a=1[a]")
        maps = ["-map", "[a]"]
    return ";".join(parts), maps


def export_edited_media(
    media: Path,
    keeps: list[tuple[float, float]],
    dest: Path,
    on_progress,
    stop_event: threading.Event | None = None,
) -> Path:
    media = Path(media)
    dest = Path(dest)
    info = probe_media(media)
    ranges = normalize_ranges(keeps, info["duration"])
    if not ranges:
        raise RuntimeError("沒有要保留的片段。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    work = dest.with_name(dest.stem + ".part" + dest.suffix)
    log_path = dest.with_name(dest.stem + ".ffmpeg.log")
    progress_path = dest.with_name(dest.stem + ".progress.txt")
    _check_stop(stop_event)
    total = ranges_duration(ranges)
    _emit(on_progress, f"正在輸出剪輯結果，長度約 {format_edit_time(total)[:8]}。")
    work.unlink(missing_ok=True)
    try:
        if is_full_keep(ranges, info["duration"]) and media.suffix.lower() == dest.suffix.lower():
            cmd = [
                ffmpeg_exe(), "-y", "-hide_banner", "-nostats", "-progress", str(progress_path),
                "-i", str(media), "-c", "copy", str(work),
            ]
            try:
                _run_ffmpeg_progress(cmd, stop_event, on_progress, info["duration"], log_path, progress_path)
            except JobStopped:
                raise
            except Exception:
                _emit(on_progress, "無法直接複製原檔，改重新編碼再輸出。")
                _encode_ranges(media, ranges, work, info, on_progress, stop_event, log_path, progress_path, total)
        else:
            _encode_ranges(media, ranges, work, info, on_progress, stop_event, log_path, progress_path, total)
        if not work.exists() or work.stat().st_size == 0:
            raise RuntimeError("剪輯結束，但沒有產出檔案。")
        work.replace(dest)
        _emit(on_progress, f"完成：{dest}")
        return dest
    except JobStopped:
        raise JobStopped("已停止") from None
    finally:
        log_path.unlink(missing_ok=True)
        progress_path.unlink(missing_ok=True)
        if work.exists() and work.resolve() != dest.resolve():
            work.unlink(missing_ok=True)


def _encode_ranges(
    media: Path,
    ranges: list[tuple[float, float]],
    dest: Path,
    info: dict,
    on_progress,
    stop_event,
    log_path: Path,
    progress_path: Path,
    total: float,
) -> None:
    has_video = bool(info["has_video"])
    has_audio = bool(info["has_audio"])
    filters, maps = _concat_filters(ranges, has_video, has_audio)
    cmd = [
        ffmpeg_exe(), "-y", "-hide_banner", "-nostats", "-progress", str(progress_path),
        "-i", str(media),
        "-filter_complex", filters,
        *maps,
    ]
    if has_video:
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
    if has_audio:
        if dest.suffix.lower() == ".mp3":
            cmd += ["-c:a", "libmp3lame", "-q:a", "2"]
        elif dest.suffix.lower() == ".wav":
            cmd += ["-c:a", "pcm_s16le"]
        else:
            cmd += ["-c:a", "aac", "-b:a", "192k"]
    if dest.suffix.lower() == ".mp4":
        cmd += ["-movflags", "+faststart"]
    cmd.append(str(dest))
    try:
        _run_ffmpeg_progress(cmd, stop_event, on_progress, total, log_path, progress_path)
    except JobStopped:
        raise
    except Exception:
        if not has_audio:
            raise
        _emit(on_progress, "這次編碼沒有成功，改只保留畫面再試一次。" if has_video else "這次編碼沒有成功，改用一般聲音編碼再試一次。")
        if has_video:
            filters, maps = _concat_filters(ranges, True, False)
            retry = [
                ffmpeg_exe(), "-y", "-hide_banner", "-nostats", "-progress", str(progress_path),
                "-i", str(media), "-filter_complex", filters, *maps,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                "-an", "-movflags", "+faststart", str(dest),
            ]
        else:
            filters, maps = _concat_filters(ranges, False, True)
            retry = [
                ffmpeg_exe(), "-y", "-hide_banner", "-nostats", "-progress", str(progress_path),
                "-i", str(media), "-filter_complex", filters, *maps,
                "-c:a", "mp3", "-q:a", "2", str(dest),
            ]
        _run_ffmpeg_progress(retry, stop_event, on_progress, total, log_path, progress_path)
