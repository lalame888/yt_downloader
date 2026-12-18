"""Google 翻譯，以及把多個字幕檔合併成一份 SRT。"""

from __future__ import annotations

import re
import time
from pathlib import Path

from workbench.common import _check_stop, _emit, _require, parse_srt, read_text, write_srt
from workbench.config import TARGET_LANGS, _GENERATED_SUFFIX, _INVALID
from workbench.names import _file_lang, language_label


def _flatten(text: str) -> str:
    return re.sub(r"\s*\n\s*", " ", text).strip()


def _normalize_markers(text: str) -> str:
    return text.translate(str.maketrans({"【": "[", "】": "]", "［": "[", "］": "]"}))


def _unpack_marked(translated: str, count: int) -> list[str] | None:
    pieces = re.split(r"\[(\d{1,4})\]", _normalize_markers(translated))
    found: dict[int, str] = {}
    pairs = pieces[1:]
    for number, text in zip(pairs[0::2], pairs[1::2]):
        found[int(number)] = text.strip()
    if len(found) != count or any(index not in found for index in range(1, count + 1)):
        return None
    return [found[index] for index in range(1, count + 1)]


def _translate_request(text: str, source: str, target: str) -> str:
    """免金鑰的 Google 翻譯。網頁版爬蟲常被擋，改走同一套翻譯的 JSON 介面。"""
    requests = _require("requests", "requests", "字幕翻譯")
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            response = requests.get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": source or "auto", "tl": target or "zh-TW", "dt": "t", "q": text},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=30,
            )
            if response.status_code == 429:
                raise RuntimeError("翻譯服務暫時忙碌，稍後再試")
            response.raise_for_status()
            data = response.json()
            parts = data[0] if isinstance(data, list) and data else None
            if not parts:
                raise RuntimeError("翻譯服務沒有回傳內容")
            joined = "".join(part[0] for part in parts if part and part[0]).strip()
            if not joined:
                raise RuntimeError("翻譯服務沒有回傳內容")
            return joined
        except Exception as exc:
            last_error = exc
            time.sleep(1.2 * (attempt + 1))
    raise RuntimeError(f"翻譯失敗：{last_error}")


