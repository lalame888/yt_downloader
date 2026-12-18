"""把視窗程式打包成 release/影片工作台/影片工作台.exe。"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from media_tools import APP_VERSION
from updater import APP_EXE_NAME

ROOT = Path(__file__).resolve().parent
# PyInstaller 內部名稱維持英文，完成後再改成使用者看得到的檔名與資料夾。
BUILD_NAME = "yt_downloader"
APP_FOLDER_NAME = "影片工作台"
BUILD_DIR = ROOT / "release" / BUILD_NAME
DIST = ROOT / "release" / APP_FOLDER_NAME
VERSION_FILE = ROOT / "build" / "version_info.txt"


def _version_tuple(version: str) -> tuple[int, int, int, int]:
    parts = [int(p) for p in version.split(".")[:4]]
    while len(parts) < 4:
        parts.append(0)
    return (parts[0], parts[1], parts[2], parts[3])


def _write_version_file(version: str) -> Path:
    ver = _version_tuple(version)
    VERSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={ver},
    prodvers={ver},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0),
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040404B0',
        [
          StringStruct('FileDescription', '影片工作台'),
          StringStruct('FileVersion', '{version}'),
          StringStruct('InternalName', '{BUILD_NAME}'),
          StringStruct('OriginalFilename', '{APP_EXE_NAME}'),
          StringStruct('ProductName', '影片工作台'),
          StringStruct('ProductVersion', '{version}'),
        ],
      )
    ]),
    VarFileInfo([VarStruct('Translation', [1028, 1200])]),
  ],
)
"""
    VERSION_FILE.write_text(content, encoding="utf-8")
    return VERSION_FILE


def _run(cmd: list[str]) -> None:
    print(" ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    _run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "pyinstaller"])
    version_file = _write_version_file(APP_VERSION)
    for folder in (BUILD_DIR, DIST):
        if folder.exists():
            shutil.rmtree(folder)
    _run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--windowed",
            "--name",
            BUILD_NAME,
            "--version-file",
            str(version_file),
            "--distpath",
            str(ROOT / "release"),
            "--workpath",
            str(ROOT / "build" / "pyinstaller"),
            "--specpath",
            str(ROOT / "build"),
            "--collect-all",
            "faster_whisper",
            "--collect-all",
            "ctranslate2",
            "--collect-all",
            "av",
            "--collect-all",
            "imageio_ffmpeg",
            "--collect-all",
            "tokenizers",
            "--collect-all",
            "huggingface_hub",
            "--collect-all",
            "onnxruntime",
            "--collect-submodules",
            "yt_dlp",
            "--collect-submodules",
            "workbench",
            "--add-data",
            f"{(ROOT / 'requirements.txt').resolve()};.",
            "--add-data",
            f"{(ROOT / 'requirements-gpu.txt').resolve()};.",
            "--add-data",
            f"{(ROOT / 'requirements-transcribe.txt').resolve()};.",
            "--add-data",
            f"{(ROOT / 'README.md').resolve()};.",
            "--add-data",
            f"{(ROOT / 'CHANGELOG.md').resolve()};.",
            "--add-data",
            f"{(ROOT / 'browser_extension').resolve()};browser_extension",
            str(ROOT / "yt_downloader.py"),
        ]
    )
    built_exe = BUILD_DIR / f"{BUILD_NAME}.exe"
    if not built_exe.is_file():
        raise SystemExit(f"打包結束，但找不到 {built_exe}")
    exe = BUILD_DIR / APP_EXE_NAME
    built_exe.rename(exe)
    if DIST.exists():
        shutil.rmtree(DIST)
    BUILD_DIR.rename(DIST)
    exe = DIST / APP_EXE_NAME
    for doc in ("README.md", "CHANGELOG.md"):
        src = ROOT / doc
        if src.is_file():
            shutil.copy2(src, DIST / doc)
    ext_src = ROOT / "browser_extension"
    if ext_src.is_dir():
        shutil.copytree(ext_src, DIST / "browser_extension", dirs_exist_ok=True)
    print(f"完成：{exe}", flush=True)


if __name__ == "__main__":
    main()
