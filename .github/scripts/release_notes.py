"""從 CHANGELOG.md 驗證版本並產生 GitHub Release 說明文。"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHANGELOG = ROOT / "CHANGELOG.md"

sys.path.insert(0, str(ROOT))
from media_tools import APP_VERSION  # noqa: E402


def normalize_version(raw: str) -> str:
    text = raw.strip()
    if text.startswith("release/"):
        text = text[len("release/") :]
    if text.startswith(("v", "V")):
        text = text[1:]
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", text):
        raise ValueError(f"無效的版本號格式：{raw!r}（預期例如 1.0.2 或 v1.0.2）")
    return text


def extract_changelog_section(version: str, changelog_path: Path = CHANGELOG) -> tuple[str, str]:
    """回傳 (標題列, 該版本區段本文)。找不到對應版本時拋出 ValueError。"""
    if not changelog_path.is_file():
        raise ValueError(f"找不到 {changelog_path}")

    lines = changelog_path.read_text(encoding="utf-8").splitlines()
    header_re = re.compile(
        rf"^##\s+\[?v?{re.escape(version)}\]?(?:\s*[-–—]\s*(?P<date>.+))?\s*$"
    )

    start_idx: int | None = None
    heading = ""
    for idx, line in enumerate(lines):
        if header_re.match(line.strip()):
            start_idx = idx + 1
            heading = line.strip()
            break

    if start_idx is None:
        raise ValueError(f"在 {changelog_path.name} 找不到版本 {version} 的紀錄（預期標題如 `## [{version}]`）。")

    body_lines: list[str] = []
    for line in lines[start_idx:]:
        if re.match(r"^##\s+", line):
            break
        body_lines.append(line)

    body = "\n".join(body_lines).strip()
    if not body:
        raise ValueError(f"{changelog_path.name} 中版本 {version} 的內容是空的。")
    return heading, body


def usage_guide(version: str) -> str:
    return (
        "## 下載與使用方式\n"
        "\n"
        f"1. 在這個 Release 頁面下載 `yt_downloader-v{version}.zip`。\n"
        "2. 把 zip 解壓縮，得到一個完整資料夾。\n"
        "3. 打開這個資料夾，連點開啟裡面的 `影片工作台.exe`。\n"
        "\n"
        "第一次用語音轉字幕時，如果出現安裝顯示卡程式庫的提示，同意後會安裝到同資料夾的 `py_packages`。\n"
        "\n"
        "請下載與處理你有權使用的內容。\n"
        "\n"
        "## 使用步驟\n"
        "\n"
        "程式分成四個步驟，做完一步會把檔案帶到下一步。\n"
        "\n"
        "1. **下載**  \n"
        "   貼上 YouTube、TwitCasting 或 X 直播網址，選擇要下載的內容後按開始。"
        "會員限定或需要登入的影片，先按「管理登入憑證」，並讓那個視窗保持開著；"
        "再依視窗裡的說明，用 Chrome 或 Edge 擴充功能同步登入。\n"
        "2. **轉字幕**  \n"
        "   確認已帶入聲音或影片，選好語言和模型後按「開始轉字幕」。"
        "也可以改貼網址，由程式先取得聲音再辨識。\n"
        "3. **翻譯**  \n"
        "   預設是「交給其他 AI」。先選好原文字幕和語言，按「複製提示給其他 AI」，"
        "再到 Gemini、ChatGPT 或 Claude 貼上提示，並附上這份字幕。"
        "AI 若拆成多個檔，回到這裡合併成一份 SRT。也可以改用 Google 翻譯。\n"
        "4. **剪輯輸出**  \n"
        "   選好影片和字幕後，按「輸出全片」把字幕完整燒進畫面。"
        "需要剪片段或改字幕時，再開剪輯視窗。右側選單有「字幕」和「字幕樣式」，樣式會在同一視窗右側打開。"
        "輸出剪輯會另存成「檔名-剪輯」，不會改寫原檔。"
        "有字幕時可勾選是否把字幕壓進影片，預設會壓進去。\n"
    )


def build_release_notes(version: str) -> str:
    heading, body = extract_changelog_section(version)
    return f"{usage_guide(version)}\n---\n\n{heading}\n\n{body}\n"


def check_consistency(expected_version: str | None = None) -> str:
    version = normalize_version(expected_version) if expected_version else normalize_version(APP_VERSION)
    if APP_VERSION != version:
        raise ValueError(
            f"版本號不一致：media_tools.APP_VERSION={APP_VERSION!r}，但預期為 {version!r}。"
        )
    extract_changelog_section(version)
    return version


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="驗證版本號，並產生含使用說明與 CHANGELOG 的 Release 說明文。")
    parser.add_argument("--version", help="目標版本號（可帶 v 或 release/v 前綴，預設使用 APP_VERSION）。")
    parser.add_argument("--check", action="store_true", help="驗證 APP_VERSION 與 CHANGELOG.md 是否一致。")
    parser.add_argument("--output", type=Path, help="將產生的 Release 說明文寫入指定檔案。")
    args = parser.parse_args()

    try:
        version = check_consistency(args.version) if args.check else normalize_version(args.version or APP_VERSION)
        notes = build_release_notes(version)
    except ValueError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 1

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(notes, encoding="utf-8")
        print(f"已產生 Release 說明文：{args.output}（v{version}）")
    else:
        print(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