def _translate_chunk(lines: list[str], source: str, target: str) -> list[str]:
    """lines 皆為非空白句子。對不齊時改成較小批次，避免字幕整段錯位。"""
    if not lines:
        return []
    if len(lines) == 1:
        return [_translate_request(lines[0], source, target)]
    if sum(len(line) + 8 for line in lines) > 4200:
        mid = max(1, len(lines) // 2)
        return _translate_chunk(lines[:mid], source, target) + _translate_chunk(lines[mid:], source, target)

    packed = "\n".join(f"[{index:04d}] {line}" for index, line in enumerate(lines, 1))
    unpacked = _unpack_marked(_translate_request(packed, source, target), len(lines))
    if unpacked is None:
        mid = max(1, len(lines) // 2)
        return _translate_chunk(lines[:mid], source, target) + _translate_chunk(lines[mid:], source, target)
    return unpacked


def translate_texts(
    lines: list[str],
    source: str,
    on_progress,
    stop_event: threading.Event | None = None,
    target: str = "zh-TW",
) -> list[str]:
    source = source or "auto"
    flattened = [_flatten(line) for line in lines]
    pending_indexes = [index for index, line in enumerate(flattened) if line]
    pending = [flattened[index] for index in pending_indexes]
    translated_pending: list[str] = []
    total = len(pending)
    batch: list[str] = []
    batch_chars = 0

    def flush():
        nonlocal batch, batch_chars
        if not batch:
            return
        _check_stop(stop_event)
        done = len(translated_pending) + len(batch)
        _emit(on_progress, f"翻譯中 {len(translated_pending) + 1}–{done} / {total}")
        translated_pending.extend(_translate_chunk(batch, source, target))
        batch = []
        batch_chars = 0
        time.sleep(0.35)

    for line in pending:
        if batch and batch_chars + len(line) + 8 > 2800:
            flush()
        batch.append(line)
        batch_chars += len(line) + 8
        if len(batch) >= 20:
            flush()
    flush()
    if len(translated_pending) != len(pending):
        raise RuntimeError("翻譯句數和原字幕不一致，已中止，沒有覆蓋舊檔。")

    output = list(flattened)
    for index, text in zip(pending_indexes, translated_pending):
        output[index] = text
    return output


def _bilingual_code(source: str) -> str:
    return {"ja": "ja", "en": "en", "ko": "ko", "zh-CN": "zh-CN", "auto": "src"}.get(source, _file_lang(source))


def _plain_stem(path: Path) -> str:
    stem = _GENERATED_SUFFIX.sub("", path.stem)
    return stem or path.stem


_MERGE_CODEBLOCK_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
_MERGE_TIMING_RE = re.compile(
    r"^\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})(\s+.*)?$"
)
_MERGE_MD_NOISE_RE = re.compile(r"^\s*(?:```.*|[-*_]{3,})\s*$")


def _parse_merge_timing(match: re.Match[str]) -> tuple[float, str, str]:
    h1, m1, s1, ms1, h2, m2, s2, ms2, tail = match.groups()
    ms1 = ms1.ljust(3, "0")[:3]
    ms2 = ms2.ljust(3, "0")[:3]
    start_sec = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(ms1) / 1000.0
    start_label = f"{int(h1):02d}:{m1}:{s1}"
    extra = (tail or "").rstrip()
    timing = f"{int(h1):02d}:{m1}:{s1},{ms1} --> {int(h2):02d}:{m2}:{s2},{ms2}{extra}"
    return start_sec, start_label, timing


def _extract_srt_entries(raw: str) -> list[tuple[float, int | None, str, str, list[str]]]:
    """抽取 SRT 段落，回傳 [(起始秒數, 原序號或None, 起始時間字串, 標準化時間軸, 字幕行清單), ...]。"""
    text = raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = _MERGE_CODEBLOCK_RE.findall(text)
    srt_blocks = [blk for blk in blocks if "-->" in blk]
    if srt_blocks:
        text = "\n\n".join(srt_blocks)

    lines = text.split("\n")
    entries: list[tuple[float, int | None, str, str, list[str]]] = []
    i = 0
    total = len(lines)
    while i < total:
        m = _MERGE_TIMING_RE.match(lines[i])
        if not m:
            i += 1
            continue
        orig_index: int | None = None
        if i > 0:
            prev = lines[i - 1].strip()
            if prev.isdigit():
                orig_index = int(prev)
        start_sec, start_label, timing = _parse_merge_timing(m)
        i += 1
        body: list[str] = []
        while i < total:
            line = lines[i]
            stripped = line.strip()
            if not stripped:
                i += 1
                break
            if _MERGE_MD_NOISE_RE.match(line):
                i += 1
                break
            if _MERGE_TIMING_RE.match(line):
                break
            if stripped.isdigit() and i + 1 < total and _MERGE_TIMING_RE.match(lines[i + 1]):
                break
            body.append(stripped)
            i += 1
        if body:
            entries.append((start_sec, orig_index, start_label, timing, body))
    return entries


def _unique_merged_srt_path(folder: Path, base_name: str) -> Path:
    stem = _INVALID.sub("_", base_name).strip(" .") or "merged"
    candidate = folder / f"{stem}.merged.srt"
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        alt = folder / f"{stem}.merged({idx}).srt"
        if not alt.exists():
            return alt
        idx += 1


def merge_subtitle_files(
    files: list[Path | str],
    reference: Path | str | None = None,
) -> tuple[Path, list[tuple[Path, str, int]], int]:
    """讀取多個 .md/.txt/.srt 內的 SRT 時間軸與序號排序，合併為單一標準 .srt 檔。

    回傳：(輸出 SRT 路徑, [(排序後檔案路徑, 首段起始時間字串, 該檔段落數), ...], 總段落數)
    """
    paths = [Path(f) for f in files if str(f).strip()]
    if not paths:
        raise RuntimeError("請至少選擇一個要合併的字幕檔案。")
    missing = [p for p in paths if not p.is_file()]
    if missing:
        raise RuntimeError(f"找不到檔案：{missing[0]}")

    parsed_files: list[tuple[tuple[int, float, int, str], Path, list[tuple[float, int | None, str, str, list[str]]]]] = []
    for path in paths:
        raw = read_text(path)
        entries = _extract_srt_entries(raw)
        if entries:
            first_start, first_idx, _label, _timing, _body = entries[0]
            sort_key = (0, first_start, first_idx if first_idx is not None else 10**9, path.name.lower())
        else:
            sort_key = (1, float("inf"), 10**9, path.name.lower())
        parsed_files.append((sort_key, path, entries))

    parsed_files.sort(key=lambda item: item[0])

    all_entries: list[tuple[str, list[str]]] = []
    ordered_details: list[tuple[Path, str, int]] = []
    for _key, path, entries in parsed_files:
        start_label = entries[0][2] if entries else ""
        ordered_details.append((path, start_label, len(entries)))
        for _start_sec, _orig_idx, _lbl, timing, body in entries:
            all_entries.append((timing, body))

    if not all_entries:
        raise RuntimeError(
            "所選檔案中找不到標準 SRT 時間軸（例如 00:00:01,000 --> 00:00:03,000），請確認檔案內容為 SRT 格式。"
        )

    target_dir: Path | None = None
    base_name = ""
    ref_raw = str(reference or "").strip().strip('"')
    if ref_raw:
        ref_path = Path(ref_raw)
        if ref_path.is_dir():
            target_dir = ref_path
        elif ref_path.parent.exists():
            target_dir = ref_path.parent
            base_name = _plain_stem(ref_path)
    if target_dir is None:
        target_dir = parsed_files[0][1].parent
    if not base_name:
        base_name = "merged"

    out_path = _unique_merged_srt_path(target_dir, base_name)
    rendered = [
        f"{idx}\n{timing}\n" + "\n".join(body)
        for idx, (timing, body) in enumerate(all_entries, 1)
    ]
    out_path.write_text("\n\n".join(rendered) + "\n", encoding="utf-8")
    return out_path, ordered_details, len(all_entries)


def translate_subtitle(
    path: Path,
    source: str,
    on_progress,
    stop_event: threading.Event | None = None,
    target: str = "zh-TW",
) -> tuple[Path, Path]:
    path = Path(path)
    if not path.exists():
        raise RuntimeError(f"找不到字幕檔：{path}")

    cues = parse_srt(path) if "-->" in read_text(path) else []
    stem = _plain_stem(path)
    source_code = _bilingual_code(source)
    target_code = _file_lang(target or "zh-TW")
    target_name = language_label(target or "zh-TW", TARGET_LANGS)
    folder = path.parent
    pair = f"{source_code}+{target_code}"

    if cues:
        _emit(on_progress, f"讀到 {len(cues)} 句字幕，準備翻成{target_name}。")
        translated = translate_texts(
            [cue.text for cue in cues], source, on_progress, stop_event, target=target or "zh-TW"
        )
        for cue, text in zip(cues, translated):
            cue.translated = text
        zh_path = folder / f"{stem}.{target_code}.srt"
        bi_path = folder / f"{stem}.{pair}.srt"
        _check_stop(stop_event)
        write_srt(zh_path, cues, "zh")
        write_srt(bi_path, cues, "bi")
        _emit(on_progress, f"譯文：{zh_path.name}")
        _emit(on_progress, f"對照字幕：{bi_path.name}（原文在上、譯文在下）")
        return zh_path, bi_path

    raw_lines = [line.strip() for line in read_text(path).replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    lines = [line for line in raw_lines if line]
    if not lines:
        raise RuntimeError("這個檔案沒有可翻譯的文字。")
    _emit(on_progress, f"這不是字幕格式，改以純文字翻譯，共 {len(lines)} 行。")
    translated = translate_texts(lines, source, on_progress, stop_event, target=target or "zh-TW")
    zh_path = folder / f"{stem}.{target_code}.txt"
    bi_path = folder / f"{stem}.{pair}.txt"
    zh_body = "\n".join(text.strip() for text in translated) + "\n"
    bi_body = "\n\n".join(
        f"{original}\n{text.strip()}" for original, text in zip(lines, translated)
    ) + "\n"
    zh_path.write_text(zh_body, encoding="utf-8-sig", newline="\r\n")
    bi_path.write_text(bi_body, encoding="utf-8-sig", newline="\r\n")
    _emit(on_progress, f"譯文：{zh_path.name}")
    _emit(on_progress, f"對照文字：{bi_path.name}")
    return zh_path, bi_path
