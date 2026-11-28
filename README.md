# yt_downloader

Windows 桌面程式。下載 YouTube 影片、用 Whisper 做字幕、翻譯成繁體中文，再把字幕燒進影片。

請只下載和處理你有權使用的內容。

## 環境

- Windows
- Python 3.11 或以上（此專案在 Python 3.13 上開發）
- 語音辨識有 NVIDIA 顯示卡會使用 CUDA；沒有則改用 CPU，長影片會慢很多

## 安裝

```bat
pip install -r requirements.txt
```

有 NVIDIA 顯示卡、要在 GPU 上辨識時，改裝：

```bat
pip install -r requirements-gpu.txt
```

## 啟動

雙擊 `啟動器.bat`，或在專案資料夾執行：

```bat
python yt_downloader.py
```

## 分頁

1. **下載影片**：輸入網址，可同時勾選 MP4 和 MP3。檔案放在 `downloads/上傳日期與標題`。
2. **語音轉字幕**：選本機檔案或網址，產生 SRT。
3. **字幕翻譯**：產出純繁體中文字幕，以及原文在上、中文在下的對照字幕。
4. **封入字幕**：把字幕燒進畫面並自動換行，Windows 內建播放器才看得到。這一步會重新編碼。

`downloads/` 是執行後才產生的，不會放進版本庫。
