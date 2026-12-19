"""交給其他 AI 的字幕翻譯提示。"""

from __future__ import annotations

import re
from pathlib import Path

from media_tools import TARGET_LANGS, TRANSLATE_LANGS, match_code

_SOURCE_PROMPT_PROFILES = {
    "ja": {
        "name": "日文",
        "srt_desc": "純日文 SRT 字幕",
        "expertise": "精通日語網路文化、次文化、遊戲與音樂領域",
        "asr_issue": (
            "語音辨識極易將專有名詞、人名、歌曲名、圈內術語轉成「同音異字」或「怪異片假名」"
            "（例如：將活動「公演」誤聽為「公園」、將人名或歌名拆成不合邏輯的漢字）。"
        ),
        "asr_fix": "回溯修正日文原文中的同音誤字、錯誤漢字拼寫與不自然斷詞，還原說話者真正想表達的日文詞彙",
        "work_orig": "先確認其正確日文原名並修正日文行",
        "honorific_zh": (
            "修正同音誤判的人名或團體名；中文譯文中的日文敬稱可依語境自然處理"
            "（例如「〜さん」譯為「桑」或「先生/小姐」，「〜ちゃん」保留「醬」或原名）。"
        ),
        "honorific_other": "修正同音誤判的人名或團體名；譯文中的日文敬稱（如「〜さん」「〜ちゃん」）依語境自然處理。",
        "filler": "「あの」「えっと」「なんか」等口頭禪與拉長音，依語氣自然融入譯文，不必每一個都硬翻成無意義的贅字。",
    },
    "en": {
        "name": "英文",
        "srt_desc": "純英文 SRT 字幕",
        "expertise": "精通英語網路文化、次文化、遊戲與音樂領域",
        "asr_issue": (
            "語音辨識極易將專有名詞、人名、歌曲名、縮寫與連音轉成「同音誤字」或「拼寫錯誤」"
            "（例如：將專有名詞或圈內術語誤聽為常見單字、大小寫與斷句錯位）。"
        ),
        "asr_fix": "回溯修正英文原文中的同音誤字、拼寫錯誤、大小寫與不自然斷詞，還原說話者真正想表達的英文詞彙",
        "work_orig": "先確認其正確英文原名並修正英文行",
        "honorific_zh": "修正同音誤判的人名、頻道名、團體名或外號；中文譯文中的稱呼依語境自然處理。",
        "honorific_other": "修正同音誤判的人名、頻道名、團體名或外號；譯文中的稱呼依語境自然處理。",
        "filler": "「uh」「um」「like」「you know」等口頭禪與語氣詞，依語氣自然融入譯文，不必每一個都硬翻成無意義的贅字。",
    },
    "ko": {
        "name": "韓文",
        "srt_desc": "純韓文 SRT 字幕",
        "expertise": "精通韓語網路文化、次文化、流行音樂與遊戲領域",
        "asr_issue": (
            "語音辨識極易將專有名詞、人名、歌曲名、外來語與連音轉成「同音異字」或「錯誤分詞」"
            "（例如：將人名、團體名或圈內縮略語拆成不合邏輯的韓文字）。"
        ),
        "asr_fix": "回溯修正韓文原文中的同音誤字、拼寫錯誤與不自然分詞，還原說話者真正想表達的韓文詞彙",
        "work_orig": "先確認其正確韓文原名並修正韓文行",
        "honorific_zh": (
            "修正同音誤判的人名或團體名；中文譯文中的韓文稱謂（如「오빠」「언니」「형」「누나」「〜님」「〜씨」）依語境自然處理。"
        ),
        "honorific_other": "修正同音誤判的人名或團體名；譯文中的韓文稱謂與敬稱依語境自然處理。",
        "filler": "「어」「음」「그냥」「막」等口頭禪與語氣詞，依語氣自然融入譯文，不必每一個都硬翻成無意義的贅字。",
    },
    "zh-CN": {
        "name": "簡體中文",
        "srt_desc": "純簡體中文 SRT 字幕",
        "expertise": "精通華語網路文化、次文化、遊戲與音樂領域",
        "asr_issue": "語音辨識極易將專有名詞、人名、歌曲名、網路梗與圈內術語轉成「同音錯別字」或「怪異斷詞」。",
        "asr_fix": "回溯修正簡體中文原文中的同音錯別字、專有名詞拼寫與不自然斷詞，還原說話者真正想表達的詞彙",
        "work_orig": "先確認其正確作品名稱並修正原文行",
        "honorific_zh": "修正同音誤判的人名、團體名與稱呼，並依目標語境自然調整用語。",
        "honorific_other": "修正同音誤判的人名、團體名與稱呼，並依語境自然翻成目標語言習慣的說法。",
        "filler": "「那個」「就是」「然後」「嗯」等口頭禪與拉長音，依語氣自然融入譯文，不必每一個都硬翻成無意義的贅字。",
    },
    "auto": {
        "name": "原文",
        "srt_desc": "純原文 SRT 字幕（請先自動判斷主要語言）",
        "expertise": "精通多國語言網路文化、次文化、遊戲與音樂領域",
        "asr_issue": "語音辨識極易將專有名詞、人名、歌曲名與圈內術語轉成「同音誤字」、「怪異音譯」或「拼寫錯誤」。",
        "asr_fix": "回溯修正原文中的同音誤字、錯誤拼寫與不自然斷詞，還原說話者真正想表達的詞彙",
        "work_orig": "先確認其正確原名並修正原文行",
        "honorific_zh": "修正同音誤判的人名、團體名與敬稱；中文譯文中的稱呼依語境自然處理。",
        "honorific_other": "修正同音誤判的人名、團體名與稱呼，並依語境自然處理。",
        "filler": "原文中的口頭禪、停頓詞與拉長音，依語氣自然融入譯文，不必每一個都硬翻成無意義的贅字。",
    },
}


