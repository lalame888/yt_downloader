"""Transcribe 2 的分段、補時，以及逐詞字幕。"""

from __future__ import annotations

from pathlib import Path

from workbench.audio_wav import _quietest_time, _read_wav_slice, _render_transcribe_wav, _wav_duration
from workbench.common import Cue, JobStopped, _check_stop, _emit, format_ts, write_srt
from workbench.config import _BACKCHANNELS, _CLAUSE_SUFFIXES, _CUE_CHAR_OVERFLOW, _CUE_MAX_CHARS_CJK, _CUE_MAX_CHARS_LATIN, _CUE_MIN_CLAUSE, _FRAGMENT_GAP, _SENTENCE_END, _SLICE_MAX, _SLICE_ONE_SHOT, _SLICE_OVERLAP, _SMALL_KANA, _STICK_AFTER, _STICK_BEFORE, _TRANSCRIBE_LANGS, _TRANSCRIBE_LEAD, _TRANSCRIBE_TAIL, _cohere_loaded, _cohere_lock
from workbench.names import transcribe_repo
from workbench.runtime import _enable_torch_dlls


def _mostly_cjk(text: str) -> bool:
    letters = [
        char
        for char in text
        if not char.isspace() and char not in _STICK_BEFORE and char not in _STICK_AFTER
    ]
    if not letters:
        return False
    cjk = 0
    for char in letters:
        code = ord(char)
        if 0x3040 <= code <= 0x30FF or 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
            cjk += 1
    return cjk * 2 >= len(letters)


def _use_cjk_join(language: str | None, sample: str) -> bool:
    if language in {"zh", "ja"}:
        return True
    if language:
        return False
    return _mostly_cjk(sample)


def _join_tokens(tokens: list[str], cjk: bool) -> str:
    cleaned = [token.strip() for token in tokens if token and token.strip()]
    if not cleaned:
        return ""
    if cjk:
        return "".join(cleaned)
    pieces: list[str] = []
    for token in cleaned:
        if pieces and (token[0] in _STICK_BEFORE or pieces[-1][-1] in _STICK_AFTER):
            pieces[-1] += token
        else:
            pieces.append(token)
    return " ".join(pieces)


def _ends_sentence(token: str) -> bool:
    return token.strip().endswith(_SENTENCE_END)


