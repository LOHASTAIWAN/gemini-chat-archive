/**
 * Gemini & Antigravity Encrypted Hardcover E-Book Archive (v2.2)
 * - 3 Eye-Care Reading Themes: 暖心米白紙張 (sepia, default) / 純淨白 (light) / 夜間暗黑 (dark)
 * - 3-Tier Chinese E-Book Typography: 標準 / 大 / 特大 (line-height 1.85 + Noto Serif TC)
 * - AI Knowledge Alchemy Visual Bookplate: Score, Evidence Audit, Logic Chain,
 *   Comparison Table, Live Mermaid SVG Diagram, 3D Thinking, Interactive Micro-Actions
 * - Period Granularity Filtering (全部/每週/每月/每季/每半年/每年) + Dynamic Topic Word Cloud
 * - True Full-Page Reader (Single Conversation + Entire Day Continuous Mode)
 */

(function () {
  "use strict";

  const SESSION_PW_KEY = "gemini_archive_session_pw_v2";
  const THEME_KEY = "gemini_archive_theme";
  const FONTSIZE_KEY = "gemini_archive_fontsize";
  const ACTION_CHECK_PREFIX = "gemini_micro_action_";

  const state = {
    manifest: null,
    envelope: null,
    archive: null,
    conversations: [],
    filtered: [],
    renderLimit: 80,
    currentConvIndex: -1,
    readerMode: "single",
    readerDayDate: null,
    readerDayConvs: [],
    readerWide: false,
    view: "timeline",
    source: "all",
    category: "all",
    slot: "all",
    onlyLinks: false,
    onlyEnriched: false,
    periodGranularity: "all",
    periodValue: "all",
    availablePeriods: [],
    selectedTopic: null,
    selectedDate: null,
    sort: "newest",
    query: "",
  };

  const $ = (id) => document.getElementById(id);

  // ---------------------------------------------------------------------------
  // Web Crypto AES-256-GCM + GZIP helpers
  // ---------------------------------------------------------------------------

  function base64ToBytes(b64) {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return bytes;
  }

  function bytesToBase64(bytes) {
    let bin = "";
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(bin);
  }

  async function gunzipBytes(bytes) {
    if (typeof DecompressionStream !== "undefined") {
      const ds = new DecompressionStream("gzip");
      const stream = new Blob([bytes]).stream().pipeThrough(ds);
      const buf = await new Response(stream).arrayBuffer();
      return new TextDecoder("utf-8").decode(buf);
    }
    throw new Error("請使用新版 Chrome / Edge / Safari / Firefox 開啟。");
  }

  async function gzipString(str) {
    const raw = new TextEncoder().encode(str);
    if (typeof CompressionStream !== "undefined") {
      const cs = new CompressionStream("gzip");
      const stream = new Blob([raw]).stream().pipeThrough(cs);
      const buf = await new Response(stream).arrayBuffer();
      return new Uint8Array(buf);
    }
    return raw;
  }

  async function decryptArchiveEnvelope(envelope, password) {
    const enc = new TextEncoder();
    const baseKey = await window.crypto.subtle.importKey("raw", enc.encode(password), "PBKDF2", false, ["deriveKey"]);
    const aesKey = await window.crypto.subtle.deriveKey(
      { name: "PBKDF2", salt: base64ToBytes(envelope.salt), iterations: Number(envelope.iterations || 210000), hash: "SHA-256" },
      baseKey,
      { name: "AES-GCM", length: 256 },
      false,
      ["decrypt"]
    );
    const plainBuf = await window.crypto.subtle.decrypt(
      { name: "AES-GCM", iv: base64ToBytes(envelope.iv) },
      aesKey,
      base64ToBytes(envelope.ciphertext)
    );
    const plainBytes = new Uint8Array(plainBuf);
    const jsonStr = envelope.compression === "gzip" ? await gunzipBytes(plainBytes) : new TextDecoder("utf-8").decode(plainBytes);
    return JSON.parse(jsonStr);
  }

  async function encryptArchiveObject(payloadObj, password) {
    const jsonStr = JSON.stringify(payloadObj);
    const useGzip = typeof CompressionStream !== "undefined";
    const dataBytes = useGzip ? await gzipString(jsonStr) : new TextEncoder().encode(jsonStr);
    const salt = window.crypto.getRandomValues(new Uint8Array(16));
    const iv = window.crypto.getRandomValues(new Uint8Array(12));
    const iterations = 210000;

    const baseKey = await window.crypto.subtle.importKey("raw", new TextEncoder().encode(password), "PBKDF2", false, ["deriveKey"]);
    const aesKey = await window.crypto.subtle.deriveKey(
      { name: "PBKDF2", salt, iterations, hash: "SHA-256" },
      baseKey,
      { name: "AES-GCM", length: 256 },
      false,
      ["encrypt"]
    );
    const ctBuf = await window.crypto.subtle.encrypt({ name: "AES-GCM", iv }, aesKey, dataBytes);
    return {
      schema_version: "2.0",
      cipher: "AES-256-GCM",
      kdf: "PBKDF2-HMAC-SHA256",
      iterations,
      compression: useGzip ? "gzip" : "none",
      salt: bytesToBase64(salt),
      iv: bytesToBase64(iv),
      ciphertext: bytesToBase64(new Uint8Array(ctBuf)),
      encrypted_at: new Date().toISOString(),
    };
  }

  // ---------------------------------------------------------------------------
  // Formatting, Period Helpers & Safe Markdown Renderer
  // ---------------------------------------------------------------------------

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function highlightQuery(text, query) {
    const safe = escapeHtml(text);
    if (!query) return safe;
    const escapedQ = query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    try {
      return safe.replace(new RegExp(`(${escapedQ})`, "gi"), "<mark>$1</mark>");
    } catch {
      return safe;
    }
  }

  function hasEnriched(conv) {
    return Boolean(conv && conv.enriched_data && conv.enriched_data.score && conv.enriched_data.score.value);
  }

  function computeIsoWeek(isoDate) {
    const [y, m, d] = isoDate.split("-").map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d));
    const dayNum = dt.getUTCDay() || 7;
    dt.setUTCDate(dt.getUTCDate() + 4 - dayNum);
    const yearStart = new Date(Date.UTC(dt.getUTCFullYear(), 0, 1));
    const weekNo = Math.ceil((((dt - yearStart) / 86400000) + 1) / 7);
    return `${dt.getUTCFullYear()}-W${String(weekNo).padStart(2, "0")}`;
  }

  function getConvPeriodKey(conv, granularity) {
    if (granularity === "all") return "all";
    if (conv[granularity]) return conv[granularity];
    const d = conv.date || "";
    if (!d || d.length < 10) return "unknown";
    const y = d.slice(0, 4);
    const mo = Number(d.slice(5, 7));
    if (granularity === "year") return y;
    if (granularity === "half_year") return `${y}-${mo <= 6 ? "H1" : "H2"}`;
    if (granularity === "quarter") return `${y}-Q${Math.floor((mo - 1) / 3) + 1}`;
    if (granularity === "month") return d.slice(0, 7);
    if (granularity === "week") return computeIsoWeek(d);
    return "all";
  }

  function formatPeriodLabel(granularity, value) {
    if (granularity === "all" || value === "all") return "全部期間";
    if (granularity === "year") return `${value} 年`;
    if (granularity === "half_year") {
      const [y, h] = value.split("-");
      return `${y} ${h === "H1" ? "上半年 (1–6月)" : "下半年 (7–12月)"}`;
    }
    if (granularity === "quarter") {
      const [y, q] = value.split("-");
      const qMap = { Q1: "Q1 (1–3月)", Q2: "Q2 (4–6月)", Q3: "Q3 (7–9月)", Q4: "Q4 (10–12月)" };
      return `${y} ${qMap[q] || q}`;
    }
    if (granularity === "month") {
      const [y, m] = value.split("-");
      return `${y} 年 ${Number(m)} 月`;
    }
    if (granularity === "week") return `${value} 週`;
    return value;
  }

  function renderMarkdown(rawText) {
    const src = String(rawText || "").replace(/\r\n/g, "\n");
    const codeBlocks = [];
    let text = src.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
      const idx = codeBlocks.length;
      codeBlocks.push({ lang: lang || "", code: code.replace(/\n$/, "") });
      return `\u0000CODEBLOCK_${idx}\u0000`;
    });

    const lines = text.split("\n");
    const htmlParts = [];
    let inUl = false;
    let inOl = false;
    let inTable = false;

    const closeLists = () => {
      if (inUl) { htmlParts.push("</ul>"); inUl = false; }
      if (inOl) { htmlParts.push("</ol>"); inOl = false; }
      if (inTable) { htmlParts.push("</tbody></table>"); inTable = false; }
    };

    const inlineFormat = (line) => {
      let s = escapeHtml(line);
      s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
      s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
      s = s.replace(/(^|[\s(（])(https?:\/\/[^\s<>")）]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
      s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      s = s.replace(/\*([^*]+)\*/g, "<em>$1</em>");
      return s;
    };

    for (let i = 0; i < lines.length; i++) {
      const trimmed = lines[i].trim();
      if (trimmed.startsWith("\u0000CODEBLOCK_") && trimmed.endsWith("\u0000")) {
        closeLists();
        const idx = Number(trimmed.replace(/\u0000CODEBLOCK_(\d+)\u0000/, "$1"));
        const blk = codeBlocks[idx];
        htmlParts.push(
          `<pre><button type="button" class="code-copy-btn" data-copy-code="${idx}">複製</button><code class="lang-${escapeHtml(blk.lang)}">${escapeHtml(blk.code)}</code></pre>`
        );
        continue;
      }
      if (!trimmed) { closeLists(); continue; }
      if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
        const cells = trimmed.slice(1, -1).split("|").map((c) => c.trim());
        const nextLine = (lines[i + 1] || "").trim();
        if (!inTable && /^\|[\s:|-]+\|$/.test(nextLine)) {
          closeLists();
          inTable = true;
          htmlParts.push("<table><thead><tr>" + cells.map((c) => `<th>${inlineFormat(c)}</th>`).join("") + "</tr></thead><tbody>");
          i++;
          continue;
        }
        if (inTable) {
          htmlParts.push("<tr>" + cells.map((c) => `<td>${inlineFormat(c)}</td>`).join("") + "</tr>");
          continue;
        }
      } else if (inTable) {
        htmlParts.push("</tbody></table>");
        inTable = false;
      }

      const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
      if (hMatch) { closeLists(); htmlParts.push(`<h${hMatch[1].length}>${inlineFormat(hMatch[2])}</h${hMatch[1].length}>`); continue; }
      if (trimmed.startsWith("> ")) { closeLists(); htmlParts.push(`<blockquote>${inlineFormat(trimmed.slice(2))}</blockquote>`); continue; }
      if (/^---+$/.test(trimmed)) { closeLists(); htmlParts.push("<hr>"); continue; }

      const ulMatch = trimmed.match(/^[-*•]\s+(.+)$/);
      if (ulMatch) {
        if (inOl) { htmlParts.push("</ol>"); inOl = false; }
        if (!inUl) { htmlParts.push("<ul>"); inUl = true; }
        htmlParts.push(`<li>${inlineFormat(ulMatch[1])}</li>`);
        continue;
      }
      const olMatch = trimmed.match(/^\d+[.)]\s+(.+)$/);
      if (olMatch) {
        if (inUl) { htmlParts.push("</ul>"); inUl = false; }
        if (!inOl) { htmlParts.push("<ol>"); inOl = true; }
        htmlParts.push(`<li>${inlineFormat(olMatch[1])}</li>`);
        continue;
      }
      closeLists();
      htmlParts.push(`<p>${inlineFormat(trimmed)}</p>`);
    }
    closeLists();
    return { html: htmlParts.join("\n"), codeBlocks };
  }

  // ---------------------------------------------------------------------------
  // Toast, 3 Eye-Care Themes (sepia/light/dark) & 3-Tier Font Size (md/lg/xl)
  // ---------------------------------------------------------------------------

  let toastTimer = null;
  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2400);
  }

  function applyTheme(theme) {
    const valid = theme === "light" || theme === "dark" ? theme : "sepia";
    document.documentElement.setAttribute("data-theme", valid);
    try { localStorage.setItem(THEME_KEY, valid); } catch {}
    document.querySelectorAll("[data-set-theme]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-set-theme") === valid);
    });
    // Re-render active Mermaid diagram if reader is open so colors match theme
    if (!$("reader-page").classList.contains("hidden") && state.readerMode === "single" && state.currentConvIndex >= 0) {
      const conv = state.filtered[state.currentConvIndex];
      if (hasEnriched(conv)) renderMermaidInside($("reader-alchemy-host"), conv.enriched_data.mermaid_diagram);
    }
  }

  function applyFontSize(sz) {
    const valid = sz === "lg" || sz === "xl" ? sz : "md";
    document.documentElement.setAttribute("data-fontsize", valid);
    try { localStorage.setItem(FONTSIZE_KEY, valid); } catch {}
    document.querySelectorAll("[data-set-fontsize]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-set-fontsize") === valid);
    });
  }

  function initThemeAndTypography() {
    const curTheme = document.documentElement.getAttribute("data-theme") || "sepia";
    const curSize = document.documentElement.getAttribute("data-fontsize") || "md";
    applyTheme(curTheme);
    applyFontSize(curSize);

    document.querySelectorAll("[data-set-theme]").forEach((btn) => {
      btn.addEventListener("click", () => applyTheme(btn.getAttribute("data-set-theme")));
    });
    document.querySelectorAll("[data-set-fontsize]").forEach((btn) => {
      btn.addEventListener("click", () => applyFontSize(btn.getAttribute("data-set-fontsize")));
    });
  }

  // ---------------------------------------------------------------------------
  // Load & Unlock Flow
  // ---------------------------------------------------------------------------

  async function loadPublicData() {
    const cacheBust = `?v=${Date.now()}`;
    const [mRes, eRes] = await Promise.all([
      fetch(`data/manifest.json${cacheBust}`),
      fetch(`data/archive.enc.json${cacheBust}`),
    ]);
    if (!mRes.ok || !eRes.ok) throw new Error("無法載入加密資料檔，請稍後重新整理。");
    state.manifest = await mRes.json();
    state.envelope = await eRes.json();

    const stats = state.manifest.stats || {};
    $("topbar-updated").textContent = (state.manifest.updated_at_display || "已同步").replace(" (UTC+8)", "");
    $("vault-total-convs").textContent = String(stats.total_conversations ?? "0");
    $("vault-total-turns").textContent = String(stats.total_turns ?? "0");
    const enrichedCnt = stats.enriched_conversations || 0;
    $("vault-active-days").textContent = `${stats.active_days ?? "0"} 天 / ${enrichedCnt} 煉金`;
    const dr = stats.date_range || {};
    $("vault-date-range").textContent = dr.earliest && dr.latest ? `${dr.earliest.slice(0, 7)} → ${dr.latest.slice(0, 7)}` : "—";
  }

  async function unlockWithPassword(password, rememberSession) {
    const errEl = $("vault-error");
    const btn = $("btn-unlock");
    errEl.classList.add("hidden");
    btn.disabled = true;
    btn.textContent = "本機端 AES-256-GCM 解密中…";

    try {
      const decrypted = await decryptArchiveEnvelope(state.envelope, password);
      state.archive = decrypted;
      state.conversations = Array.isArray(decrypted.conversations) ? decrypted.conversations : [];
      if (rememberSession) sessionStorage.setItem(SESSION_PW_KEY, password);
      else sessionStorage.removeItem(SESSION_PW_KEY);
      enterWorkspace();
      showToast(`已解鎖 ${state.conversations.length} 筆對話紀錄`);
    } catch {
      sessionStorage.removeItem(SESSION_PW_KEY);
      errEl.textContent = "密碼錯誤或密文驗證失敗，請重新確認密碼。";
      errEl.classList.remove("hidden");
      const card = document.querySelector(".vault-card");
      card.classList.remove("shake");
      void card.offsetWidth;
      card.classList.add("shake");
      $("unlock-password").select();
    } finally {
      btn.disabled = false;
      btn.textContent = "解鎖並開啟精裝閱讀庫";
    }
  }

  function lockVault() {
    state.archive = null;
    state.conversations = [];
    state.filtered = [];
    sessionStorage.removeItem(SESSION_PW_KEY);
    closeReader();
    $("workspace").classList.add("hidden");
    ["inline-kpis", "btn-toggle-cloud", "btn-toggle-heatmap", "btn-export-md", "btn-change-pw", "btn-lock"].forEach((id) =>
      $(id).classList.add("hidden")
    );
    $("vault-screen").classList.remove("hidden");
    $("unlock-password").value = "";
    $("unlock-password").focus();
    showToast("已安全上鎖");
  }

  // ---------------------------------------------------------------------------
  // Workspace, Period Selector, Topic Word Cloud & Heatmap
  // ---------------------------------------------------------------------------

  function enterWorkspace() {
    $("vault-screen").classList.add("hidden");
    $("workspace").classList.remove("hidden");
    ["inline-kpis", "btn-toggle-cloud", "btn-toggle-heatmap", "btn-export-md", "btn-change-pw", "btn-lock"].forEach((id) =>
      $(id).classList.remove("hidden")
    );
    $("btn-toggle-cloud").classList.add("active-toggle");

    const convs = state.conversations;
    const totalTurns = convs.reduce((acc, c) => acc + (c.turn_count || 0), 0);
    const agyCount = convs.filter((c) => c.source === "antigravity").length;
    const gemCount = convs.filter((c) => c.source !== "antigravity").length;
    const daysCount = new Set(convs.map((c) => c.date).filter(Boolean)).size;
    const enrichedCount = convs.filter(hasEnriched).length;

    $("kpi-total").textContent = String(convs.length);
    $("kpi-turns").textContent = String(totalTurns);
    $("kpi-days").textContent = String(daysCount);
    $("kpi-agy").textContent = String(agyCount);
    $("kpi-gem").textContent = String(gemCount);
    if (enrichedCount > 0) {
      $("kpi-enriched").textContent = String(enrichedCount);
      $("kpi-enriched-wrap").classList.remove("hidden");
    }

    populateCategoryDropdown();
    rebuildPeriodSelector();
    renderHeatmap();
    applyFiltersAndRender();
  }

  function populateCategoryDropdown() {
    const cats = new Map();
    for (const c of state.conversations) cats.set(c.category, (cats.get(c.category) || 0) + 1);
    const sel = $("filter-category");
    sel.innerHTML = '<option value="all">全部分類</option>';
    [...cats.entries()]
      .sort((a, b) => b[1] - a[1])
      .forEach(([k, v]) => {
        const opt = document.createElement("option");
        opt.value = k;
        opt.textContent = `${k} (${v})`;
        sel.appendChild(opt);
      });
  }

  function rebuildPeriodSelector() {
    const gran = state.periodGranularity;
    const navEl = $("period-nav");
    const sel = $("period-select");
    if (gran === "all") {
      navEl.classList.add("hidden");
      state.periodValue = "all";
      state.availablePeriods = [];
      return;
    }
    const counts = new Map();
    for (const c of state.conversations) {
      const k = getConvPeriodKey(c, gran);
      if (k && k !== "unknown") counts.set(k, (counts.get(k) || 0) + 1);
    }
    const sortedKeys = [...counts.keys()].sort((a, b) => b.localeCompare(a));
    state.availablePeriods = sortedKeys;
    sel.innerHTML = "";
    sortedKeys.forEach((k) => {
      const opt = document.createElement("option");
      opt.value = k;
      opt.textContent = `${formatPeriodLabel(gran, k)} (${counts.get(k)} 筆)`;
      sel.appendChild(opt);
    });
    if (!sortedKeys.includes(state.periodValue)) state.periodValue = sortedKeys[0] || "all";
    sel.value = state.periodValue;
    navEl.classList.remove("hidden");
    syncPeriodNavButtons();
  }

  function syncPeriodNavButtons() {
    const idx = state.availablePeriods.indexOf(state.periodValue);
    $("btn-period-next").disabled = idx <= 0;
    $("btn-period-prev").disabled = idx < 0 || idx >= state.availablePeriods.length - 1;
  }

  function renderTopicWordCloud(baseList) {
    const box = $("wordcloud-box");
    const lbl = $("cloud-period-label");
    const periodText = state.selectedDate
      ? `日期 ${state.selectedDate}`
      : formatPeriodLabel(state.periodGranularity, state.periodValue);

    lbl.textContent = `${periodText} · 共 ${baseList.length} 筆對話 · 點選主題即時篩選`;
    box.innerHTML = "";

    const counts = new Map();
    for (const c of baseList) {
      const topics = Array.isArray(c.topics) && c.topics.length ? c.topics : [c.category].filter(Boolean);
      const seen = new Set();
      for (const t of topics) {
        if (!t || seen.has(t)) continue;
        seen.add(t);
        counts.set(t, (counts.get(t) || 0) + 1);
      }
    }

    const sorted = [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 36);
    if (!sorted.length) {
      box.innerHTML = '<span class="panel-caption">此時間段尚無主題詞資料</span>';
      return;
    }

    const maxCnt = sorted[0][1];
    const minCnt = sorted[sorted.length - 1][1];
    const span = Math.max(1, maxCnt - minCnt);
    const arranged = [];
    sorted.forEach((entry, i) => {
      if (i % 2 === 0) arranged.push(entry);
      else arranged.unshift(entry);
    });

    const frag = document.createDocumentFragment();
    arranged.forEach(([topic, cnt], idx) => {
      const ratio = (cnt - minCnt) / span;
      const fontSizeRem = (0.78 + Math.pow(ratio, 0.72) * 1.05).toFixed(2);
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `wc-word wc-c${idx % 6}${state.selectedTopic === topic ? " active" : ""}`;
      btn.style.fontSize = `${fontSizeRem}rem`;
      btn.title = `${topic}：${cnt} 筆對話`;
      btn.innerHTML = `<span>${escapeHtml(topic)}</span><span class="wc-count">${cnt}</span>`;
      btn.addEventListener("click", () => {
        state.selectedTopic = state.selectedTopic === topic ? null : topic;
        applyFiltersAndRender();
      });
      frag.appendChild(btn);
    });
    box.appendChild(frag);
  }

  function renderHeatmap() {
    const grid = $("heatmap-grid");
    grid.innerHTML = "";
    const dateCounts = {};
    for (const c of state.conversations) dateCounts[c.date] = (dateCounts[c.date] || 0) + 1;
    const sortedMonths = [...new Set(state.conversations.map((c) => c.month).filter(Boolean))].sort();
    for (const ym of sortedMonths) {
      const [y, m] = ym.split("-").map(Number);
      const daysInMonth = new Date(y, m, 0).getDate();
      const firstDow = new Date(y, m - 1, 1).getDay();
      const mWrap = document.createElement("div");
      mWrap.className = "hm-month";
      mWrap.innerHTML = `<div class="hm-month-label">${ym}</div>`;
      const daysGrid = document.createElement("div");
      daysGrid.className = "hm-days";
      for (let pad = 0; pad < firstDow; pad++) {
        const sp = document.createElement("span");
        sp.className = "cell";
        sp.style.visibility = "hidden";
        daysGrid.appendChild(sp);
      }
      for (let d = 1; d <= daysInMonth; d++) {
        const iso = `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
        const cnt = dateCounts[iso] || 0;
        const lv = cnt === 0 ? 0 : cnt === 1 ? 1 : cnt === 2 ? 2 : cnt <= 4 ? 3 : 4;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `cell lv${lv}${state.selectedDate === iso ? " selected" : ""}`;
        btn.title = `${iso}：${cnt} 筆對話`;
        btn.addEventListener("click", () => {
          state.selectedDate = state.selectedDate === iso ? null : iso;
          renderHeatmap();
          applyFiltersAndRender();
        });
        daysGrid.appendChild(btn);
      }
      mWrap.appendChild(daysGrid);
      grid.appendChild(mWrap);
    }
  }

  function applyFiltersAndRender() {
    const q = state.query.trim().toLowerCase();
    const baseList = state.conversations.filter((c) => {
      if (state.source !== "all" && c.source !== state.source) return false;
      if (state.category !== "all" && c.category !== state.category) return false;
      if (state.slot !== "all" && c.time_slot !== state.slot) return false;
      if (state.onlyLinks && !(c.links && c.links.length)) return false;
      if (state.onlyEnriched && !hasEnriched(c)) return false;
      if (state.selectedDate && c.date !== state.selectedDate) return false;
      if (state.periodGranularity !== "all" && state.periodValue !== "all") {
        if (getConvPeriodKey(c, state.periodGranularity) !== state.periodValue) return false;
      }
      if (q) {
        const ed = c.enriched_data || {};
        const metaMatch =
          (c.title || "").toLowerCase().includes(q) ||
          (c.project || "").toLowerCase().includes(q) ||
          (c.category || "").toLowerCase().includes(q) ||
          (c.summary || "").toLowerCase().includes(q) ||
          (c.date || "").includes(q) ||
          (ed.score && (ed.score.comment || "").toLowerCase().includes(q)) ||
          (c.topics || []).some((t) => t.toLowerCase().includes(q)) ||
          (c.links || []).some((l) => (l.url + " " + l.label + " " + l.site).toLowerCase().includes(q));
        if (metaMatch) return true;
        return (c.messages || []).some((m) => (m.text || "").toLowerCase().includes(q));
      }
      return true;
    });

    renderTopicWordCloud(baseList);

    let list = state.selectedTopic
      ? baseList.filter((c) => (c.topics || []).includes(state.selectedTopic) || c.category === state.selectedTopic)
      : baseList.slice();

    if (state.sort === "oldest") {
      list.sort((a, b) => (a.updated_at || "").localeCompare(b.updated_at || ""));
    } else if (state.sort === "turns") {
      list.sort((a, b) => (b.turn_count || 0) - (a.turn_count || 0) || (b.updated_at || "").localeCompare(a.updated_at || ""));
    } else if (state.sort === "score") {
      const getSc = (x) => (hasEnriched(x) ? Number(x.enriched_data.score.value) : -1);
      list.sort((a, b) => getSc(b) - getSc(a) || (b.updated_at || "").localeCompare(a.updated_at || ""));
    } else {
      list.sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""));
    }

    state.filtered = list;
    state.renderLimit = 80;

    const hasFilter =
      state.source !== "all" || state.category !== "all" || state.slot !== "all" ||
      state.onlyLinks || state.onlyEnriched || state.periodGranularity !== "all" ||
      Boolean(state.selectedTopic) || Boolean(state.selectedDate) || Boolean(q);

    $("btn-reset-filters").classList.toggle("hidden", !hasFilter);
    $("result-summary").textContent = `顯示 ${list.length} / ${state.conversations.length} 筆對話`;

    const tChip = $("active-topic-chip");
    if (state.selectedTopic) { tChip.textContent = `主題：${state.selectedTopic} ✕`; tChip.classList.remove("hidden"); }
    else tChip.classList.add("hidden");

    const dChip = $("active-date-chip");
    if (state.selectedDate) { dChip.textContent = `日期：${state.selectedDate} ✕`; dChip.classList.remove("hidden"); }
    else dChip.classList.add("hidden");

    renderArchiveList(list);
  }

  function formatDateZh(isoDate) {
    const [y, m, d] = isoDate.split("-");
    return `${y} 年 ${Number(m)} 月 ${Number(d)} 日`;
  }

  function renderArchiveList(list) {
    const container = $("archive-content");
    container.innerHTML = "";
    if (!list.length) {
      container.innerHTML = '<div class="empty-state"><p>此時間段或條件下尚無符合的對話紀錄，請嘗試切換期間或重設篩選。</p></div>';
      return;
    }

    const visible = list.slice(0, state.renderLimit || 80);
    const groups = new Map();
    for (const c of visible) {
      let key, title, badge, isDay = false;
      if (state.view === "monthly") {
        key = c.month || "未分類月份";
        const [y, m] = key.split("-");
        title = y && m ? `${y} 年 ${Number(m)} 月` : key;
        badge = "月份";
      } else if (state.view === "project") {
        key = c.project || "未分類專案";
        title = key;
        badge = c.category || "專案";
      } else {
        key = c.date || "未知日期";
        title = formatDateZh(key);
        badge = c.weekday || "";
        isDay = true;
      }
      if (!groups.has(key)) groups.set(key, { key, title, badge, isDay, items: [] });
      groups.get(key).items.push(c);
    }

    const frag = document.createDocumentFragment();
    groups.forEach((grp) => {
      const sec = document.createElement("section");
      sec.className = "group-section";

      const hdr = document.createElement("div");
      hdr.className = "group-header";
      const allDayCount = grp.isDay ? list.filter((x) => x.date === grp.key).length : grp.items.length;

      hdr.innerHTML = `
        <h2 class="group-title">
          <span>${escapeHtml(grp.title)}</span>
          ${grp.badge ? `<span class="group-weekday">${escapeHtml(grp.badge)}</span>` : ""}
        </h2>
        <div class="group-right">
          <span class="group-count">${allDayCount} 筆對話</span>
          ${grp.isDay ? `<button type="button" class="btn btn-xs btn-outline btn-open-day" data-day="${escapeHtml(grp.key)}">📖 全頁閱讀當日全部</button>` : ""}
        </div>
      `;
      const openDayBtn = hdr.querySelector(".btn-open-day");
      if (openDayBtn) {
        openDayBtn.addEventListener("click", () => {
          openDailyFullPage(grp.key, list.filter((x) => x.date === grp.key));
        });
      }
      sec.appendChild(hdr);

      const listEl = document.createElement("div");
      listEl.className = "timeline-list";

      grp.items.forEach((conv) => {
        const globalIdx = state.filtered.indexOf(conv);
        const enriched = hasEnriched(conv);
        const card = document.createElement("article");
        card.className = `conv-card${enriched ? " has-alchemy" : ""}`;
        card.tabIndex = 0;
        card.setAttribute("role", "button");

        const timeLabel = state.view === "timeline" ? conv.time : `${conv.date} ${conv.time}`;
        const alchemyBadge = enriched
          ? `<span class="tag tag-alchemy" title="${escapeHtml(conv.enriched_data.score.comment || "")}">🧪 煉金 ${conv.enriched_data.score.value}/10</span>`
          : "";
        const linkBadge = conv.links && conv.links.length
          ? `<span class="tag tag-link">🔗 ${escapeHtml(conv.links[0].site)}${conv.links.length > 1 ? ` +${conv.links.length - 1}` : ""}</span>`
          : "";
        const topicHtml = (conv.topics || []).slice(0, 4)
          .map((t) => `<button type="button" class="topic-chip" data-topic="${escapeHtml(t)}">#${escapeHtml(t)}</button>`)
          .join("");
        const previewText = enriched && conv.enriched_data.score.comment
          ? `【煉金短評】${conv.enriched_data.score.comment} — ${conv.summary || ""}`
          : (conv.summary || "");

        card.innerHTML = `
          <div class="conv-top">
            <div class="conv-badges">
              <span class="tag tag-time">${escapeHtml(timeLabel)}</span>
              <span class="tag tag-src-${escapeHtml(conv.source)}">${escapeHtml(conv.source_label)}</span>
              <span class="tag tag-cat">${escapeHtml(conv.category)}</span>
              ${alchemyBadge}
              ${linkBadge}
            </div>
            <span class="conv-turns">${conv.turn_count || 0} 輪 · ${escapeHtml(conv.time_slot || "")}</span>
          </div>
          <h3 class="conv-title">${highlightQuery(conv.title, state.query)}</h3>
          <p class="conv-summary">${highlightQuery(previewText, state.query)}</p>
          ${topicHtml ? `<div class="conv-topics">${topicHtml}</div>` : ""}
        `;

        card.querySelectorAll(".topic-chip").forEach((chip) => {
          chip.addEventListener("click", (e) => {
            e.stopPropagation();
            const t = chip.getAttribute("data-topic");
            state.selectedTopic = state.selectedTopic === t ? null : t;
            applyFiltersAndRender();
          });
        });

        const open = () => openFullPageReader(globalIdx);
        card.addEventListener("click", open);
        card.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); }
        });
        listEl.appendChild(card);
      });

      sec.appendChild(listEl);
      frag.appendChild(sec);
    });

    if (list.length > visible.length) {
      const moreWrap = document.createElement("div");
      moreWrap.style.textAlign = "center";
      moreWrap.style.padding = "18px 0 6px";
      const btnMore = document.createElement("button");
      btnMore.type = "button";
      btnMore.className = "btn btn-outline";
      btnMore.textContent = `載入更多對話紀錄（尚餘 ${list.length - visible.length} 筆）`;
      btnMore.addEventListener("click", () => {
        state.renderLimit = (state.renderLimit || 80) + 100;
        renderArchiveList(list);
      });
      moreWrap.appendChild(btnMore);
      frag.appendChild(moreWrap);
    }
    container.appendChild(frag);
  }

  // ---------------------------------------------------------------------------
  // AI Knowledge Alchemy Bookplate & Live Mermaid Renderer
  // ---------------------------------------------------------------------------

  async function renderMermaidInside(hostEl, diagramCode) {
    if (!hostEl || !diagramCode) return;
    const svgBox = hostEl.querySelector(".mermaid-svg-box");
    if (!svgBox) return;

    if (typeof window.mermaid === "undefined") {
      svgBox.innerHTML = `<pre class="mermaid-raw-pre">${escapeHtml(diagramCode)}</pre>`;
      return;
    }

    const theme = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "neutral";
    try {
      window.mermaid.initialize({
        startOnLoad: false,
        theme,
        securityLevel: "strict",
        fontFamily: '"Noto Sans TC", sans-serif',
      });
      const uid = `mmd_${Date.now()}_${Math.floor(Math.random() * 10000)}`;
      const { svg } = await window.mermaid.render(uid, diagramCode);
      svgBox.innerHTML = svg;
    } catch {
      svgBox.innerHTML = `<pre class="mermaid-raw-pre">${escapeHtml(diagramCode)}</pre>`;
    }
  }

  function renderAlchemyBookplate(conv, hostEl) {
    hostEl.innerHTML = "";
    if (!hasEnriched(conv)) return false;

    const ed = conv.enriched_data;
    const sc = ed.score || { value: 7, comment: "" };
    const ev = ed.evidence_audit || {};
    const lc = ed.logic_chain || {};
    const tbl = ed.comparison_table || {};
    const t3 = ed.thinking_3d || {};
    const acts = Array.isArray(ed.micro_actions) ? ed.micro_actions : [];

    const mkList = (arr) => (arr || []).map((x) => `<li>${escapeHtml(x)}</li>`).join("");

    const tblHtml = tbl.headers && tbl.headers.length && tbl.rows && tbl.rows.length
      ? `
        <div class="alchemy-block">
          <h3 class="alchemy-sec-title">📊 ${escapeHtml(tbl.title || "結構化比較表")}</h3>
          <div class="alchemy-table-wrap">
            <table class="alchemy-table">
              <thead><tr>${tbl.headers.map((h) => `<th>${escapeHtml(h)}</th>`).join("")}</tr></thead>
              <tbody>${tbl.rows.map((row) => `<tr>${row.map((cell) => `<td>${escapeHtml(cell)}</td>`).join("")}</tr>`).join("")}</tbody>
            </table>
          </div>
        </div>`
      : "";

    const mermaidHtml = ed.mermaid_diagram
      ? `
        <div class="alchemy-block">
          <h3 class="alchemy-sec-title">
            <span>🗺️ 結構邏輯圖（Mermaid）</span>
            <button type="button" class="btn btn-xs btn-ghost btn-toggle-mmd-raw">檢視原始語法</button>
          </h3>
          <div class="mermaid-shell">
            <div class="mermaid-svg-box"><span class="panel-caption">圖表渲染中…</span></div>
            <pre class="mermaid-raw-pre hidden">${escapeHtml(ed.mermaid_diagram)}</pre>
          </div>
        </div>`
      : "";

    const actionsHtml = acts.length
      ? `
        <div class="alchemy-block">
          <h3 class="alchemy-sec-title">⚡ 生活微行動清單（可點擊勾選追蹤）</h3>
          <ul class="micro-actions-list">
            ${acts.map((act, idx) => {
              const key = `${ACTION_CHECK_PREFIX}${conv.id}_${idx}`;
              const checked = (() => { try { return localStorage.getItem(key) === "1"; } catch { return false; } })();
              return `
                <li>
                  <label class="micro-action-item${checked ? " checked" : ""}">
                    <input type="checkbox" data-act-key="${escapeHtml(key)}" ${checked ? "checked" : ""} />
                    <span>${escapeHtml(act)}</span>
                  </label>
                </li>`;
            }).join("")}
          </ul>
        </div>`
      : "";

    hostEl.innerHTML = `
      <section class="alchemy-bookplate" id="alchemy-section" aria-label="AI 知識煉金手札">
        <div class="alchemy-header">
          <div class="alchemy-title-group">
            <div class="score-ring" title="AI 知識價值評分 ${sc.value}/10">
              <strong>${escapeHtml(sc.value)}</strong>
              <span>/ 10</span>
            </div>
            <div>
              <div class="alchemy-eyebrow">🧪 AI 知識煉金手札 · KNOWLEDGE ALCHEMY</div>
              <p class="alchemy-comment">${escapeHtml(sc.comment || "")}</p>
            </div>
          </div>
          <span class="alchemy-model-tag">${escapeHtml(ed.model || "gemini-3.5-flash-lite")}</span>
        </div>

        <div class="alchemy-block">
          <h3 class="alchemy-sec-title">🔍 三維證據稽核（客觀事實／主觀推論／潛在盲點）</h3>
          <div class="audit-grid">
            <div class="audit-col col-facts"><h4>✅ 客觀事實</h4><ul>${mkList(ev.facts)}</ul></div>
            <div class="audit-col col-inferences"><h4>💭 主觀推論</h4><ul>${mkList(ev.inferences)}</ul></div>
            <div class="audit-col col-blinds"><h4>⚠️ 潛在盲點</h4><ul>${mkList(ev.blind_spots)}</ul></div>
          </div>
        </div>

        <div class="alchemy-block">
          <h3 class="alchemy-sec-title">🔗 邏輯推理鏈（前提 → 證據 → 推理 → 結論）</h3>
          <div class="logic-chain">
            <div class="logic-step"><span class="logic-step-lbl">01 前提 PREMISE</span><p>${escapeHtml(lc.premise || "")}</p></div>
            <div class="logic-step"><span class="logic-step-lbl">02 依據 EVIDENCE</span><p>${escapeHtml(lc.evidence || "")}</p></div>
            <div class="logic-step"><span class="logic-step-lbl">03 推理 REASONING</span><p>${escapeHtml(lc.reasoning || "")}</p></div>
            <div class="logic-step"><span class="logic-step-lbl">04 結論 CONCLUSION</span><p>${escapeHtml(lc.conclusion || "")}</p></div>
          </div>
        </div>

        ${tblHtml}
        ${mermaidHtml}

        <div class="alchemy-block">
          <h3 class="alchemy-sec-title">🧭 立體思維透視（高度／廣度／深度）</h3>
          <div class="thinking-grid">
            <div class="thinking-card"><h4>🏔️ 高度 · 戰略格局</h4><p>${escapeHtml(t3.altitude || "")}</p></div>
            <div class="thinking-card"><h4>🌐 廣度 · 跨界連結</h4><p>${escapeHtml(t3.breadth || "")}</p></div>
            <div class="thinking-card"><h4>🔬 深度 · 本質拆解</h4><p>${escapeHtml(t3.depth || "")}</p></div>
          </div>
        </div>

        ${actionsHtml}
      </section>
      <h3 class="section-transcript-label" id="transcript-start">💬 原始完整對話逐字紀錄</h3>
    `;

    // Wire micro-action checkboxes
    hostEl.querySelectorAll("[data-act-key]").forEach((chk) => {
      chk.addEventListener("change", () => {
        const k = chk.getAttribute("data-act-key");
        chk.closest(".micro-action-item").classList.toggle("checked", chk.checked);
        try { localStorage.setItem(k, chk.checked ? "1" : "0"); } catch {}
      });
    });

    // Wire Mermaid raw toggle
    const rawBtn = hostEl.querySelector(".btn-toggle-mmd-raw");
    if (rawBtn) {
      rawBtn.addEventListener("click", () => {
        const pre = hostEl.querySelector(".mermaid-raw-pre");
        const isHidden = pre.classList.toggle("hidden");
        rawBtn.textContent = isHidden ? "檢視原始語法" : "隱藏原始語法";
      });
    }

    if (ed.mermaid_diagram) {
      renderMermaidInside(hostEl, ed.mermaid_diagram);
    }
    return true;
  }

  // ---------------------------------------------------------------------------
  // True Full-Page Hardcover E-Book Reader (Single + Entire Day Continuous Mode)
  // ---------------------------------------------------------------------------

  function renderTurnCard(m, turnNum, sourceLabel, fallbackTime, anchorId) {
    const card = document.createElement("div");
    card.className = `turn-card ${m.role === "user" ? "turn-user" : "turn-assistant"}`;
    card.id = anchorId;
    const roleLabel = m.role === "user" ? "我的提問" : `${sourceLabel} 回覆`;
    const { html, codeBlocks } = renderMarkdown(m.text);

    card.innerHTML = `
      <div class="turn-head">
        <span class="turn-role">#${turnNum} · ${escapeHtml(roleLabel)}</span>
        <span class="turn-time">${escapeHtml(m.time || fallbackTime || "")}</span>
      </div>
      <div class="md-content">${html}</div>
    `;

    card.querySelectorAll(".code-copy-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const blk = codeBlocks[Number(btn.getAttribute("data-copy-code"))];
        if (blk) navigator.clipboard.writeText(blk.code).then(() => showToast("已複製程式碼"));
      });
    });
    return card;
  }

  function populateSidebarLinksAndTopics(links, topics) {
    const linkSec = $("sidebar-links-sec");
    const linkList = $("sidebar-links");
    linkList.innerHTML = "";
    if (links && links.length) {
      links.forEach((lk) => {
        const li = document.createElement("li");
        const label = lk.label || lk.domain || lk.url;
        li.innerHTML = `<a href="${escapeHtml(lk.url)}" target="_blank" rel="noopener noreferrer"><span class="sidebar-link-site">${escapeHtml(lk.site || lk.domain)}</span>${escapeHtml(label)} ↗</a>`;
        linkList.appendChild(li);
      });
      linkSec.classList.remove("hidden");
    } else {
      linkSec.classList.add("hidden");
    }

    const topicSec = $("sidebar-topics-sec");
    const topicBox = $("sidebar-topics");
    topicBox.innerHTML = "";
    if (topics && topics.length) {
      topics.forEach((t) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "topic-chip";
        btn.textContent = `#${t}`;
        btn.addEventListener("click", () => {
          closeReader();
          state.selectedTopic = t;
          applyFiltersAndRender();
        });
        topicBox.appendChild(btn);
      });
      topicSec.classList.remove("hidden");
    } else {
      topicSec.classList.add("hidden");
    }
  }

  function openFullPageReader(idx) {
    if (idx < 0 || idx >= state.filtered.length) return;
    state.readerMode = "single";
    state.currentConvIndex = idx;
    const conv = state.filtered[idx];

    $("reader-nav-group").classList.remove("hidden");
    $("reader-crumb").textContent = `${idx + 1} / ${state.filtered.length} · ${conv.date} ${conv.time}`;

    $("reader-badges").innerHTML = `
      <span class="tag tag-src-${escapeHtml(conv.source)}">${escapeHtml(conv.source_label)}</span>
      <span class="tag tag-cat">${escapeHtml(conv.category)}</span>
      <span class="tag tag-time">${escapeHtml(conv.project)}</span>
      ${hasEnriched(conv) ? `<span class="tag tag-alchemy">🧪 AI 煉金 ${conv.enriched_data.score.value}/10</span>` : ""}
    `;
    $("reader-title").textContent = conv.title;

    const metaParts = [
      `${conv.date} (${conv.weekday}) ${conv.time} UTC+8`,
      `時段：${conv.time_slot}`,
      `共 ${conv.turn_count || 0} 輪問答`,
    ];
    if (conv.sub_conversations > 0) metaParts.push(`含 ${conv.sub_conversations} 個子任務`);
    let metaHtml = metaParts.map((m) => `<span>${escapeHtml(m)}</span>`).join("");
    if (conv.drive_url) {
      const lbl = conv.drive_url.includes("gemini.google.com") ? "開啟原始 Gemini 對話 ↗" : "開啟原始 Google 文件 ↗";
      metaHtml += `<a href="${escapeHtml(conv.drive_url)}" target="_blank" rel="noopener noreferrer">${lbl}</a>`;
    }
    $("reader-meta").innerHTML = metaHtml;

    populateSidebarLinksAndTopics(conv.links || [], conv.topics || []);

    const hasBookplate = renderAlchemyBookplate(conv, $("reader-alchemy-host"));
    const bodyEl = $("reader-body");
    const tocEl = $("sidebar-toc");
    $("sidebar-toc-heading").textContent = "📑 閱讀快速跳轉";
    bodyEl.innerHTML = "";
    tocEl.innerHTML = "";

    if (hasBookplate) {
      const liA = document.createElement("li");
      const btnA = document.createElement("button");
      btnA.type = "button";
      btnA.className = "toc-btn toc-alchemy";
      btnA.textContent = `🧪 AI 知識煉金手札 (${conv.enriched_data.score.value}/10)`;
      btnA.addEventListener("click", () => {
        $("alchemy-section").scrollIntoView({ behavior: "smooth", block: "start" });
        $("reader-sidebar").classList.remove("mobile-open");
      });
      liA.appendChild(btnA);
      tocEl.appendChild(liA);
    }

    const msgs = conv.messages && conv.messages.length ? conv.messages : [
      { role: "assistant", time: conv.time, text: conv.summary || "（此對話僅含摘要）" },
    ];

    msgs.forEach((m, mIdx) => {
      const anchor = `turn-${mIdx}`;
      bodyEl.appendChild(renderTurnCard(m, mIdx + 1, conv.source_label, conv.time, anchor));
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "toc-btn";
      const snippet = (m.text || "").replace(/\s+/g, " ").slice(0, 34);
      btn.textContent = `${m.role === "user" ? "❓" : "✦"} #${mIdx + 1} ${snippet}`;
      btn.addEventListener("click", () => {
        const target = $(anchor);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
        $("reader-sidebar").classList.remove("mobile-open");
      });
      li.appendChild(btn);
      tocEl.appendChild(li);
    });

    $("btn-prev-conv").disabled = idx <= 0;
    $("btn-next-conv").disabled = idx >= state.filtered.length - 1;

    $("reader-page").classList.remove("hidden");
    $("reader-canvas").scrollTop = 0;
    document.body.style.overflow = "hidden";
  }

  function openDailyFullPage(isoDate, dayConvs) {
    if (!dayConvs || !dayConvs.length) return;
    state.readerMode = "daily";
    state.readerDayDate = isoDate;
    const ordered = dayConvs.slice().sort((a, b) => (a.updated_at || "").localeCompare(b.updated_at || ""));
    state.readerDayConvs = ordered;

    $("reader-nav-group").classList.add("hidden");
    $("reader-alchemy-host").innerHTML = "";
    $("reader-crumb").textContent = `當日全頁連續閱讀 · ${isoDate} · 共 ${ordered.length} 篇`;

    const totalTurns = ordered.reduce((acc, c) => acc + (c.turn_count || 0), 0);
    const weekday = ordered[0].weekday || "";
    $("reader-badges").innerHTML = `<span class="tag tag-src-takeout">當日完整合輯</span><span class="tag tag-time">${escapeHtml(isoDate)} ${escapeHtml(weekday)}</span>`;
    $("reader-title").textContent = `${formatDateZh(isoDate)}（${weekday}）全部 Gemini 對話紀錄`;
    $("reader-meta").innerHTML = `<span>共 ${ordered.length} 篇對話</span><span>合計 ${totalTurns} 輪問答</span>`;

    const allLinksMap = new Map();
    const allTopicsSet = new Set();
    ordered.forEach((c) => {
      (c.links || []).forEach((lk) => { if (!allLinksMap.has(lk.url)) allLinksMap.set(lk.url, lk); });
      (c.topics || []).forEach((t) => allTopicsSet.add(t));
    });
    populateSidebarLinksAndTopics([...allLinksMap.values()].slice(0, 20), [...allTopicsSet].slice(0, 14));

    const bodyEl = $("reader-body");
    const tocEl = $("sidebar-toc");
    $("sidebar-toc-heading").textContent = `📑 當日 ${ordered.length} 篇對話目錄`;
    bodyEl.innerHTML = "";
    tocEl.innerHTML = "";

    ordered.forEach((conv, cIdx) => {
      const convAnchor = `day-conv-${cIdx}`;
      const divider = document.createElement("div");
      divider.className = "daily-conv-divider";
      divider.id = convAnchor;
      divider.innerHTML = `
        <h2>${cIdx + 1}. ${escapeHtml(conv.title)}${hasEnriched(conv) ? ` <span class="tag tag-alchemy">🧪 ${conv.enriched_data.score.value}/10</span>` : ""}</h2>
        <div class="daily-conv-sub">${escapeHtml(conv.time)} · ${escapeHtml(conv.source_label)} · ${escapeHtml(conv.category)} · ${conv.turn_count || 0} 輪</div>
      `;
      bodyEl.appendChild(divider);

      if (hasEnriched(conv)) {
        const miniHost = document.createElement("div");
        renderAlchemyBookplate(conv, miniHost);
        bodyEl.appendChild(miniHost);
      }

      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "toc-btn toc-day-conv";
      btn.textContent = `${conv.time}｜${conv.title}`;
      btn.addEventListener("click", () => {
        const el = $(convAnchor);
        if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
        $("reader-sidebar").classList.remove("mobile-open");
      });
      li.appendChild(btn);
      tocEl.appendChild(li);

      const msgs = conv.messages && conv.messages.length ? conv.messages : [{ role: "assistant", time: conv.time, text: conv.summary || "" }];
      msgs.forEach((m, mIdx) => {
        bodyEl.appendChild(renderTurnCard(m, mIdx + 1, conv.source_label, conv.time, `day-${cIdx}-t-${mIdx}`));
      });
    });

    $("reader-page").classList.remove("hidden");
    $("reader-canvas").scrollTop = 0;
    document.body.style.overflow = "hidden";
  }

  function closeReader() {
    $("reader-page").classList.add("hidden");
    $("reader-sidebar").classList.remove("mobile-open");
    document.body.style.overflow = "";
    state.currentConvIndex = -1;
  }

  function conversationToMarkdown(conv) {
    const lines = [
      `# ${conv.title}`,
      "",
      `- **日期時間**：${conv.date} (${conv.weekday}) ${conv.time} (UTC+8)`,
      `- **來源**：${conv.source_label} ｜ **分類**：${conv.category}`,
      conv.topics && conv.topics.length ? `- **主題標籤**：${conv.topics.join("、")}` : "",
      "",
    ].filter((x) => x !== "");

    if (hasEnriched(conv)) {
      const ed = conv.enriched_data;
      lines.push(
        `## 🧪 AI 知識煉金（${ed.score.value}/10）`,
        "",
        `> ${ed.score.comment}`,
        "",
        `- **前提 → 依據 → 推理 → 結論**：${ed.logic_chain.premise} → ${ed.logic_chain.evidence} → ${ed.logic_chain.reasoning} → ${ed.logic_chain.conclusion}`,
        `- **高度**：${ed.thinking_3d.altitude}`,
        `- **廣度**：${ed.thinking_3d.breadth}`,
        `- **深度**：${ed.thinking_3d.depth}`,
        "",
        "### 生活微行動",
        ...(ed.micro_actions || []).map((a) => `- [ ] ${a}`),
        "",
        "```mermaid",
        ed.mermaid_diagram || "",
        "```",
        "",
        "---",
        ""
      );
    } else {
      lines.push("---", "");
    }

    for (const m of conv.messages || []) {
      const who = m.role === "user" ? "### 我的提問" : `### ${conv.source_label} 回覆`;
      lines.push(`${who}${m.time ? ` (${m.time})` : ""}`, "", m.text || "", "");
    }
    return lines.join("\n");
  }

  function getActiveReaderMarkdown() {
    if (state.readerMode === "daily") {
      return `# ${state.readerDayDate} 全部 Gemini 對話紀錄（共 ${state.readerDayConvs.length} 篇）\n\n` +
        state.readerDayConvs.map(conversationToMarkdown).join("\n\n---\n\n");
    }
    const conv = state.filtered[state.currentConvIndex];
    return conv ? conversationToMarkdown(conv) : "";
  }

  function downloadBlob(filename, content, mime = "text/markdown;charset=utf-8") {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  // ---------------------------------------------------------------------------
  // Event Wiring
  // ---------------------------------------------------------------------------

  function bindEvents() {
    $("btn-toggle-pw").addEventListener("click", () => {
      const inp = $("unlock-password");
      const show = inp.type === "password";
      inp.type = show ? "text" : "password";
      $("btn-toggle-pw").textContent = show ? "隱藏" : "顯示";
    });

    $("unlock-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const pw = $("unlock-password").value;
      if (pw) unlockWithPassword(pw, $("chk-remember-session").checked);
    });

    $("btn-lock").addEventListener("click", lockVault);

    const togglePanel = (panelId, btnId) => {
      const hidden = $(panelId).classList.toggle("hidden");
      $(btnId).classList.toggle("active-toggle", !hidden);
    };
    $("btn-toggle-cloud").addEventListener("click", () => togglePanel("wordcloud-panel", "btn-toggle-cloud"));
    $("btn-collapse-cloud").addEventListener("click", () => togglePanel("wordcloud-panel", "btn-toggle-cloud"));
    $("btn-toggle-heatmap").addEventListener("click", () => togglePanel("heatmap-panel", "btn-toggle-heatmap"));
    $("btn-collapse-heatmap").addEventListener("click", () => togglePanel("heatmap-panel", "btn-toggle-heatmap"));

    $("search-input").addEventListener("input", (e) => {
      state.query = e.target.value;
      $("btn-clear-search").classList.toggle("hidden", !state.query);
      applyFiltersAndRender();
    });
    $("btn-clear-search").addEventListener("click", () => {
      state.query = "";
      $("search-input").value = "";
      $("btn-clear-search").classList.add("hidden");
      applyFiltersAndRender();
    });

    document.querySelectorAll(".view-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll(".view-tab").forEach((t) => {
          t.classList.remove("active");
          t.setAttribute("aria-selected", "false");
        });
        tab.classList.add("active");
        tab.setAttribute("aria-selected", "true");
        state.view = tab.dataset.view;
        applyFiltersAndRender();
      });
    });

    document.querySelectorAll("#period-tabs .ptab").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll("#period-tabs .ptab").forEach((t) => t.classList.remove("active"));
        tab.classList.add("active");
        state.periodGranularity = tab.dataset.granularity;
        state.selectedDate = null;
        rebuildPeriodSelector();
        applyFiltersAndRender();
      });
    });

    $("period-select").addEventListener("change", (e) => {
      state.periodValue = e.target.value;
      syncPeriodNavButtons();
      applyFiltersAndRender();
    });
    $("btn-period-prev").addEventListener("click", () => {
      const idx = state.availablePeriods.indexOf(state.periodValue);
      if (idx >= 0 && idx < state.availablePeriods.length - 1) {
        state.periodValue = state.availablePeriods[idx + 1];
        $("period-select").value = state.periodValue;
        syncPeriodNavButtons();
        applyFiltersAndRender();
      }
    });
    $("btn-period-next").addEventListener("click", () => {
      const idx = state.availablePeriods.indexOf(state.periodValue);
      if (idx > 0) {
        state.periodValue = state.availablePeriods[idx - 1];
        $("period-select").value = state.periodValue;
        syncPeriodNavButtons();
        applyFiltersAndRender();
      }
    });

    document.querySelectorAll("#source-pills .pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        document.querySelectorAll("#source-pills .pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        state.source = pill.dataset.source;
        applyFiltersAndRender();
      });
    });

    $("filter-category").addEventListener("change", (e) => { state.category = e.target.value; applyFiltersAndRender(); });
    $("filter-slot").addEventListener("change", (e) => { state.slot = e.target.value; applyFiltersAndRender(); });
    $("sort-order").addEventListener("change", (e) => { state.sort = e.target.value; applyFiltersAndRender(); });
    $("chk-only-links").addEventListener("change", (e) => { state.onlyLinks = e.target.checked; applyFiltersAndRender(); });
    $("chk-only-enriched").addEventListener("change", (e) => { state.onlyEnriched = e.target.checked; applyFiltersAndRender(); });

    $("active-topic-chip").addEventListener("click", () => { state.selectedTopic = null; applyFiltersAndRender(); });
    $("active-date-chip").addEventListener("click", () => { state.selectedDate = null; renderHeatmap(); applyFiltersAndRender(); });

    $("btn-reset-filters").addEventListener("click", () => {
      state.source = "all"; state.category = "all"; state.slot = "all";
      state.onlyLinks = false; state.onlyEnriched = false;
      state.periodGranularity = "all"; state.periodValue = "all";
      state.selectedTopic = null; state.selectedDate = null; state.query = "";
      $("search-input").value = "";
      $("btn-clear-search").classList.add("hidden");
      $("filter-category").value = "all";
      $("filter-slot").value = "all";
      $("chk-only-links").checked = false;
      $("chk-only-enriched").checked = false;
      document.querySelectorAll("#source-pills .pill").forEach((p) => p.classList.toggle("active", p.dataset.source === "all"));
      document.querySelectorAll("#period-tabs .ptab").forEach((t) => t.classList.toggle("active", t.dataset.granularity === "all"));
      rebuildPeriodSelector();
      renderHeatmap();
      applyFiltersAndRender();
    });

    $("btn-close-reader").addEventListener("click", closeReader);
    $("btn-prev-conv").addEventListener("click", () => openFullPageReader(state.currentConvIndex - 1));
    $("btn-next-conv").addEventListener("click", () => openFullPageReader(state.currentConvIndex + 1));

    $("btn-toggle-sidebar").addEventListener("click", () => {
      if (window.innerWidth <= 960) $("reader-sidebar").classList.toggle("mobile-open");
      else $("reader-sidebar").classList.toggle("hidden");
    });

    $("btn-width-toggle").addEventListener("click", () => {
      state.readerWide = !state.readerWide;
      $("reader-article").classList.toggle("wide-mode", state.readerWide);
      $("btn-width-toggle").textContent = state.readerWide ? "適中" : "全寬";
    });

    $("btn-copy-conv").addEventListener("click", () => {
      const md = getActiveReaderMarkdown();
      if (md) navigator.clipboard.writeText(md).then(() => showToast("已複製完整 Markdown（含 AI 知識煉金）"));
    });

    $("btn-dl-conv").addEventListener("click", () => {
      const md = getActiveReaderMarkdown();
      if (!md) return;
      const fname = state.readerMode === "daily"
        ? `gemini-daily-${state.readerDayDate}.md`
        : `${state.filtered[state.currentConvIndex].date}_${(state.filtered[state.currentConvIndex].title || "chat").replace(/[\\/:*?"<>|]/g, "_").slice(0, 44)}.md`;
      downloadBlob(fname, md);
      showToast("已下載 Markdown 檔");
    });

    $("btn-export-md").addEventListener("click", () => {
      if (!state.filtered.length) return;
      const periodLabel = formatPeriodLabel(state.periodGranularity, state.periodValue);
      const header = `# Gemini 對話紀錄彙整（${periodLabel} · 共 ${state.filtered.length} 筆）\n\n匯出時間：${new Date().toLocaleString("zh-TW")}\n\n---\n\n`;
      const body = state.filtered.map(conversationToMarkdown).join("\n\n---\n\n");
      downloadBlob(`gemini-archive-${new Date().toISOString().slice(0, 10)}.md`, header + body);
      showToast(`已匯出 ${state.filtered.length} 筆對話`);
    });

    const closePwModal = () => $("pw-modal-backdrop").classList.add("hidden");
    $("btn-change-pw").addEventListener("click", () => {
      $("new-pw-1").value = ""; $("new-pw-2").value = "";
      $("reencrypt-msg").classList.add("hidden");
      $("pw-modal-backdrop").classList.remove("hidden");
    });
    $("btn-close-pw-modal").addEventListener("click", closePwModal);
    $("btn-cancel-pw-modal").addEventListener("click", closePwModal);
    $("reencrypt-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const p1 = $("new-pw-1").value;
      const p2 = $("new-pw-2").value;
      const msg = $("reencrypt-msg");
      if (p1 !== p2) { msg.textContent = "兩次輸入的新密碼不一致。"; msg.classList.remove("hidden"); return; }
      msg.classList.add("hidden");
      try {
        const newEnv = await encryptArchiveObject(state.archive, p1);
        downloadBlob("archive.enc.json", JSON.stringify(newEnv, null, 2), "application/json;charset=utf-8");
        closePwModal();
        showToast("已下載新版加密檔 archive.enc.json");
      } catch (err) {
        msg.textContent = `加密失敗：${err.message}`;
        msg.classList.remove("hidden");
      }
    });

    document.addEventListener("keydown", (e) => {
      if ($("reader-page").classList.contains("hidden")) return;
      if (e.key === "Escape") closeReader();
      if (state.readerMode === "single") {
        if (e.key === "ArrowLeft" && state.currentConvIndex > 0) openFullPageReader(state.currentConvIndex - 1);
        if (e.key === "ArrowRight" && state.currentConvIndex < state.filtered.length - 1) openFullPageReader(state.currentConvIndex + 1);
      }
    });
  }

  async function init() {
    initThemeAndTypography();
    bindEvents();
    try {
      await loadPublicData();
      const cachedPw = sessionStorage.getItem(SESSION_PW_KEY);
      if (cachedPw) await unlockWithPassword(cachedPw, true);
    } catch (err) {
      $("vault-error").textContent = err.message;
      $("vault-error").classList.remove("hidden");
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
