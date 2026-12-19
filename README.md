# yt_downloader

版本：`v1.0.4`

Windows 桌面工具，整合 **影片與直播存檔下載 → 語音轉字幕 → 字幕翻譯／AI 協作 → 字幕燒錄封入** 四步驟完整工作流，並內建登入憑證同步與應用程式自動更新。

> 請只下載與處理你有權使用的內容。

---

## 主要功能與四步驟流程

程式分為四個分頁，並支援**步驟間自動銜接**：

1. **1. 下載影片**
   - 支援 **YouTube**（一般影片、會員限定／需登入影片）、**TwitCasting** 直播存檔（支援單段與多段錄播自動合併），以及 **X（Twitter）直播與回放**（`https://x.com/i/broadcasts/編號`；進行中的直播會從當下錄到結束，已結束且有回放的會下載完整存檔）。
   - 可切到 **「錄製直播」**。還沒開播會先等待；直播結束會自動停止。可暫停或停止，停止後會把已錄片段合成 MP4。YouTube 預設從直播開頭錄，勾選「從按下開始錄」則只錄按下之後的內容。TwitCasting 與 X 從按下開始錄到結束。
   - 可同時勾選輸出 **MP4** 與 **MP3**；MP4 畫質可選「最高」、「1080p」、「720p」或「480p」（無對應畫質時自動挑選最接近的較低畫質）。
   - 內建 YouTube 強化下載機制：自動偵測本機 JS Runtime（Node.js／Deno／Bun／QuickJS）、遇格式受限時自動切換備用客戶端重試，並於 Cookie 失效或權限不足時提供中文排查指引。
   - 下載完成後會依上傳日期與標題存於 `downloads/` 子資料夾，並自動：
     - 優先將 **MP3**（無 MP3 則用 MP4）帶入第二步「語音轉字幕」。
     - 優先將 **MP4**（無 MP4 則用 MP3）帶入第四步「封入字幕」。

2. **2. 語音轉字幕**
   - 可選本機音訊／影片檔，或直接貼網址自動下載音訊後辨識並產出原文字幕 `.srt`。網址轉字幕時，若輸出資料夾已有同名 MP3，會直接使用這份聲音。
   - 模型從清單選擇。預設為 **large-v3**。
   - 支援兩大語音模型家族：
     - **Whisper**（faster-whisper）：例如 `large-v3`、`turbo`。
     - **Cohere Transcribe 2（2B）** 與 **Transcribe 2 Nano（450M）**：支援時間戳、自動判斷語言，並可勾選「去除口語贅詞」。同一輪會寫出程式斷句的 `【Transcribe 2】標題.srt`，以及模型逐詞時間的 `【Transcribe 2-逐詞】標題.srt`。
   - 「覆蓋產出字幕」預設不勾選。同名字幕已存在時，會另存為 `檔名(1).srt`。
   - 開始前會自動檢查執行環境；若缺少 CUDA 或 PyTorch／transformers 套件，會提示一鍵安裝，若顯示卡程式庫無法載入亦可選擇改用 CPU 繼續執行。
   - 轉譯完成後，會自動將產出的 `.srt` 路徑帶入第三步「字幕翻譯」。Transcribe 會帶入程式斷句的那一份。

3. **3. 字幕翻譯（含 AI 協作工具）**
   - 預設是 **「交給其他 AI」**。這個步驟由你把提示和原文字幕交給其他 AI 完成翻譯：
     1. 確認已選好原文字幕，並選好原文和譯文語言。
     2. 按左下角 **「複製提示給其他 AI」**。打開 Gemini、ChatGPT 或 Claude，貼上提示，並把這份原文字幕一起附上。畫面上的 AI 名稱可直接點開對應網站。
     3. 等 AI 交出雙語字幕後，把檔案存下來。提示詞會要求 AI 交出檔案後，再確認內容長度是否完整。
     4. 若 AI 拆成多個檔，再按「合併多個檔案成 SRT」。存好或合併後的字幕，再到第四步封入影片。
   - 提示詞會依所選「原文語言」與「譯文語言」產生三階段校對與自然口語化翻譯要求（涵蓋背景推理、ASR 除錯潤字、專有名詞與台灣繁體用語規範）。若已選取字幕檔，會在提示詞開頭註明 `這是 [ 影片檔名 ] 的語音辨識原文字幕。`，幫助其他 AI 掌握影片主題與人名。
   - 來源檔名包含 Transcribe 時，可改按 **「複製逐詞版本提示」**，讓其他 AI 依逐詞稿自行斷句並翻成雙語字幕。
   - **Google 翻譯**：透過 Google 翻譯（免金鑰，需網路）產出純譯文檔，以及「原文在上、譯文在下」的雙語對照檔；譯文語言可選常見選項或自訂語言代碼（如 `th`、`vi`、`pt-BR`）。
   - **合併多檔為 SRT**：當 AI 因字數上限拆成多個 `.md`、`.txt` 或 `.srt` 檔輸出時，可一次多選檔案自動合併：
     - 自動抽離 Markdown 程式碼區塊並濾除前後解說文字與分隔線。
     - **直接依據檔案內容的 SRT 時間軸與序號排序**（不依賴檔名命名）並重新從 `1` 連續編號。
     - 產出標準 `.merged.srt` 至來源字幕同一資料夾；若第四步字幕欄為空會自動帶入。

