"""本機登入憑證儲存、瀏覽器擴充同步接收器，以及 cURL / cookies.txt 智慧匯入。"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

SITE_YOUTUBE = "youtube"
SITE_TWITCASTING = "twitcasting"
SITE_X = "x"
SITE_OTHER = "other"

SUPPORTED_AUTH_SITES = (SITE_TWITCASTING, SITE_YOUTUBE, SITE_X)

SITE_LABELS = {
    SITE_YOUTUBE: "YouTube",
    SITE_TWITCASTING: "TwitCasting",
    SITE_X: "X",
    SITE_OTHER: "網站",
}

SITE_COOKIE_DOMAINS = {
    SITE_YOUTUBE: ("youtube.com", "google.com", "youtu.be"),
    SITE_TWITCASTING: ("twitcasting.tv",),
    SITE_X: ("x.com", "twitter.com"),
}

_DEFAULT_COOKIE_DOMAIN = {
    SITE_YOUTUBE: ".youtube.com",
    SITE_TWITCASTING: ".twitcasting.tv",
    SITE_X: ".x.com",
}

_YOUTUBE_LOGIN_COOKIES = {
    "SID", "HSID", "SSID", "SAPISID", "APISID", "LOGIN_INFO", "__Secure-1PSID", "__Secure-3PSID",
}
_TWITCASTING_LOGIN_COOKIES = {"tc_ss", "tc_id", "tc_u", "tc_sid", "PHPSESSID"}
_X_LOGIN_COOKIES = {"auth_token", "ct0"}
_TWITCASTING_NON_LOGIN_COOKIES = {
    "mfadid", "did", "hl", "lang", "locale", "_ga", "_gid", "_gat", "_fbp", "_gcl_au", "cf_clearance",
}


def _is_twitcasting_non_login_cookie(name: str) -> bool:
    lowered = (name or "").strip().lower()
    if lowered in _TWITCASTING_NON_LOGIN_COOKIES:
        return True
    return lowered.startswith(("_ga_", "_gat_", "_gcl_", "__utm"))

SYNC_HOST = "127.0.0.1"
SYNC_PORT = 47891
_MAX_SYNC_BODY = 2 * 1024 * 1024
_META_LOCK = threading.Lock()


def _runtime_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def auth_store_dir() -> Path:
    return _runtime_dir() / "auth_store"


def browser_extension_dir() -> Path:
    candidates = [
        _runtime_dir() / "browser_extension",
        Path(__file__).resolve().parent / "browser_extension",
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "browser_extension")
    for path in candidates:
        if (path / "manifest.json").is_file():
            return path
    return candidates[0]


def browser_extension_version() -> str:
    manifest = browser_extension_dir() / "manifest.json"
    if not manifest.is_file():
        return "未知"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        return str(data.get("version") or "未知")
    except (OSError, ValueError):
        return "未知"


def site_label(site: str) -> str:
    return SITE_LABELS.get(site, "網站")


def detect_site_from_url(url: str) -> str:
    host = (urlparse((url or "").strip()).hostname or "").lower()
    if host == "twitcasting.tv" or host.endswith(".twitcasting.tv"):
        return SITE_TWITCASTING
    if (
        host in {"x.com", "twitter.com", "t.co"}
        or host.endswith(".x.com")
        or host.endswith(".twitter.com")
        or host.endswith(".t.co")
    ):
        return SITE_X
    if (
        host in {"youtube.com", "youtu.be", "youtube-nocookie.com"}
        or host.endswith(".youtube.com")
        or host.endswith(".youtu.be")
        or host.endswith(".youtube-nocookie.com")
    ):
        return SITE_YOUTUBE
    return SITE_OTHER


def cookie_matches_site(domain: str, site: str) -> bool:
    targets = SITE_COOKIE_DOMAINS.get(site)
    if not targets:
        return True
    cleaned = (domain or "").strip().lower().lstrip(".")
    return any(cleaned == target or cleaned.endswith("." + target) for target in targets)


def has_site_login(cookies: list[dict], site: str) -> bool:
    if site == SITE_YOUTUBE:
        for item in cookies:
            domain = str(item.get("domain") or "")
            if not cookie_matches_site(domain, SITE_YOUTUBE):
                continue
            if item.get("name") in _YOUTUBE_LOGIN_COOKIES and item.get("value"):
                return True
        return False
    if site == SITE_TWITCASTING:
        extra_non_tracking = 0
        for item in cookies:
            domain = str(item.get("domain") or "")
            if not cookie_matches_site(domain, SITE_TWITCASTING):
                continue
            name = str(item.get("name") or "")
            value = str(item.get("value") or "")
            if not name or not value:
                continue
            if name in _TWITCASTING_LOGIN_COOKIES or any(
                token in name.lower() for token in ("sess", "auth", "token", "login")
            ):
                return True
            if not _is_twitcasting_non_login_cookie(name):
                extra_non_tracking += 1
        return extra_non_tracking >= 1
    if site == SITE_X:
        found: set[str] = set()
        for item in cookies:
            domain = str(item.get("domain") or "")
            if not cookie_matches_site(domain, SITE_X):
                continue
            name = str(item.get("name") or "")
            if name in _X_LOGIN_COOKIES and item.get("value"):
                found.add(name)
        return _X_LOGIN_COOKIES <= found
    return bool(cookies)


def _normalize_x_cookies(cookies: list[dict]) -> list[dict]:
    """把 x.com / twitter.com 的登入 Cookie 統一寫成 .x.com，yt-dlp 呼叫 api.x.com 才帶得上。"""
    ranked: dict[tuple[str, str], tuple[int, dict]] = {}
    for item in cookies:
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain") or "").strip().lower().lstrip(".")
        on_x = domain == "x.com" or domain.endswith(".x.com")
        on_twitter = domain == "twitter.com" or domain.endswith(".twitter.com")
        if not on_x and not on_twitter:
            continue
        name = str(item.get("name") or "")
        if not name:
            continue
        copied = dict(item)
        copied["domain"] = ".x.com"
        key = (name, str(item.get("path") or "/"))
        rank = 2 if on_x else 1
        current = ranked.get(key)
        if current is None or rank > current[0]:
            ranked[key] = (rank, copied)
    return [pair[1] for pair in ranked.values()]


@dataclass
class AuthRecord:
    site: str
    label: str
    exists: bool
    updated_at: str
    source: str
    cookie_count: int
    path: Path


def _meta_path() -> Path:
    return auth_store_dir() / "meta.json"


def _cookie_file_path(site: str) -> Path:
    return auth_store_dir() / f"{site}.cookies.txt"


def _load_meta() -> dict:
    path = _meta_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_meta(data: dict) -> None:
    folder = auth_store_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = _meta_path()
    temp = target.with_suffix(".json.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(target)


def _format_mtime(path: Path) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(path.stat().st_mtime))
    except OSError:
        return ""


def get_auth_record(site: str) -> AuthRecord:
    path = _cookie_file_path(site)
    exists = path.is_file() and path.stat().st_size > 0
    with _META_LOCK:
        meta = _load_meta().get(site) or {}
    if not exists:
        return AuthRecord(
            site=site,
            label=site_label(site),
            exists=False,
            updated_at="",
            source="",
            cookie_count=0,
            path=path,
        )
    updated_at = str(meta.get("updated_at") or "") or _format_mtime(path)
    source = str(meta.get("source") or "已儲存")
    count = int(meta.get("cookie_count") or 0)
    return AuthRecord(
        site=site,
        label=site_label(site),
        exists=True,
        updated_at=updated_at,
        source=source,
        cookie_count=count,
        path=path,
    )


def list_auth_records() -> list[AuthRecord]:
    return [get_auth_record(site) for site in SUPPORTED_AUTH_SITES]


def saved_cookie_path(site: str) -> Path | None:
    if site not in SUPPORTED_AUTH_SITES:
        return None
    path = _cookie_file_path(site)
    if path.is_file() and path.stat().st_size > 0:
        return path
    return None


def format_auth_summary() -> str:
    parts = []
    for rec in list_auth_records():
        if rec.exists:
            short_time = rec.updated_at[:16] if len(rec.updated_at) >= 16 else rec.updated_at
            parts.append(f"{rec.label}（{short_time}）")
        else:
            parts.append(f"{rec.label}（尚未設定）")
    return "已存憑證：" + "｜".join(parts)


def write_netscape_cookies(cookies: list[dict], path: Path, site: str) -> int:
    lines = ["# Netscape HTTP Cookie File", ""]
    count = 0
    for item in cookies:
        domain = str(item.get("domain") or "").strip()
        if not domain or not cookie_matches_site(domain, site):
            continue
        name = str(item.get("name") or "")
        value = str(item.get("value") or "")
        if not name or any(char in value or char in name for char in "\r\n\t"):
            continue
        host = f"#HttpOnly_{domain}" if item.get("httpOnly") else domain
        flag = "TRUE" if domain.startswith(".") else "FALSE"
        secure = "TRUE" if item.get("secure") else "FALSE"
        expires = item.get("expires") or 0
        expires_str = "0" if not isinstance(expires, (int, float)) or expires < 0 else str(int(expires))
        cookie_path = str(item.get("path") or "/")
        lines.append("\t".join((host, flag, cookie_path, secure, expires_str, name, value)))
        count += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".txt.tmp")
    temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temp.replace(path)
    return count


def save_site_cookies(site: str, cookies: list[dict], source: str) -> AuthRecord:
    if site not in SUPPORTED_AUTH_SITES:
        raise RuntimeError(f"不支援的網站類型：{site}")
    filtered = [
        item for item in cookies
        if isinstance(item, dict)
        and cookie_matches_site(str(item.get("domain") or ""), site)
        and str(item.get("name") or "")
    ]
    if site == SITE_X:
        filtered = _normalize_x_cookies(filtered)
    if not filtered:
        raise RuntimeError(f"找不到任何 {site_label(site)} 的 Cookie，請確認已在瀏覽器登入 {site_label(site)}。")
    if not has_site_login(filtered, site):
        names = ", ".join(sorted({str(item.get("name") or "") for item in filtered})[:8])
        raise RuntimeError(
            f"只讀到 {len(filtered)} 筆非登入 {site_label(site)} Cookie（{names}），找不到登入憑證。\n"
            f"請確認：1. 你是在「這個安裝擴充功能的瀏覽器視窗／設定檔」裡登入 {site_label(site)}"
            f"（不同設定檔或無痕視窗彼此不共用 Cookie）；2. 若是在其他視窗登入，也可改用「方法 B：從剪貼簿匯入 cURL」。"
        )
    target = _cookie_file_path(site)
    count = write_netscape_cookies(filtered, target, site=site)
    if count <= 0:
        raise RuntimeError(f"沒有寫入有效的 {site_label(site)} Cookie。")
    now_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    with _META_LOCK:
        meta = _load_meta()
        meta[site] = {
            "updated_at": now_str,
            "source": source,
            "cookie_count": count,
        }
        _save_meta(meta)
    return get_auth_record(site)


def clear_site_cookies(site: str) -> None:
    if site not in SUPPORTED_AUTH_SITES:
        return
    _cookie_file_path(site).unlink(missing_ok=True)
    with _META_LOCK:
        meta = _load_meta()
        if site in meta:
            del meta[site]
            _save_meta(meta)


# ---------------------------------------------------------------------------
# 方法 B-1：解析 Netscape cookies.txt 與自動掃描「下載」資料夾
# ---------------------------------------------------------------------------

def parse_netscape_file(path: Path) -> list[dict]:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise RuntimeError(f"無法讀取檔案：{exc}") from exc
    rows: list[dict] = []
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        http_only = False
        if text.startswith("#HttpOnly_"):
            http_only = True
            text = text[len("#HttpOnly_"):]
        elif text.startswith("#"):
            continue
        parts = text.split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, cookie_path, secure_raw, expires_raw, name = parts[:6]
        value = "\t".join(parts[6:])
        if not domain or not name:
            continue
        try:
            expires = int(float(expires_raw))
        except ValueError:
            expires = 0
        rows.append(
            {
                "domain": domain,
                "name": name,
                "value": value,
                "path": cookie_path or "/",
                "secure": secure_raw.strip().upper() == "TRUE",
                "httpOnly": http_only,
                "expires": max(0, expires),
            }
        )
    return rows


def import_from_cookie_file(
    path: Path,
    site_hint: str = "auto",
    source: str = "cookies.txt 匯入",
) -> list[AuthRecord]:
    file_path = Path(path)
    if not file_path.is_file():
        raise RuntimeError("找不到指定的 cookies 檔案。")
    rows = parse_netscape_file(file_path)
    if not rows:
        raise RuntimeError("這份檔案不是有效的 Netscape cookies.txt 格式，或裡面沒有任何 Cookie。")

    if site_hint in SUPPORTED_AUTH_SITES:
        return [save_site_cookies(site_hint, rows, source=source)]

    saved: list[AuthRecord] = []
    errors: list[str] = []
    for site in SUPPORTED_AUTH_SITES:
        site_rows = [r for r in rows if cookie_matches_site(str(r.get("domain") or ""), site)]
        if not site_rows:
            continue
        try:
            saved.append(save_site_cookies(site, site_rows, source=source))
        except RuntimeError as exc:
            errors.append(str(exc))
    if not saved:
        if errors:
            raise RuntimeError(errors[0])
        raise RuntimeError("這份 cookies 檔裡找不到 TwitCasting、YouTube 或 X 的登入資料。")
    return saved


def get_windows_downloads_dir() -> Path:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as key:
            raw, _ = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")
            expanded = Path(os.path.expandvars(str(raw)))
            if expanded.is_dir():
                return expanded
    except Exception:
        pass
    return Path.home() / "Downloads"


def _looks_like_cookie_file(path: Path) -> bool:
    try:
        if path.stat().st_size == 0 or path.stat().st_size > 5 * 1024 * 1024:
            return False
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(2048)
    except OSError:
        return False
    lowered = head.lower()
    if "netscape http cookie file" in lowered or "http cookie file" in lowered:
        return True
    for line in head.splitlines()[:25]:
        text = line.strip()
        if not text or (text.startswith("#") and not text.startswith("#HttpOnly_")):
            continue
        parts = text.split("\t")
        if len(parts) >= 7 and parts[1].upper() in {"TRUE", "FALSE"}:
            return True
    return False


def find_latest_downloads_cookie_file(site_hint: str = "auto") -> Path | None:
    downloads = get_windows_downloads_dir()
    if not downloads.is_dir():
        return None
    candidates = [
        p for p in downloads.glob("*.txt")
        if p.is_file()
    ]
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    target_sites = (site_hint,) if site_hint in SUPPORTED_AUTH_SITES else SUPPORTED_AUTH_SITES
    for path in candidates[:80]:
        if not _looks_like_cookie_file(path):
            continue
        try:
            rows = parse_netscape_file(path)
        except RuntimeError:
            continue
        if any(has_site_login(rows, site) for site in target_sites):
            return path
    return None


def import_latest_from_downloads(site_hint: str = "auto") -> tuple[Path, list[AuthRecord]]:
    found = find_latest_downloads_cookie_file(site_hint=site_hint)
    if found is None:
        target_name = site_label(site_hint) if site_hint in SUPPORTED_AUTH_SITES else "TwitCasting、YouTube 或 X"
        raise RuntimeError(
            f"在「下載」資料夾找不到包含 {target_name} 登入資料的 cookies.txt。\n"
            f"（掃描路徑：{get_windows_downloads_dir()}）"
        )
    records = import_from_cookie_file(
        found,
        site_hint=site_hint,
        source=f"下載資料夾（{found.name}）",
    )
    return found, records


# ---------------------------------------------------------------------------
# 方法 B-2：從剪貼簿匯入 Copy as cURL (bash / cmd) 或 Cookie header
# ---------------------------------------------------------------------------

def _unescape_cmd_curl(text: str) -> str:
    joined = re.sub(r"\^\r?\n\s*", " ", text)
    joined = joined.replace('^"', '"')
    # 還原 cmd 單字元跳脫（例如 ^% ^& ^= ^;），保留 ^^ -> ^
    return re.sub(r"\^([^^\r\n])", r"\1", joined).replace("^^", "^")


def _extract_cookie_header_from_text(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if '^"' in text or re.search(r"\^\r?\n", text):
        text = _unescape_cmd_curl(text)
    else:
        text = re.sub(r"\\\r?\n\s*", " ", text)

    patterns = [
        # curl -b '...' / --cookie '...'
        r"""(?:^|\s)(?:-b|--cookie)\s+\$?'([^']+)'""",
        r"""(?:^|\s)(?:-b|--cookie)\s+"([^"]+)" """,
        r"""(?:^|\s)(?:-b|--cookie)\s+"([^"]+)"(?:\s|$)""",
        # curl -H 'cookie: ...' / --header "Cookie: ..."
        r"""(?:^|\s)(?:-H|--header)\s+\$?'[Cc]ookie\s*:\s*([^']+)'""",
        r"""(?:^|\s)(?:-H|--header)\s+"[Cc]ookie\s*:\s*([^"]+)" """,
        r"""(?:^|\s)(?:-H|--header)\s+"[Cc]ookie\s*:\s*([^"]+)"(?:\s|$)""",
        # Copy as fetch / JSON header: "cookie": "..."
        r"""["'][Cc]ookie["']\s*:\s*["']([^"']+)["']""",
        # 直接貼上多行 HTTP Request Headers 的 Cookie: ...
        r"""(?m)^[Cc]ookie\s*:\s*(.+)$""",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return match.group(1).strip()

    # 若使用者直接貼上純 Cookie 字串（例如 tc_ss=xxx; tc_id=yyy）
    if "\n" not in text and "curl " not in text.lower() and "=" in text:
        if text.lower().startswith("cookie:"):
            return text.split(":", 1)[1].strip()
        if ";" in text or re.fullmatch(r"[A-Za-z0-9_.\-]+=[^;\s]+", text):
            return text
    return ""


