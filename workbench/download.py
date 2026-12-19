"""探測網址、下載影片與聲音、多段合併。"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from pathlib import Path

from workbench.common import DownloadResult, JobStopped, LiveEnded, _check_stop, _emit, ffmpeg_exe, is_stopped, safe_title
from workbench.config import SITE_TWITCASTING, SITE_X, SITE_YOUTUBE
from workbench.ffmpeg_run import _run_ffmpeg, extract_mp3, write_mp3_comment
from workbench.login import VideoInfo, _YdlLogger, _announce_login, _apply_js_runtime, _reraise_download, _use_login, _validate_twitcasting_url, _validate_x_url, detect_source_site, match_login
from workbench.record_support import _finalize_recording, _start_ffmpeg_hls_watcher, _start_pause_watcher, _watch_record_stop


_YTDLP_LIVE_TITLE_STAMP = re.compile(r" \d{4}-\d{2}-\d{2} \d{2}:\d{2}$")


def _strip_ytdlp_live_stamp(title: str) -> str:
    """讀取直播資訊時，yt-dlp 會在標題後面加上當下時間。檔名不要跟著每次確認而改變。"""
    return _YTDLP_LIVE_TITLE_STAMP.sub("", title or "").strip()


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


def _is_waiting_live_error(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    return (
        "usernotlive" in name
        or "has not yet started" in msg
        or "scheduled to start" in msg
        or "is not currently live" in msg
        or "usernotlive" in msg
    )


def live_phase(info: VideoInfo) -> str:
    """waiting：還沒開播。live：正在播。ended：已結束。vod：一般影片。"""
    status = (info.live_status or "").lower()
    if info.is_live or status == "is_live":
        return "live"
    if status in {"is_upcoming", "upcoming"}:
        return "waiting"
    if status in {"was_live", "post_live"}:
        return "ended"
    return "vod"


def probe_video(
    url: str,
    login: str = "none",
    cookie_file: str | None = None,
    on_progress=None,
    *,
    for_record: bool = False,
) -> VideoInfo:
    import yt_dlp

    site = detect_source_site(url)
    if site == SITE_TWITCASTING:
        _validate_twitcasting_url(url, allow_channel=for_record)
    elif site == SITE_X:
        _validate_x_url(url)

    ydl_logger = _YdlLogger(on_progress, site=site)
    opts = {
        "quiet": True,
        "no_warnings": False,
        "logger": ydl_logger,
        "ffmpeg_location": ffmpeg_exe(),
        "noplaylist": True,
        "socket_timeout": 30,
        "skip_download": True,
        "ignore_no_formats_error": True,
    }
    if site != SITE_TWITCASTING:
        opts["playlist_items"] = "1"
    _apply_js_runtime(opts, site)
    cookie_tmp = _use_login(opts, login, cookie_file, url=url)
    try:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            if for_record and _is_waiting_live_error(exc):
                return VideoInfo(
                    title="",
                    url=url,
                    site=site,
                    is_live=False,
                    live_status="is_upcoming",
                    cookie_invalid=ydl_logger.cookie_invalid,
                )
            _reraise_download(exc, site=site, login=login, cookie_invalid=ydl_logger.cookie_invalid)
        if not isinstance(info, dict):
            raise RuntimeError("無法取得影片資訊。")
        is_multi_video = False
        entry_count = 1
        info_type = info.get("_type")
        if info_type == "multi_video":
            entries = [item for item in (info.get("entries") or []) if item]
            if not entries:
                raise RuntimeError("這場直播存檔沒有可下載的分段影片。")
            entry_count = len(entries)
            is_multi_video = entry_count > 1
            if not info.get("title"):
                info = entries[0]
        elif info_type == "playlist":
            entries = [item for item in (info.get("entries") or []) if item]
            if not entries:
                raise RuntimeError("這個清單裡沒有可下載的影片。")
            info = entries[0]
        live_status = str(info.get("live_status") or "")
        is_live = bool(info.get("is_live")) or live_status == "is_live"
        if not for_record and site == SITE_X and live_status == "is_upcoming":
            raise RuntimeError("這場 X 直播還沒開始。請等開播後再貼上同一個網址。")
        if not for_record and site == SITE_TWITCASTING and is_live:
            raise RuntimeError(
                "這場 TwitCasting 目前正在直播中。現階段僅支援下載已結束的直播存檔，請等直播結束並轉為存檔後再試。"
            )
        release_at = info.get("release_timestamp")
        try:
            release_timestamp = float(release_at) if release_at else None
        except (TypeError, ValueError):
            release_timestamp = None
        upload_date = str(info.get("upload_date") or "")
        if not re.fullmatch(r"\d{8}", upload_date):
            timestamp = info.get("timestamp") or info.get("release_timestamp")
            upload_date = time.strftime("%Y%m%d", time.localtime(timestamp)) if timestamp else ""
        channel = (
            info.get("channel")
            or info.get("uploader")
            or info.get("creator")
            or info.get("uploader_id")
            or ""
        )
        title = media_basename(_strip_ytdlp_live_stamp(str(info.get("title") or "video")), upload_date, str(channel))
        webpage = str(info.get("webpage_url") or url).strip()
        return VideoInfo(
            title=title,
            url=webpage,
            site=site,
            is_live=is_live,
            live_status=live_status,
            is_multi_video=is_multi_video,
            entry_count=entry_count,
            release_timestamp=release_timestamp,
            cookie_invalid=ydl_logger.cookie_invalid,
        )
    finally:
        if cookie_tmp is not None:
            cookie_tmp.unlink(missing_ok=True)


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


def _youtube_http_403(exc: BaseException) -> bool:
    return "http error 403" in str(exc).lower()


def _login_for_public_youtube(site: str, login: str, cookie_invalid: bool, on_progress) -> str:
    """失效的 YouTube Cookie 會讓公開影片的下載被拒。讀得到影片時改以未登入繼續。"""
    login = match_login(login)
    if site != SITE_YOUTUBE or not cookie_invalid or login == "none":
        return login
    _emit(on_progress, "YouTube 登入已失效。這部影片不需登入，改以未登入方式繼續。")
    return "none"


def _strip_cookie_opts(opts: dict, cookie_tmp: Path | None) -> None:
    opts.pop("cookiefile", None)
    opts.pop("cookiesfrombrowser", None)
    if cookie_tmp is not None:
        cookie_tmp.unlink(missing_ok=True)


def _mp4_format(quality: str) -> str:
    height = {"1080": 1080, "720": 720, "480": 480}.get(quality)
    if not height:
        return (
            "bestvideo[ext=mp4]+bestaudio[ext=m4a]/"
            "bestvideo+bestaudio/"
            "best[ext=mp4]/"
            "best/"
            "bestvideo*+bestaudio/"
            "best*"
        )
    cap = f"[height<={height}]"
    return (
        f"bestvideo[ext=mp4]{cap}+bestaudio[ext=m4a]/"
        f"bestvideo{cap}+bestaudio/"
        f"best[ext=mp4]{cap}/"
        f"best{cap}/"
        f"bestvideo+bestaudio/"
        f"best/"
        f"bestvideo*+bestaudio/"
        f"best*"
    )


def _download_one(
    url: str,
    folder: Path,
    title: str,
    kind: str,
    on_progress,
    stop_event,
    quality: str = "best",
    login: str = "none",
    cookie_file: str | None = None,
    is_live: bool = False,
    cookie_invalid: bool = False,
    *,
    recording: bool = False,
    from_start: bool = False,
    pause_event: threading.Event | None = None,
    end_event: threading.Event | None = None,
    assembling: threading.Event | None = None,
    capture_ended: list[float] | None = None,
    started_late: list[bool] | None = None,
) -> Path:
    import yt_dlp

    site = detect_source_site(url)
    started = time.time()
    last_ui = {"t": 0.0}

    def hook(data):
        _check_stop(stop_event)
        if end_event is not None and end_event.is_set():
            raise LiveEnded("直播已結束")
        if pause_event is not None and pause_event.is_set():
            if not last_ui.get("paused"):
                last_ui["paused"] = True
                _emit(on_progress, "已暫停。按繼續會接著錄。")
            while pause_event.is_set():
                _check_stop(stop_event)
                if end_event is not None and end_event.is_set():
                    raise LiveEnded("直播已結束")
                time.sleep(0.3)
            last_ui["paused"] = False
            _emit(on_progress, "繼續錄製。")
        status = data.get("status")
        if status == "downloading":
            now = time.monotonic()
            if now - last_ui["t"] < 0.3:
                return
            last_ui["t"] = now
            percent = (data.get("_percent_str") or "").strip()
            speed = (data.get("_speed_str") or "").strip()
            verb = "錄製中" if recording else "下載中"
            _emit(on_progress, f"{kind} {verb} {percent}  速度 {speed}".strip(), False)
        elif status == "finished":
            _emit(on_progress, f"{kind} 串流下載完成，正在處理檔案...")

    ydl_logger = _YdlLogger(on_progress, site=site)
    opts = {
        "outtmpl": str(folder / f"{title}.%(ext)s"),
        "ffmpeg_location": ffmpeg_exe(),
        "noplaylist": True,
        "windowsfilenames": True,
        "overwrites": True,
        "retries": 10,
        "fragment_retries": 10,
        "socket_timeout": 30,
        "quiet": True,
        "no_warnings": False,
        "logger": ydl_logger,
        "progress_hooks": [hook],
    }
    if from_start:
        opts["live_from_start"] = True
    _apply_js_runtime(opts, site)
    if site == SITE_TWITCASTING:
        # TwitCasting fMP4 HLS 串流中途常有新的 #EXT-X-MAP，需交給 ffmpeg 處理
        opts["hls_prefer_native"] = False
    if site == SITE_X:
        opts["http_headers"] = {"Referer": "https://x.com/", "Origin": "https://x.com"}
        if is_live:
            opts["retries"] = 20
            opts["fragment_retries"] = 20
        else:
            opts["concurrent_fragment_downloads"] = 4
    login_for_error = match_login(login)
    login = _login_for_public_youtube(site, login, cookie_invalid, on_progress)
    cookie_tmp = _use_login(opts, login, cookie_file, url=url)
    metadata = {"key": "FFmpegMetadata", "add_metadata": True, "add_chapters": False}
    if kind == "MP4":
        quality = match_video_quality(quality)
        opts["format"] = _mp4_format(quality)
        opts["merge_output_format"] = "mp4"
        opts["postprocessors"] = [metadata]
        ext = ".mp4"
        label = dict(VIDEO_QUALITY_CHOICES)[quality]
    else:
        opts["format"] = "bestaudio/best/bestaudio*"
        opts["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"},
            metadata,
        ]
        ext = ".mp3"

    if recording:
        if kind == "MP4":
            _emit(on_progress, f"開始錄製 MP4（{label}）。直播結束會自動停止。")
        else:
            _emit(on_progress, f"開始錄製 {kind}。直播結束會自動停止。")
    elif kind == "MP4":
        _emit(on_progress, f"開始下載 MP4（{label}）...")
    else:
        _emit(on_progress, f"開始下載 {kind}...")
    watcher_done = None
    if site == SITE_X and is_live and not recording:
        _emit(on_progress, "這場 X 直播正在進行，會從現在錄到結束。要提早結束請按停止。")
    if site == SITE_TWITCASTING and not recording:
        _emit(on_progress, "TwitCasting 串流使用 ffmpeg 下載，長影片需要幾分鐘，請稍候...")
        watcher_done = _start_ffmpeg_hls_watcher(folder, started, kind, on_progress)
    elif site == SITE_TWITCASTING and recording:
        watcher_done = _start_ffmpeg_hls_watcher(folder, started, kind, on_progress)
    pause_done = _start_pause_watcher(pause_event, stop_event)
    release_stop = threading.Event()
    stop_settled = threading.Event()
    if recording:
        threading.Thread(
            target=_watch_record_stop,
            args=(stop_event, folder, started, on_progress, release_stop, stop_settled),
            daemon=True,
        ).start()
    else:
        stop_settled.set()

    def locate() -> Path | None:
        exact = folder / f"{title}{ext}"
        if exact.is_file() and exact.stat().st_size > 0:
            return exact
        fresh = _find_fresh(folder, ext, started)
        if fresh is not None and fresh.stat().st_size > 0:
            return fresh
        candidates: list[Path] = []
        try:
            for path in folder.iterdir():
                if not path.is_file():
                    continue
                stat = path.stat()
                if stat.st_mtime < started - 2 or stat.st_size <= 0:
                    continue
                name = path.name.lower()
                if ext not in name and not name.endswith(".part"):
                    continue
                candidates.append(path)
        except OSError:
            return None
        if not candidates:
            return None
        return max(candidates, key=lambda path: path.stat().st_size)

    def attempt(options) -> None:
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([url])
        except LiveEnded:
            if stop_event is not None and stop_event.is_set():
                raise JobStopped("已停止")
            return
        except Exception as exc:
            user_stopped = stop_event is not None and stop_event.is_set()
            if end_event is not None and end_event.is_set() and not user_stopped:
                return
            if is_stopped(exc) or (recording and user_stopped):
                raise JobStopped("已停止") from exc
            raise

    def finish_recording() -> Path | None:
        if capture_ended is not None and not capture_ended:
            capture_ended.append(time.time())
        release_stop.set()
        stop_settled.wait(timeout=3)
        if assembling is not None:
            assembling.set()
        try:
            return _finalize_recording(folder, title, on_progress, started=started)
        finally:
            if assembling is not None:
                assembling.clear()

    try:
        try:
            attempt(opts)
        except JobStopped:
            raise
        except Exception as exc:
            if from_start and "live-from-start" in str(exc).lower():
                if started_late is not None:
                    started_late.append(True)
                _emit(on_progress, "無法從開頭補錄，改從現在開始錄。檔名會加上開始時間和結束時間。")
                retry_opts = dict(opts)
                retry_opts["live_from_start"] = False
                try:
                    attempt(retry_opts)
                except JobStopped:
                    raise
                except Exception as retry_exc:
                    _reraise_download(
                        retry_exc,
                        site=site,
                        login=login_for_error,
                        cookie_invalid=cookie_invalid or ydl_logger.cookie_invalid,
                    )
            elif (
                site == SITE_YOUTUBE
                and "requested format is not available" in str(exc).lower()
            ):
                _emit(on_progress, "預設來源找不到可用格式，改用備用 YouTube 串流來源重試...")
                retry_opts = dict(opts)
                retry_opts["extractor_args"] = {
                    "youtube": {"player_client": ["web_safari", "tv", "tv_downgraded", "mweb", "web"]},
                }
                try:
                    attempt(retry_opts)
                except JobStopped:
                    raise
                except Exception as retry_exc:
                    _reraise_download(
                        retry_exc,
                        site=site,
                        login=login_for_error,
                        cookie_invalid=cookie_invalid or ydl_logger.cookie_invalid,
                    )
            elif (
                site == SITE_YOUTUBE
                and match_login(login) != "none"
                and (
                    cookie_invalid
                    or ydl_logger.cookie_invalid
                    or _youtube_http_403(exc)
                )
            ):
                _emit(on_progress, "YouTube 拒絕目前的登入下載，改以未登入方式重試...")
                _strip_cookie_opts(opts, cookie_tmp)
                cookie_tmp = None
                login = "none"
                try:
                    attempt(opts)
                except JobStopped:
                    raise
                except Exception as retry_exc:
                    _reraise_download(
                        retry_exc,
                        site=site,
                        login=login_for_error,
                        cookie_invalid=True,
                    )
            else:
                _reraise_download(
                    exc,
                    site=site,
                    login=login_for_error,
                    cookie_invalid=cookie_invalid or ydl_logger.cookie_invalid,
                )

        if recording and stop_event is not None and stop_event.is_set():
            raise JobStopped("已停止")
        found = finish_recording() if recording else locate()
        if found is None or not found.exists():
            found = locate()
        if found is None or not found.exists():
            raise RuntimeError(f"下載結束，但找不到 {kind} 檔案。")
        if recording and end_event is not None and end_event.is_set():
            _emit(on_progress, f"直播已結束，{kind} 完成：{found.name}")
        else:
            _emit(on_progress, f"{kind} 完成：{found.name}")
        return found
    except JobStopped as exc:
        saved = finish_recording() if recording else locate()
        raise JobStopped("已停止", saved) from exc
    finally:
        release_stop.set()
        stop_settled.set()
        pause_done.set()
        if watcher_done is not None:
            watcher_done.set()
        if cookie_tmp is not None:
            cookie_tmp.unlink(missing_ok=True)


def _concat_media_files(
    parts: list[Path],
    dest: Path,
    kind: str,
    page_url: str,
    on_progress,
    stop_event,
) -> Path:
    _check_stop(stop_event)
    list_path = dest.parent / f".concat_{os.getpid()}_{int(time.time())}.txt"
    log_path = dest.with_suffix(".concat.ffmpeg.log")
    lines = []
    for part in parts:
        escaped = part.resolve().as_posix().replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    meta_args = ["-metadata", f"comment={page_url}"] if page_url else []
    try:
        if kind == "MP4":
            _emit(on_progress, f"正在合併 {len(parts)} 個分段成完整 MP4...")
            copy_cmd = [
                ffmpeg_exe(), "-y",
                "-f", "concat", "-safe", "0",
                "-i", str(list_path),
                "-c", "copy",
                "-movflags", "+faststart",
                *meta_args,
                str(dest),
            ]
            try:
                _run_ffmpeg(copy_cmd, stop_event, log_path)
            except JobStopped:
                dest.unlink(missing_ok=True)
                raise
            except Exception:
                _emit(on_progress, "分段串流規格不同，改用重新編碼合併 MP4...")
                reencode_cmd = [
                    ffmpeg_exe(), "-y",
                    "-f", "concat", "-safe", "0",
                    "-i", str(list_path),
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                    "-c:a", "aac", "-b:a", "192k",
                    "-movflags", "+faststart",
                    *meta_args,
                    str(dest),
                ]
                try:
                    _run_ffmpeg(reencode_cmd, stop_event, log_path)
                except JobStopped:
                    dest.unlink(missing_ok=True)
                    raise
        else:
            _emit(on_progress, f"正在合併 {len(parts)} 個分段並轉出完整 MP3...")
            base = [
                ffmpeg_exe(), "-y",
                "-f", "concat", "-safe", "0",
                "-i", str(list_path),
                "-vn",
                "-id3v2_version", "3",
                *meta_args,
            ]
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
            raise RuntimeError(f"分段合併失敗，沒有產生 {kind} 檔案。")
        _emit(on_progress, f"{kind} 完成：{dest.name}")
        return dest
    finally:
        list_path.unlink(missing_ok=True)


def _download_multi(
    url: str,
    folder: Path,
    title: str,
    kind: str,
    on_progress,
    stop_event,
    quality: str = "best",
    login: str = "none",
    cookie_file: str | None = None,
    page_url: str = "",
    expected_count: int = 0,
    cookie_invalid: bool = False,
) -> Path:
    import yt_dlp

    site = detect_source_site(url)
    started = time.time()
    last_ui = {"t": 0.0}
    parts_dir = folder / f".parts_{int(started)}_{os.getpid()}"
    parts_dir.mkdir(parents=True, exist_ok=True)

    def hook(data):
        _check_stop(stop_event)
        info_dict = data.get("info_dict") or {}
        idx = info_dict.get("playlist_index") or info_dict.get("autonumber")
        total = info_dict.get("n_entries") or expected_count
        part_tag = f"（第 {idx}/{total} 段）" if idx and total else (f"（第 {idx} 段）" if idx else "")
        status = data.get("status")
        if status == "downloading":
            now = time.monotonic()
            if now - last_ui["t"] < 0.3:
                return
            last_ui["t"] = now
            percent = (data.get("_percent_str") or "").strip()
            speed = (data.get("_speed_str") or "").strip()
            _emit(on_progress, f"{kind} 分段下載中{part_tag} {percent}  速度 {speed}".strip(), False)
        elif status == "finished":
            _emit(on_progress, f"{kind} 分段下載完成{part_tag}")

    ydl_logger = _YdlLogger(on_progress, site=site)
    opts = {
        "outtmpl": str(parts_dir / "part_%(autonumber)03d.%(ext)s"),
        "ffmpeg_location": ffmpeg_exe(),
        "noplaylist": False,
        "windowsfilenames": True,
        "overwrites": True,
        "retries": 10,
        "fragment_retries": 10,
        "socket_timeout": 30,
        "quiet": True,
        "no_warnings": False,
        "logger": ydl_logger,
        "progress_hooks": [hook],
    }
    _apply_js_runtime(opts, site)
    if site == SITE_TWITCASTING:
        opts["hls_prefer_native"] = False
    login_for_error = match_login(login)
    login = _login_for_public_youtube(site, login, cookie_invalid, on_progress)
    cookie_tmp = _use_login(opts, login, cookie_file, url=url)
    if kind == "MP4":
        quality = match_video_quality(quality)
        opts["format"] = _mp4_format(quality)
        opts["merge_output_format"] = "mp4"
        ext = ".mp4"
        label = dict(VIDEO_QUALITY_CHOICES)[quality]
        _emit(on_progress, f"開始逐段下載 MP4（{label}）...")
    else:
        opts["format"] = "bestaudio/best"
        ext = ".mp3"
        _emit(on_progress, "開始逐段下載聲音串流...")

    watcher_done = None
    if site == SITE_TWITCASTING:
        _emit(on_progress, "TwitCasting 串流使用 ffmpeg 下載，長影片需要幾分鐘，請稍候...")
        watcher_done = _start_ffmpeg_hls_watcher(parts_dir, started, kind, on_progress)
    try:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
        except Exception as exc:
            if (
                site == SITE_YOUTUBE
                and match_login(login) != "none"
                and (
                    cookie_invalid
                    or ydl_logger.cookie_invalid
                    or _youtube_http_403(exc)
                )
            ):
                _emit(on_progress, "YouTube 拒絕目前的登入下載，改以未登入方式重試...")
                _strip_cookie_opts(opts, cookie_tmp)
                cookie_tmp = None
                login = "none"
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        ydl.download([url])
                except Exception as retry_exc:
                    _reraise_download(
                        retry_exc,
                        site=site,
                        login=login_for_error,
                        cookie_invalid=True,
                    )
            else:
                _reraise_download(
                    exc,
                    site=site,
                    login=login_for_error,
                    cookie_invalid=cookie_invalid or ydl_logger.cookie_invalid,
                )

        parts = sorted(
            path
            for path in parts_dir.glob("part_*.*")
            if path.is_file()
            and not path.name.endswith((".part", ".ytdl", ".temp"))
            and path.stat().st_size > 0
        )
        if not parts:
            raise RuntimeError(f"分段下載結束，但找不到任何 {kind} 分段檔案。")

        dest = folder / f"{title}{ext}"
        return _concat_media_files(parts, dest, kind, page_url, on_progress, stop_event)
    finally:
        if watcher_done is not None:
            watcher_done.set()
        if cookie_tmp is not None:
            cookie_tmp.unlink(missing_ok=True)
        shutil.rmtree(parts_dir, ignore_errors=True)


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
    login: str = "none",
    cookie_file: str | None = None,
    is_multi_video: bool = False,
    entry_count: int = 1,
    is_live: bool = False,
    live_status: str = "",
    cookie_invalid: bool = False,
) -> DownloadResult:
    if not want_mp4 and not want_mp3:
        raise RuntimeError("請至少勾選 MP4 或 MP3。")

    _check_stop(stop_event)
    page_url = (source_url or url).strip()
    site = detect_source_site(url)
    login = match_login(login)
    _announce_login(site, login, on_progress)
    if not title:
        _emit(on_progress, "正在讀取影片標題...")
        probed = probe_video(url, login, cookie_file, on_progress=on_progress)
        title = probed.title
        page_url = probed.url
        is_multi_video = probed.is_multi_video
        entry_count = probed.entry_count
        is_live = probed.is_live
        live_status = probed.live_status
        cookie_invalid = probed.cookie_invalid
    login = _login_for_public_youtube(site, login, cookie_invalid, on_progress)
    title = safe_title(title, limit=140)
    folder = _output_folder(base_dir, title)
    _emit(on_progress, f"輸出資料夾：{folder}")
    if is_multi_video:
        _emit(on_progress, f"偵測到多段直播存檔（共 {entry_count} 段），將逐段下載並自動合併。")
    if site == SITE_X and not is_live and live_status == "was_live":
        _emit(on_progress, "這是 X 直播回放，將下載完整存檔。")
    result = DownloadResult(title=title, folder=folder)

    if want_mp4:
        if is_multi_video:
            result.mp4 = _download_multi(
                url, folder, title, "MP4", on_progress, stop_event,
                quality=match_video_quality(video_quality), login=login, cookie_file=cookie_file,
                page_url=page_url, expected_count=entry_count, cookie_invalid=cookie_invalid,
            )
        else:
            result.mp4 = _download_one(
                url, folder, title, "MP4", on_progress, stop_event,
                quality=match_video_quality(video_quality), login=login, cookie_file=cookie_file,
                is_live=is_live, cookie_invalid=cookie_invalid,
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
                if is_multi_video:
                    result.mp3 = _download_multi(
                        url, folder, title, "MP3", on_progress, stop_event,
                        login=login, cookie_file=cookie_file,
                        page_url=page_url, expected_count=entry_count,
                        cookie_invalid=cookie_invalid,
                    )
                else:
                    result.mp3 = _download_one(
                        url, folder, title, "MP3", on_progress, stop_event, login=login, cookie_file=cookie_file,
                        is_live=is_live, cookie_invalid=cookie_invalid,
                    )
        else:
            if is_multi_video:
                result.mp3 = _download_multi(
                    url, folder, title, "MP3", on_progress, stop_event,
                    login=login, cookie_file=cookie_file,
                    page_url=page_url, expected_count=entry_count,
                    cookie_invalid=cookie_invalid,
                )
            else:
                result.mp3 = _download_one(
                    url, folder, title, "MP3", on_progress, stop_event, login=login, cookie_file=cookie_file,
                    is_live=is_live, cookie_invalid=cookie_invalid,
                )
        if result.mp3 and page_url:
            try:
                write_mp3_comment(result.mp3, page_url)
                _emit(on_progress, "已把來源網址寫進 MP3 詳細資料的註解")
            except Exception as exc:
                _emit(on_progress, f"MP3 已下載，但註解沒寫成：{exc}")

    if result.mp4 and page_url:
        _emit(on_progress, "已把來源網址寫進 MP4 詳細資料的註解")
    return result