4. **4. 封入字幕**
   - 將字幕硬燒進影片畫面並自動換行（支援 MP4／MKV／WEBM 等影片，亦支援將 MP3 等聲音檔做成黑底 MP4 加上字幕），確保 Windows 內建播放器正常顯示。
   - 檔案大小可選「較小」、「接近原檔（預設）」或「較清晰」，預設會將位元率控制在原片附近避免體積暴增。
   - **字幕樣式預覽與設定**：按「預覽與設定字幕」可另開視窗，一邊看加上字幕的畫面、一邊調整字體、大小、粗斜體、顏色、外框、位置（九宮格對齊與座標偏移）、左右／上下留白與換行寬度。數值可用拉桿或右側輸入框修改；輸入框可用上下鍵增減，按 Enter 或離開輸入框時套用，超出範圍會自動限制。預覽區上方有以句子為單位的時間軸，滑過會顯示該句時間；開啟時會先跳到字數最多的那一句，也可按「最長句」跳回。預覽畫面可用「放大」「縮小」或滑鼠滾輪縮放，放大後可拖曳查看；視窗右上角可最大化。左右留白決定字幕可以出現的範圍，對齊會貼齊這個範圍；勾選「顯示留白範圍」可在預覽畫面上看到這個範圍的遮罩。每行最大寬度用來控制一行長度，安全區放不下時會自動改短。儲存後會寫入本機 `settings.json`，下次開啟仍沿用；也可把常用參數存成命名組合。
   - **字幕語言自動偵測與動態命名**：自動分析字幕檔上行（原文）與下行（譯文）所屬語言，依「**譯文在前、原文在後**」規則動態決定輸出檔名前綴並即時預覽：
     - 雙語範例：日→中為 `【中日字幕】原檔名.mp4`、英→中為 `【中英字幕】原檔名.mp4`、韓→中為 `【中韓字幕】原檔名.mp4`。
     - 單語範例：純中文為 `【中文字幕】原檔名.mp4`、純日文為 `【日文字幕】原檔名.mp4`。

---

## 登入憑證管理（會員限定／需登入影片）

在「1. 下載影片」點擊 **「管理登入憑證」** 即可設定 YouTube、TwitCasting 與 X（Twitter）登入狀態。所有憑證僅儲存在本機 `auth_store/` 資料夾，程式不接收帳號密碼，下載時會自動套用已保存的憑證。公開的 X 直播不需登入；限定觀看的直播才需要同步 X 登入。遇到憑證問題時，程式會直接打開這個視窗。

目前只提供瀏覽器擴充功能同步：
- 先打開「管理登入憑證」並保持視窗開著。
- 於 Chrome／Edge 載入未封裝擴充功能（選擇本程式資料夾內的 `browser_extension`）。視窗裡有完整逐步說明。
- 登入對應網站後，點擴充圖示同步回主程式。同步成功後，上方「已儲存的資料」會更新。

---

## 自動檢查與一鍵更新

- 程式啟動時會於背景檢查 GitHub Releases 是否有新版本，有更新時會在視窗頂部顯示提示列。
- 點擊「立即更新」後，於更新視窗中可一鍵下載新版並自動套用：
  - **打包執行檔模式**：自動下載新版壓縮檔並於背景覆蓋更新，**保留**本機 `downloads/`、`auth_store/`、`py_packages/`、`cookies.txt` 與 `settings.json`。
  - **原始碼模式**：直接執行 `git pull` 同步最新版本。

