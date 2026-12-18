"""網址所屬網站、登入方式、瀏覽器 Cookie。"""

from __future__ import annotations

from dataclasses import dataclass

import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from workbench.common import _emit, is_stopped
from workbench.config import SITE_OTHER, SITE_TWITCASTING, SITE_X, SITE_YOUTUBE, _NO_WINDOW, _SITE_COOKIE_DOMAINS, _SITE_LABELS


def detect_source_site(url: str) -> str:
    from auth_sync import detect_site_from_url

    site = detect_site_from_url(url)
    if site in {SITE_YOUTUBE, SITE_TWITCASTING, SITE_X}:
        return site
    return SITE_OTHER


def site_label(site: str) -> str:
    return _SITE_LABELS.get(site, "網站")


def _validate_twitcasting_url(url: str, *, allow_channel: bool = False) -> None:
    parsed = urlparse((url or "").strip())
    parts = [part for part in parsed.path.split("/") if part]
    if not parts:
        raise RuntimeError(
            "請貼上 TwitCasting 的單場直播存檔網址（例如 https://twitcasting.tv/實況主/movie/編號）。"
        )
    if len(parts) >= 2 and parts[1].lower() in {"show", "archive"}:
        raise RuntimeError(
            "這是 TwitCasting 的直播清單頁。請先點進單場存檔（網址含 /movie/數字）再貼上網址。"
        )
    if len(parts) == 1:
        if allow_channel:
            return
        raise RuntimeError(
            "這是 TwitCasting 的直播首頁（對應正在開播中的直播）。"
            "目前僅支援下載已結束的直播存檔，請貼上單場存檔網址（含 /movie/數字）。"
        )
    if len(parts) < 3 or parts[1].lower() not in {"movie", "twplayer"} or not parts[2].isdigit():
        raise RuntimeError(
            "不支援這個 TwitCasting 網址格式。請貼上單場直播存檔網址（例如 https://twitcasting.tv/實況主/movie/編號）。"
        )


def _validate_x_url(url: str) -> None:
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if host in {"t.co", "www.t.co"} or host.endswith(".t.co"):
        return
    parts = [part for part in parsed.path.split("/") if part]
    lowered = [part.lower() for part in parts]
    if "spaces" in lowered[:3]:
        raise RuntimeError(
            "這是 X 的音訊 Space。目前只支援 X 影片直播與直播回放，請貼上 https://x.com/i/broadcasts/編號。"
        )
    if len(lowered) >= 3 and lowered[0] == "i" and lowered[1] == "broadcasts" and re.fullmatch(r"\w+", parts[2] or ""):
        return
    if len(lowered) >= 3 and lowered[0] == "i" and lowered[1] == "events" and parts[2].isdigit():
        return
    if len(lowered) >= 3 and lowered[1] in {"status", "statuses"} and parts[2].isdigit():
        return
    if len(lowered) >= 2 and lowered[0] in {"status", "statuses"} and parts[1].isdigit():
        return
    if len(lowered) >= 4 and lowered[0] == "i" and lowered[1] == "web" and lowered[2] == "status" and parts[3].isdigit():
        return
    raise RuntimeError(
        "不支援這個 X 網址。請貼上單場直播或回放（例如 https://x.com/i/broadcasts/編號），"
        "或含有這場直播的貼文網址。"
    )


@dataclass
class VideoInfo:
    title: str
    url: str
    site: str = SITE_OTHER
    is_live: bool = False
    live_status: str = ""
    is_multi_video: bool = False
    entry_count: int = 1
    release_timestamp: float | None = None


LOGIN_CHOICES = (
    ("none", "不使用"),
    ("saved", "已存登入憑證"),
    ("firefox", "Firefox"),
    ("chrome", "Chrome"),
    ("edge", "Edge"),
    ("file", "cookies 檔"),
)


def match_login(text: str) -> str:
    raw = (text or "").strip()
    for key, label in LOGIN_CHOICES:
        if raw == key or raw == label:
            return key
    return "none"


def login_label(login: str) -> str:
    key = match_login(login)
    return dict(LOGIN_CHOICES)[key]


