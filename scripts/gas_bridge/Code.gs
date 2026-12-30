/**
 * Google Apps Script — Gemini & Google Takeout 雲端免開機橋接腳本（每日 22:00 台北時間）
 *
 * 自動雙資料夾監控：
 *  1. Gemini_對話匯出（含子資料夾 Takeout_放置區）：183APzLFAQpVWAAOZTnjkaDO55trOHLnb
 *  2. Google Takeout 預設資料夾（Takeout）：1uOwModHvprDQTKCG3GPBLQYp6C0hMBNc_XGWREJNP1TQ7MErlWvzt-lB1mjYROXBqTNntBAB
 *
 * 支援檔案類型：
 *  - Google 文件（含捷徑，自動匯出 Markdown）
 *  - Google Takeout 原始 `.zip`（免手動解壓！直接由雲端 `Utilities.unzip` 抽出 Gemini 活動 HTML/JSON）
 *  - 已解壓之 `MyActivity.html` / `我的活動.html` / `MyActivity.json` / `.md` / `.txt`
 *
 * 硬性限制安全設計：
 *  - 免手動開啟「進階 Drive 服務」，全程使用 UrlFetchApp + ScriptApp.getOAuthToken()
 *  - 4.3 分鐘（258 秒）安全執行切片，絕不觸及 6 分鐘上限
 *  - 單檔 ZIP 上限 45 MB（符合 GAS UrlFetchApp 50 MB 記憶體限制）；大型 ZIP 建議由本機 22:00 排程自動解壓
 *  - 嚴格只讀 Drive，絕不修改、移動或刪除任何原始檔案
 */