def _is_only_punct(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    for char in stripped:
        code = ord(char)
        if char.isalnum() or 0x3040 <= code <= 0x30FF or 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
            return False
    return True


def _hiragana_token(text: str) -> bool:
    if not text:
        return False
    saw = False
    for char in text:
        if char in "ー〜～":
            continue
        code = ord(char)
        if 0x3040 <= code <= 0x309F:
            saw = True
            continue
        return False
    return saw


def _katakana_char(char: str) -> bool:
    code = ord(char)
    return 0x30A0 <= code <= 0x30FF or char == "ー"


def _cjk_ideograph(char: str) -> bool:
    code = ord(char)
    return 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF


def _token_continues(previous: str, nxt: str) -> bool:
    """下一個詞還黏在上一個詞上。字數滿了也不要從這裡切開。"""
    prev = previous.strip()
    cur = nxt.strip()
    if not prev or not cur or _is_only_punct(prev) or _is_only_punct(cur):
        return False
    if cur[0] in _SMALL_KANA:
        return True
    if _katakana_char(prev[-1]) and _katakana_char(cur[0]) and len(cur) <= _CUE_CHAR_OVERFLOW:
        return True
    last = prev[-1]
    last_code = ord(last)
    if _hiragana_token(cur) and len(cur) <= 8 and (
        _cjk_ideograph(last) or _katakana_char(last) or 0x3040 <= last_code <= 0x309F
    ):
        return True
    return False


def _ends_clause(token: str) -> bool:
    text = token.strip()
    if not text or _is_only_punct(text):
        return False
    if text[-1] in _SENTENCE_END or text.endswith(("、", "，", ",")):
        return True
    if text.endswith(("ってる", "てる", "てた", "ていた", "でいる", "でいた")):
        return False
    if text.endswith(_CLAUSE_SUFFIXES):
        return True
    return text.endswith("て") or text.endswith("で")


def _is_backchannel(text: str) -> bool:
    cleaned = text.strip().strip("。！？!?…、，. ")
    if cleaned in _BACKCHANNELS or cleaned.lower() in _BACKCHANNELS:
        return True
    core = cleaned.replace("ー", "").replace("〜", "").replace("～", "")
    return bool(core) and len(core) <= 6 and set(core) <= set("あいうえおんっ")


def _clause_split(tokens: list[tuple[str, float | None, float | None]], max_chars: int, cjk: bool) -> int | None:
    """往回找最後一個語氣斷點。回傳要先送出的詞數。"""
    best: int | None = None
    for index in range(1, len(tokens)):
        if not _ends_clause(tokens[index - 1][0]):
            continue
        left = _join_tokens([item[0] for item in tokens[:index]], cjk)
        if _CUE_MIN_CLAUSE <= len(left) <= max_chars:
            best = index
    return best


def _peel_continuation(tokens: list[tuple[str, float | None, float | None]], nxt: str) -> int:
    """還黏在下一個詞上的部分留到下一句。0 代表整段都分不開。"""
    index = len(tokens)
    current = nxt
    while index > 0 and _token_continues(tokens[index - 1][0], current):
        current = tokens[index - 1][0]
        index -= 1
    return index


def _dangling_kana(token: str, nxt: str) -> bool:
    text = token.strip()
    cur = nxt.strip()
    if len(text) != 1 or not cur or _is_backchannel(text):
        return False
    kana = _katakana_char(text) or 0x3040 <= ord(text) <= 0x309F
    nxt_kana = _katakana_char(cur[0]) or 0x3040 <= ord(cur[0]) <= 0x309F or cur[0] in _SMALL_KANA
    return kana and nxt_kana


def _split_overflow(
    tokens: list[tuple[str, float | None, float | None]],
    nxt: str,
    max_chars: int,
    cjk: bool,
    force: bool,
) -> int:
    clause = _clause_split(tokens, max_chars, cjk)
    if clause:
        return clause
    peel = _peel_continuation(tokens, nxt)
    if 0 < peel < len(tokens):
        return peel
    if peel == 0 and not force:
        return 0
    if len(tokens) >= 2 and _dangling_kana(tokens[-1][0], nxt):
        return len(tokens) - 1
    return len(tokens)


def _ordered_words(result: dict) -> list[dict]:
    chunks = [item for item in (result.get("chunks") or []) if isinstance(item, dict)]
    extras = [item for item in (result.get("unaligned_words") or []) if isinstance(item, dict)]
    if not extras:
        return chunks
    total = len(chunks) + len(extras)
    slots: list[dict | None] = [None] * total
    for item in extras:
        try:
            index = int(item.get("index"))
        except (TypeError, ValueError):
            index = -1
        if index < 0 or index >= total or slots[index] is not None:
            continue
        slots[index] = {"text": item.get("text") or "", "timestamp": None}
    pending = iter(chunks)
    ordered: list[dict] = []
    for slot in slots:
        if slot is None:
            slot = next(pending, None)
        if slot is not None:
            ordered.append(slot)
    ordered.extend(pending)
    return ordered


def _cues_from_words(words: list[dict], offset: float, language: str | None) -> list[Cue]:
    sample = "".join(str(word.get("text") or "") for word in words)
    cjk = _use_cjk_join(language, sample)
    max_chars = _CUE_MAX_CHARS_CJK if cjk else _CUE_MAX_CHARS_LATIN
    cues: list[Cue] = []
    buf: list[tuple[str, float | None, float | None]] = []

    def flush(count: int | None = None) -> None:
        nonlocal buf
        if count is None:
            count = len(buf)
        chunk = buf[:count]
        buf = buf[count:]
        if not chunk:
            return
        text = _join_tokens([item[0] for item in chunk], cjk)
        start = next((item[1] for item in chunk if item[1] is not None), None)
        end = next((item[2] for item in reversed(chunk) if item[2] is not None), None)
        if not text:
            return
        if start is None:
            start = 0.0
        if end is None or end <= start:
            end = start + 0.2
        if _is_only_punct(text):
            if cues:
                cues[-1].text += text
                cues[-1].end = max(cues[-1].end, offset + end)
            return
        cues.append(Cue(offset + start, offset + end, text))

    for word in words:
        text = str(word.get("text") or "").strip()
        if not text:
            continue
        stamp = word.get("timestamp")
        span: tuple[float, float] | None = None
        if stamp and len(stamp) >= 2:
            try:
                start = float(stamp[0])
                end = float(stamp[1])
            except (TypeError, ValueError):
                start = end = 0.0
            else:
                if end < start:
                    end = start
                span = (start, end)
        if buf:
            buf_end = next((item[2] for item in reversed(buf) if item[2] is not None), None)
            buf_start = next((item[1] for item in buf if item[1] is not None), None)
            gap = span[0] - buf_end if span and buf_end is not None else 0.0
            duration = span[1] - buf_start if span and buf_start is not None else 0.0
            pieces = [item[0] for item in buf]
            prospective = _join_tokens(pieces + [text], cjk)
            hard = False
            if span and buf_end is not None and gap >= 0.8:
                hard = True
            if _ends_sentence(buf[-1][0]) and not _is_only_punct(_join_tokens(pieces, cjk)):
                hard = True
            over_time = duration >= 7.0
            over_chars = len(prospective) > max_chars
            if (
                over_chars
                and cjk
                and _token_continues(buf[-1][0], text)
                and len(prospective) <= max_chars + _CUE_CHAR_OVERFLOW
                and not hard
                and not over_time
            ):
                over_chars = False
            if hard:
                flush()
            elif over_chars or over_time:
                split = _split_overflow(buf, text, max_chars, cjk, force=over_time)
                if split <= 0:
                    pass
                elif split >= len(buf):
                    flush()
                else:
                    flush(split)
        start_t = span[0] if span else None
        end_t = span[1] if span else None
        buf.append((text, start_t, end_t))
    flush()
    return cues


def _slice_end(pos: float, duration: float, quiet_at) -> float:
    remaining = duration - pos
    if remaining <= _SLICE_ONE_SHOT:
        return duration
    region_end = min(duration, pos + _SLICE_MAX)
    region_start = min(pos + 22.0, region_end)
    try:
        cut = float(quiet_at(region_start, region_end))
    except (TypeError, ValueError):
        cut = region_end
    if cut <= pos + 8.0 or cut > pos + _SLICE_MAX + 0.05:
        cut = min(duration, pos + _SLICE_MAX)
    if cut <= pos:
        cut = min(duration, pos + _SLICE_MAX)
    return min(duration, cut)


def _as_text_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(item) for item in value]