def _detect_site_from_curl_text(raw: str, parsed_cookies: list[dict]) -> str:
    for url_match in re.finditer(r"https?://[^\s'\"^`<>]+", raw or ""):
        detected = detect_site_from_url(url_match.group(0))
        if detected in SUPPORTED_AUTH_SITES:
            return detected
    names = {item["name"] for item in parsed_cookies}
    if names & _TWITCASTING_LOGIN_COOKIES:
        return SITE_TWITCASTING
    if "auth_token" in names or _X_LOGIN_COOKIES <= names:
        return SITE_X
    if names & _YOUTUBE_LOGIN_COOKIES:
        return SITE_YOUTUBE
    return SITE_OTHER


def import_from_curl_text(text: str, site_hint: str = "auto") -> AuthRecord:
    raw = (text or "").strip()
    if not raw:
        raise RuntimeError("剪貼簿裡是空的。請先在瀏覽器開發者工具複製 cURL 後再點匯入。")

    cookie_header = _extract_cookie_header_from_text(raw)
    if not cookie_header:
        raise RuntimeError(
            "在剪貼簿內容裡找不到 Cookie 資料。\n"
            "請確認已登入目標網站，按 F12 → Network → 對該網站的請求按右鍵 →「複製」→「複製為 cURL」。"
        )

    pairs: list[tuple[str, str]] = []
    for chunk in cookie_header.split(";"):
        part = chunk.strip()
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        value = value.strip()
        if name and not any(ch in name or ch in value for ch in "\r\n\t"):
            pairs.append((name, value))

    if not pairs:
        raise RuntimeError("解析不到有效的 Cookie 鍵值對，請重新複製 cURL。")

    probe_items = [{"name": n, "value": v} for n, v in pairs]
    site = site_hint if site_hint in SUPPORTED_AUTH_SITES else _detect_site_from_curl_text(raw, probe_items)
    if site not in SUPPORTED_AUTH_SITES:
        raise RuntimeError(
            "無法自動判斷這份 Cookie 屬於哪個網站。請先在上方「目標網站」選擇 TwitCasting、YouTube 或 X 後再按匯入。"
        )

    domain = _DEFAULT_COOKIE_DOMAIN[site]
    cookies = [
        {
            "domain": domain,
            "name": name,
            "value": value,
            "path": "/",
            "secure": True,
            "httpOnly": False,
            "expires": 0,
        }
        for name, value in pairs
    ]
    return save_site_cookies(site, cookies, source="cURL 剪貼簿匯入")


