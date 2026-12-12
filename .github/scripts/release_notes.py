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


def build_release_notes(version: str) -> str:
    heading, body = extract_changelog_section(version)
    return f"{heading}\n\n{body}\n"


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

    parser = argparse.ArgumentParser(description="驗證版本號並從 CHANGELOG.md 產生 Release 說明文。")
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
