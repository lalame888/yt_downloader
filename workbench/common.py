"""停止例外、進度回報、檔名清理、SRT 讀寫。"""

from __future__ import annotations

from dataclasses import dataclass

import os
import re
from pathlib import Path

from workbench.config import _INVALID, _LANG_CODE, _TS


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


def cue_covers(cue: Cue, stamp: float) -> bool:
    """字幕顯示區間為 [開始, 結束)。前後句剛好相接時，相接那一瞬只算下一句。"""
    return cue.start <= stamp < cue.end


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


def _spare_name(path: Path) -> Path:
    if not path.exists():
        return path
    number = 1
    while True:
        candidate = path.with_name(f"{path.stem}({number}){path.suffix}")
        if not candidate.exists():
            return candidate
        number += 1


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
