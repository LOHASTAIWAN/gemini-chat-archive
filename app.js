/**
 * Gemini & Antigravity Encrypted Archive Web App
 * - Zero-Knowledge Browser-Native AES-256-GCM + PBKDF2-HMAC-SHA256 + GZIP Decryption
 * - Interactive Date Calendar Heatmap, Timeline / Monthly / Project Views
 * - Full-Text Search with Keyword Highlighting, Markdown Transcript Reader, Export & Re-Encrypt Tool
 */

(function () {
  "use strict";

  const SESSION_PW_KEY = "gemini_archive_session_pw_v2";
  const THEME_KEY = "gemini_archive_theme";

  const state = {
    manifest: null,
    envelope: null,
    archive: null,
    conversations: [],
    filtered: [],
    currentConvIndex: -1,
    view: "timeline",
    source: "all",
    category: "all",
    month: "all",
    slot: "all",
    selectedDate: null,
    sort: "newest",
    query: "",
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  // ---------------------------------------------------------------------------
  // Base64 & Web Crypto AES-256-GCM + GZIP helpers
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
    throw new Error("您的瀏覽器版本過舊，請使用新版 Chrome / Edge / Safari / Firefox 開啟。");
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
    const salt = base64ToBytes(envelope.salt);
    const iv = base64ToBytes(envelope.iv);
    const ciphertext = base64ToBytes(envelope.ciphertext);
    const iterations = Number(envelope.iterations || 210000);

    const baseKey = await window.crypto.subtle.importKey(
      "raw",
      enc.encode(password),
      "PBKDF2",
      false,
      ["deriveKey"]
    );
    const aesKey = await window.crypto.subtle.deriveKey(
      { name: "PBKDF2", salt, iterations, hash: "SHA-256" },
      baseKey,
      { name: "AES-GCM", length: 256 },
      false,
      ["decrypt"]
    );
    const plainBuf = await window.crypto.subtle.decrypt(
      { name: "AES-GCM", iv },
      aesKey,
      ciphertext
    );
    const plainBytes = new Uint8Array(plainBuf);
    const jsonStr =
      envelope.compression === "gzip"
        ? await gunzipBytes(plainBytes)
        : new TextDecoder("utf-8").decode(plainBytes);
    return JSON.parse(jsonStr);
  }

  async function encryptArchiveObject(payloadObj, password) {
    const jsonStr = JSON.stringify(payloadObj);
    const useGzip = typeof CompressionStream !== "undefined";
    const dataBytes = useGzip ? await gzipString(jsonStr) : new TextEncoder().encode(jsonStr);
    const salt = window.crypto.getRandomValues(new Uint8Array(16));
    const iv = window.crypto.getRandomValues(new Uint8Array(12));
    const iterations = 210000;

    const baseKey = await window.crypto.subtle.importKey(
      "raw",
      new TextEncoder().encode(password),
      "PBKDF2",
      false,
      ["deriveKey"]
    );
    const aesKey = await window.crypto.subtle.deriveKey(
      { name: "PBKDF2", salt, iterations, hash: "SHA-256" },
      baseKey,
      { name: "AES-GCM", length: 256 },
      false,
      ["encrypt"]
    );
    const ctBuf = await window.crypto.subtle.encrypt(
      { name: "AES-GCM", iv },
      aesKey,
      dataBytes
    );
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
  // Safe HTML Escaping & Lightweight Markdown Renderer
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

  function renderMarkdown(rawText) {
    const src = String(rawText || "").replace(/\r\n/g, "\n");
    const codeBlocks = [];
    // Extract fenced code blocks first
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
      // Inline code
      s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
      // Links [text](https://...)
      s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
      // Bold & italic
      s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      s = s.replace(/\*([^*]+)\*/g, "<em>$1</em>");
      return s;
    };

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const trimmed = line.trim();

      if (trimmed.startsWith("\u0000CODEBLOCK_") && trimmed.endsWith("\u0000")) {
        closeLists();
        const idx = Number(trimmed.replace(/\u0000CODEBLOCK_(\d+)\u0000/, "$1"));
        const blk = codeBlocks[idx];
        htmlParts.push(
          `<pre><button type="button" class="code-copy-btn" data-copy-code="${idx}">複製</button><code class="lang-${escapeHtml(blk.lang)}">${escapeHtml(blk.code)}</code></pre>`
        );
        continue;
      }

      if (!trimmed) {
        closeLists();
        continue;
      }

      // Markdown table detection
      if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
        const cells = trimmed.slice(1, -1).split("|").map((c) => c.trim());
        const nextLine = (lines[i + 1] || "").trim();
        if (!inTable && /^\|[\s:|-]+\|$/.test(nextLine)) {
          closeLists();
          inTable = true;
          htmlParts.push("<table><thead><tr>" + cells.map((c) => `<th>${inlineFormat(c)}</th>`).join("") + "</tr></thead><tbody>");
          i++; // skip separator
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
      if (hMatch) {
        closeLists();
        const level = hMatch[1].length;
        htmlParts.push(`<h${level}>${inlineFormat(hMatch[2])}</h${level}>`);
        continue;
      }

      if (trimmed.startsWith("> ")) {
        closeLists();
        htmlParts.push(`<blockquote>${inlineFormat(trimmed.slice(2))}</blockquote>`);
        continue;
      }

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
  // Toast & Theme
  // ---------------------------------------------------------------------------

  let toastTimer = null;
  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2600);
  }

  function syncThemeButton() {
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    $("theme-toggle-label").textContent = isDark ? "淺色" : "深色";
  }

  function initTheme() {
    syncThemeButton();
    $("btn-theme-toggle").addEventListener("click", () => {
      const isDark = document.documentElement.getAttribute("data-theme") === "dark";
      if (isDark) {
        document.documentElement.removeAttribute("data-theme");
        localStorage.setItem(THEME_KEY, "light");
      } else {
        document.documentElement.setAttribute("data-theme", "dark");
        localStorage.setItem(THEME_KEY, "dark");
      }
      syncThemeButton();
    });
  }

  // ---------------------------------------------------------------------------
  // Data Loading & Unlock Flow
  // ---------------------------------------------------------------------------

  async function loadPublicData() {
    const cacheBust = `?v=${Date.now()}`;
    const [mRes, eRes] = await Promise.all([
      fetch(`data/manifest.json${cacheBust}`),
      fetch(`data/archive.enc.json${cacheBust}`),
    ]);
    if (!mRes.ok || !eRes.ok) {
      throw new Error("無法載入加密資料檔，請稍後重新整理。");
    }
    state.manifest = await mRes.json();
    state.envelope = await eRes.json();

    const stats = state.manifest.stats || {};
    $("topbar-updated").textContent = state.manifest.updated_at_display || "已同步";
    $("vault-total-convs").textContent = String(stats.total_conversations ?? "0");
    $("vault-total-turns").textContent = String(stats.total_turns ?? "0");
    $("vault-active-days").textContent = String(stats.active_days ?? "0");
    const dr = stats.date_range || {};
    $("vault-date-range").textContent =
      dr.earliest && dr.latest ? `${dr.earliest.slice(0, 7)} → ${dr.latest.slice(0, 7)}` : "—";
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
      if (rememberSession) {
        sessionStorage.setItem(SESSION_PW_KEY, password);
      } else {
        sessionStorage.removeItem(SESSION_PW_KEY);
      }
      enterWorkspace();
      showToast(`已成功解鎖 ${state.conversations.length} 筆對話紀錄`);
    } catch (err) {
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
      btn.textContent = "解鎖並載入全部對話紀錄";
    }
  }

  function lockVault() {
    state.archive = null;
    state.conversations = [];
    state.filtered = [];
    sessionStorage.removeItem(SESSION_PW_KEY);
    closeReader();
    $("workspace").classList.add("hidden");
    $("btn-export-md").classList.add("hidden");
    $("btn-change-pw").classList.add("hidden");
    $("btn-lock").classList.add("hidden");
    $("vault-screen").classList.remove("hidden");
    $("unlock-password").value = "";
    $("unlock-password").focus();
    showToast("已安全上鎖並清除記憶體中的解密資料");
  }

  // ---------------------------------------------------------------------------
  // Workspace Rendering: KPIs, Heatmap, Filters, Views
  // ---------------------------------------------------------------------------

  function enterWorkspace() {
    $("vault-screen").classList.add("hidden");
    $("workspace").classList.remove("hidden");
    $("btn-export-md").classList.remove("hidden");
    $("btn-change-pw").classList.remove("hidden");
    $("btn-lock").classList.remove("hidden");

    const convs = state.conversations;
    const totalTurns = convs.reduce((acc, c) => acc + (c.turn_count || 0), 0);
    const agyCount = convs.filter((c) => c.source === "antigravity").length;
    const gemCount = convs.filter((c) => c.source !== "antigravity").length;

    $("kpi-total").textContent = String(convs.length);
    $("kpi-turns").textContent = String(totalTurns);
    $("kpi-agy").textContent = String(agyCount);
    $("kpi-gem").textContent = String(gemCount);

    populateFilterDropdowns();
    renderHeatmap();
    applyFiltersAndRender();
  }

  function populateFilterDropdowns() {
    const cats = new Map();
    const months = new Map();
    for (const c of state.conversations) {
      cats.set(c.category, (cats.get(c.category) || 0) + 1);
      months.set(c.month, (months.get(c.month) || 0) + 1);
    }

    const catSel = $("filter-category");
    catSel.innerHTML = '<option value="all">全部主題分類</option>';
    [...cats.entries()]
      .sort((a, b) => b[1] - a[1])
      .forEach(([k, v]) => {
        const opt = document.createElement("option");
        opt.value = k;
        opt.textContent = `${k} (${v})`;
        catSel.appendChild(opt);
      });

    const monSel = $("filter-month");
    monSel.innerHTML = '<option value="all">全部月份</option>';
    [...months.entries()]
      .sort((a, b) => b[0].localeCompare(a[0]))
      .forEach(([k, v]) => {
        const opt = document.createElement("option");
        opt.value = k;
        opt.textContent = `${k} (${v} 筆)`;
        monSel.appendChild(opt);
      });
  }

  function renderHeatmap() {
    const grid = $("heatmap-grid");
    grid.innerHTML = "";
    const dateCounts = {};
    for (const c of state.conversations) {
      dateCounts[c.date] = (dateCounts[c.date] || 0) + 1;
    }

    const monthsSet = new Set(state.conversations.map((c) => c.month).filter(Boolean));
    const sortedMonths = [...monthsSet].sort();
    if (!sortedMonths.length) return;

    for (const ym of sortedMonths) {
      const [y, m] = ym.split("-").map(Number);
      const daysInMonth = new Date(y, m, 0).getDate();
      const firstDow = new Date(y, m - 1, 1).getDay(); // 0=Sun

      const mWrap = document.createElement("div");
      mWrap.className = "hm-month";
      const lbl = document.createElement("div");
      lbl.className = "hm-month-label";
      lbl.textContent = ym;
      mWrap.appendChild(lbl);

      const daysGrid = document.createElement("div");
      daysGrid.className = "hm-days";

      // Leading empty spacers for calendar weekday alignment
      for (let pad = 0; pad < firstDow; pad++) {
        const spacer = document.createElement("span");
        spacer.className = "cell";
        spacer.style.visibility = "hidden";
        daysGrid.appendChild(spacer);
      }

      for (let d = 1; d <= daysInMonth; d++) {
        const iso = `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
        const cnt = dateCounts[iso] || 0;
        const lv = cnt === 0 ? 0 : cnt === 1 ? 1 : cnt === 2 ? 2 : cnt <= 4 ? 3 : 4;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `cell lv${lv}${state.selectedDate === iso ? " selected" : ""}`;
        btn.title = `${iso}：${cnt} 筆對話`;
        btn.setAttribute("aria-label", `${iso}，${cnt} 筆對話`);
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

    $("btn-clear-date").classList.toggle("hidden", !state.selectedDate);
    $("heatmap-hint").textContent = state.selectedDate
      ? `目前鎖定日期：${state.selectedDate}（再次點選或按右側按鈕即可檢視全部）`
      : "點選任一日期方塊即可快速篩選當天所有對話";
  }

  function applyFiltersAndRender() {
    const q = state.query.trim().toLowerCase();
    let list = state.conversations.filter((c) => {
      if (state.source !== "all" && c.source !== state.source) return false;
      if (state.category !== "all" && c.category !== state.category) return false;
      if (state.month !== "all" && c.month !== state.month) return false;
      if (state.slot !== "all" && c.time_slot !== state.slot) return false;
      if (state.selectedDate && c.date !== state.selectedDate) return false;
      if (q) {
        const metaMatch =
          (c.title || "").toLowerCase().includes(q) ||
          (c.project || "").toLowerCase().includes(q) ||
          (c.category || "").toLowerCase().includes(q) ||
          (c.summary || "").toLowerCase().includes(q) ||
          (c.date || "").includes(q);
        if (metaMatch) return true;
        return (c.messages || []).some((m) => (m.text || "").toLowerCase().includes(q));
      }
      return true;
    });

    if (state.sort === "oldest") {
      list.sort((a, b) => (a.updated_at || "").localeCompare(b.updated_at || ""));
    } else if (state.sort === "turns") {
      list.sort((a, b) => (b.turn_count || 0) - (a.turn_count || 0) || (b.updated_at || "").localeCompare(a.updated_at || ""));
    } else {
      list.sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""));
    }

    state.filtered = list;

    const hasActiveFilter =
      state.source !== "all" ||
      state.category !== "all" ||
      state.month !== "all" ||
      state.slot !== "all" ||
      Boolean(state.selectedDate) ||
      Boolean(q);

    $("btn-reset-filters").classList.toggle("hidden", !hasActiveFilter);
    $("result-summary").textContent = `顯示 ${list.length} / ${state.conversations.length} 筆對話紀錄`;
    state.renderLimit = 80;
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
      container.innerHTML = `
        <div class="empty-state">
          <p>找不到符合目前條件的對話紀錄，請嘗試放寬關鍵字或重設篩選條件。</p>
        </div>
      `;
      return;
    }

    const limit = state.renderLimit || 80;
    const visible = list.slice(0, limit);

    // Group according to active view mode
    const groups = new Map();
    for (const c of visible) {
      let key, title, badge;
      if (state.view === "monthly") {
        key = c.month || "未分類月份";
        const [y, m] = key.split("-");
        title = y && m ? `${y} 年 ${Number(m)} 月` : key;
        badge = "月份年鑑";
      } else if (state.view === "project") {
        key = c.project || "未分類專案";
        title = key;
        badge = c.category || "專案";
      } else {
        key = c.date || "未知日期";
        title = formatDateZh(key);
        badge = c.weekday || "";
      }
      if (!groups.has(key)) groups.set(key, { title, badge, items: [] });
      groups.get(key).items.push(c);
    }

    const frag = document.createDocumentFragment();
    groups.forEach((grp) => {
      const sec = document.createElement("section");
      sec.className = "group-section";

      const hdr = document.createElement("div");
      hdr.className = "group-header";
      hdr.innerHTML = `
        <h2 class="group-title">
          <span>${escapeHtml(grp.title)}</span>
          ${grp.badge ? `<span class="group-weekday">${escapeHtml(grp.badge)}</span>` : ""}
        </h2>
        <span class="group-count">${grp.items.length} 筆對話</span>
      `;
      sec.appendChild(hdr);

      const listEl = document.createElement("div");
      listEl.className = "timeline-list";

      grp.items.forEach((conv) => {
        const globalIdx = state.filtered.indexOf(conv);
        const card = document.createElement("article");
        card.className = "conv-card";
        card.tabIndex = 0;
        card.setAttribute("role", "button");

        const timeLabel =
          state.view === "timeline" ? conv.time : `${conv.date} ${conv.time}`;

        card.innerHTML = `
          <div class="conv-top">
            <div class="conv-badges">
              <span class="tag tag-time">${escapeHtml(timeLabel)}</span>
              <span class="tag tag-src-${escapeHtml(conv.source)}">${escapeHtml(conv.source_label)}</span>
              <span class="tag tag-cat">${escapeHtml(conv.category)}</span>
              <span class="tag tag-proj">${escapeHtml(conv.project)}</span>
            </div>
            <span class="conv-turns">${conv.turn_count || 0} 輪問答 · ${escapeHtml(conv.time_slot || "")}</span>
          </div>
          <h3 class="conv-title">${highlightQuery(conv.title, state.query)}</h3>
          <p class="conv-summary">${highlightQuery(conv.summary, state.query)}</p>
        `;

        const open = () => openReader(globalIdx);
        card.addEventListener("click", open);
        card.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            open();
          }
        });
        listEl.appendChild(card);
      });

      sec.appendChild(listEl);
      frag.appendChild(sec);
    });

    if (list.length > visible.length) {
      const moreWrap = document.createElement("div");
      moreWrap.style.textAlign = "center";
      moreWrap.style.padding = "20px 0 8px";
      const remain = list.length - visible.length;
      const btnMore = document.createElement("button");
      btnMore.type = "button";
      btnMore.className = "btn btn-outline";
      btnMore.textContent = `載入更多對話紀錄（尚餘 ${remain} 筆）`;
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
  // Reader Drawer
  // ---------------------------------------------------------------------------

  function openReader(idx) {
    if (idx < 0 || idx >= state.filtered.length) return;
    state.currentConvIndex = idx;
    const conv = state.filtered[idx];

    $("reader-badges").innerHTML = `
      <span class="tag tag-src-${escapeHtml(conv.source)}">${escapeHtml(conv.source_label)}</span>
      <span class="tag tag-cat">${escapeHtml(conv.category)}</span>
      <span class="tag tag-proj">${escapeHtml(conv.project)}</span>
    `;
    $("reader-title").textContent = conv.title;

    const metaParts = [
      `更新時間：${conv.date} (${conv.weekday}) ${conv.time} UTC+8`,
      `時段：${conv.time_slot}`,
      `共 ${conv.turn_count || 0} 輪對話`,
    ];
    if (conv.sub_conversations > 0) metaParts.push(`含 ${conv.sub_conversations} 個子任務`);
    let metaHtml = metaParts.map((m) => `<span>${escapeHtml(m)}</span>`).join("");
    if (conv.drive_url) {
      const linkLabel = conv.drive_url.includes("gemini.google.com")
        ? "開啟原始 Gemini 對話 ↗"
        : "開啟原始 Google 文件 ↗";
      metaHtml += `<a href="${escapeHtml(conv.drive_url)}" target="_blank" rel="noopener noreferrer">${linkLabel}</a>`;
    }
    $("reader-meta").innerHTML = metaHtml;

    const bodyEl = $("reader-body");
    bodyEl.innerHTML = "";

    const msgs = conv.messages && conv.messages.length ? conv.messages : [
      { role: "assistant", time: conv.time, text: conv.summary || "（此對話僅同步標題與摘要，尚未包含完整逐字紀錄）" },
    ];

    msgs.forEach((m, mIdx) => {
      const card = document.createElement("div");
      card.className = `turn-card ${m.role === "user" ? "turn-user" : "turn-assistant"}`;
      const roleLabel = m.role === "user" ? "我的提問" : `${conv.source_label} 回覆`;
      const { html, codeBlocks } = renderMarkdown(m.text);

      card.innerHTML = `
        <div class="turn-head">
          <span class="turn-role">#${mIdx + 1} · ${escapeHtml(roleLabel)}</span>
          <span class="turn-time">${escapeHtml(m.time || conv.time || "")}</span>
        </div>
        <div class="md-content">${html}</div>
      `;

      // Bind copy buttons on fenced code blocks
      card.querySelectorAll(".code-copy-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const ci = Number(btn.getAttribute("data-copy-code"));
          const blk = codeBlocks[ci];
          if (blk) {
            navigator.clipboard.writeText(blk.code).then(() => showToast("已複製程式碼區塊"));
          }
        });
      });

      bodyEl.appendChild(card);
    });

    $("btn-prev-conv").disabled = idx <= 0;
    $("btn-next-conv").disabled = idx >= state.filtered.length - 1;

    $("reader-backdrop").classList.remove("hidden");
    $("reader-drawer").classList.remove("hidden");
    bodyEl.scrollTop = 0;
    document.body.style.overflow = "hidden";
  }

  function closeReader() {
    $("reader-backdrop").classList.add("hidden");
    $("reader-drawer").classList.add("hidden");
    document.body.style.overflow = "";
    state.currentConvIndex = -1;
  }

  function conversationToMarkdown(conv) {
    const lines = [
      `# ${conv.title}`,
      "",
      `- **日期時間**：${conv.date} (${conv.weekday}) ${conv.time} (UTC+8)`,
      `- **來源**：${conv.source_label}`,
      `- **分類**：${conv.category} ｜ **專案**：${conv.project}`,
      `- **對話輪數**：${conv.turn_count || 0}`,
      "",
      "---",
      "",
    ];
    for (const m of conv.messages || []) {
      const who = m.role === "user" ? "### 我的提問" : `### ${conv.source_label} 回覆`;
      lines.push(`${who}${m.time ? ` (${m.time})` : ""}`, "", m.text || "", "");
    }
    return lines.join("\n");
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
      if (!pw) return;
      unlockWithPassword(pw, $("chk-remember-session").checked);
    });

    $("btn-lock").addEventListener("click", lockVault);

    // Search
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

    // View tabs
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

    // Source pills
    document.querySelectorAll("#source-pills .pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        document.querySelectorAll("#source-pills .pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        state.source = pill.dataset.source;
        applyFiltersAndRender();
      });
    });

    $("filter-category").addEventListener("change", (e) => { state.category = e.target.value; applyFiltersAndRender(); });
    $("filter-month").addEventListener("change", (e) => { state.month = e.target.value; applyFiltersAndRender(); });
    $("filter-slot").addEventListener("change", (e) => { state.slot = e.target.value; applyFiltersAndRender(); });
    $("sort-order").addEventListener("change", (e) => { state.sort = e.target.value; applyFiltersAndRender(); });

    $("btn-clear-date").addEventListener("click", () => {
      state.selectedDate = null;
      renderHeatmap();
      applyFiltersAndRender();
    });

    $("btn-reset-filters").addEventListener("click", () => {
      state.source = "all";
      state.category = "all";
      state.month = "all";
      state.slot = "all";
      state.selectedDate = null;
      state.query = "";
      $("search-input").value = "";
      $("btn-clear-search").classList.add("hidden");
      $("filter-category").value = "all";
      $("filter-month").value = "all";
      $("filter-slot").value = "all";
      document.querySelectorAll("#source-pills .pill").forEach((p) =>
        p.classList.toggle("active", p.dataset.source === "all")
      );
      renderHeatmap();
      applyFiltersAndRender();
    });

    // Reader controls
    $("btn-close-reader").addEventListener("click", closeReader);
    $("reader-backdrop").addEventListener("click", closeReader);
    $("btn-prev-conv").addEventListener("click", () => openReader(state.currentConvIndex - 1));
    $("btn-next-conv").addEventListener("click", () => openReader(state.currentConvIndex + 1));

    $("btn-copy-conv").addEventListener("click", () => {
      const conv = state.filtered[state.currentConvIndex];
      if (!conv) return;
      navigator.clipboard.writeText(conversationToMarkdown(conv)).then(() => showToast("已複製完整對話 Markdown"));
    });

    $("btn-dl-conv").addEventListener("click", () => {
      const conv = state.filtered[state.currentConvIndex];
      if (!conv) return;
      const safeTitle = (conv.title || "conversation").replace(/[\\/:*?"<>|]/g, "_").slice(0, 48);
      downloadBlob(`${conv.date}_${safeTitle}.md`, conversationToMarkdown(conv));
      showToast("已下載對話 Markdown 檔");
    });

    $("btn-export-md").addEventListener("click", () => {
      if (!state.filtered.length) return;
      const header = `# Gemini 對話紀錄彙整（共 ${state.filtered.length} 筆）\n\n匯出時間：${new Date().toLocaleString("zh-TW")}\n\n---\n\n`;
      const body = state.filtered.map(conversationToMarkdown).join("\n\n---\n\n");
      const today = new Date().toISOString().slice(0, 10);
      downloadBlob(`gemini-conversations-${today}.md`, header + body);
      showToast(`已匯出 ${state.filtered.length} 筆對話為 Markdown`);
    });

    // Change password modal
    const closePwModal = () => $("pw-modal-backdrop").classList.add("hidden");
    $("btn-change-pw").addEventListener("click", () => {
      $("new-pw-1").value = "";
      $("new-pw-2").value = "";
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
      if (p1 !== p2) {
        msg.textContent = "兩次輸入的新密碼不一致，請重新確認。";
        msg.classList.remove("hidden");
        return;
      }
      msg.classList.add("hidden");
      try {
        const newEnv = await encryptArchiveObject(state.archive, p1);
        downloadBlob("archive.enc.json", JSON.stringify(newEnv, null, 2), "application/json;charset=utf-8");
        closePwModal();
        showToast("已下載新版加密檔 archive.enc.json，請同步更新 ARCHIVE_PASSWORD");
      } catch (err) {
        msg.textContent = `加密失敗：${err.message}`;
        msg.classList.remove("hidden");
      }
    });

    // Keyboard shortcuts
    document.addEventListener("keydown", (e) => {
      if ($("reader-drawer").classList.contains("hidden")) return;
      if (e.key === "Escape") closeReader();
      if (e.key === "ArrowLeft" && state.currentConvIndex > 0) openReader(state.currentConvIndex - 1);
      if (e.key === "ArrowRight" && state.currentConvIndex < state.filtered.length - 1) openReader(state.currentConvIndex + 1);
    });
  }

  // ---------------------------------------------------------------------------
  // Bootstrap
  // ---------------------------------------------------------------------------

  async function init() {
    initTheme();
    bindEvents();
    try {
      await loadPublicData();
      const cachedPw = sessionStorage.getItem(SESSION_PW_KEY);
      if (cachedPw) {
        await unlockWithPassword(cachedPw, true);
      }
    } catch (err) {
      $("vault-error").textContent = err.message;
      $("vault-error").classList.remove("hidden");
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