var CONFIG = {
  GITHUB_OWNER: "LOHASTAIWAN",
  GITHUB_REPO: "gemini-chat-archive",
  WATCH_FOLDERS: [
    { id: "183APzLFAQpVWAAOZTnjkaDO55trOHLnb", label: "Gemini 對話匯出", strictTakeout: false },
    { id: "13w9AANGSD9oBXsVk1aYkapjB9UbtiXUK", label: "Takeout_放置區", strictTakeout: false },
    { id: "1uOwModHvprDQTKCG3GPBLQYp6C0hMBNc_XGWREJNP1TQ7MErlWvzt-lB1mjYROXBqTNntBAB", label: "Takeout", strictTakeout: true },
  ],
  MAX_EXECUTION_MS: 258000, // 4.3 分鐘安全切片
  MAX_ZIP_BYTES: 45 * 1024 * 1024, // 45 MB GAS 安全記憶體上限
  MAX_DISPATCH_CHARS: 52000, // 控制 GitHub repository_dispatch 單批大小 < 64 KB
  SKIP_KEYWORDS: ["googlephoto", "classic site", "100epa2", "photos-"],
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

function listFolderFiles_(folderId) {
  var q = encodeURIComponent("'" + folderId + "' in parents and trashed = false");
  var fields = encodeURIComponent("files(id,name,mimeType,size,createdTime,modifiedTime,webViewLink,shortcutDetails)");
  var url = "https://www.googleapis.com/drive/v3/files?q=" + q + "&fields=" + fields + "&pageSize=200";
  var data = JSON.parse(driveApiGet_(url).getContentText());
  return data.files || [];
}

function isGeminiTakeoutEntryName_(entryName) {
  var norm = String(entryName || "").replace(/\\/g, "/").toLowerCase();
  if (norm.slice(-1) === "/") return null;
  var hasHint = norm.indexOf("gemini") !== -1 || norm.indexOf("bard") !== -1 || norm.indexOf("myactivity") !== -1 || norm.indexOf("我的活動") !== -1;
  if (!hasHint) return null;
  if ((norm.indexOf("my activity/") !== -1 || norm.indexOf("我的活動/") !== -1) && norm.indexOf("gemini") === -1 && norm.indexOf("bard") === -1) {
    return null;
  }
  if (/\.html?$/.test(norm)) return "takeout_html";
  if (/\.json$/.test(norm)) return "takeout_json";
  return null;
}

function shouldSkipName_(name, strictTakeout) {
  var low = String(name || "").toLowerCase();
  for (var i = 0; i < CONFIG.SKIP_KEYWORDS.length; i++) {
    if (low.indexOf(CONFIG.SKIP_KEYWORDS[i]) !== -1) return true;
  }
  if (strictTakeout && /\.zip$/i.test(low)) {
    return low.indexOf("takeout") === -1 && low.indexOf("gemini") === -1 && low.indexOf("activity") === -1;
  }
  return false;
}

function splitTakeoutHtmlChunks_(rawHtml, maxChars) {
  if (rawHtml.length <= maxChars) return [rawHtml];
  var parts = rawHtml.split('<div class="outer-cell');
  var chunks = [];
  var cur = "";
  for (var i = 1; i < parts.length; i++) {
    var cell = '<div class="outer-cell' + parts[i];
    if (cur.length + cell.length > maxChars && cur.length > 0) {
      chunks.push(cur);
      cur = cell;
    } else {
      cur += cell;
    }
  }
  if (cur.length > 0) chunks.push(cur);
  return chunks;
}

function resolveAndExtractItems_(item, folderLabel, strictTakeout) {
  var info = item;
  var fid = item.id;
  var mime = item.mimeType || "";

  if (mime === "application/vnd.google-apps.shortcut") {
    if (!item.shortcutDetails || !item.shortcutDetails.targetId) return [];
    fid = item.shortcutDetails.targetId;
    var fields = encodeURIComponent("id,name,mimeType,size,createdTime,modifiedTime,webViewLink");
    info = JSON.parse(driveApiGet_("https://www.googleapis.com/drive/v3/files/" + fid + "?fields=" + fields).getContentText());
    mime = info.mimeType || "";
  }

  var name = info.name || fid;
  var sizeBytes = Number(info.size || 0);
  if (shouldSkipName_(name, strictTakeout)) return [];

  // 1. Google Doc -> Markdown
  if (mime === "application/vnd.google-apps.document") {
    var content = "";
    try {
      content = driveApiGet_("https://www.googleapis.com/drive/v3/files/" + fid + "/export?mimeType=text%2Fmarkdown").getContentText("UTF-8");
    } catch (e) {
      content = driveApiGet_("https://www.googleapis.com/drive/v3/files/" + fid + "/export?mimeType=text%2Fplain").getContentText("UTF-8");
    }
    content = (content || "").trim();
    if (!content) return [];
    if (content.length > 14000) content = content.slice(0, 14000) + "\n\n…（已達單篇傳輸上限）";
    return [{
      kind: "doc",
      id: fid,
      name: name,
      createdTime: info.createdTime || info.modifiedTime || "",
      modifiedTime: info.modifiedTime || "",
      webViewLink: info.webViewLink || "",
      folder: folderLabel,
      content: content,
    }];
  }

  // 2. Google Takeout ZIP -> Direct Server-Side Unzip!
  if (/\.zip$/i.test(name) || mime === "application/zip" || mime === "application/x-zip-compressed") {
    if (sizeBytes > CONFIG.MAX_ZIP_BYTES) {
      Logger.log("跳過超過 45MB 之大型壓縮檔（請由本機 22:00 排程處理）: " + name);
      return [];
    }
    var zipBlob = driveApiGet_("https://www.googleapis.com/drive/v3/files/" + fid + "?alt=media").getBlob();
    zipBlob.setContentType("application/zip");
    var unzipped = Utilities.unzip(zipBlob);
    var extracted = [];
    for (var u = 0; u < unzipped.length; u++) {
      var entry = unzipped[u];
      var eName = String(entry.getName() || "").replace(/\\/g, "/");
      if (/^conversations\/.+\.md$/i.test(eName)) {
        var mdText = entry.getDataAsString("UTF-8").trim();
        if (mdText) {
          extracted.push({
            kind: "doc",
            id: fid + "_" + eName.replace(/[^a-zA-Z0-9_-]/g, "_"),
            name: eName.split("/").pop(),
            createdTime: info.createdTime || info.modifiedTime || "",
            modifiedTime: info.modifiedTime || "",
            webViewLink: info.webViewLink || "",
            folder: "Gemini 自動備份庫",
            content: mdText.slice(0, 14000),
          });
        }
        continue;
      }
      var kind = isGeminiTakeoutEntryName_(eName);
      if (!kind) continue;
      var rawText = entry.getDataAsString("UTF-8");
      if (kind === "takeout_html") {
        var htmlChunks = splitTakeoutHtmlChunks_(rawText, CONFIG.MAX_DISPATCH_CHARS - 4000);
        for (var c = 0; c < htmlChunks.length; c++) {
          extracted.push({
            kind: "takeout_html",
            id: fid + "_p" + c,
            name: eName,
            modifiedTime: info.modifiedTime || "",
            folder: folderLabel,
            content: htmlChunks[c],
          });
        }
      } else if (kind === "takeout_json") {
        var arr = JSON.parse(rawText);
        if (Array.isArray(arr)) {
          var sliceBuf = [];
          var sliceChars = 0;
          for (var j = 0; j < arr.length; j++) {
            var s = JSON.stringify(arr[j]);
            if (sliceChars + s.length > CONFIG.MAX_DISPATCH_CHARS - 4000 && sliceBuf.length > 0) {
              extracted.push({ kind: "takeout_json", id: fid + "_j" + j, name: entry.getName(), modifiedTime: info.modifiedTime || "", folder: folderLabel, content: JSON.stringify(sliceBuf) });
              sliceBuf = [];
              sliceChars = 0;
            }
            sliceBuf.push(arr[j]);
            sliceChars += s.length;
          }
          if (sliceBuf.length > 0) {
            extracted.push({ kind: "takeout_json", id: fid + "_jend", name: entry.getName(), modifiedTime: info.modifiedTime || "", folder: folderLabel, content: JSON.stringify(sliceBuf) });
          }
        }
      }
    }
    return extracted;
  }

  // 3. Loose Takeout HTML / JSON or Markdown / Text
  if (/\.html?$/i.test(name) && (name.toLowerCase().indexOf("activity") !== -1 || name.indexOf("我的活動") !== -1 || name.toLowerCase().indexOf("gemini") !== -1)) {
    var htmlRaw = driveApiGet_("https://www.googleapis.com/drive/v3/files/" + fid + "?alt=media").getContentText("UTF-8");
    return splitTakeoutHtmlChunks_(htmlRaw, CONFIG.MAX_DISPATCH_CHARS - 4000).map(function (ch, idx) {
      return { kind: "takeout_html", id: fid + "_h" + idx, name: name, modifiedTime: info.modifiedTime || "", folder: folderLabel, content: ch };
    });
  }

  if (/\.json$/i.test(name) && (name.toLowerCase().indexOf("activity") !== -1 || name.indexOf("我的活動") !== -1 || name.toLowerCase().indexOf("takeout") !== -1)) {
    var jsonRaw = driveApiGet_("https://www.googleapis.com/drive/v3/files/" + fid + "?alt=media").getContentText("UTF-8");
    return [{ kind: "takeout_json", id: fid, name: name, modifiedTime: info.modifiedTime || "", folder: folderLabel, content: jsonRaw.slice(0, CONFIG.MAX_DISPATCH_CHARS - 4000) }];
  }

  if (/\.(md|txt)$/i.test(name)) {
    var txt = driveApiGet_("https://www.googleapis.com/drive/v3/files/" + fid + "?alt=media").getContentText("UTF-8").trim();
    if (!txt) return [];
    return [{
      kind: "doc",
      id: fid,
      name: name,
      createdTime: info.createdTime || info.modifiedTime || "",
      modifiedTime: info.modifiedTime || "",
      webViewLink: info.webViewLink || "",
      folder: folderLabel,
      content: txt.slice(0, 14000),
    }];
  }

  return [];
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
 * 每日晚上 22:00 自動執行：掃描 Gemini_對話匯出、Takeout_放置區 與 Google Drive Takeout 資料夾
 */
function syncGeminiExportsToGitHub() {
  var startMs = Date.now();
  var batch = [];
  var batchChars = 0;
  var sentItems = 0;

  for (var f = 0; f < CONFIG.WATCH_FOLDERS.length; f++) {
    var folderCfg = CONFIG.WATCH_FOLDERS[f];
    var files = listFolderFiles_(folderCfg.id);
    for (var i = 0; i < files.length; i++) {
      if (Date.now() - startMs > CONFIG.MAX_EXECUTION_MS) {
        Logger.log("已達 4.3 分鐘安全執行切片上限，本輪已安全結束。");
        break;
      }
      if (files[i].mimeType === "application/vnd.google-apps.folder") continue;
      try {
        var extracted = resolveAndExtractItems_(files[i], folderCfg.label, folderCfg.strictTakeout);
        for (var k = 0; k < extracted.length; k++) {
          var sz = JSON.stringify(extracted[k]).length;
          if (batchChars + sz > CONFIG.MAX_DISPATCH_CHARS && batch.length > 0) {
            dispatchToGitHub_(batch);
            sentItems += batch.length;
            batch = [];
            batchChars = 0;
            Utilities.sleep(1500);
          }
          batch.push(extracted[k]);
          batchChars += sz;
        }
      } catch (err) {
        Logger.log("跳過單一檔案 (" + (files[i].name || files[i].id) + "): " + err.message);
      }
    }
  }

  if (batch.length > 0) {
    dispatchToGitHub_(batch);
    sentItems += batch.length;
  }

  Logger.log("同步完成：共推送 " + sentItems + " 筆資料片段至 GitHub Actions 加密建置。");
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
  Logger.log("已建立每日 22:00 (Asia/Taipei) 自動同步觸發器（監控 Gemini_對話匯出 + Takeout_放置區 + Takeout）！");
}