def _resolve_target_prompt(target_label: str) -> dict[str, str]:
    raw = (target_label or "").strip()
    code = match_code(raw, TARGET_LANGS, allow_custom=True) or "zh-TW"
    if code == "zh-TW":
        return {
            "code": code,
            "display": "臺灣繁體中文",
            "audience": "臺灣觀眾",
            "line_name": "中文行",
            "is_zh": "1",
            "work_rule": (
                "中文行請加上《書名號》，並優先採用**華語圈最通用的正式譯名**"
                "（若該作品在華語圈普遍直接保留英文或原名，則保留通用寫法）。"
            ),
            "script_rule_title": "純繁體中文限制（零容忍）",
            "script_rule_body": (
                "中文行**嚴禁出現任何簡體字**（如「后、里、发、觉、体、转、么、于」等），"
                "且須符合臺灣繁體中文的用字與標點習慣。"
            ),
        }
    if code == "zh-CN":
        return {
            "code": code,
            "display": "簡體中文",
            "audience": "華語觀眾",
            "line_name": "中文行",
            "is_zh": "1",
            "work_rule": (
                "中文行請加上《書名號》，並優先採用**華語圈最通用的正式譯名**"
                "（若該作品在華語圈普遍直接保留英文或原名，則保留通用寫法）。"
            ),
            "script_rule_title": "純簡體中文規範",
            "script_rule_body": "中文行須統一使用規範簡體中文與標點習慣，不可夾雜繁簡混用。",
        }
    display = raw or code
    for pair_code, pair_label in TARGET_LANGS:
        if pair_code == code:
            display = pair_label
            break
    return {
        "code": code,
        "display": display,
        "audience": f"{display}母語觀眾",
        "line_name": f"{display}譯文行",
        "is_zh": "",
        "work_rule": (
            f"{display}譯文行請依該語言習慣標示作品名稱，並優先採用該語區最通用的正式譯名"
            "（若普遍直接保留原名，則保留通用寫法）。"
        ),
        "script_rule_title": f"自然{display}規範",
        "script_rule_body": (
            f"譯文行須完全符合{display}的自然語法、用字與標點習慣，"
            "不可殘留未翻完的原文（專有名詞與習慣保留詞除外）。"
        ),
    }


