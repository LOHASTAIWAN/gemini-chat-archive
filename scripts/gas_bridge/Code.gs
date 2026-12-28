/**
 * Google Apps Script — Gemini 對話雲端免開機橋接腳本（每日 22:00 台北時間）
 *
 * 設計符合 Google Apps Script 硬性規範：
 *  - 免手動開啟「進階 Drive 服務」，全程使用 UrlFetchApp + ScriptApp.getOAuthToken()
 *  - 內建 4.3 分鐘（258 秒）安全時間切片，絕不觸及 6 分鐘逾時上限
 *  - PropertiesService 僅存極短設定鍵，遠低於 9 KB 單鍵上限
 *  - 嚴格只讀 Drive，絕不修改、移動或刪除任何原始檔案
 *
 * 初次安裝步驟（僅需設定一次，約 1 分鐘）：
 *  1. 前往 https://script.google.com/ 建立新專案，貼上本檔案全部內容並存檔
 *  2. 點選左側「專案設定」→「指令碼屬性」，新增屬性：
 *       GITHUB_TOKEN = 您的 GitHub Personal Access Token（需 repo 權限）
 *  3. 在上方函式選單執行一次 `setupDaily2200Trigger` 並授權 Google Drive 讀取權限
 *  4. 可執行一次 `syncGeminiExportsToGitHub` 立即測試推送！
 */

var CONFIG = {
  GITHUB_OWNER: "LOHASTAIWAN",
  GITHUB_REPO: "gemini-chat-archive",
  GEMINI_EXPORT_FOLDER_ID: "183APzLFAQpVWAAOZTnjkaDO55trOHLnb",
  MAX_EXECUTION_MS: 258000, // 4.3 分鐘安全上限（遠低於 6 分鐘硬性上限）
  MAX_CHARS_PER_DOC: 14000,
  BATCH_SIZE: 6, // 避免超過 GitHub repository_dispatch payload 大小限制
};

function getGitHubToken_() {
  var token = PropertiesService.getScriptProperties().getProperty("GITHUB_TOKEN");
  if (!token) {
    throw new Error("請先於『專案設定 → 指令碼屬性』新增 GITHUB_TOKEN。");
  }
  return token.trim();
}

function driveApiGet_(url) {
  var resp = UrlFetchApp.fetch(url, {
    method: "get",
    headers: { Authorization: "Bearer " + ScriptApp.getOAuthToken() },
    muteHttpExceptions: true,
  });
  var code = resp.getResponseCode();
  if (code < 200 || code >= 300) {
    throw new Error("Drive API HTTP " + code + ": " + resp.getContentText().slice(0, 300));
  }
  return resp;
}

function listExportFolderItems_() {
  var q = encodeURIComponent("'" + CONFIG.GEMINI_EXPORT_FOLDER_ID + "' in parents and trashed = false");
  var fields = encodeURIComponent("files(id,name,mimeType,createdTime,modifiedTime,webViewLink,shortcutDetails)");
  var url = "https://www.googleapis.com/drive/v3/files?q=" + q + "&fields=" + fields + "&pageSize=200";
  var data = JSON.parse(driveApiGet_(url).getContentText());
  return data.files || [];
}