---

## 取得與執行方式

### 方式一：直接使用打包執行檔（推薦）

1. 至 [GitHub Releases](https://github.com/lalame888/yt_downloader/releases) 下載最新版 `yt_downloader-vX.Y.Z.zip`。
2. 把 zip 解壓縮，得到一個完整資料夾。
3. 打開這個資料夾，連點裡面的 `影片工作台.exe`。
4. 第一次用語音轉字幕時，如果出現安裝顯示卡程式庫的提示，同意後會安裝到同資料夾的 `py_packages/`。

### 方式二：從原始碼安裝與執行

#### 環境需求
- Windows 10 / 11
- Python 3.11 以上（本專案於 Python 3.13 開發）
- （選用）NVIDIA 顯示卡與對應驅動（GPU 加速語音辨識；無顯卡可改用 CPU）
- （建議）本機安裝 Node.js、Deno 或 Bun 其中之一，可提升 YouTube 受保護／會員限定影片的解析成功率

#### 安裝相依套件

基本安裝：

```bat
pip install -r requirements.txt
```

若有 NVIDIA 顯示卡並要在 GPU 上使用 Whisper，改裝：

```bat
pip install -r requirements-gpu.txt
```

若要使用 Cohere Transcribe 2 或 Transcribe 2 Nano（亦可在程式內選用模型時讓程式自動安裝）：

- 有 NVIDIA 顯示卡：
  ```bat
  pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
  pip install -r requirements-transcribe.txt
  ```
- 無顯示卡（CPU）：
  ```bat
  pip install torch torchaudio
  pip install -r requirements-transcribe.txt
  ```

#### 啟動程式

雙擊 `啟動器.bat`（會自動檢查環境與缺少的套件後啟動），或於終端機執行：

```bat
python yt_downloader.py
```

---

## 專案結構

- `yt_downloader.py`：Tkinter 桌面主程式與四分頁介面
- `ui_widgets.py`：按鈕、勾選、輸入框、步驟列與配色
- `ai_prompts.py`：交給其他 AI 的字幕翻譯提示
- `media_tools.py`：對外入口。實際下載、轉字幕、翻譯與封入在 `workbench/`
- `workbench/`：依工作拆開的核心模組。接手時先看 `AGENTS.md`
- `auth_sync.py`：本機憑證儲存管理與瀏覽器擴充同步接收伺服器
- `updater.py`：GitHub Releases 版本檢查與一鍵更新機制
- `browser_extension/`：Chrome／Edge 登入憑證一鍵同步擴充功能（Manifest V3）
- `build_release.py` / `build_release.bat`：Windows 執行檔打包腳本
- `CHANGELOG.md`：各版本更新紀錄

> 執行後產生的 `downloads/`、`auth_store/`、`py_packages/`、`cookies.txt` 與 `settings.json` 皆列於 `.gitignore`，不會納入版本庫。

---

## 打包與自動發版（CI/CD）

### 本機打包

雙擊 `build_release.bat` 或執行：

```bat
python build_release.py
```

產出位置位於 `release/影片工作台/影片工作台.exe`（自動附帶 `browser_extension/` 與 Windows 檔案版本資訊）。

### GitHub Actions

僅在推送 `release/` 開頭的分支時觸發：

- **CI（`.github/workflows/ci.yml`）**：推送至 `release/**` 分支時，自動執行 Python 語法檢查、驗證 `media_tools.APP_VERSION` 與 `CHANGELOG.md` 一致，並測試版本資訊檔產生。
- **Release（`.github/workflows/release.yml`）**：推送 `release/<名稱>` 分支（例如 `release/v1.0.2`）時，直接以 `/` 後面的內容作為 Release 名稱與 Git tag，並自動執行：
  1. 驗證版本號、`media_tools.APP_VERSION` 與 `CHANGELOG.md` 一致。
  2. 透過 `build_release.py` 打包 Windows 執行檔並壓縮為 `yt_downloader-<名稱>.zip`。
  3. 產生 Release 說明文：最上面是下載、解壓縮與使用步驟，下面接 `CHANGELOG.md` 對應版本的更新內容。接著自動建立或更新 Git tag 與 GitHub Release。