_PROMPT_LANG_SUFFIX = re.compile(
    r"\.[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?(?:\+[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?)?$"
)
_PROMPT_MODEL_PREFIX = re.compile(r"^【[^】]*】")


def _prompt_video_name(subtitle_path: str | Path | None) -> str:
    raw = str(subtitle_path or "").strip().strip('"')
    if not raw:
        return ""
    stem = Path(raw).stem.strip()
    if not stem:
        return ""
    cleaned = _PROMPT_LANG_SUFFIX.sub("", stem).strip()
    return cleaned or stem


def ai_subtitle_prompt(
    source_label: str,
    target_label: str,
    subtitle_path: str | Path | None = None,
) -> str:
    source_code = match_code(source_label, TRANSLATE_LANGS) or "ja"
    src = _SOURCE_PROMPT_PROFILES.get(source_code, _SOURCE_PROMPT_PROFILES["auto"])
    tgt = _resolve_target_prompt(target_label)

    src_name = src["name"]
    src_original = "原文" if src_name == "原文" else f"{src_name}原文"
    tgt_display = tgt["display"]
    honorific_rule = src["honorific_zh"] if tgt["is_zh"] else src["honorific_other"]
    filler_rule = src["filler"].replace("譯文", "中文") if tgt["is_zh"] else src["filler"]
    video_name = _prompt_video_name(subtitle_path)
    header = f"這是 [ {video_name} ] 的語音辨識原文字幕。\n\n" if video_name else ""

    return (
        f"{header}"
        f"你是一位{src['expertise']}的專業字幕翻譯與校對師。\n"
        f"我會提供一份由語音辨識（ASR）產生的{src['srt_desc']}。請你直接透過三階段推理與校對流程，"
        f"將{src_original}除錯潤字並翻譯成自然道地的「{tgt_display}」，最後輸出標準雙語 `.srt` 檔案。\n"
        "\n"
        "---\n"
        "\n"
        "### 一、 三階段全自動處理邏輯（必須在內部嚴格執行後再輸出）\n"
        "\n"
        "1. **第一階段：全篇通讀與背景自動推理（Global Context Inference）**\n"
        "    - 在動筆翻譯前，請先快速掃描整份 SRT 字幕的頭尾與高頻詞彙，自行建立這份音檔的「背景知識庫」：\n"
        "        - 判斷直播／影片類型（如：個人雜談、雙人連動、遊戲實況、歌回、企劃訪談等）。\n"
        "        - 推斷說話者身分、常見口頭禪、性格與說話節奏（如：自嘲、毒舌、謙虛、嗨咖等）。\n"
        "        - 盤點全篇反覆出現的**人名、團體名、歌曲名、遊戲名稱、活動名稱與圈內術語**。\n"
        f"2. **第二階段：ASR 語音辨識除錯與{src_name}潤字**\n"
        f"    - {src['asr_issue']}\n"
        f"    - 請依據第一階段推斷出的背景知識與領域常識，{src['asr_fix']}，但**不可擅自增減原意或改寫句型**。\n"
        f"3. **第三階段：自然口語化翻譯（{tgt_display}）**\n"
        f"    - 譯文必須像{tgt['audience']}在看直播時聽到的自然口語，貼合第一階段判讀出的說話者語氣與情緒起伏，避免生硬的逐字機翻或書面腔。\n"
        "\n"
        "---\n"
        "\n"
        "### 二、 專有名詞與用字規範\n"
        "\n"
        "1. **歌曲／作品／遊戲名稱處理**：\n"
        f"    - 遇到歌名、動畫、遊戲或企劃名稱時，{src['work_orig']}。\n"
        f"    - {tgt['work_rule']}\n"
        "2. **人名與稱呼**：\n"
        f"    - {honorific_rule}\n"
        f"3. **{tgt['script_rule_title']}**：\n"
        f"    - {tgt['script_rule_body']}\n"
        "4. **語氣詞處理**：\n"
        f"    - {filler_rule}\n"
        "\n"
        "---\n"
        "\n"
        "### 三、 輸出格式嚴格限制\n"
        "\n"
        "1. **檔案交付與防截斷**：\n"
        "    - 直接產出可下載的 `.srt` 檔案（對話回覆中**不要貼出字幕全文**，僅需簡短列出你推斷出的影片背景與修正的重點專有名詞即可；若這個環境不支援提供檔案下載，再把完整 `.srt` 放進程式碼區塊方便一次複製）。\n"
        "    - 若字幕行數過多超過單次輸出上限，請自動拆分成 `Part1`、`Part2` 等多個完整檔案，**絕對不可摘要、省略或中途截斷**。\n"
        "2. **結構鎖死**：\n"
        "    - 序號與時間軸必須 100% 原樣保留，不可合併、刪除或拆開段落（僅修正明顯的跨小時時間軸系統筆誤）。\n"
        "    - 每一段固定為四行結構：\n"
        "        1. 序號\n"
        "        2. 時間軸\n"
        f"        3. 修正後的正確{src_original}\n"
        f"        4. {tgt_display}譯文\n"
        "3. **交出檔案後再確認長度是否完整**：\n"
        "    - 交出 `.srt` 檔案之後，必須再確認一次內容長度是否已完整，不可只交出檔案就結束。\n"
        "    - 請對照來源字幕：總段數、第一段與最後一段的序號和時間軸，都要與來源一致。若拆成多個檔，合起來仍須涵蓋來源從頭到尾的每一段。\n"
        "    - 若發現少段、中途截斷，或最後一段對不上來源結尾，請立刻補齊並重新交出完整檔案。確認無誤後，在回覆中簡短寫出來源總段數、輸出總段數，以及最後一段的序號與時間軸。\n"
    )


