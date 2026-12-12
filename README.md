# yt_downloader

版本：`v1.0.2`

Windows 桌面程式。下載 YouTube 影片、用 Whisper 做字幕、翻譯字幕，再把字幕燒進影片。

請只下載和處理你有權使用的內容。

## 環境

- Windows
- Python 3.11 或以上（此專案在 Python 3.13 上開發）
- 語音辨識有 NVIDIA 顯示卡會使用 CUDA；沒有則改用 CPU，長影片會慢很多
- Cohere Transcribe 2 另外需要 PyTorch。顯示卡是否可用，看 PyTorch 能不能看到 CUDA

## 安裝

```bat
pip install -r requirements.txt
```

有 NVIDIA 顯示卡、要在 GPU 上用 Whisper 辨識時，改裝：

```bat
pip install -r requirements-gpu.txt
```

要用 Cohere Transcribe 2 或 Nano 時再安裝。有 NVIDIA 顯示卡：

```bat
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
pip install -r requirements-transcribe.txt
```

沒有顯示卡：

```bat
pip install torch torchaudio
pip install -r requirements-transcribe.txt
```

在程式裡選 Transcribe 2 並同意安裝時，有顯示卡會自動安裝顯示卡版 PyTorch。

## 啟動

雙擊 `啟動器.bat` 會先檢查環境。缺少套件，或有 NVIDIA 顯示卡但缺少程式庫時，會先安裝再開啟視窗。也可以直接執行：

```bat
python yt_downloader.py
```

## 分頁

1. **下載影片**：輸入網址，可同時勾選 MP4 和 MP3。MP4 畫質可選最高、1080p、720p 或 480p。會員限定或要登入才看得到的影片，請選 Firefox，程式會直接讀取目前的登入。Chrome 或 Edge 的按鈕只在正在使用的視窗加一個分頁。程式不接收密碼。檔案放在 `downloads/上傳日期與標題`。
2. **語音轉字幕**：選本機檔案或網址，產生 SRT。模型可選 Whisper，或 Cohere Transcribe 2（2B）與 Transcribe 2 Nano（450M）。Transcribe 2 會寫入時間戳，可自動判斷語言，並可勾選去除口語贅詞。按下開始後會先檢查環境；選 Transcribe 2 時若還沒裝 PyTorch，會詢問是否現在安裝。Whisper 也可直接填新的模型名稱。
3. **字幕翻譯**：譯文語言可選常見語言，或自行填語言代碼。會產出純譯文，以及原文在上、譯文在下的對照字幕。若要更好的翻譯，可複製頁面上的提示，把第二步的原文 SRT 附上，貼給 Gemini 或其他 AI。提示會要求對方提供可下載的 SRT。
4. **封入字幕**：把字幕燒進畫面並自動換行，Windows 內建播放器才看得到。這一步會重新編碼。檔案大小可選較小、接近原檔或較清晰；預設接近原檔，位元率會限制在原片附近。

`downloads/` 是執行後才產生的，不會放進版本庫。

## 打包成執行檔

在專案資料夾雙擊 `build_release.bat`，或執行：

```bat
python build_release.py
```

完成後的程式在 `release/yt_downloader/yt_downloader.exe`。顯示卡程式庫不會包進執行檔；若要使用 GPU，開始轉字幕時若缺少程式庫，同意安裝後會放到同資料夾的 `py_packages`。

## 自動打包與發版（CI/CD）

專案已設定 GitHub Actions：

- **CI（`.github/workflows/ci.yml`）**：推送到 `master`、`feature/**`、`release/**` 或建立 Pull Request 時，會自動進行 Python 語法檢查、驗證 `media_tools.APP_VERSION` 與 `CHANGELOG.md` 版本一致，並測試版本資訊檔產生。
- **Release（`.github/workflows/release.yml`）**：推送 `release/v版本號` 分支（例如 `release/v1.0.2`）時，會自動：
  1. 驗證分支版本號與 `media_tools.APP_VERSION`、`CHANGELOG.md` 一致。
  2. 透過 `build_release.py` 打包 Windows 執行檔並壓縮成 `yt_downloader-v版本號.zip`。
  3. 擷取 `CHANGELOG.md` 中對應版本號的更新內容作為說明文，自動建立（或更新）Git tag 與 GitHub Release。

