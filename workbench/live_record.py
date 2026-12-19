"""從直播網址開始錄，直到停止或直播結束。"""

from __future__ import annotations

import threading
import time

from workbench.common import DownloadResult, JobStopped, _check_stop, _emit, safe_title
from workbench.config import SITE_YOUTUBE
from workbench.download import (
    _download_one,
    _login_for_public_youtube,
    _output_folder,
    download_media,
    live_phase,
    match_video_quality,
    probe_video,
)
from workbench.ffmpeg_run import extract_mp3, write_mp3_comment
from workbench.login import VideoInfo, _LOGIN_BROWSERS, _announce_login, detect_source_site, login_label, match_login, site_label
from workbench.record_support import _folder_media_size, _terminate_ffmpeg_children, prefix_record_span


def _wait_record_controls(stop_event, pause_event, on_progress, hold: dict) -> None:
    _check_stop(stop_event)
    if pause_event is None or not pause_event.is_set():
        if hold.get("paused"):
            hold["paused"] = False
            _emit(on_progress, "繼續錄製。")
        return
    if not hold.get("paused"):
        hold["paused"] = True
        _emit(on_progress, "已暫停。按繼續會接著錄。")
    while pause_event.is_set():
        _check_stop(stop_event)
        time.sleep(0.3)
    hold["paused"] = False
    _emit(on_progress, "繼續錄製。")


def _sleep_record_controls(seconds: float, stop_event, pause_event, on_progress, hold: dict) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        _wait_record_controls(stop_event, pause_event, on_progress, hold)
        time.sleep(0.25)


def _watch_live_end(
    url: str,
    login: str,
    cookie_file: str | None,
    folder: Path,
    started: float,
    end_event: threading.Event,
    stop_event,
    pause_event,
    on_progress,
    done: threading.Event,
    assembling: threading.Event | None = None,
) -> None:
    last_size = -1
    stalled = 0
    announced = False
    while not done.wait(15):
        if stop_event is not None and stop_event.is_set():
            return
        if pause_event is not None and pause_event.is_set():
            stalled = 0
            continue
        try:
            info = probe_video(url, login, cookie_file, for_record=True)
            phase = live_phase(info)
        except Exception as exc:
            msg = str(exc).lower()
            if "no longer available" in msg or "has ended" in msg:
                phase = "ended"
            else:
                continue
        size = _folder_media_size(folder, started)
        if phase == "live":
            stalled = 0
            last_size = size
            continue
        if not announced:
            announced = True
            _emit(on_progress, "偵測到直播已結束，正在把最後一段寫進檔案。")
        if size == last_size:
            stalled += 15
        else:
            stalled = 0
        last_size = size
        if stalled >= 45:
            if assembling is not None and assembling.is_set():
                stalled = 0
                continue
            _emit(on_progress, "直播已結束，停止錄製。")
            end_event.set()
            _terminate_ffmpeg_children()
            return


