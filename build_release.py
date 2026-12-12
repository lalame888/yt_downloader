"""把視窗程式打包成 release/yt_downloader/yt_downloader.exe。"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RELEASE_NAME = "yt_downloader"
DIST = ROOT / "release" / RELEASE_NAME


def _run(cmd: list[str]) -> None:
    print(" ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)


def main() -> None:
    _run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "pyinstaller"])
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
            str(ROOT / "yt_downloader.py"),
        ]
    )
    exe = DIST / f"{RELEASE_NAME}.exe"
    if not exe.is_file():
        raise SystemExit(f"打包結束，但找不到 {exe}")
    print(f"完成：{exe}", flush=True)


if __name__ == "__main__":
    main()