def transcribe_word_prompt(
    source_label: str,
    target_label: str,
    subtitle_path: str | Path | None = None,
) -> str:
    """給 Transcribe 逐詞時間軸。背景與用字要求比照通用提示，輸入是尚未分句的詞。"""
    source_code = match_code(source_label, TRANSLATE_LANGS) or "ja"
    src = _SOURCE_PROMPT_PROFILES.get(source_code, _SOURCE_PROMPT_PROFILES["auto"])
    tgt = _resolve_target_prompt(target_label)

    src_name = src["name"]
    src_original = "原文" if src_name == "原文" else f"{src_name}原文"
    tgt_display = tgt["display"]
    honorific_rule = src["honorific_zh"] if tgt["is_zh"] else src["honorific_other"]
    filler_rule = src["filler"].replace("譯文", "中文") if tgt["is_zh"] else src["filler"]
    video_name = _PROMPT_MODEL_PREFIX.sub("", _prompt_video_name(subtitle_path)).strip()
    header = f"這是 [ {video_name} ] 的語音辨識逐詞稿。\n\n" if video_name else ""

    return (
        f"{header}"
        f"你是一位{src['expertise']}的專業字幕翻譯與校對師。\n"
        f"我會提供一份由語音辨識（ASR）產生的逐詞時間軸，而不是已經分好句的字幕。"
        f"每一段只是模型聽出來的一個詞，以及那個詞被說出來的時間。"
        f"請你直接透過三階段推理與校對流程，先把這些零碎的詞重組成分句，"
        f"再將{src_original}除錯潤字並翻譯成自然道地的「{tgt_display}」，最後輸出標準雙語 `.srt` 檔案。\n"
        "\n"
        "---\n"
        "\n"
        "### 一、 三階段全自動處理邏輯（必須在內部嚴格執行後再輸出）\n"
        "\n"
        "1. **第一階段：全篇通讀與背景自動推理（Global Context Inference）**\n"
        "    - 在動筆翻譯前，請先快速掃描整份逐詞稿的頭尾與高頻詞彙，自行建立這份音檔的「背景知識庫」：\n"
        "        - 判斷直播／影片類型（如：個人雜談、雙人連動、遊戲實況、歌回、企劃訪談等）。\n"
        "        - 推斷說話者身分、常見口頭禪、性格與說話節奏（如：自嘲、毒舌、謙虛、嗨咖等）。\n"
        "        - 盤點全篇反覆出現的**人名、團體名、歌曲名、遊戲名稱、活動名稱與圈內術語**。\n"
        f"2. **第二階段：ASR 語音辨識除錯與{src_name}潤字**\n"
        f"    - {src['asr_issue']}\n"
        f"    - 請依據第一階段推斷出的背景知識與領域常識，{src['asr_fix']}，但**不可擅自增減原意或改寫句型**。\n"
        f"3. **第三階段：自然口語化翻譯（{tgt_display}）**\n"
        f"    - 譯文必須像{tgt['audience']}在看直播時聽到的自然口語，貼合第一階段判讀出的說話者語氣與情緒起伏，避免生硬的逐字機翻或書面腔。\n"
        "\n"
        "---\n"
        "\n"
        "### 二、 專有名詞與用字規範\n"
        "\n"
        "1. **歌曲／作品／遊戲名稱處理**：\n"
        f"    - 遇到歌名、動畫、遊戲或企劃名稱時，{src['work_orig']}。\n"
        f"    - {tgt['work_rule']}\n"
        "2. **人名與稱呼**：\n"
        f"    - {honorific_rule}\n"
        f"3. **{tgt['script_rule_title']}**：\n"
        f"    - {tgt['script_rule_body']}\n"
        "4. **語氣詞處理**：\n"
        f"    - {filler_rule}\n"
        "\n"
        "---\n"
        "\n"
        "### 三、 輸出格式\n"
        "\n"
        "1. **檔案交付與防截斷**：\n"
        "    - 直接產出可下載的 `.srt` 檔案（對話回覆中**不要貼出字幕全文**，僅需簡短列出你推斷出的影片背景與修正的重點專有名詞即可；若這個環境不支援提供檔案下載，再把完整 `.srt` 放進程式碼區塊方便一次複製）。\n"
        "    - 若字幕行數過多超過單次輸出上限，請自動拆分成 `Part1`、`Part2` 等多個完整檔案，**絕對不可摘要、省略或中途截斷**。\n"
        "2. **把零碎的詞組成字幕**：\n"
        "    - 輸入還沒有分成句子。請自行重組，讓每一段都是觀眾讀得完、也跟得上說話的一句。\n"
        "    - 斷在哪裡、一段放進哪些詞、時間從哪裡到哪裡，請依語意、停頓和可讀性自己決定。詞上的時間只是這些字大約在什麼時候被說出來的依據。\n"
        "    - 每一段固定為四行結構：\n"
        "        1. 序號\n"
        "        2. 時間軸\n"
        f"        3. 修正後的正確{src_original}\n"
        f"        4. {tgt_display}譯文\n"
        "3. **交出檔案後再確認長度是否完整**：\n"
        "    - 交出 `.srt` 檔案之後，必須再確認一次內容長度是否已完整，不可只交出檔案就結束。\n"
        "    - 請對照來源逐詞稿：輸出必須從第一個詞涵蓋到最後一個詞，最後一段的結束時間要對上來源結尾。若拆成多個檔，合起來仍須從頭到尾完整，中間不可漏掉整段內容。\n"
        "    - 若發現後半被截斷、中間缺漏，或結尾沒有接到來源最後的詞，請立刻補齊並重新交出完整檔案。確認無誤後，在回覆中簡短寫出輸出總段數，以及最後一段的序號與時間軸。\n"
    )
