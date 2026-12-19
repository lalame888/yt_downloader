"""檢查 GitHub Releases 新版本，並支援打包版自動下載覆蓋更新與原始碼版 git pull 更新。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

import requests

# 給一般使用者看的檔名。舊版打包檔仍叫 yt_downloader.exe，更新時兩種都會找。
APP_EXE_NAME = "影片工作台.exe"
LEGACY_EXE_NAMES = ("yt_downloader.exe",)

GITHUB_REPO = "lalame888/yt_downloader"
LATEST_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_USER_DATA_KEEP = ("downloads", "auth_store", "py_packages", "cookies.txt", "browser_profile", "settings.json")


@dataclass
class UpdateInfo:
    current_version: str
    latest_version: str
    tag_name: str
    release_url: str
    notes: str
    asset_name: str = ""
    asset_url: str = ""
    asset_size: int = 0


def is_frozen_app() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_install_dir() -> Path:
    if is_frozen_app():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def parse_version(text: str) -> tuple[int, ...]:
    cleaned = (text or "").strip().lstrip("vV")
    nums = [int(part) for part in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    a = parse_version(latest)
    b = parse_version(current)
    width = max(len(a), len(b))
    a_pad = a + (0,) * (width - len(a))
    b_pad = b + (0,) * (width - len(b))
    return a_pad > b_pad


def _pick_zip_asset(assets: list[dict]) -> tuple[str, str, int]:
    zips = [
        item for item in (assets or [])
        if isinstance(item, dict)
        and str(item.get("name") or "").lower().endswith(".zip")
        and str(item.get("browser_download_url") or "").startswith(("http://", "https://"))
    ]
    if not zips:
        return "", "", 0
    zips.sort(
        key=lambda item: (
            0 if "yt_downloader" in str(item.get("name") or "").lower() else 1,
            str(item.get("name") or "").lower(),
        )
    )
    chosen = zips[0]
    return (
        str(chosen.get("name") or ""),
        str(chosen.get("browser_download_url") or ""),
        int(chosen.get("size") or 0),
    )


def check_for_update(current_version: str, timeout: float = 8.0) -> UpdateInfo | None:
    """檢查 GitHub 最新正式 Release；若有更新版本回傳 UpdateInfo，否則回傳 None。"""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"yt-downloader/{current_version}",
    }
    resp = requests.get(LATEST_RELEASE_API, headers=headers, timeout=timeout)
    if resp.status_code != 200:
        return None
    data = resp.json()
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag_name = str(data.get("tag_name") or "").strip()
    if not tag_name:
        return None
    latest = tag_name.lstrip("vV")
    if not is_newer_version(latest, current_version):
        return None
    asset_name, asset_url, asset_size = _pick_zip_asset(data.get("assets") or [])
    release_url = str(data.get("html_url") or RELEASES_PAGE_URL).strip()
    notes = str(data.get("body") or "").strip()
    return UpdateInfo(
        current_version=current_version,
        latest_version=latest,
        tag_name=tag_name,
        release_url=release_url,
        notes=notes,
        asset_name=asset_name,
        asset_url=asset_url,
        asset_size=asset_size,
    )


def download_release_zip(
    info: UpdateInfo,
    dest_zip: Path,
    on_progress,
    stop_event: threading.Event | None = None,
) -> Path:
    if not info.asset_url:
        raise RuntimeError("這個版本沒有提供可自動下載的 ZIP 壓縮檔，請前往 GitHub 頁面手動下載。")
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": f"yt-downloader/{info.current_version}"}
    with requests.get(info.asset_url, headers=headers, stream=True, timeout=30) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length") or info.asset_size or 0)
        downloaded = 0
        started = time.monotonic()
        last_report = 0.0
        with dest_zip.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=256 * 1024):
                if stop_event is not None and stop_event.is_set():
                    raise InterruptedError("已取消更新下載")
                if not chunk:
                    continue
                fh.write(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if now - last_report >= 0.15 or (total and downloaded >= total):
                    last_report = now
                    elapsed = max(now - started, 0.01)
                    speed_mb = (downloaded / (1024 * 1024)) / elapsed
                    pct = (downloaded * 100.0 / total) if total > 0 else 0.0
                    on_progress(downloaded, total, pct, speed_mb)
    if not dest_zip.is_file() or dest_zip.stat().st_size == 0:
        raise RuntimeError("更新檔下載不完整，請稍後再試。")
    return dest_zip


def _candidate_exe_names(exe_name: str | None = None) -> list[str]:
    names: list[str] = []
    for name in (exe_name, APP_EXE_NAME, *LEGACY_EXE_NAMES):
        if name and name not in names:
            names.append(name)
    return names


def extract_release_root(zip_path: Path, extract_dir: Path, exe_name: str | None = None) -> Path:
    """安全解壓更新壓縮包，並回傳包含主程式執行檔的根資料夾。"""
    extract_dir.mkdir(parents=True, exist_ok=True)
    base_resolved = extract_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            target = (extract_dir / member.filename).resolve()
            if base_resolved != target and base_resolved not in target.parents:
                raise RuntimeError(f"更新壓縮檔包含不安全路徑：{member.filename}")
        zf.extractall(extract_dir)

    names = _candidate_exe_names(exe_name)
    for name in names:
        if (extract_dir / name).is_file():
            return extract_dir
        for candidate in sorted(extract_dir.rglob(name)):
            if candidate.is_file():
                return candidate.parent
    joined = "、".join(names)
    raise RuntimeError(f"更新壓縮檔內找不到主程式（{joined}），無法自動套用更新。")


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_updater_script(
    source_dir: Path,
    target_dir: Path,
    staging_root: Path,
    pid: int,
    exe_name: str = APP_EXE_NAME,
) -> str:
    keep_literal = ", ".join(_ps_quote(name.lower()) for name in _USER_DATA_KEEP)
    return (
        "$ErrorActionPreference = 'Stop'\n"
        f"$oldPid = {int(pid)}\n"
        f"$sourceDir = {_ps_quote(str(source_dir.resolve()))}\n"
        f"$targetDir = {_ps_quote(str(target_dir.resolve()))}\n"
        f"$stagingRoot = {_ps_quote(str(staging_root.resolve()))}\n"
        f"$exeName = {_ps_quote(exe_name)}\n"
        f"$keepNames = @({keep_literal})\n"
        "$logPath = Join-Path $env:TEMP 'yt_downloader_update_error.log'\n"
        "try {\n"
        "    for ($i = 0; $i -lt 60; $i++) {\n"
        "        if (-not (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) { break }\n"
        "        Start-Sleep -Milliseconds 500\n"
        "    }\n"
        "    Start-Sleep -Milliseconds 500\n"
        "    $items = Get-ChildItem -LiteralPath $sourceDir -Force\n"
        "    foreach ($item in $items) {\n"
        "        if ($keepNames -contains $item.Name.ToLowerInvariant()) { continue }\n"
        "        $dest = Join-Path $targetDir $item.Name\n"
        "        if ($item.PSIsContainer) {\n"
        "            if (Test-Path -LiteralPath $dest) {\n"
        "                Remove-Item -LiteralPath $dest -Recurse -Force\n"
        "            }\n"
        "            Copy-Item -LiteralPath $item.FullName -Destination $dest -Recurse -Force\n"
        "        } else {\n"
        "            Copy-Item -LiteralPath $item.FullName -Destination $dest -Force\n"
        "        }\n"
        "    }\n"
        "    $exePath = Join-Path $targetDir $exeName\n"
        "    if (Test-Path -LiteralPath $exePath) {\n"
        "        Start-Process -FilePath $exePath -WorkingDirectory $targetDir\n"
        "    }\n"
        "} catch {\n"
        "    $msg = $_.Exception.ToString()\n"
        "    Set-Content -LiteralPath $logPath -Value $msg -Encoding UTF8\n"
        "    Add-Type -AssemblyName PresentationFramework -ErrorAction SilentlyContinue\n"
        "    try {\n"
        "        [System.Windows.MessageBox]::Show(\n"
        "            \"自動更新失敗，請前往 GitHub 手動下載新版。`n`n詳細紀錄：$logPath\", '更新失敗'\n"
        "        ) | Out-Null\n"
        "    } catch {}\n"
        "} finally {\n"
        "    if (Test-Path -LiteralPath $stagingRoot) {\n"
        "        Remove-Item -LiteralPath $stagingRoot -Recurse -Force -ErrorAction SilentlyContinue\n"
        "    }\n"
        "    Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue\n"
        "}\n"
    )


def prepare_and_launch_frozen_update(
    info: UpdateInfo,
    on_status,
    on_download_progress,
    stop_event: threading.Event | None = None,
) -> None:
    """下載、解壓新版並啟動背景 PowerShell 腳本，待主程式關閉後覆蓋並重啟。"""
    staging_root = Path(tempfile.mkdtemp(prefix="yt_dl_update_"))
    zip_path = staging_root / (info.asset_name or f"yt_downloader-{info.tag_name}.zip")
    extract_dir = staging_root / "extracted"
    try:
        on_status(f"正在下載 {info.tag_name}（{zip_path.name}）...")
        download_release_zip(info, zip_path, on_download_progress, stop_event)
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("已取消更新")
        on_status("下載完成，正在解壓更新檔案...")
        source_dir = extract_release_root(zip_path, extract_dir)
        on_status("正在準備套用更新並重新啟動程式...")
        target_dir = app_install_dir()
        exe_name = Path(sys.executable).name if is_frozen_app() else APP_EXE_NAME
        script_text = build_updater_script(
            source_dir=source_dir,
            target_dir=target_dir,
            staging_root=staging_root,
            pid=os.getpid(),
            exe_name=exe_name,
        )
        script_path = Path(tempfile.gettempdir()) / f"yt_downloader_update_{os.getpid()}.ps1"
        # UTF-8 with BOM 確保 Windows PowerShell 5.1 正確讀取中文路徑與提示
        script_path.write_text(script_text, encoding="utf-8-sig")
        subprocess.Popen(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(script_path),
            ],
            creationflags=_NO_WINDOW,
        )
    except Exception:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise


def update_git_checkout(repo_dir: Path | None = None) -> str:
    """開發／原始碼模式使用 git pull --ff-only 更新。"""
    root = repo_dir or app_install_dir()
    if not (root / ".git").exists():
        raise RuntimeError("目前資料夾不是 Git 儲存庫，請點擊「前往 GitHub 頁面」手動下載最新版。")
    git_exe = shutil.which("git")
    if not git_exe:
        raise RuntimeError("找不到 git 指令，請點擊「前往 GitHub 頁面」手動下載最新版。")

    status = subprocess.run(
        [git_exe, "status", "--porcelain"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_NO_WINDOW,
    )
    if status.returncode != 0:
        raise RuntimeError(status.stderr.strip() or "無法檢查 Git 狀態。")
    if status.stdout.strip():
        raise RuntimeError(
            "偵測到目前原始碼資料夾有尚未提交的本地修改，為避免覆蓋你的變更，已取消自動 git pull。\n"
            "請先提交／備份修改，或改點「前往 GitHub 頁面」下載發行版。"
        )

    pulled = subprocess.run(
        [git_exe, "pull", "--ff-only"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_NO_WINDOW,
    )
    if pulled.returncode != 0:
        raise RuntimeError((pulled.stderr or pulled.stdout or "git pull 失敗。").strip())
    return (pulled.stdout or "已更新至最新版本。").strip()