def record_livestream(
    url: str,
    base_dir: Path,
    want_mp4: bool,
    want_mp3: bool,
    on_progress,
    stop_event: threading.Event | None = None,
    pause_event: threading.Event | None = None,
    video_quality: str = "best",
    login: str = "none",
    cookie_file: str | None = None,
    *,
    from_now: bool = False,
) -> DownloadResult:
    """錄直播。預設從開頭補錄；from_now 為真時只錄按下之後的內容。"""
    if not want_mp4 and not want_mp3:
        raise RuntimeError("請至少勾選 MP4 或 MP3。")
    _check_stop(stop_event)
    site = detect_source_site((url or "").strip())
    login = match_login(login)
    _announce_login(site, login, on_progress, verb="錄製")
    _emit(on_progress, "正在確認直播狀態。若還沒開播，會等到開播才開始寫檔。")

    hold: dict = {}
    noted = ""
    probed: VideoInfo | None = None
    while True:
        _wait_record_controls(stop_event, pause_event, on_progress, hold)
        probed = probe_video(url, login, cookie_file, on_progress=on_progress, for_record=True)
        phase = live_phase(probed)
        if phase == "vod":
            raise RuntimeError("這不是直播網址。一般影片請改用一般下載。")
        if phase == "ended":
            _emit(on_progress, "這場直播已經結束，改下載完整回放。")
            return download_media(
                url,
                base_dir,
                want_mp4,
                want_mp3,
                on_progress,
                stop_event,
                title=probed.title or None,
                source_url=probed.url,
                video_quality=video_quality,
                login=login,
                cookie_file=cookie_file,
                is_multi_video=probed.is_multi_video,
                entry_count=probed.entry_count,
                is_live=False,
                live_status=probed.live_status,
                cookie_invalid=probed.cookie_invalid,
            )
        if phase == "live":
            break
        when = ""
        if probed.release_timestamp and probed.release_timestamp > time.time():
            when = time.strftime("%m/%d %H:%M", time.localtime(probed.release_timestamp))
        message = f"直播還沒開始{f'（預計 {when}）' if when else ''}。開播後才會寫進檔案。"
        if message != noted:
            _emit(on_progress, message)
            noted = message
        else:
            _emit(on_progress, message, False)
        _sleep_record_controls(8, stop_event, pause_event, on_progress, hold)

    assert probed is not None
    login = _login_for_public_youtube(site, login, probed.cookie_invalid, on_progress)
    title = safe_title(probed.title or "直播", limit=140)
    folder = _output_folder(base_dir, title)
    page_url = probed.url or url.strip()
    _emit(on_progress, f"輸出資料夾：{folder}")
    from_start = site == SITE_YOUTUBE and not from_now
    if from_now and site == SITE_YOUTUBE:
        _emit(on_progress, "直播已開始。只錄從這一刻開始的內容，直到直播結束。檔名會加上開始時間和結束時間。")
    elif from_start:
        _emit(on_progress, "直播已開始。檔案會從這場直播的開頭錄到結束。")
    else:
        _emit(on_progress, "這個網站不能從已經播出的部分補錄。只錄從現在開始的內容，檔名會加上開始時間和結束時間。")

    started = time.time()
    end_event = threading.Event()
    watch_done = threading.Event()
    assembling = threading.Event()
    threading.Thread(
        target=_watch_live_end,
        args=(page_url, login, cookie_file, folder, started, end_event, stop_event, pause_event, on_progress, watch_done, assembling),
        daemon=True,
    ).start()
    result = DownloadResult(title=title, folder=folder)
    capture_ended: list[float] = []
    started_late: list[bool] = []

    def stamp_partial(path: Path | None) -> Path | None:
        if from_start and not started_late:
            return path
        ended = capture_ended[-1] if capture_ended else time.time()
        renamed = prefix_record_span(path, started, ended)
        if renamed is not None and path is not None and renamed != path:
            _emit(on_progress, f"檔名已加上錄製時間：{renamed.name}")
        return renamed

    try:
        try:
            if want_mp4 or want_mp3:
                captured = _download_one(
                    page_url,
                    folder,
                    title,
                    "MP4" if want_mp4 else "MP3",
                    on_progress,
                    stop_event,
                    quality=match_video_quality(video_quality),
                    login=login,
                    cookie_file=cookie_file,
                    is_live=True,
                    cookie_invalid=probed.cookie_invalid,
                    recording=True,
                    from_start=from_start,
                    pause_event=pause_event,
                    end_event=end_event,
                    assembling=assembling,
                    capture_ended=capture_ended,
                    started_late=started_late,
                )
                captured = stamp_partial(captured)
                if want_mp4:
                    result.mp4 = captured
                else:
                    result.mp3 = captured
                if stop_event is not None and stop_event.is_set():
                    raise JobStopped("已停止", result.mp4 or result.mp3)
            if want_mp3 and result.mp4 and result.mp4.exists():
                mp3_path = folder / f"{result.mp4.stem}.mp3"
                try:
                    extract_mp3(result.mp4, mp3_path, on_progress, stop_event)
                    result.mp3 = mp3_path
                except JobStopped as exc:
                    raise JobStopped("已停止", result.mp4) from exc
                except Exception as exc:
                    _emit(on_progress, f"影片已錄好，但轉 MP3 失敗：{exc}")
        except JobStopped as exc:
            saved = stamp_partial(exc.output)
            raise JobStopped("已停止", saved) from exc
        if result.mp3 and page_url:
            try:
                write_mp3_comment(result.mp3, page_url)
                _emit(on_progress, "已把來源網址寫進 MP3 詳細資料的註解")
            except Exception as exc:
                _emit(on_progress, f"MP3 已完成，但註解沒寫成：{exc}")
        if result.mp4 and page_url:
            _emit(on_progress, "已把來源網址寫進 MP4 詳細資料的註解")
    finally:
        watch_done.set()
    return result
