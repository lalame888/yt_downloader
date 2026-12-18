"""字幕輸出檔名，以及模型名稱判斷。"""

from __future__ import annotations

import re
from pathlib import Path

from workbench.config import WHISPER_MODELS, _MODEL_ID, _TRANSCRIBE_REPOS


def model_file_tag(model_size: str) -> str:
    """字幕檔名前綴用的模型短名，對應畫面上的選項。"""
    raw = (model_size or "").strip().strip('"')
    for code, label in WHISPER_MODELS:
        if raw == code or raw == label:
            short = label.split("（", 1)[0].strip()
            return short or code
    name = Path(raw).name or raw
    return name or "model"


def subtitle_output_name(stem: str, model_size: str) -> str:
    tag = model_file_tag(model_size)
    prefix = f"【{tag}】"
    base = (stem or "").strip()
    if base.startswith(prefix):
        return f"{base}.srt"
    return f"{prefix}{base}.srt"


def available_subtitle_path(path: Path, overwrite: bool) -> Path:
    """同名字幕已存在時，預設改存成檔名(1).srt、檔名(2).srt。勾選覆蓋才沿用原檔名。"""
    if overwrite or not path.exists():
        return path
    index = 1
    while True:
        candidate = path.with_name(f"{path.stem}({index}){path.suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def word_subtitle_path(path: Path) -> Path:
    """Transcribe 逐詞時間軸。【Transcribe 2】標題.srt → 【Transcribe 2-逐詞】標題.srt。"""
    stem = path.stem
    if stem.startswith("【") and "】" in stem:
        tag, rest = stem.split("】", 1)
        if not tag.endswith("-逐詞"):
            tag = f"{tag}-逐詞"
        stem = f"{tag}】{rest}"
    else:
        stem = f"【逐詞】{stem}"
    return path.with_name(f"{stem}{path.suffix}")


def available_transcribe_outputs(path: Path, overwrite: bool) -> tuple[Path, Path]:
    """斷句檔與逐詞檔使用同一組編號，避免只蓋到其中一個。"""
    if overwrite:
        return path, word_subtitle_path(path)
    index = 0
    while True:
        candidate = path if index == 0 else path.with_name(f"{path.stem}({index}){path.suffix}")
        words = word_subtitle_path(candidate)
        if not candidate.exists() and not words.exists():
            return candidate, words
        index += 1


def match_model(text: str) -> str | None:
    raw = (text or "").strip()
    if not raw:
        return None
    for code, label in WHISPER_MODELS:
        if raw == label or raw == code:
            return code
    candidate = Path(raw).expanduser()
    if candidate.exists():
        return str(candidate)
    if _MODEL_ID.fullmatch(raw):
        return raw
    return None


def transcribe_repo(model_size: str) -> str | None:
    """Whisper 以外的 Cohere Transcribe 2 模型。回傳 Hugging Face 名稱或本機資料夾。"""
    raw = (model_size or "").strip().strip('"')
    if not raw:
        return None
    path = Path(raw).expanduser()
    if path.exists() and path.name.lower().startswith("cohere-transcribe"):
        return str(path)
    key = raw.replace("\\", "/")
    leaf = key.split("/")[-1].lower()
    if leaf in _TRANSCRIBE_REPOS and "/" not in key:
        return _TRANSCRIBE_REPOS[leaf]
    if leaf.startswith("cohere-transcribe"):
        return key if "/" in key else "CohereLabs/" + leaf
    return None


def is_cohere_transcribe(model_size: str) -> bool:
    return transcribe_repo(model_size) is not None


def language_label(code: str, pairs: list[tuple[str, str]]) -> str:
    for item, label in pairs:
        if item.lower() == code.lower():
            return label
    return code


def _file_lang(code: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", code).strip("-")
    return cleaned or "lang"
