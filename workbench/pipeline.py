"""轉字幕的入口：下載聲音、選模型、寫出字幕檔。"""

from __future__ import annotations

from pathlib import Path

from workbench.common import _check_stop, _emit, safe_title
from workbench.download import download_media, probe_video
from workbench.names import available_subtitle_path, available_transcribe_outputs, is_cohere_transcribe, subtitle_output_name
from workbench.runtime import check_speech_environment
from workbench.transcribe import transcribe_cohere_file
from workbench.whisper import transcribe_file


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
    overwrite: bool,
    on_progress,
    stop_event: threading.Event | None = None,
    *,
    skip_env_check: bool = False,
    transcript_mode: str = "verbatim",
    force_cpu: bool = False,
) -> Path:
    if not skip_env_check:
        _emit(on_progress, "正在檢查語音辨識環境...")
        ready = check_speech_environment(model_size)
        for line in ready.lines:
            _emit(on_progress, line)
        if not ready.ok:
            raise RuntimeError(ready.summary)
    if is_url:
        _emit(on_progress, "正在讀取影片標題...")
        _check_stop(stop_event)
        probed = probe_video(source.strip())
        title = probed.title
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
            is_multi_video=probed.is_multi_video,
            entry_count=probed.entry_count,
            is_live=probed.is_live,
            live_status=probed.live_status,
        )
        if result.mp3 is None:
            raise RuntimeError("沒有取得 MP3，無法辨識。")
        audio = result.mp3
        srt_path = result.folder / subtitle_output_name(result.title, model_size)
    else:
        audio = Path(source.strip().strip('"'))
        if not audio.exists():
            raise RuntimeError(f"找不到檔案：{audio}")
        folder = output_dir_for_local(base_dir, audio)
        srt_path = folder / subtitle_output_name(audio.stem, model_size)
        _emit(on_progress, f"輸出資料夾：{folder}")

    word_path: Path | None = None
    if is_cohere_transcribe(model_size):
        original = srt_path
        srt_path, word_path = available_transcribe_outputs(srt_path, overwrite)
        if srt_path != original:
            _emit(on_progress, f"同名字幕已存在，改存成 {srt_path.name}")
    else:
        chosen = available_subtitle_path(srt_path, overwrite)
        if chosen != srt_path:
            _emit(on_progress, f"同名字幕已存在，改存成 {chosen.name}")
        srt_path = chosen

    if is_cohere_transcribe(model_size):
        if initial_prompt.strip():
            _emit(on_progress, "Transcribe 2 不使用提示語，已略過。")
        if word_path is not None:
            _emit(on_progress, f"另存模型逐詞時間軸：{word_path.name}")
        return transcribe_cohere_file(
            audio,
            srt_path,
            language,
            model_size,
            "clean" if transcript_mode == "clean" else "verbatim",
            on_progress,
            stop_event,
            word_srt_path=word_path,
        )
    if transcript_mode == "clean":
        _emit(on_progress, "去除口語贅詞只適用 Transcribe 2，這次仍用 Whisper。")
    return transcribe_file(
        audio,
        srt_path,
        language,
        model_size,
        initial_prompt,
        on_progress,
        stop_event,
        force_cpu=force_cpu,
    )
