"""Whisper 語音辨識。字幕時間用模型自己的結果。"""

from __future__ import annotations

import time
from pathlib import Path

from workbench.audio_wav import _read_wav_slice, _wav_duration
from workbench.common import Cue, JobStopped, _check_stop, _emit, _require, ffmpeg_exe, format_ts, write_srt
from workbench.ffmpeg_run import _probe_duration, _run_ffmpeg
from workbench.runtime import _patch_pyav_open, _whisper_runtime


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


_WHISPER_CHUNK = 300.0


def _render_whisper_wav(src: Path, dest: Path, on_progress, stop_event) -> None:
    """整段先解成 WAV 並回報進度。Whisper 若直接吃原檔，要等整段解完才會出第一句。"""
    probed = _probe_duration(src)
    if probed:
        _emit(on_progress, f"正在解碼聲音，長度約 {probed / 60:.1f} 分鐘。解完才開始辨識。")
    else:
        _emit(on_progress, "正在解碼聲音。解完才開始辨識。")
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
    last_note = 0.0

    def tick() -> None:
        nonlocal last_note
        now = time.time()
        if now - last_note < 1.0:
            return
        last_note = now
        try:
            size = dest.stat().st_size
        except OSError:
            return
        if probed and probed > 0:
            done = min(probed, size / 32000.0)
            _emit(on_progress, f"解碼聲音 {format_ts(done)[:8]} / {format_ts(probed)[:8]}", False)
        else:
            _emit(on_progress, f"解碼聲音…已寫入 {size / 1048576:.1f} MB", False)

    try:
        _run_ffmpeg(cmd, stop_event, log_path, tick)
    except JobStopped:
        dest.unlink(missing_ok=True)
        raise
    if not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError("無法把聲音轉成 WAV。")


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
    beam_size = 5 if device == "cuda" else 1
    kwargs = {
        "language": language or None,
        "initial_prompt": initial_prompt.strip() or None,
        "vad_filter": True,
        "beam_size": beam_size,
        "condition_on_previous_text": False,
    }
    wav_path = srt_path.with_name(srt_path.stem + ".16k.tmp.wav")
    cues: list[Cue] = []
    announced = False
    try:
        _render_whisper_wav(audio_path, wav_path, on_progress, stop_event)
        duration = _wav_duration(wav_path)
        _emit(
            on_progress,
            f"開始辨識，聲音約 {duration / 60:.1f} 分鐘。畫面會跟著目前時間更新。",
        )
        pos = 0.0
        while duration - pos > 0.05:
            _check_stop(stop_event)
            chunk_end = min(duration, pos + _WHISPER_CHUNK)
            _emit(
                on_progress,
                f"辨識 {format_ts(pos)[:8]} / {format_ts(duration)[:8]}",
                False,
            )
            samples = _read_wav_slice(wav_path, pos, chunk_end)
            if samples.size == 0:
                pos = chunk_end
                continue
            try:
                segments, info = model.transcribe(samples, **kwargs)
            except Exception as exc:
                if not kwargs.get("vad_filter"):
                    raise
                _emit(on_progress, f"語音活動偵測無法使用，改為直接辨識（{exc}）")
                kwargs["vad_filter"] = False
                segments, info = model.transcribe(samples, **kwargs)
            if not announced:
                probability = getattr(info, "language_probability", 0) or 0
                _emit(
                    on_progress,
                    f"語言：{getattr(info, 'language', language) or '自動'}（信心 {probability:.0%}），"
                    f"長度約 {duration / 60:.1f} 分鐘",
                )
                announced = True
            for segment in segments:
                _check_stop(stop_event)
                text = (segment.text or "").strip()
                if not text:
                    continue
                start = pos + segment.start
                end = pos + (segment.end if segment.end > segment.start else segment.start + 0.2)
                cues.append(Cue(start, end, text))
                _emit(on_progress, f"{format_ts(end)}  {text}", False)
                if len(cues) == 1 or len(cues) % 20 == 0:
                    write_srt(srt_path, cues)
                    _emit(on_progress, f"已寫入 {len(cues)} 句到 {srt_path.name}")
            pos = chunk_end
    except JobStopped:
        raise JobStopped("已停止", srt_path if cues else None) from None
    finally:
        wav_path.unlink(missing_ok=True)
        if cues:
            write_srt(srt_path, cues)
    if not cues:
        raise RuntimeError("沒有辨識到任何文字。")
    _emit(on_progress, f"字幕完成：{srt_path}")
    return srt_path
