"""直播錄製時暫停、停止，以及把片段組成 MP4。"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path

from workbench.common import _emit, _spare_name, ffmpeg_exe
from workbench.config import _NO_WINDOW
from workbench.ffmpeg_run import _run_ffmpeg_growing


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
