"""把視窗程式打包成 release/yt_downloader/yt_downloader.exe。"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from media_tools import APP_VERSION

ROOT = Path(__file__).resolve().parent
RELEASE_NAME = "yt_downloader"
DIST = ROOT / "release" / RELEASE_NAME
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
          StringStruct('FileDescription', 'YouTube 下載與字幕工具'),
          StringStruct('FileVersion', '{version}'),
          StringStruct('InternalName', '{RELEASE_NAME}'),
          StringStruct('OriginalFilename', '{RELEASE_NAME}.exe'),
          StringStruct('ProductName', '{RELEASE_NAME}'),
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
    if DIST.exists():
        shutil.rmtree(DIST)
    _run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--windowed",
            "--name",
            RELEASE_NAME,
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
    exe = DIST / f"{RELEASE_NAME}.exe"
    if not exe.is_file():
        raise SystemExit(f"打包結束，但找不到 {exe}")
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