_LOGIN_BROWSERS = {
    "chrome": {
        "process": "chrome.exe",
        "user_data": ("Google", "Chrome", "User Data"),
        "paths": (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ),
    },
    "edge": {
        "process": "msedge.exe",
        "user_data": ("Microsoft", "Edge", "User Data"),
        "paths": (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ),
    },
}
_LOGIN_COOKIE_NAMES = {"SID", "HSID", "SSID", "SAPISID", "APISID", "LOGIN_INFO", "__Secure-1PSID", "__Secure-3PSID"}


def _find_browser(key: str) -> Path:
    spec = _LOGIN_BROWSERS[key]
    candidates = [Path(path) for path in spec["paths"]]
    local = os.environ.get("LOCALAPPDATA", "")
    if key == "chrome" and local:
        candidates.insert(0, Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe")
    for path in candidates:
        if path.is_file():
            return path
    raise RuntimeError(f"找不到 {login_label(key)}。請先安裝，或改選另一個瀏覽器。")


def _browser_user_data(key: str) -> Path:
    local = os.environ.get("LOCALAPPDATA", "")
    return Path(local).joinpath(*_LOGIN_BROWSERS[key]["user_data"])


def _profile_directory(key: str) -> str:
    try:
        import json

        state = json.loads((_browser_user_data(key) / "Local State").read_text(encoding="utf-8"))
        name = str((state.get("profile") or {}).get("last_used") or "")
    except (OSError, ValueError):
        name = ""
    if name and "\\" not in name and "/" not in name and name not in {".", ".."}:
        return name
    return "Default"


def _cookie_matches_site(domain: str, site: str) -> bool:
    targets = _SITE_COOKIE_DOMAINS.get(site)
    if not targets:
        return True
    cleaned = (domain or "").strip().lower().lstrip(".")
    return any(cleaned == target or cleaned.endswith("." + target) for target in targets)


def _has_site_login(cookies: list[dict], site: str) -> bool:
    from auth_sync import has_site_login

    return has_site_login(cookies, site)


def _has_youtube_login(cookies: list[dict]) -> bool:
    return _has_site_login(cookies, SITE_YOUTUBE)


def _write_netscape(cookies: list[dict], path: Path, site: str = SITE_YOUTUBE) -> None:
    lines = ["# Netscape HTTP Cookie File", ""]
    for item in cookies:
        domain = str(item.get("domain") or "")
        if not _cookie_matches_site(domain, site):
            continue
        name = str(item.get("name") or "")
        value = str(item.get("value") or "")
        if not name or any(char in value or char in name for char in "\r\n\t"):
            continue
        host = f"#HttpOnly_{domain}" if item.get("httpOnly") else domain
        flag = "TRUE" if domain.startswith(".") else "FALSE"
        secure = "TRUE" if item.get("secure") else "FALSE"
        expires = item.get("expires") or 0
        expires = "0" if not isinstance(expires, (int, float)) or expires < 0 else str(int(expires))
        cookie_path = str(item.get("path") or "/")
        lines.append("\t".join((host, flag, cookie_path, secure, expires, name, value)))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _validate_cookie_file(path: Path, site: str) -> None:
    if site != SITE_TWITCASTING:
        return
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise RuntimeError(f"無法讀取 cookies 檔：{exc}") from exc
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        if text.startswith("#HttpOnly_"):
            text = text[len("#HttpOnly_"):]
        elif text.startswith("#"):
            continue
        parts = text.split("\t")
        if len(parts) < 7:
            continue
        if _cookie_matches_site(parts[0], SITE_TWITCASTING):
            return
    raise RuntimeError(
        "這份 cookies 檔裡沒有 TwitCasting 的登入資料。"
        "請先在瀏覽器登入 TwitCasting，再匯出包含 twitcasting.tv 的 cookies.txt。"
    )


def _browser_pids(process_name: str) -> set[int]:
    text = subprocess.check_output(
        ["tasklist", "/FI", f"IMAGENAME eq {process_name}", "/FO", "CSV", "/NH"],
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_NO_WINDOW,
    )
    pids = set()
    for line in text.splitlines():
        parts = line.strip().strip('"').split('","')
        if len(parts) >= 2 and parts[1].isdigit():
            pids.add(int(parts[1]))
    return pids


def _copy_open_sqlite(source: Path, dest: Path, process_name: str) -> None:
    """瀏覽器開著時，從它已開啟的資料庫把手複製一份。"""
    import ctypes
    from ctypes import wintypes

    ntdll = ctypes.WinDLL("ntdll")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll.NtQuerySystemInformation.restype = ctypes.c_ulong
    ntdll.NtQueryObject.restype = ctypes.c_ulong
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.DuplicateHandle.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.DuplicateHandle.restype = wintypes.BOOL
    pids = _browser_pids(process_name)
    if not pids:
        raise RuntimeError("瀏覽器目前沒有開著，也讀不到它的登入資料。")
    probe = Path(os.environ.get("TEMP", ".")) / "yt_type_probe.txt"
    probe.write_text("probe", encoding="utf-8")
    probe_handle = int(kernel32.CreateFileW(str(probe), 0x80000000, 7, None, 3, 0, None))
    status = 0xC0000004
    length = 1 << 20
    raw = None
    count = 0
    while status == 0xC0000004 and length < 256 << 20:
        buf = ctypes.create_string_buffer(length)
        needed = ctypes.c_ulong(0)
        status = ntdll.NtQuerySystemInformation(64, buf, length, ctypes.byref(needed))
        if status == 0xC0000004:
            length = max(length * 2, int(needed.value) + 65536)
            continue
        if status != 0:
            kernel32.CloseHandle(probe_handle)
            probe.unlink(missing_ok=True)
            raise RuntimeError("讀不到瀏覽器目前開啟的登入資料。")
        count = int.from_bytes(buf.raw[:8], "little")
        raw = memoryview(buf.raw)
        break
    if raw is None:
        kernel32.CloseHandle(probe_handle)
        probe.unlink(missing_ok=True)
        raise RuntimeError("讀不到瀏覽器目前開啟的登入資料。")
    kind = None
    mine = os.getpid()
    needle = ""
    parts = [part.lower() for part in source.parts]
    for index, part in enumerate(parts):
        if part == "user data":
            needle = "\\".join(parts[index:])
            break
    processes: dict[int, int] = {}
    try:
        for index in range(count):
            off = 16 + index * 40
            pid = int.from_bytes(raw[off + 8 : off + 16], "little")
            handle = int.from_bytes(raw[off + 16 : off + 24], "little")
            if pid == mine and handle == probe_handle:
                kind = int.from_bytes(raw[off + 30 : off + 32], "little")
                break
        if kind is None:
            raise RuntimeError("讀不到瀏覽器目前開啟的登入資料。")
        found = b""
        for index in range(count):
            off = 16 + index * 40
            pid = int.from_bytes(raw[off + 8 : off + 16], "little")
            if pid not in pids:
                continue
            if int.from_bytes(raw[off + 30 : off + 32], "little") != kind:
                continue
            handle_value = int.from_bytes(raw[off + 16 : off + 24], "little")
            if pid not in processes or processes[pid] == 0:
                processes[pid] = int(kernel32.OpenProcess(0x0040, False, pid) or 0)
            process = processes[pid]
            if not process:
                continue
            dup = wintypes.HANDLE()
            ok = kernel32.DuplicateHandle(
                process,
                wintypes.HANDLE(handle_value),
                kernel32.GetCurrentProcess(),
                ctypes.byref(dup),
                0,
                False,
                0x00000002,
            )
            if not ok or not dup.value:
                continue
            size = ctypes.c_ulong(0)
            ntdll.NtQueryObject(dup, 1, None, 0, ctypes.byref(size))
            name = ""
            if size.value:
                name_buf = ctypes.create_string_buffer(size.value + 64)
                if ntdll.NtQueryObject(dup, 1, name_buf, len(name_buf), ctypes.byref(size)) == 0:
                    name_len = int.from_bytes(name_buf.raw[0:2], "little")
                    ptr = int.from_bytes(name_buf.raw[8:16], "little")
                    if ptr and name_len:
                        name = ctypes.wstring_at(ptr, name_len // 2)
            lowered = name.lower()
            if not needle or needle not in lowered or not lowered.endswith("\\cookies"):
                kernel32.CloseHandle(dup)
                continue
            kernel32.SetFilePointer(dup, 0, None, 0)
            chunks = []
            total = 0
            while total < 80 * 1024 * 1024:
                block = ctypes.create_string_buffer(1024 * 1024)
                read = wintypes.DWORD(0)
                good = kernel32.ReadFile(dup, block, len(block), ctypes.byref(read), None)
                if not good or read.value == 0:
                    break
                chunks.append(block.raw[: read.value])
                total += read.value
            kernel32.CloseHandle(dup)
            found = b"".join(chunks)
            break
        if not found.startswith(b"SQLite format 3"):
            raise RuntimeError("讀不到瀏覽器目前開啟的登入資料。")
        dest.write_bytes(found)
    finally:
        kernel32.CloseHandle(probe_handle)
        probe.unlink(missing_ok=True)
        for handle in processes.values():
            if handle:
                kernel32.CloseHandle(handle)


def _copy_sqlite(source: Path, dest: Path, process_name: str) -> None:
    import shutil

    try:
        shutil.copy(source, dest)
    except PermissionError:
        _copy_open_sqlite(source, dest, process_name)


def open_login_browser(login: str, url: str | None = None) -> None:
    """在目前已登入的瀏覽器加一個分頁。"""
    key = match_login(login)
    if key not in _LOGIN_BROWSERS:
        raise RuntimeError("請選擇 Chrome 或 Edge。")
    target = (url or "").strip()
    if not target.startswith(("http://", "https://")):
        target = "https://www.youtube.com/"
    exe = _find_browser(key)
    subprocess.Popen(
        [str(exe), f"--profile-directory={_profile_directory(key)}", target],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _login_stays_in_browser(key: str) -> bool:
    try:
        import json

        state = json.loads((_browser_user_data(key) / "Local State").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool((state.get("os_crypt") or {}).get("app_bound_encrypted_key"))


def _login_unavailable(key: str) -> RuntimeError:
    label = login_label(key)
    return RuntimeError(f"{label} 把登入留在瀏覽器裡，下載程式拿不到這份登入。請改選 Firefox，它可以直接用目前的登入。")


def _chromium_cookie_file(key: str, site: str = SITE_YOUTUBE) -> Path:
    import sqlite3
    import tempfile

    import yt_dlp.cookies as cookies

    spec = _LOGIN_BROWSERS[key]
    if _login_stays_in_browser(key):
        raise _login_unavailable(key)
    original = cookies._open_database_copy

    def opener(database_path, tmpdir):
        database_copy_path = os.path.join(tmpdir, "temporary.sqlite")
        _copy_sqlite(Path(database_path), Path(database_copy_path), spec["process"])
        return sqlite3.connect(database_copy_path).cursor()

    cookies._open_database_copy = opener
    try:
        try:
            jar = cookies.extract_cookies_from_browser(key)
        except Exception as exc:
            raise _login_unavailable(key) from exc
    finally:
        cookies._open_database_copy = original
    rows = [
        {
            "domain": cookie.domain,
            "name": cookie.name,
            "value": cookie.value or "",
            "path": cookie.path,
            "secure": cookie.secure,
            "expires": cookie.expires or 0,
            "httpOnly": bool(getattr(cookie, "has_nonstandard_attr", lambda _name: False)("HttpOnly")),
        }
        for cookie in jar
    ]
    if not _has_site_login(rows, site):
        raise _login_unavailable(key)
    handle, name = tempfile.mkstemp(prefix="yt_login_", suffix=".txt")
    os.close(handle)
    path = Path(name)
    try:
        _write_netscape(rows, path, site=site)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path


def _reraise_download(
    exc: Exception,
    site: str = SITE_OTHER,
    login: str = "none",
    cookie_invalid: bool = False,
) -> None:
    if is_stopped(exc):
        raise
    msg = str(exc)
    lowered = msg.lower()
    if "Could not copy Chrome cookie database" in msg:
        raise RuntimeError("讀不到瀏覽器的登入狀態。請完全關閉瀏覽器後再試。") from exc
    if site == SITE_TWITCASTING:
        if "protected by a password" in lowered:
            raise RuntimeError(
                "這場 TwitCasting 存檔設有合言葉／密碼保護，目前版本尚未支援密碼輸入。"
            ) from exc
        if "is not currently live" in lowered or "usernotlive" in lowered:
            raise RuntimeError(
                "這位實況主目前沒有在直播，或請貼上已結束的單場存檔網址（含 /movie/數字）。"
            ) from exc
        if (
            "failed to get m3u8 playlist" in lowered
            or "login" in lowered
            or "sign in" in lowered
            or "authentication" in lowered
        ):
            login_key = match_login(login)
            if login_key == "saved":
                from auth_sync import saved_cookie_path

                if saved_cookie_path(site) is None:
                    raise RuntimeError(
                        "TwitCasting 直播存檔需要登入才能下載。"
                        "請點「管理登入憑證」同步或匯入 TwitCasting 登入。"
                    ) from exc
                raise RuntimeError(
                    "抓不到 TwitCasting 影片串流。已存的 TwitCasting 登入憑證可能已過期，或該帳號沒有觀看權限。"
                    "請點「管理登入憑證」重新同步或匯入一次。"
                ) from exc
            if login_key == "none":
                raise RuntimeError(
                    "TwitCasting 直播存檔需要登入才能下載。"
                    "請點「管理登入憑證」同步或匯入 TwitCasting 登入。"
                ) from exc
            raise RuntimeError(
                "抓不到 TwitCasting 影片串流。目前的登入狀態可能已過期、尚未登入 TwitCasting，或該帳號沒有觀看此存檔的權限。"
                "請點「管理登入憑證」更新登入憑證。"
            ) from exc
        if "http error 403" in lowered or "http error 401" in lowered:
            raise RuntimeError(
                "TwitCasting 拒絕存取（401/403）。請確認登入憑證有效且該帳號有觀看權限，或點「管理登入憑證」重新同步。"
            ) from exc
    if site == SITE_X:
        if "broadcast is no longer available" in lowered:
            raise RuntimeError("這場 X 直播已結束，而且沒有開放回放。") from exc
        if "has not yet started" in lowered or "scheduled to start" in lowered:
            raise RuntimeError("這場 X 直播還沒開始。請等開播後再貼上同一個網址。") from exc
        if "not available from your location" in lowered or "geo restricted" in lowered:
            raise RuntimeError("這場 X 直播在你的地區無法觀看。") from exc
        if "unsupported url" in lowered:
            raise RuntimeError(
                "不支援這個 X 網址。請貼上單場直播或回放（例如 https://x.com/i/broadcasts/編號）。"
            ) from exc
        if "guest token" in lowered or "rate limit" in lowered or "http error 429" in lowered:
            raise RuntimeError(
                "X 暫時拒絕訪客存取。請稍後再試，或點「管理憑證」同步 X 登入後再下載。"
            ) from exc
        if (
            "sign in" in lowered
            or "not authorized" in lowered
            or "login required" in lowered
            or "http error 401" in lowered
            or "http error 403" in lowered
        ):
            from auth_sync import saved_cookie_path

            has_saved = match_login(login) == "saved" and saved_cookie_path(SITE_X) is not None
            if has_saved:
                raise RuntimeError(
                    "X 拒絕存取這場直播。已存的 X 登入可能已過期，或這個帳號沒有觀看權限。"
                    "請點「管理憑證」重新同步 X 登入。"
                ) from exc
            raise RuntimeError(
                "X 拒絕存取這場直播。若這是限定觀看，請點「管理憑證」同步 X（Twitter）登入後再試。"
            ) from exc
    if site == SITE_YOUTUBE:
        if (
            cookie_invalid
            or "members-only" in lowered
            or "join this channel" in lowered
            or "channel's members" in lowered
            or "members on level" in lowered
            or "sign in to confirm" in lowered
            or "private video" in lowered
            or "cookies are no longer valid" in lowered
        ):
            login_key = match_login(login)
            has_saved = False
            if login_key == "saved":
                from auth_sync import saved_cookie_path

                has_saved = saved_cookie_path(SITE_YOUTUBE) is not None
            if login_key == "none" or (login_key == "saved" and not has_saved):
                raise RuntimeError(
                    "這是 YouTube 會員限定或需要登入的影片。"
                    "請點「管理登入憑證」同步已加入該頻道會員的瀏覽器 YouTube 登入狀態。"
                ) from exc
            raise RuntimeError(
                "無法存取這部 YouTube 會員限定／需登入影片。\n"
                "可能原因：已存的 YouTube 憑證已被瀏覽器自動輪換失效（或是舊版擴充同步缺少完整 Cookie），"
                "或該帳號沒有對應的頻道會員等級權限。\n"
                "請點「管理登入憑證」→ 確認擴充已更新為最新版 → 回到瀏覽器按一次「同步 YouTube」，同步完後立刻按「開始下載」。"
            ) from exc
    raise


class _YdlLogger:
    """靜音接收 yt-dlp 訊息，只攔截關鍵登入失效警告回報給介面。"""

    def __init__(self, on_progress=None, site: str = SITE_OTHER):
        self.on_progress = on_progress
        self.site = site
        self.cookie_invalid = False

    def debug(self, msg: str) -> None:
        return

    def info(self, msg: str) -> None:
        return

    def warning(self, msg: str) -> None:
        lowered = (msg or "").lower()
        if "cookies are no longer valid" in lowered and not self.cookie_invalid:
            self.cookie_invalid = True
            if self.on_progress is not None and self.site == SITE_YOUTUBE:
                _emit(
                    self.on_progress,
                    "提示：已存的 YouTube 憑證已被瀏覽器自動輪換失效；若要下載會員限定影片，請點「管理登入憑證」重新同步一次 YouTube。",
                )

    def error(self, msg: str) -> None:
        return


def _apply_js_runtime(opts: dict, site: str) -> None:
    if site in {SITE_TWITCASTING, SITE_X}:
        return
    runtimes: dict[str, dict[str, str]] = {}
    for name, binary in (("deno", "deno"), ("node", "node"), ("bun", "bun"), ("quickjs", "qjs")):
        found = shutil.which(binary)
        if found:
            runtimes[name] = {"path": found}
    if runtimes:
        opts["js_runtimes"] = runtimes
        opts["remote_components"] = {"ejs:github"}


def _use_login(opts: dict, login: str, cookie_file: str | None, url: str = "") -> Path | None:
    key = match_login(login)
    if key == "none":
        return None
    site = detect_source_site(url) if url else SITE_YOUTUBE
    if key == "saved":
        import tempfile
        from auth_sync import saved_cookie_path

        path = saved_cookie_path(site)
        if path is None:
            return None
        # 複製到暫存檔再交給 yt-dlp，避免 yt-dlp 結束時覆寫原始憑證檔
        handle, temp_name = tempfile.mkstemp(prefix=f"saved_{site}_", suffix=".txt")
        os.close(handle)
        temp_path = Path(temp_name)
        try:
            shutil.copy2(path, temp_path)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
        opts["cookiefile"] = str(temp_path)
        return temp_path
    if key == "file":
        path = Path((cookie_file or "").strip().strip('"'))
        if not path.is_file():
            raise RuntimeError("找不到 cookies 檔。請選擇從瀏覽器匯出的 cookies.txt。")
        _validate_cookie_file(path, site)
        opts["cookiefile"] = str(path)
        return None
    if key in _LOGIN_BROWSERS:
        path = _chromium_cookie_file(key, site=site)
        opts["cookiefile"] = str(path)
        return path
    opts["cookiesfrombrowser"] = (key,)
    return None


def _announce_login(site: str, login: str, on_progress, *, verb: str = "下載") -> None:
    login = match_login(login)
    target_site_label = site_label(site)
    if login == "saved":
        from auth_sync import get_auth_record

        rec = get_auth_record(site)
        if rec.exists:
            suffix = f"（上次更新：{rec.updated_at}）" if rec.updated_at else ""
            _emit(on_progress, f"使用已存的 {target_site_label} 登入憑證{suffix}。")
        else:
            _emit(on_progress, f"尚未儲存 {target_site_label} 登入憑證，將以未登入狀態{verb}。")
    elif login == "file":
        _emit(on_progress, f"使用 cookies 檔的 {target_site_label} 登入狀態。")
    elif login in _LOGIN_BROWSERS:
        _emit(on_progress, f"讀取目前 {login_label(login)} 的登入狀態。")
    elif login != "none":
        _emit(on_progress, f"使用 {login_label(login)} 的 {target_site_label} 登入狀態。")