function resolveAndReadItem_(item) {
  var info = item;
  var fid = item.id;
  var mime = item.mimeType || "";

  if (mime === "application/vnd.google-apps.shortcut") {
    if (!item.shortcutDetails || !item.shortcutDetails.targetId) return null;
    fid = item.shortcutDetails.targetId;
    var fields = encodeURIComponent("id,name,mimeType,createdTime,modifiedTime,webViewLink");
    info = JSON.parse(driveApiGet_("https://www.googleapis.com/drive/v3/files/" + fid + "?fields=" + fields).getContentText());
    mime = info.mimeType || "";
  }

  var content = "";
  if (mime === "application/vnd.google-apps.document") {
    try {
      content = driveApiGet_(
        "https://www.googleapis.com/drive/v3/files/" + fid + "/export?mimeType=text%2Fmarkdown"
      ).getContentText("UTF-8");
    } catch (e) {
      content = driveApiGet_(
        "https://www.googleapis.com/drive/v3/files/" + fid + "/export?mimeType=text%2Fplain"
      ).getContentText("UTF-8");
    }
  } else if (/\.(md|txt)$/i.test(info.name || "")) {
    content = driveApiGet_("https://www.googleapis.com/drive/v3/files/" + fid + "?alt=media").getContentText("UTF-8");
  } else {
    return null;
  }

  content = (content || "").trim();
  if (!content) return null;
  if (content.length > CONFIG.MAX_CHARS_PER_DOC) {
    content = content.slice(0, CONFIG.MAX_CHARS_PER_DOC) + "\n\n…（已達單篇傳輸上限）";
  }

  return {
    id: fid,
    name: info.name || fid,
    createdTime: info.createdTime || info.modifiedTime || "",
    modifiedTime: info.modifiedTime || "",
    webViewLink: info.webViewLink || "",
    folder: "Gemini 對話匯出",
    content: content,
  };
}

function dispatchToGitHub_(items) {
  var token = getGitHubToken_();
  var url = "https://api.github.com/repos/" + CONFIG.GITHUB_OWNER + "/" + CONFIG.GITHUB_REPO + "/dispatches";
  var resp = UrlFetchApp.fetch(url, {
    method: "post",
    contentType: "application/json",
    headers: {
      Authorization: "Bearer " + token,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    payload: JSON.stringify({
      event_type: "gas-gemini-sync",
      client_payload: {
        synced_at: new Date().toISOString(),
        items: items,
      },
    }),
    muteHttpExceptions: true,
  });
  var code = resp.getResponseCode();
  if (code !== 204) {
    throw new Error("GitHub dispatch failed HTTP " + code + ": " + resp.getContentText().slice(0, 300));
  }
}

/**
 * 每日晚上 22:00 由排程觸發執行：只讀掃描 Gemini_對話匯出 並觸發 GitHub Actions 加密建置
 */
function syncGeminiExportsToGitHub() {
  var startMs = Date.now();
  var rawItems = listExportFolderItems_();
  var batch = [];
  var sentCount = 0;

  for (var i = 0; i < rawItems.length; i++) {
    if (Date.now() - startMs > CONFIG.MAX_EXECUTION_MS) {
      Logger.log("已達 4.3 分鐘安全執行切片上限，本輪已安全結束。");
      break;
    }
    try {
      var parsed = resolveAndReadItem_(rawItems[i]);
      if (parsed) {
        batch.push(parsed);
      }
      if (batch.length >= CONFIG.BATCH_SIZE) {
        dispatchToGitHub_(batch);
        sentCount += batch.length;
        batch = [];
        Utilities.sleep(1500);
      }
    } catch (err) {
      Logger.log("跳過單一檔案 (" + (rawItems[i].name || rawItems[i].id) + "): " + err.message);
    }
  }

  if (batch.length > 0) {
    dispatchToGitHub_(batch);
    sentCount += batch.length;
  }

  Logger.log("同步完成：共推送 " + sentCount + " 筆 Gemini 對話文件至 GitHub Actions 加密更新。");
}

/**
 * 一鍵建立每日晚上 22:00（台北時間）定時觸發器
 */
function setupDaily2200Trigger() {
  var triggers = ScriptApp.getProjectTriggers();
  for (var i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === "syncGeminiExportsToGitHub") {
      ScriptApp.deleteTrigger(triggers[i]);
    }
  }
  ScriptApp.newTrigger("syncGeminiExportsToGitHub")
    .timeBased()
    .atHour(22)
    .everyDays(1)
    .inTimezone("Asia/Taipei")
    .create();
  Logger.log("已建立每日 22:00 (Asia/Taipei) 自動同步觸發器！");
}
