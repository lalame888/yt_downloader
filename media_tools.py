"""下載、語音轉字幕、字幕翻譯。供視窗程式呼叫。"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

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
    ("small", "small（建議先用，約 500MB）"),
    ("medium", "medium（約 1.5GB）"),
    ("large-v3", "large-v3（最準、最慢，約 3GB）"),
    ("large-v3-turbo", "turbo（速度較快）"),
]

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


@dataclass
class VideoInfo:
    title: str
    url: str


def probe_video(url: str) -> VideoInfo:
    import yt_dlp

    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("_type") == "playlist":
        entries = [item for item in (info.get("entries") or []) if item]
        if not entries:
            raise RuntimeError("這個清單裡沒有可下載的影片。")
        info = entries[0]
    upload_date = str(info.get("upload_date") or "")
    if not re.fullmatch(r"\d{8}", upload_date):
        timestamp = info.get("timestamp") or info.get("release_timestamp")
        upload_date = time.strftime("%Y%m%d", time.localtime(timestamp)) if timestamp else ""
    channel = info.get("channel") or info.get("uploader") or info.get("creator") or ""
    title = media_basename(info.get("title") or "video", upload_date, str(channel))
    webpage = str(info.get("webpage_url") or url).strip()
    return VideoInfo(title=title, url=webpage)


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
        return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"
    cap = f"[height<={height}]"
    return (
        f"bestvideo[ext=mp4]{cap}+bestaudio[ext=m4a]/"
        f"bestvideo{cap}+bestaudio/"
        f"best[ext=mp4]{cap}/"
        f"best{cap}/best"
    )


def _download_one(url: str, folder: Path, title: str, kind: str, on_progress, stop_event, quality: str = "best") -> Path:
    import yt_dlp

    started = time.time()
    last_ui = {"t": 0.0}

    def hook(data):
        _check_stop(stop_event)
        status = data.get("status")
        if status == "downloading":
            now = time.monotonic()
            if now - last_ui["t"] < 0.3:
                return
            last_ui["t"] = now
            percent = (data.get("_percent_str") or "").strip()
            speed = (data.get("_speed_str") or "").strip()
            _emit(on_progress, f"{kind} 下載中 {percent}  速度 {speed}".strip(), False)
        elif status == "finished":
            _emit(on_progress, f"{kind} 串流下載完成，正在處理檔案...")

    opts = {
        "outtmpl": str(folder / f"{title}.%(ext)s"),
        "ffmpeg_location": ffmpeg_exe(),
        "noplaylist": True,
        "windowsfilenames": True,
        "overwrites": True,
        "retries": 10,
        "fragment_retries": 10,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [hook],
    }
    metadata = {"key": "FFmpegMetadata", "add_metadata": True, "add_chapters": False}
    if kind == "MP4":
        quality = match_video_quality(quality)
        opts["format"] = _mp4_format(quality)
        opts["merge_output_format"] = "mp4"
        opts["postprocessors"] = [metadata]
        ext = ".mp4"
        label = dict(VIDEO_QUALITY_CHOICES)[quality]
    else:
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"},
            metadata,
        ]
        ext = ".mp3"

    if kind == "MP4":
        _emit(on_progress, f"開始下載 MP4（{label}）...")
    else:
        _emit(on_progress, f"開始下載 {kind}...")
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])

    found = folder / f"{title}{ext}"
    if not found.exists():
        found = _find_fresh(folder, ext, started)
    if found is None or not found.exists():
        raise RuntimeError(f"下載結束，但找不到 {kind} 檔案。")
    _emit(on_progress, f"{kind} 完成：{found.name}")
    return found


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
) -> DownloadResult:
    if not want_mp4 and not want_mp3:
        raise RuntimeError("請至少勾選 MP4 或 MP3。")

    _check_stop(stop_event)
    page_url = (source_url or url).strip()
    if not title:
        _emit(on_progress, "正在讀取影片標題...")
        probed = probe_video(url)
        title = probed.title
        page_url = probed.url
    title = safe_title(title, limit=140)
    folder = _output_folder(base_dir, title)
    _emit(on_progress, f"輸出資料夾：{folder}")
    result = DownloadResult(title=title, folder=folder)

    if want_mp4:
        result.mp4 = _download_one(
            url, folder, title, "MP4", on_progress, stop_event, quality=match_video_quality(video_quality)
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
                result.mp3 = _download_one(url, folder, title, "MP3", on_progress, stop_event)
        else:
            result.mp3 = _download_one(url, folder, title, "MP3", on_progress, stop_event)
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


def _enable_cuda_dlls() -> None:
    """把 pip 安裝的 CUDA 程式庫加進搜尋路徑，否則 ctranslate2 找不到 cublas。"""
    import os
    import sys

    _activate_local_packages()
    path = os.environ.get("PATH", "")
    known = {item.lower() for item in path.split(os.pathsep) if item}
    for entry in sys.path:
        nvidia = Path(entry) / "nvidia"
        if not nvidia.is_dir():
            continue
        for folder in nvidia.glob("*/bin"):
            if not folder.is_dir() or not any(folder.glob("*.dll")):
                continue
            folder_s = str(folder)
            try:
                os.add_dll_directory(folder_s)
            except (OSError, AttributeError):
                pass
            if folder_s.lower() not in known:
                path = folder_s + os.pathsep + path
                known.add(folder_s.lower())
    os.environ["PATH"] = path


def _whisper_runtime() -> tuple[str, str]:
    _enable_cuda_dlls()
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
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


def _pip_command() -> list[str]:
    import shutil
    import sys

    if not getattr(sys, "frozen", False):
        return [sys.executable, "-m", "pip"]
    py = shutil.which("py")
    if py:
        return [py, "-3", "-m", "pip"]
    python = shutil.which("python")
    if python and Path(python).resolve() != Path(sys.executable).resolve():
        return [python, "-m", "pip"]
    raise RuntimeError("找不到 Python，無法自動安裝。請先安裝 Python 3.11 或以上，並確認命令 py 或 python 可用。")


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


def install_requirements(filename: str, on_progress, stop_event: threading.Event | None = None) -> None:
    """安裝 requirements.txt 或 requirements-gpu.txt。打包後的程式會裝到執行檔旁邊的 py_packages。"""
    if filename not in {"requirements.txt", "requirements-gpu.txt"}:
        raise RuntimeError(f"無法安裝這個檔案：{filename}")
    req = resource_path(filename)
    if not req.is_file():
        raise RuntimeError(f"找不到 {filename}")
    _check_stop(stop_event)
    cmd = _pip_command() + ["install", "--disable-pip-version-check", "-r", str(req)]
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
        )
    lines.append("環境檢查通過。第一次辨識才會下載你選的模型。")
    return EnvReport(True, lines)


def _load_whisper(model_size: str, on_progress):
    whisper_mod = _require("faster_whisper", "faster-whisper", "語音轉字幕")
    _patch_pyav_open()
    device, compute = _whisper_runtime()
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
) -> Path:
    audio_path = Path(audio_path)
    srt_path = Path(srt_path)
    if not audio_path.exists():
        raise RuntimeError(f"找不到聲音檔：{audio_path}")

    model, device = _load_whisper(model_size, on_progress)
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
    skip_existing: bool,
    on_progress,
    stop_event: threading.Event | None = None,
    *,
    skip_env_check: bool = False,
) -> Path:
    if not skip_env_check:
        _emit(on_progress, "正在檢查語音辨識環境...")
        ready = check_whisper_environment()
        for line in ready.lines:
            _emit(on_progress, line)
        if not ready.ok:
            raise RuntimeError(ready.summary)
    if is_url:
        _emit(on_progress, "正在讀取影片標題...")
        _check_stop(stop_event)
        probed = probe_video(source.strip())
        title = probed.title
        folder = _output_folder(base_dir, title)
        srt_path = folder / f"{title}.srt"
        if skip_existing and srt_path.exists() and srt_path.stat().st_size > 0:
            _emit(on_progress, f"字幕已存在，略過：{srt_path}")
            return srt_path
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
        )
        if result.mp3 is None:
            raise RuntimeError("沒有取得 MP3，無法辨識。")
        audio = result.mp3
        srt_path = result.folder / f"{result.title}.srt"
    else:
        audio = Path(source.strip().strip('"'))
        if not audio.exists():
            raise RuntimeError(f"找不到檔案：{audio}")
        folder = output_dir_for_local(base_dir, audio)
        srt_path = folder / f"{audio.stem}.srt"
        _emit(on_progress, f"輸出資料夾：{folder}")
        if skip_existing and srt_path.exists() and srt_path.stat().st_size > 0:
            _emit(on_progress, f"字幕已存在，略過：{srt_path}")
            return srt_path

    return transcribe_file(audio, srt_path, language, model_size, initial_prompt, on_progress, stop_event)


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


def mux_output_stem(media: Path) -> str:
    stem = Path(media).stem
    if not stem.endswith("(中文字幕)"):
        stem += "(中文字幕)"
    return stem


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

    dest = media.with_name(mux_output_stem(media) + ".mp4")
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
