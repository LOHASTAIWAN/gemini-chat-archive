# Gemini 個人對話時間軸年鑑｜LOHASTAIWAN 私人加密彙整庫

> 獨立網站入口：**https://lohastaiwan.github.io/gemini-chat-archive/**  
> 自動更新排程：**每日晚上 22:00（台北時間 UTC+8）**  
> 隱私安全等級：**前端零知識 AES-256-GCM 加密鎖（PBKDF2-HMAC-SHA256 210,000 次衍生 + GZIP 壓縮）**

---

## 核心特色

1. **零明文外洩（Zero-Plaintext Architecture）**
   - 本公開 GitHub 倉庫**絕不存放任何明文對話內容、標題、專案名稱或原始 `.db` 檔案**。
   - `data/manifest.json` 僅公開無個資之統計數值（總筆數、問答輪數、日期分布、更新時間）。
   - `data/archive.enc.json` 為完整對話資料庫之 AES-256-GCM 密文，僅於您打開網頁並輸入專屬密碼後，在**本機瀏覽器記憶體內**透過原生 Web Crypto API 即時解密呈現。
   - 每次排程與提交皆自動執行 `python3 scripts/build_archive.py --audit` 零明文安全稽核。

2. **雙軌資料來源自動整合**
   - **軌道一｜Antigravity AI（`.gemini` / `Antigravity_Sync`）**：完整解析 `conversation_summaries.db` 與各別 `conversations/*.db`，保留每一輪提問、AI 回覆與精確 UTC+8 時間戳。
   - **軌道二｜Gemini 網頁版 & 語音對話（Google Drive `Gemini_對話匯出` 資料夾）**：自動解析資料夾內的 Google 文件（含捷徑，不搬動原檔）、`.md` / `.txt` 筆記，以及 Google Takeout（`MyActivity.html` / `MyActivity.json`）。

3. **美觀互動排版與檢索介面**
   - 日期活躍度日曆熱力圖（點選任一日期即篩選當天對話）
   - 三種檢視模式：**時間軸檢視（依日期分組）**、**月份年鑑**、**專案分類**
   - 來源、主題分類、月份、時段（清晨/上午/午後/晚間/深夜）多維度篩選與**全文關鍵字即時檢索**
   - 側滑全文閱讀器（支援 Markdown 表格、程式碼一鍵複製、鍵盤 `←`/`→` 切換、一鍵匯出 `.md`）
   - 雙主題切換（溫潤紙本年鑑淺色 / 深夜書齋深色）與內建本機**變更密碼重新加密工具**

---

## 雙軌每日 22:00（UTC+8）自動排程架構

### 軌道 A：雲端全自動（免開電腦）
- **GitHub Actions**（[`.github/workflows/daily-gemini-archive.yml`](.github/workflows/daily-gemini-archive.yml)）已設定每日 `22:00 UTC+8`（`cron: "0 14 * * *"`）定時執行並支援接收 Google Apps Script 推送事件（`repository_dispatch: gas-gemini-sync`）。
- **Google Apps Script 橋接**（[`scripts/gas_bridge/Code.gs`](scripts/gas_bridge/Code.gs)）：
  1. 開啟 [script.google.com](https://script.google.com/) 新增專案，貼上 `Code.gs`。
  2. 於「專案設定 → 指令碼屬性」填入 `GITHUB_TOKEN`（具 `repo` 權限之 PAT）。
  3. 執行一次 `setupDaily2200Trigger()` 即完成每日 22:00 雲端免開機同步！

### 軌道 B：本機 Windows 每日 22:00 排程（已同步至 `Antigravity_Sync\gemini-archive-sync\`）
已將完整腳本放置於您的 Google Drive `Antigravity_Sync\gemini-archive-sync\`：
- 點兩下 **`enable_2200_schedule.bat`**：免系統管理員權限，自動建立每日晚上 22:00 Windows 排程（讀取本機 `.gemini`＋雲端 `Gemini_對話匯出` → 加密 → 推送更新網頁）。
- 點兩下 **`sync_now.bat`**：隨時一鍵立即同步並更新網站。
- 點兩下 **`disable_2200_schedule.bat`**：隨時取消本機排程。

---

## 日常如何將 Google Takeout 與 Gemini 對話加入彙整？（免手動解壓縮）

### 方法一：Google Takeout 匯出直傳 Google 雲端硬碟（最完整，支援全部歷史紀錄）
1. 前往 **[Google Takeout（資料匯出）](https://takeout.google.com/)** → 先按「取消全選」，僅勾選：
   - **`我的活動（My Activity）`** → 點擊「已包含所有活動資料」→ 僅勾選 **`Gemini 應用程式（Gemini Apps）`**（建議格式選 `JSON` 或預設 `HTML` 皆支援）。
2. 下一步 → 傳送方式選擇 **「新增至雲端硬碟（Add to Drive）」**（可設定每 2 個月自動匯出一次，或隨時手動匯出）。
3. **免解壓縮**：Takeout 會自動將 `takeout-*.zip` 存進您的 Google Drive **`Takeout`** 資料夾；您也可以自行將 `.zip` / `.tgz` / `我的活動.html` / `MyActivity.json` 上傳至指定資料夾 **`Gemini_對話匯出/Takeout_放置區`**。
4. 每天晚上 **22:00（UTC+8）** 排程會**自動同時掃描這兩個雲端資料夾**，直接從 `.zip` 內擷取 Gemini 對話、自動將同場連續問答合併為清晰場次並依日期時間分類、AES-256-GCM 加密後更新至獨立網頁！

### 方法二：單篇 Gemini 網頁／語音對話即時匯出
1. 在 `gemini.google.com` 或 Gemini App 對話下方點選 **「匯出至 Google 文件」**。
2. 在 Google Drive 將該文件**新增捷徑**或放入個人雲端硬碟的 **`Gemini_對話匯出`** 資料夾。
3. 每天晚上 **22:00**（或於電腦點擊 `sync_now.bat`）即自動收錄並更新網站！

---

## 如何更改網頁解鎖密碼？

1. 更新 GitHub Repository Secret：`Settings → Secrets and variables → Actions → ARCHIVE_PASSWORD`。
2. 同步修改 Google Drive `Antigravity_Sync\gemini-archive-sync\archive_config.json` 內的 `archive_password`。
3. 在網頁右上角點選「變更密碼」或執行一次 `sync_now.bat` 重新加密推送即可。
