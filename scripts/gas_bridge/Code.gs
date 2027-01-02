/**
 * Google Apps Script — Gemini & Google Takeout 雙倉庫 07:40 雲端免開機橋接腳本
 *
 * 同步目標倉庫（一次掃描，自動雙軌推送）：
 *  1. LOHASTAIWAN/gemini-chat-archive（加密版 AES-256-GCM 全對話時間軸）
 *  2. LOHASTAIWAN/gemini-archive（公開版 AI 知識煉金精裝電子書，含自動隱私過濾與金鑰脫敏）
 *
 * 自動三資料夾監控：
 *  1. Gemini_對話匯出：183APzLFAQpVWAAOZTnjkaDO55trOHLnb
 *  2. Takeout_放置區：13w9AANGSD9oBXsVk1aYkapjB9UbtiXUK
 *  3. Google Takeout 預設資料夾：1uOwModHvprDQTKCG3GPBLQYp6C0hMBNc_XGWREJNP1TQ7MErlWvzt-lB1mjYROXBqTNntBAB
 *
 * 使用方式（只需做一次）：
 *  1. 覆蓋貼上本程式碼至 script.google.com 專案並儲存。
 *  2. 確認「專案設定 → 指令碼屬性」已填入 GITHUB_TOKEN（具 repo 權限之 PAT）。
 *  3. 上方函式選單選擇 `setupDaily0740Trigger` 並按「執行」即完成每日 07:40（台北時間）自動排程。
 *  4. 如需立即測試同步一次，選擇 `syncGeminiExportsToGitHub` 按「執行」即可。
 */

var CONFIG = {
  GITHUB_OWNER: "LOHASTAIWAN",
  GITHUB_REPOS: [
    "gemini-chat-archive",
    "gemini-archive",
  ],
  WATCH_FOLDERS: [
    { id: "183APzLFAQpVWAAOZTnjkaDO55trOHLnb", label: "Gemini 對話匯出", strictTakeout: false },
    { id: "13w9AANGSD9oBXsVk1aYkapjB9UbtiXUK", label: "Takeout_放置區", strictTakeout: false },
    { id: "1uOwModHvprDQTKCG3GPBLQYp6C0hMBNc_XGWREJNP1TQ7MErlWvzt-lB1mjYROXBqTNntBAB", label: "Takeout", strictTakeout: true },
  ],
  DAILY_LOOKBACK_DAYS: 14,   // 每日 07:40 排程僅掃描近 14 天內更新檔案（防漏又省時；完整歷史已回補）
  MAX_EXECUTION_MS: 258000,  // 4.3 分鐘安全切片（絕不觸及 GAS 6 分鐘上限）
  MAX_ZIP_BYTES: 45 * 1024 * 1024, // 45 MB GAS 安全記憶體上限
  MAX_DISPATCH_CHARS: 50000, // 控制 GitHub repository_dispatch 單批大小 < 64 KB
  SKIP_KEYWORDS: ["googlephoto", "classic site", "100epa2", "photos-", "backup_manifest"],
};

function getGitHubToken_() {
  var token = PropertiesService.getScriptProperties().getProperty("GITHUB_TOKEN");
  if (!token) {
    throw new Error("請先於『專案設定 → 指令碼屬性』新增 GITHUB_TOKEN（具 repo 權限）。");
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
  var url = "https://www.googleapis.com/drive/v3/files?q=" + q + "&fields=" + fields + "&pageSize=200&orderBy=modifiedTime desc";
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

function isWithinLookback_(modifiedTime, lookbackDays) {
  if (!lookbackDays || lookbackDays <= 0 || !modifiedTime) return true;
  var ms = Date.parse(modifiedTime);
  if (isNaN(ms)) return true;
  return (Date.now() - ms) <= lookbackDays * 86400 * 1000;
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

  // 2. ZIP（Gemini 每日差異備份 / 全量備份 / Takeout 小型壓縮包）
  if (/\.zip$/i.test(name) || mime === "application/zip" || mime === "application/x-zip-compressed") {
    if (sizeBytes > CONFIG.MAX_ZIP_BYTES) {
      Logger.log("跳過超過 45MB 之大型壓縮檔（歷史已回補）: " + name);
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

  // 3. 散裝 Takeout HTML / JSON 或 Markdown / Text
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
  var payloadStr = JSON.stringify({
    event_type: "gas-gemini-sync",
    client_payload: {
      synced_at: new Date().toISOString(),
      items: items,
    },
  });

  for (var r = 0; r < CONFIG.GITHUB_REPOS.length; r++) {
    var repo = CONFIG.GITHUB_REPOS[r];
    var url = "https://api.github.com/repos/" + CONFIG.GITHUB_OWNER + "/" + repo + "/dispatches";
    var resp = UrlFetchApp.fetch(url, {
      method: "post",
      contentType: "application/json",
      headers: {
        Authorization: "Bearer " + token,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      payload: payloadStr,
      muteHttpExceptions: true,
    });
    var code = resp.getResponseCode();
    if (code !== 204) {
      Logger.log("推送至 " + repo + " 失敗 HTTP " + code + ": " + resp.getContentText().slice(0, 260));
    } else {
      Logger.log("已成功觸發 " + CONFIG.GITHUB_OWNER + "/" + repo + "（" + items.length + " 筆片段）");
    }
    Utilities.sleep(400);
  }
}

function runSyncWithLookback_(lookbackDays) {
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
      if (!isWithinLookback_(files[i].modifiedTime, lookbackDays)) continue;

      try {
        var extracted = resolveAndExtractItems_(files[i], folderCfg.label, folderCfg.strictTakeout);
        for (var k = 0; k < extracted.length; k++) {
          var sz = JSON.stringify(extracted[k]).length;
          if (batchChars + sz > CONFIG.MAX_DISPATCH_CHARS && batch.length > 0) {
            dispatchToGitHub_(batch);
            sentItems += batch.length;
            batch = [];
            batchChars = 0;
            Utilities.sleep(1200);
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

  Logger.log("雙倉庫同步完成：共推送 " + sentItems + " 筆資料片段至 " + CONFIG.GITHUB_REPOS.join(" & "));
}

/**
 * 每日上午 07:40 自動執行（僅掃描近 14 天新增／異動檔案，省時不漏檔）
 */
function syncGeminiExportsToGitHub() {
  runSyncWithLookback_(CONFIG.DAILY_LOOKBACK_DAYS);
}

/**
 * 手動全量重掃（不限天數，必要時可手動執行）
 */
function syncAllHistoryToGitHub() {
  runSyncWithLookback_(0);
}

/**
 * 一鍵建立每日上午 07:40（台北時間）雙倉庫定時觸發器
 */
function setupDaily0740Trigger() {
  var triggers = ScriptApp.getProjectTriggers();
  for (var i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === "syncGeminiExportsToGitHub") {
      ScriptApp.deleteTrigger(triggers[i]);
    }
  }
  ScriptApp.newTrigger("syncGeminiExportsToGitHub")
    .timeBased()
    .atHour(7)
    .nearMinute(40)
    .everyDays(1)
    .inTimezone("Asia/Taipei")
    .create();
  Logger.log("已建立每日 07:40 (Asia/Taipei) 雙倉庫自動同步觸發器（gemini-chat-archive + gemini-archive）！");
}

/** 向下相容舊函式名稱，同樣改設為每日 07:40 */
function setupDaily2200Trigger() {
  setupDaily0740Trigger();
}