# ---------------------------------------------------------------------------
# 方法 A：本機瀏覽器擴充同步接收器（僅監聽 127.0.0.1）
# ---------------------------------------------------------------------------

class _ReuseHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class CookieSyncServer:
    """只綁定 127.0.0.1 的輕量 HTTP 伺服器，接收專屬瀏覽器擴充功能送來的 Cookie。"""

    def __init__(
        self,
        on_synced: Callable[[AuthRecord], None] | None = None,
        host: str = SYNC_HOST,
        port: int = SYNC_PORT,
    ):
        self.host = host
        self.port = port
        self.on_synced = on_synced
        self._server: _ReuseHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._server is not None

    def start(self) -> None:
        if self._server is not None:
            return
        on_synced = self.on_synced

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def _send_json(self, status: int, payload: dict) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()

            def do_GET(self):
                if self.path.rstrip("/") == "/ping":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "app": "yt_downloader",
                            "sites": list(SUPPORTED_AUTH_SITES),
                            "ext_version": browser_extension_version(),
                        },
                    )
                    return
                self._send_json(404, {"ok": False, "error": "Not found"})

            def do_POST(self):
                if self.path.rstrip("/") != "/sync":
                    self._send_json(404, {"ok": False, "error": "Not found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    length = 0
                if length <= 0 or length > _MAX_SYNC_BODY:
                    self._send_json(400, {"ok": False, "error": "傳送的資料大小無效。"})
                    return
                try:
                    raw = self.rfile.read(length)
                    payload = json.loads(raw.decode("utf-8"))
                except (OSError, UnicodeDecodeError, ValueError):
                    self._send_json(400, {"ok": False, "error": "傳送的 JSON 格式不正確。"})
                    return

                site = str(payload.get("site") or "").strip().lower()
                cookies = payload.get("cookies")
                ext_ver = str(payload.get("ext_version") or "").strip()
                latest_ver = browser_extension_version()
                if site not in SUPPORTED_AUTH_SITES or not isinstance(cookies, list):
                    self._send_json(400, {"ok": False, "error": "缺少有效的網站名稱或 Cookie 清單。"})
                    return
                try:
                    source_tag = f"瀏覽器擴充 v{ext_ver}" if ext_ver else "瀏覽器擴充同步"
                    record = save_site_cookies(site, cookies, source=source_tag)
                except Exception as exc:
                    err_msg = str(exc)
                    if latest_ver != "未知" and ext_ver != latest_ver:
                        shown = f"v{ext_ver}" if ext_ver else "舊版"
                        err_msg = (
                            f"瀏覽器擴充目前為 {shown}（最新版為 v{latest_ver}），請先到瀏覽器擴充頁面按「重新載入」更新後再同步。\n"
                            + err_msg
                        )
                    self._send_json(400, {"ok": False, "error": err_msg})
                    return

                if on_synced is not None:
                    try:
                        on_synced(record)
                    except Exception:
                        pass
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "site": record.site,
                        "label": record.label,
                        "updated_at": record.updated_at,
                        "cookie_count": record.cookie_count,
                        "ext_version": latest_ver,
                    },
                )

        self._server = _ReuseHTTPServer((self.host, self.port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        server = self._server
        self._server = None
        self._thread = None
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
