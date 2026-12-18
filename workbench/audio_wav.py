"""把聲音轉成 16 kHz WAV，並依時間讀取片段。"""

from __future__ import annotations

from workbench.common import JobStopped, _check_stop, _emit, ffmpeg_exe
from workbench.ffmpeg_run import _run_ffmpeg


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