def _as_dicts(value) -> list[dict]:
    if isinstance(value, dict):
        return [value]
    if value is None:
        return []
    return [item for item in value if isinstance(item, dict)]


def _batch_get(batch, key: str):
    try:
        return batch[key]
    except Exception:
        return getattr(batch, key, None)


def _cohere_language(language: str, on_progress) -> str | None:
    code = (language or "").strip().lower().replace("_", "-")
    if code.startswith("zh"):
        return "zh"
    if code in _TRANSCRIBE_LANGS:
        return code
    if code and code not in {"auto", "none"}:
        _emit(on_progress, f"Transcribe 2 沒有「{code}」，改為自動判斷語言。")
    return None


def _transcribe_label(repo: str) -> str:
    leaf = repo.replace("\\", "/").split("/")[-1].lower()
    if leaf == "cohere-transcribe-2.0":
        return "Transcribe 2"
    if leaf == "cohere-transcribe-2.0-nano":
        return "Transcribe 2 Nano"
    return leaf


def _is_oom(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "out of memory" in text or ("cuda" in text and "memory" in text)


def _release_cohere() -> None:
    model = _cohere_loaded.pop("model", None)
    _cohere_loaded.pop("processor", None)
    _cohere_loaded.pop("key", None)
    if model is not None:
        del model
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _cuda_dtype(torch_mod):
    try:
        if torch_mod.cuda.is_bf16_supported():
            return torch_mod.bfloat16
    except Exception:
        pass
    return torch_mod.float16


def _load_pretrained(factory, repo: str, dtype):
    try:
        return factory.from_pretrained(repo, dtype=dtype, low_cpu_mem_usage=True)
    except TypeError:
        return factory.from_pretrained(repo, torch_dtype=dtype, low_cpu_mem_usage=True)


def _load_cohere(repo: str, on_progress, *, prefer_cuda: bool = True):
    _enable_torch_dlls()
    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

    attempts: list[tuple[str, object]] = []
    if prefer_cuda and torch.cuda.is_available():
        attempts.append(("cuda", _cuda_dtype(torch)))
    attempts.append(("cpu", torch.float32))
    label = _transcribe_label(repo)
    last_error: Exception | None = None
    with _cohere_lock:
        for device, dtype in attempts:
            key = (repo, device, str(dtype))
            if _cohere_loaded.get("key") == key:
                _emit(on_progress, f"使用已載入的 {label}（{device}）。")
                return _cohere_loaded["model"], _cohere_loaded["processor"], device
            _emit(on_progress, f"載入 {label}（{device}）。第一次使用會下載模型，請稍候...")
            try:
                _release_cohere()
                processor = AutoProcessor.from_pretrained(repo)
                model = _load_pretrained(AutoModelForSpeechSeq2Seq, repo, dtype)
                model = model.to(device)
                model.eval()
                model.requires_grad_(False)
                _cohere_loaded["key"] = key
                _cohere_loaded["model"] = model
                _cohere_loaded["processor"] = processor
                return model, processor, device
            except Exception as exc:
                last_error = exc
                _release_cohere()
                if device == "cuda":
                    _emit(on_progress, f"顯示卡載入失敗，改用 CPU（{exc}）")
                    continue
                break
    raise RuntimeError(f"無法載入 Transcribe 2：{last_error}")


def _fallback_cue(texts: list[str], start: float, end: float, language: str | None) -> list[Cue]:
    sample = "".join(texts)
    text = _join_tokens([part.strip() for part in texts if part and part.strip()], _use_cjk_join(language, sample))
    if not text or _is_only_punct(text):
        return []
    if end <= start:
        end = start + 0.2
    return [Cue(start, end, text)]


def _generate_cohere(model, inputs):
    import torch

    moved = inputs.to(model.device, dtype=model.dtype)
    try:
        with torch.inference_mode():
            outputs = model.generate(**moved, return_alignment_logits=True)
    except TypeError as exc:
        if "audio_chunk_index" not in str(exc):
            raise
        payload = {key: moved[key] for key in moved.keys() if key != "audio_chunk_index"}
        with torch.inference_mode():
            outputs = model.generate(**payload, return_alignment_logits=True)
    return outputs, moved


def _words_as_cues(words: list[dict], offset: float) -> list[Cue]:
    """模型給出的每個詞和它自己的時間，不再斷句、也不補前後空白。"""
    cues: list[Cue] = []
    for word in words:
        text = str(word.get("text") or "").strip()
        if not text:
            continue
        stamp = word.get("timestamp")
        if not stamp or len(stamp) < 2:
            if cues:
                cues[-1].text = _append_joined_text(cues[-1].text, text) if not _is_only_punct(text) else cues[-1].text + text
            continue
        try:
            start = float(stamp[0])
            end = float(stamp[1])
        except (TypeError, ValueError):
            continue
        if end < start:
            end = start
        if end <= start:
            end = start + 0.02
        cues.append(Cue(offset + start, offset + end, text))
    return cues


def _cues_for_slice(
    processor, outputs, moved, language: str | None, start: float, end: float,
) -> tuple[list[Cue], list[Cue]]:
    sequences = outputs.sequences if hasattr(outputs, "sequences") else outputs
    texts = _as_text_list(processor.decode(sequences, skip_special_tokens=True))
    alignment = getattr(outputs, "alignment_logits", None)
    if alignment is None:
        return _fallback_cue(texts, start, end, language), []
    try:
        timestamps = processor.align_word_timestamps(
            texts,
            alignment,
            _batch_get(moved, "attention_mask"),
            language=language,
            audio_chunk_index=_batch_get(moved, "audio_chunk_index"),
        )
    except Exception:
        return _fallback_cue(texts, start, end, language), []
    results = _as_dicts(timestamps)
    if len(results) != 1:
        return _fallback_cue(texts, start, end, language), []
    words = _ordered_words(results[0])
    raw = _words_as_cues(words, start) if words else []
    cues = _cues_from_words(words, start, language) if words else []
    if cues:
        return cues, raw
    transcript = str(results[0].get("text") or "").strip()
    return _fallback_cue([transcript] if transcript else texts, start, end, language), raw


def _pad_transcribe_cues(cues: list[Cue], duration: float) -> list[Cue]:
    """只給 Transcribe 系列。Whisper 的段落時間本來就偏長，不要套用。"""
    if not cues:
        return []
    lead_max = _TRANSCRIBE_LEAD
    tail_max = _TRANSCRIBE_TAIL
    share = lead_max + tail_max
    raw = [(max(0.0, cue.start), max(cue.start, cue.end)) for cue in cues]
    padded: list[Cue] = []
    last = len(cues) - 1
    for index, cue in enumerate(cues):
        start, end = raw[index]
        if index == 0:
            lead = min(lead_max, start)
        else:
            gap = start - raw[index - 1][1]
            if gap >= share:
                lead = lead_max
            elif gap <= 0:
                lead = 0.0
            else:
                lead = gap * lead_max / share
        if index == last:
            room = max(0.0, duration - end) if duration > 0 else tail_max
            tail = min(tail_max, room)
        else:
            gap = raw[index + 1][0] - end
            if gap >= share:
                tail = tail_max
            elif gap <= 0:
                tail = 0.0
            else:
                tail = gap * tail_max / share
        new_start = max(0.0, start - lead)
        if padded and new_start < padded[-1].end:
            new_start = padded[-1].end
        new_end = end + tail
        if duration > 0:
            new_end = min(new_end, duration)
        if new_end <= new_start:
            new_end = new_start + 0.2
            if duration > new_start:
                new_end = min(new_end, duration)
        padded.append(Cue(new_start, new_end, cue.text, cue.translated))
    return padded


def _append_joined_text(base: str, extra: str) -> str:
    if _use_cjk_join(None, base + extra):
        return base + extra
    if base[-1:] in _STICK_AFTER or extra[:1] in _STICK_BEFORE:
        return base + extra
    return f"{base} {extra}"


def _is_fragment_tail(previous: str, nxt: str) -> bool:
    """被字數切開的詞尾。應聲和獨立短句不要併。"""
    cur = nxt.strip()
    if not cur or _is_backchannel(cur) or _is_backchannel(previous):
        return False
    # 下一段重聽時，新句子會連同上一個字一起出現，不要再黏一次。
    if cur[0] not in _SMALL_KANA and previous.endswith(cur[0]):
        return False
    if _is_only_punct(cur):
        return True
    if not _token_continues(previous, cur):
        return False
    if cur[0] in _SMALL_KANA:
        return True
    return len(cur) <= 4


def _merge_fragment_tails(cues: list[Cue]) -> None:
    if len(cues) < 2:
        return
    merged: list[Cue] = [cues[0]]
    for cue in cues[1:]:
        prev = merged[-1]
        gap = cue.start - prev.end
        if gap <= _FRAGMENT_GAP and _is_fragment_tail(prev.text, cue.text):
            prev.text = _append_joined_text(prev.text, cue.text.strip())
            prev.end = max(prev.end, cue.end)
            continue
        merged.append(cue)
    cues[:] = merged


def _separate_cues(cues: list[Cue]) -> None:
    for index, cue in enumerate(cues):
        if index and cue.start < cues[index - 1].end:
            cue.start = cues[index - 1].end
        if cue.end <= cue.start:
            cue.end = cue.start + 0.2


def _absorb_slice(
    cues: list[Cue],
    hold: list[Cue],
    new_cues: list[Cue],
    overlap_start: float,
    slice_end: float,
    is_last: bool,
) -> None:
    """用下一段重聽的結果換掉上一段最後 1 秒裡還沒定案的句子。"""
    incoming: list[Cue] = []
    for cue in new_cues:
        text = cue.text.strip()
        if not text or cue.end <= overlap_start + 0.05:
            continue
        cue.text = text
        if slice_end > 0 and cue.end > slice_end:
            cue.end = slice_end
        incoming.append(cue)
    if hold:
        first = incoming[0].start if incoming else slice_end
        kept: list[Cue] = []
        for cue in hold:
            # 這句在重聽區間之前就開始，新的一段不會再聽到它的開頭。
            if cue.start < overlap_start - 0.05 and cue.start < first:
                if cue.end > first:
                    cue.end = first
                if cue.end > cue.start:
                    kept.append(cue)
                continue
            if cue.end <= first + 0.05:
                kept.append(cue)
        cues.extend(kept)
        hold.clear()
    if is_last:
        cues.extend(incoming)
        return
    cutoff = max(overlap_start, slice_end - _SLICE_OVERLAP)
    for cue in incoming:
        if cue.end <= cutoff + 0.05:
            cues.append(cue)
        else:
            hold.append(cue)


def _prepare_transcribe_cues(cues: list[Cue], hold: list[Cue], duration: float) -> list[Cue]:
    combined = [Cue(cue.start, cue.end, cue.text, cue.translated) for cue in [*cues, *hold]]
    _separate_cues(combined)
    _merge_fragment_tails(combined)
    _separate_cues(combined)
    return _pad_transcribe_cues(combined, duration)


def _append_cues(cues: list[Cue], new_cues: list[Cue], limit: float) -> None:
    for cue in new_cues:
        text = cue.text.strip()
        if not text:
            continue
        cue.text = text
        if cues and cue.start < cues[-1].end:
            cue.start = cues[-1].end
        if cue.start < 0:
            cue.start = 0.0
        if limit > 0 and cue.end > limit:
            cue.end = limit
        if cue.end <= cue.start:
            cue.end = cue.start + 0.2
        cues.append(cue)


def transcribe_cohere_file(
    audio_path: Path,
    srt_path: Path,
    language: str,
    model_size: str,
    transcript_mode: str,
    on_progress,
    stop_event: threading.Event | None = None,
    *,
    word_srt_path: Path | None = None,
) -> Path:
    import numpy as np

    audio_path = Path(audio_path)
    srt_path = Path(srt_path)
    if not audio_path.exists():
        raise RuntimeError(f"找不到聲音檔：{audio_path}")
    repo = transcribe_repo(model_size)
    if repo is None:
        raise RuntimeError(f"無法辨識這個 Transcribe 模型：{model_size}")
    mode = "clean" if transcript_mode == "clean" else "verbatim"
    spoken = _cohere_language(language, on_progress)
    if mode == "clean":
        _emit(on_progress, "逐字稿會去掉口語贅詞。")
    else:
        _emit(on_progress, "逐字稿會保留口語，包含贅詞。")

    wav_path = srt_path.with_name(srt_path.stem + ".16k.tmp.wav")
    cues: list[Cue] = []
    hold: list[Cue] = []
    word_cues: list[Cue] = []
    duration = 0.0
    try:
        _render_transcribe_wav(audio_path, wav_path, on_progress, stop_event)
        duration = _wav_duration(wav_path)
        _emit(on_progress, f"聲音長度約 {duration / 60:.1f} 分鐘。長影片會分段辨識。")
        model, processor, device = _load_cohere(repo, on_progress)
        _check_stop(stop_event)
        _emit(on_progress, "開始辨識。長影片會很久，畫面會跟著目前時間更新。")
        pos = 0.0
        steps = 0
        while duration - pos > 0.05:
            _check_stop(stop_event)
            end = _slice_end(pos, duration, lambda start, stop: _quietest_time(wav_path, start, stop))
            if end <= pos + 0.05:
                break
            steps += 1
            if steps > 100000:
                raise RuntimeError("聲音切片沒有前進。")
            _emit(
                on_progress,
                f"辨識 {format_ts(pos)[:8]} / {format_ts(duration)[:8]}",
                False,
            )
            samples = _read_wav_slice(wav_path, pos, end)
            is_last = end >= duration - 0.05
            if samples.size == 0 or float(np.max(np.abs(samples))) < 0.01:
                cues.extend(hold)
                hold.clear()
                pos = end
                continue
            retried = False
            while True:
                _check_stop(stop_event)
                try:
                    inputs = processor.apply_transcription_request(
                        samples,
                        language=spoken,
                        transcript_mode=mode,
                    )
                    outputs, moved = _generate_cohere(model, inputs)
                    new_cues, new_words = _cues_for_slice(processor, outputs, moved, spoken, pos, end)
                    del inputs, outputs, moved
                    break
                except RuntimeError as exc:
                    if retried or device != "cuda" or not _is_oom(exc):
                        if _is_oom(exc):
                            raise RuntimeError(
                                "記憶體不足。可改選 Transcribe 2 Nano，或關閉其他占用記憶體的程式。"
                            ) from exc
                        raise
                    retried = True
                    _emit(on_progress, "顯示卡記憶體不足，這段改用 CPU 繼續。")
                    inputs = outputs = moved = model = processor = None
                    model, processor, device = _load_cohere(repo, on_progress, prefer_cuda=False)
            _absorb_slice(cues, hold, new_cues, pos, end, is_last)
            _separate_cues(cues)
            if pos > 0.05:
                word_cues = [word for word in word_cues if word.start < pos - 0.02]
            word_cues.extend(new_words)
            shown = [*cues, *hold]
            for cue in new_cues:
                _emit(on_progress, f"{format_ts(cue.end)}  {cue.text}", False)
            if shown and (len(shown) == 1 or len(shown) % 20 == 0):
                write_srt(srt_path, _prepare_transcribe_cues(cues, hold, duration))
                if word_srt_path is not None and word_cues:
                    write_srt(word_srt_path, sorted(word_cues, key=lambda cue: (cue.start, cue.end)))
                _emit(on_progress, f"已寫入 {len(shown)} 句到 {srt_path.name}")
            if is_last:
                break
            nxt = end - _SLICE_OVERLAP
            if nxt < pos + 1.0:
                nxt = min(duration, pos + 1.0)
            pos = nxt
        if hold:
            cues.extend(hold)
            hold.clear()
            _separate_cues(cues)
    except JobStopped:
        raise JobStopped("已停止", srt_path if cues or hold else None) from None
    finally:
        wav_path.unlink(missing_ok=True)
        if cues or hold:
            write_srt(srt_path, _prepare_transcribe_cues(cues, hold, duration))
        if word_srt_path is not None and word_cues:
            write_srt(word_srt_path, sorted(word_cues, key=lambda cue: (cue.start, cue.end)))
    if not cues:
        raise RuntimeError("沒有辨識到任何文字。")
    _emit(on_progress, f"字幕完成：{srt_path}")
    if word_srt_path is not None and word_cues:
        _emit(on_progress, f"逐詞時間軸完成：{word_srt_path}")
    return srt_path
