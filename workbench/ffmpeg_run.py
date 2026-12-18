"""呼叫 ffmpeg，並回報轉檔進度。"""

from __future__ import annotations

import re
import subprocess
import time

from workbench.common import JobStopped, _check_stop, _emit, ffmpeg_exe, format_ts
from workbench.config import _NO_WINDOW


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


def _run_ffmpeg(cmd: list[str], stop_event, log_path: Path, on_tick=None) -> None:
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
                if on_tick is not None:
                    on_tick()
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
