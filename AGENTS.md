# 接手說明

這是 Windows 桌面程式「影片工作台」。流程是下載或錄直播、轉字幕、翻譯，以及把字幕燒進全片；需要時再開剪輯視窗剪片段。

改完原始碼後，要關掉程式再重新打開，執行中的視窗不會載入新程式。

## 先看哪裡

| 要改的事 | 檔案 |
| --- | --- |
| 視窗、四個步驟、按鈕何時出現 | `yt_downloader.py` |
| 剪輯視窗 | `edit_ui.py` |
| 剪輯視窗右側的字幕設定 | `subtitle_style_ui.py` |
| 按鈕、勾選框、輸入框、配色 | `ui_widgets.py` |
| 交給其他 AI 的翻譯提示 | `ai_prompts.py` |
| 版本號、語言、模型、Transcribe 切字幕常數 | `workbench/config.py` |
| 停止、進度文字、SRT 讀寫 | `workbench/common.py` |
| 字幕輸出檔名 | `workbench/names.py` |
| 網址屬於哪個網站、登入與 Cookie | `workbench/login.py`、`auth_sync.py` |
| 下載影片和聲音 | `workbench/download.py` |
| 直播錄製、暫停、停止、組成 MP4 | `workbench/live_record.py`、`workbench/record_support.py` |
| 呼叫 ffmpeg | `workbench/ffmpeg_run.py` |
| 安裝套件、CUDA、環境檢查 | `workbench/runtime.py` |
| Whisper 辨識 | `workbench/whisper.py` |
| Transcribe 2 分段、補時、逐詞字幕 | `workbench/transcribe.py` |
| 轉字幕入口 | `workbench/pipeline.py` |
| Google 翻譯、合併多個字幕檔 | `workbench/translate.py` |
| 字幕語言與燒錄 | `workbench/mux.py` |
| 剪輯影片、依剪輯重算字幕時間 | `workbench/edit.py` |
| 自動更新 | `updater.py` |
| 打包 | `build_release.py` |

`media_tools.py` 只負責把上面的名字轉出去。啟動器、打包和版本檢查都從這裡讀 `APP_VERSION`。新功能寫進對應的 `workbench` 模組，不要再把邏輯堆回 `media_tools.py`。

`APP_DIR`、`runtime_dir()`、`resource_path()` 必須指向專案根目錄，不是 `workbench/` 資料夾。

## 不要改掉的行為

- Whisper 的字幕時間用模型自己的結果。不要套用 Transcribe 的補時或 36 字重切。
- Transcribe 2 / Transcribe 2 Nano 才做這些後處理：開始提前 0.25 秒、結束延後 1 秒；下一句緊接時只分配剩下的空隙，字幕相接但不重疊。36 字是上限，不是目標。
- Transcribe 一次辨識寫出兩份字幕：程式分段的 `【Transcribe 2】標題.srt`，以及模型逐詞時間的 `【Transcribe 2-逐詞】標題.srt`。Nano 同理。逐詞檔不補時、不按 36 字重切。
- 轉字幕結束後，翻譯步驟預設帶入非逐詞的那一份。翻譯方式只有「交給其他 AI」和「Google 翻譯」。
- 「複製給 AI 的提示」要求時間軸原樣保留、不要合併或拆句。「複製逐詞版本提示」只在來源檔名含有 Transcribe 時出現。逐詞提示可以要求 AI 自己斷句，但不要寫進 36 字、0.25 秒、1 秒，或「不可合併」。
- 「覆蓋產出字幕」沒勾時，同名檔改存成 `檔名(1).srt`。不要因為已有字幕就跳過辨識。
- 「從按下開始錄」只在錄製模式且網址是 YouTube 時出現。其他網站只能從現在錄到結束。不是從直播開頭錄到的檔案，檔名前面加上 `HH-MM-SS_HH-MM-SS_`。
- 內附的 ffmpeg 檔名是 `ffmpeg-win-x86_64-v9.0.2.exe`，不是 `ffmpeg.exe`。停止和暫停要認得這個名字。
- 已經產出的字幕不要自動重寫，除非使用者明確要求改那一份。

## 執行

```bat
python yt_downloader.py
```

PowerShell 裡多個指令用 `;` 連接。

版本號在 `workbench/config.py` 的 `APP_VERSION`，並與 `CHANGELOG.md` 一致。沒有被要求時不要改 CHANGELOG，也不要建立 commit。
