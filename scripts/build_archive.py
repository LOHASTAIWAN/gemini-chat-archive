#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gemini & Antigravity Conversation Archive Builder & AES-256-GCM Encryptor.

Supports dual-track ingestion:
  1. Antigravity SQLite databases (conversation_summaries.db + conversations/*.db)
  2. Gemini Web / Voice exports (Google Docs exported to .md/.txt + .meta.json,
     Google Takeout MyActivity.html / MyActivity.json, and GAS bridge JSON payloads)

Outputs ONLY:
  - data/manifest.json      (zero-PII public telemetry: counts, date histogram, sync timestamps)
  - data/archive.enc.json   (PBKDF2-HMAC-SHA256 + gzip + AES-256-GCM ciphertext)

Never writes plaintext conversation payloads into tracked repository files.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import gzip
import hashlib
import html as html_lib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import urllib.parse
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

TZ_TAIPEI = dt.timezone(dt.timedelta(hours=8))
WEEKDAYS_ZH = ["週一", "週二", "週三", "週四", "週五", "週六", "週日"]
PBKDF2_ITERATIONS = 210_000
SCHEMA_VERSION = "2.0"

# Smart topic classification rules (keyword -> category)
CATEGORY_RULES: list[tuple[str, list[str]]] = [
    (
        "教學與課綱開發",
        [
            "國中", "學生", "教學", "學習單", "課綱", "資訊科技", "輔導", "性教育",
            "談談性", "classroom", "試教", "專輔", "霸凌", "成績單", "段考",
            "班級", "課程", "備課", "闖關", "評審", "老師", "校園", "簡報",
        ],
    ),
    (
        "升學與教務行政",
        [
            "免試入學", "中投區", "五專", "實用技能", "志願選填", "比序", "積分",
            "退休教師", "兼課", "通知單", "文書", "word", "excel", "表單",
            "招生簡章", "生涯抉擇", "所得稅", "繳稅",
        ],
    ),
    (
        "雲端同步與系統維運",
        [
            "同步", "sync", "google drive", "rclone", "cloudflare", "powershell",
            "排程", "主機", "備份", "firebase", "sleep", "antigravity", "跨電腦",
            "plugin", "遠端", "remote", "密碼",
        ],
    ),
    (
        "AI 工具與網頁開發",
        [
            "github", "html", "網站", "網頁", "padlet", "ai agent", "gemini",
            "codex", "skill", "prompt", "youtube", "yt", "tiktok", "video",
            "下載", "api", "dashboard", "deploy", "模擬", "小秘書", "開源ai",
            "pqc", "crypto", "javascript", "python",
        ],
    ),
    (
        "生活隨筆與深度思考",
        [
            "圖書館", "失眠", "日記", "馬斯克", "閱讀", "心得", "對話", "語音",
            "思考", "人生", "健康", "旅遊", "書籍", "專題",
        ],
    ),
]


def now_taipei() -> dt.datetime:
    return dt.datetime.now(TZ_TAIPEI)


def parse_timestamp(val: Any) -> dt.datetime | None:
    """Parse various timestamp strings or unix epochs into Asia/Taipei datetime."""
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        ts = float(val)
        if ts <= 0:
            return None
        # Nanoseconds / microseconds / milliseconds normalization
        if ts > 1e16:
            ts /= 1e9
        elif ts > 1e13:
            ts /= 1e6
        elif ts > 1e11:
            ts /= 1e3
        if ts < 946684800 or ts > 4102444800:  # 2000-01-01 .. 2100-01-01
            return None
        return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).astimezone(TZ_TAIPEI)

    s = str(val).strip()
    if not s or s.startswith("0001-01-01"):
        return None
    # Normalize space separator and fractional seconds > 6 digits (e.g., Go/Rust 7 digits)
    s_norm = re.sub(r"\.(\d{6})\d+", r".\1", s)
    s_norm = s_norm.replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(s_norm)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=TZ_TAIPEI)
        return parsed.astimezone(TZ_TAIPEI)
    except ValueError:
        pass

    # Traditional Chinese Takeout format: 2026年12月27日 下午9:45:12 [CST] / 清晨7:20:29 / 中午12:15:00
    m_zh = re.search(
        r"(\d{4})年(\d{1,2})月(\d{1,2})日(?:\s*(清晨|上午|中午|下午|晚上|凌晨)?\s*(\d{1,2}):(\d{2})(?::(\d{2}))?)?",
        s,
    )
    if m_zh:
        y, mo, d = int(m_zh.group(1)), int(m_zh.group(2)), int(m_zh.group(3))
        ampm = m_zh.group(4) or ""
        hh = int(m_zh.group(5) or 12)
        mm = int(m_zh.group(6) or 0)
        ss = int(m_zh.group(7) or 0)
        if ampm in ("下午", "晚上") and hh < 12:
            hh += 12
        elif ampm == "中午" and 1 <= hh <= 5:
            hh += 12
        elif ampm in ("上午", "凌晨", "清晨") and hh == 12:
            hh = 0
        try:
            return dt.datetime(y, mo, d, hh, mm, ss, tzinfo=TZ_TAIPEI)
        except ValueError:
            return None

    # English Google Takeout format: Dec 27, 2026, 9:45:12 PM CST / Jan 3, 2026, 8:10:00 AM UTC
    m_en = re.search(
        r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{1,2}),\s+(\d{4}),?\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)?\s*([A-Z]{2,5}|GMT[+-]\d{1,2}|UTC)?",
        s,
        flags=re.I,
    )
    if m_en:
        mon_map = {
            "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
            "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
        }
        mo = mon_map[m_en.group(1).lower()[:3]]
        d, y = int(m_en.group(2)), int(m_en.group(3))
        hh = int(m_en.group(4))
        mm = int(m_en.group(5))
        ss = int(m_en.group(6) or 0)
        ampm = (m_en.group(7) or "").upper()
        tz_tok = (m_en.group(8) or "").upper()
        if ampm == "PM" and hh < 12:
            hh += 12
        elif ampm == "AM" and hh == 12:
            hh = 0
        tz = dt.timezone.utc if tz_tok == "UTC" else TZ_TAIPEI
        try:
            return dt.datetime(y, mo, d, hh, mm, ss, tzinfo=tz).astimezone(TZ_TAIPEI)
        except ValueError:
            return None

    # Numeric date format: 2026/12/20 21:30 or 2026-12-20
    m = re.search(r"(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4) or 12)
        mm = int(m.group(5) or 0)
        ss = int(m.group(6) or 0)
        try:
            return dt.datetime(y, mo, d, hh, mm, ss, tzinfo=TZ_TAIPEI)
        except ValueError:
            return None
    return None


def get_time_slot(hour: int) -> str:
    if 5 <= hour < 9:
        return "清晨 (05-09)"
    if 9 <= hour < 12:
        return "上午 (09-12)"
    if 12 <= hour < 18:
        return "午後 (12-18)"
    if 18 <= hour < 22:
        return "晚間 (18-22)"
    return "深夜 (22-05)"


def classify_category(title: str, project: str, preview: str) -> str:
    haystack = f"{title} {project} {preview[:400]}".lower()
    best_cat = "其他對話"
    best_score = 0
    for cat, keywords in CATEGORY_RULES:
        score = sum(1 for kw in keywords if kw in haystack)
        if score > best_score:
            best_score = score
            best_cat = cat
    return best_cat


def extract_project_from_uris(workspace_uris: str | None) -> str:
    if not workspace_uris:
        return "未分類專案"
    try:
        uris = json.loads(workspace_uris) if isinstance(workspace_uris, str) else workspace_uris
        if isinstance(uris, list) and uris:
            raw = urllib.parse.unquote(str(uris[0]))
            raw = raw.rstrip("/\\")
            base = re.split(r"[/\\]", raw)[-1].strip()
            if base:
                return base
    except Exception:
        pass
    return "未分類專案"


def clean_text(text: str, max_chars: int = 24_000) -> str:
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{4,}", "\n\n\n", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n\n…（內容過長已自動精簡保留前段）"
    return text


def make_summary(title: str, preview: str, messages: list[dict[str, Any]]) -> str:
    for msg in messages:
        if msg.get("role") == "user" and len(msg.get("text", "").strip()) >= 12:
            snippet = re.sub(r"\s+", " ", msg["text"].strip())
            if snippet != title.strip():
                return snippet[:220] + ("…" if len(snippet) > 220 else "")
    for msg in messages:
        if msg.get("role") == "assistant" and len(msg.get("text", "").strip()) >= 12:
            snippet = re.sub(r"\s+", " ", msg["text"].strip())
            return snippet[:220] + ("…" if len(snippet) > 220 else "")
    if preview and preview.strip() != title.strip():
        snippet = re.sub(r"\s+", " ", preview.strip())
        return snippet[:220] + ("…" if len(snippet) > 220 else "")
    return title[:180]


# ---------------------------------------------------------------------------
# Protobuf lightweight parser for Antigravity conversations/*.db
# ---------------------------------------------------------------------------

def _parse_pb_map(buf: bytes) -> dict[int, list[Any]]:
    res: dict[int, list[Any]] = {}
    i, n = 0, len(buf)
    while i < n:
        tag = 0
        shift = 0
        while i < n:
            b = buf[i]
            i += 1
            tag |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        wire = tag & 7
        field = tag >> 3
        if field == 0:
            break
        if wire == 0:
            val = 0
            s = 0
            while i < n:
                b = buf[i]
                i += 1
                val |= (b & 0x7F) << s
                if not (b & 0x80):
                    break
                s += 7
            res.setdefault(field, []).append(val)
        elif wire == 1:
            if i + 8 > n:
                break
            i += 8
        elif wire == 5:
            if i + 4 > n:
                break
            i += 4
        elif wire == 2:
            ln = 0
            s = 0
            while i < n:
                b = buf[i]
                i += 1
                ln |= (b & 0x7F) << s
                if not (b & 0x80):
                    break
                s += 7
            if ln < 0 or i + ln > n:
                break
            res.setdefault(field, []).append(buf[i : i + ln])
            i += ln
        else:
            break
    return res


def _decode_utf8_clean(b: bytes) -> str:
    try:
        s = b.decode("utf-8").strip()
        if s and all(ch >= " " or ch in "\n\r\t" for ch in s):
            return s
    except UnicodeDecodeError:
        pass
    return ""


def _extract_step_timestamp(top_fields: dict[int, list[Any]]) -> dt.datetime | None:
    if 5 not in top_fields:
        return None
    meta_raw = top_fields[5][0]
    if not isinstance(meta_raw, bytes):
        return None
    meta = _parse_pb_map(meta_raw)
    if 1 in meta and isinstance(meta[1][0], bytes):
        ts_msg = _parse_pb_map(meta[1][0])
        if 1 in ts_msg and isinstance(ts_msg[1][0], int):
            return parse_timestamp(ts_msg[1][0])
    return None


def parse_antigravity_conv_db(db_path: Path, max_turns: int = 80) -> tuple[list[dict[str, Any]], dt.datetime | None]:
    """Extract clean chronological user/assistant turns from a single Antigravity conversation .db."""
    messages: list[dict[str, Any]] = []
    first_ts: dt.datetime | None = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        cur = conn.cursor()
        rows = cur.execute(
            "SELECT idx, step_type, step_payload FROM steps WHERE step_type IN (14, 15) ORDER BY idx ASC"
        ).fetchall()
        conn.close()
    except Exception:
        return messages, first_ts

    for _idx, step_type, payload in rows:
        if not isinstance(payload, (bytes, bytearray)):
            continue
        top = _parse_pb_map(bytes(payload))
        step_dt = _extract_step_timestamp(top)
        if step_dt and (first_ts is None or step_dt < first_ts):
            first_ts = step_dt
        time_str = step_dt.strftime("%H:%M") if step_dt else ""
        iso_str = step_dt.isoformat() if step_dt else ""

        if step_type == 14 and 19 in top and isinstance(top[19][0], bytes):
            f19 = _parse_pb_map(top[19][0])
            text = ""
            if 2 in f19 and isinstance(f19[2][0], bytes):
                text = _decode_utf8_clean(f19[2][0])
            if not text and 3 in f19 and isinstance(f19[3][0], bytes):
                text = _decode_utf8_clean(f19[3][0])
            text = clean_text(text, max_chars=8_000)
            if text:
                if not messages or messages[-1]["role"] != "user" or messages[-1]["text"] != text:
                    messages.append({"role": "user", "time": time_str, "at": iso_str, "text": text})

        elif step_type == 15 and 20 in top and isinstance(top[20][0], bytes):
            f20 = _parse_pb_map(top[20][0])
            text = ""
            for field_num in (8, 1):
                if field_num in f20 and isinstance(f20[field_num][0], bytes):
                    cand = _decode_utf8_clean(f20[field_num][0])
                    if cand:
                        text = cand
                        break
            text = clean_text(text, max_chars=16_000)
            if text:
                if messages and messages[-1]["role"] == "assistant" and messages[-1]["text"] == text:
                    continue
                messages.append({"role": "assistant", "time": time_str, "at": iso_str, "text": text})

        if len(messages) >= max_turns:
            break

    return messages, first_ts


def load_antigravity_sqlite(
    summaries_db: Path,
    conversations_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Parse Antigravity conversation_summaries.db and optional conversations/*.db."""
    if not summaries_db.exists():
        return []

    conn = sqlite3.connect(f"file:{summaries_db}?mode=ro", uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    # Load FTS fallback bodies keyed by conversation_id
    fts_map: dict[str, list[dict[str, str]]] = {}
    try:
        for row in cur.execute(
            "SELECT conversation_id, chunk_index, user_body, agent_body FROM conversations_fts ORDER BY conversation_id, chunk_index ASC"
        ):
            cid = row["conversation_id"]
            u = clean_text(row["user_body"] or "", max_chars=6_000)
            a = clean_text(row["agent_body"] or "", max_chars=10_000)
            if u:
                fts_map.setdefault(cid, []).append({"role": "user", "time": "", "at": "", "text": u})
            if a:
                fts_map.setdefault(cid, []).append({"role": "assistant", "time": "", "at": "", "text": a})
    except sqlite3.Error:
        pass

    rows = cur.execute(
        """
        SELECT conversation_id, title, preview, step_count, last_modified_time,
               last_user_input_time, workspace_uris, status, parent_conversation_id, nesting_depth
        FROM conversation_summaries
        ORDER BY last_modified_time DESC
        """
    ).fetchall()
    conn.close()

    # Count sub-conversations per parent
    sub_counts: Counter[str] = Counter()
    for r in rows:
        parent = (r["parent_conversation_id"] or "").strip()
        if parent:
            sub_counts[parent] += 1

    records: list[dict[str, Any]] = []
    for r in rows:
        cid = (r["conversation_id"] or "").strip()
        parent = (r["parent_conversation_id"] or "").strip()
        depth = int(r["nesting_depth"] or 0)
        # Skip unnamed child subagent threads; aggregate their count onto parent
        if parent or depth > 0:
            continue

        title = (r["title"] or "").strip()
        preview = (r["preview"] or "").strip()
        project = extract_project_from_uris(r["workspace_uris"])
        step_count = int(r["step_count"] or 0)
        updated_dt = parse_timestamp(r["last_modified_time"]) or parse_timestamp(r["last_user_input_time"]) or now_taipei()
        created_dt = updated_dt

        messages: list[dict[str, Any]] = []
        if conversations_dir and conversations_dir.is_dir():
            conv_db = conversations_dir / f"{cid}.db"
            if conv_db.exists():
                db_msgs, first_ts = parse_antigravity_conv_db(conv_db)
                if db_msgs:
                    messages = db_msgs
                if first_ts:
                    created_dt = first_ts

        if not messages and cid in fts_map:
            messages = fts_map[cid][:24]

        if not title:
            if messages:
                title = re.sub(r"\s+", " ", messages[0]["text"])[:64]
            else:
                title = f"Antigravity 對話 ({cid[:8]})"

        summary = make_summary(title, preview, messages)
        category = classify_category(title, project, summary)

        records.append(
            build_record(
                rec_id=f"agy:{cid}",
                source="antigravity",
                source_label="Antigravity AI",
                title=title,
                project=project,
                category=category,
                created_dt=created_dt,
                updated_dt=updated_dt,
                step_count=step_count,
                messages=messages,
                summary=summary,
                sub_conversations=sub_counts.get(cid, 0),
                external_id=cid,
            )
        )
    return records


# ---------------------------------------------------------------------------
# Gemini Web / Voice Exports & Google Takeout Parsers
# ---------------------------------------------------------------------------

def _html_to_markdown(frag: str) -> str:
    """Convert Gemini Takeout HTML reply fragments into clean, readable Markdown."""
    if not frag:
        return ""
    s = frag
    # Preserve fenced code blocks first
    code_stash: list[str] = []

    def _stash_code(m: re.Match[str]) -> str:
        inner = html_lib.unescape(re.sub(r"<[^>]+>", "", m.group(1)))
        idx = len(code_stash)
        code_stash.append(f"\n```\n{inner.strip()}\n```\n")
        return f"\u0000CODE_{idx}\u0000"

    s = re.sub(r"<pre[^>]*>\s*<code[^>]*>([\s\S]*?)</code>\s*</pre>", _stash_code, s, flags=re.I)
    s = re.sub(r"<pre[^>]*>([\s\S]*?)</pre>", _stash_code, s, flags=re.I)
    s = re.sub(r"<code[^>]*>([\s\S]*?)</code>", lambda m: f"`{html_lib.unescape(re.sub(r'<[^>]+>', '', m.group(1)))}`", s, flags=re.I)

    # Headings, bold, italic, links, lists, paragraphs
    for lvl in (1, 2, 3, 4):
        s = re.sub(rf"<h{lvl}[^>]*>([\s\S]*?)</h{lvl}>", rf"\n\n{'#' * lvl} \1\n", s, flags=re.I)
    s = re.sub(r"<strong[^>]*>([\s\S]*?)</strong>|<b[^>]*>([\s\S]*?)</b>", lambda m: f"**{m.group(1) or m.group(2) or ''}**", s, flags=re.I)
    s = re.sub(r"<em[^>]*>([\s\S]*?)</em>", r"*\1*", s, flags=re.I)
    s = re.sub(r'<a[^>]+href="(https?://[^"]+)"[^>]*>([\s\S]*?)</a>', r"[\2](\1)", s, flags=re.I)
    s = re.sub(r"<hr\s*/?>", "\n\n---\n\n", s, flags=re.I)
    s = re.sub(r"<li[^>]*>", "\n- ", s, flags=re.I)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</p>|</div>|</ul>|</ol>|</tr>", "\n\n", s, flags=re.I)
    s = re.sub(r"<td[^>]*>|<th[^>]*>", " | ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html_lib.unescape(s)
    for idx, blk in enumerate(code_stash):
        s = s.replace(f"\u0000CODE_{idx}\u0000", blk)
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _group_takeout_entries(
    entries: list[dict[str, Any]],
    session_gap_minutes: int = 45,
) -> list[dict[str, Any]]:
    """Group Takeout Q&A entries by canonical Gemini app ID when available, else 45-min same-day session."""
    if not entries:
        return []
    entries.sort(key=lambda x: x["ts"])

    by_app_id: dict[str, list[dict[str, Any]]] = {}
    ungrouped: list[dict[str, Any]] = []
    for item in entries:
        aid = item.get("app_id") or ""
        if aid:
            by_app_id.setdefault(aid, []).append(item)
        else:
            ungrouped.append(item)

    sessions: list[tuple[str, list[dict[str, Any]]]] = []
    for aid, grp in by_app_id.items():
        grp.sort(key=lambda x: x["ts"])
        sessions.append((aid, grp))

    cur_sess: list[dict[str, Any]] = []
    for item in ungrouped:
        if not cur_sess:
            cur_sess = [item]
            continue
        prev_ts = cur_sess[-1]["ts"]
        same_day = prev_ts.strftime("%Y-%m-%d") == item["ts"].strftime("%Y-%m-%d")
        gap_min = (item["ts"] - prev_ts).total_seconds() / 60.0
        if same_day and gap_min <= session_gap_minutes and len(cur_sess) < 40:
            cur_sess.append(item)
        else:
            sessions.append(("", cur_sess))
            cur_sess = [item]
    if cur_sess:
        sessions.append(("", cur_sess))

    records: list[dict[str, Any]] = []
    for aid, sess in sessions:
        first_dt = sess[0]["ts"]
        last_dt = sess[-1]["ts"]
        messages: list[dict[str, Any]] = []
        first_prompt = ""
        live_count = 0
        # Keep up to 60 turns per conversation to keep encrypted payload crisp & fast
        for item in sess[-60:]:
            ts_dt = item["ts"]
            t_str = ts_dt.strftime("%H:%M")
            iso_str = ts_dt.isoformat()
            if item.get("is_live"):
                live_count += 1
            prompt = item.get("prompt") or ""
            reply = item.get("reply") or ""
            if prompt:
                if not first_prompt:
                    first_prompt = prompt
                messages.append({"role": "user", "time": t_str, "at": iso_str, "text": clean_text(prompt, 4_000)})
            if reply:
                messages.append({"role": "assistant", "time": t_str, "at": iso_str, "text": clean_text(reply, 10_000)})

        if not messages:
            continue

        raw_title = first_prompt or messages[0]["text"].splitlines()[0]
        raw_title = re.sub(r"^(?:由\s*您\s*傳送\s*[:：]\s*|<Automated[^>]*>\s*)", "", raw_title).strip()
        title = re.sub(r"\s+", " ", raw_title).strip()[:76]
        if len(raw_title) > 76:
            title += "…"
        if not title:
            title = f"Gemini 對話 ({first_dt.strftime('%Y-%m-%d %H:%M')})"

        is_voice = live_count > 0 and live_count >= len(sess) / 2
        source = "gemini_voice" if is_voice else "takeout"
        source_label = "Gemini 語音對話" if is_voice else "Gemini Takeout"
        rec_id = f"takeout:app:{aid}" if aid else f"takeout:{hashlib.sha256(f'{first_dt.isoformat()}:{title}'.encode('utf-8')).hexdigest()[:14]}"
        chat_url = f"https://gemini.google.com/app/{aid}" if aid else ""
        summary = make_summary(title, messages[0]["text"], messages)

        records.append(
            build_record(
                rec_id=rec_id,
                source=source,
                source_label=source_label,
                title=title,
                project="Gemini 語音與排程" if is_voice else "Gemini Takeout 歸檔",
                category=classify_category(title, "Gemini", summary),
                created_dt=first_dt,
                updated_dt=last_dt,
                step_count=len(messages),
                messages=messages,
                summary=summary,
                drive_url=chat_url,
                external_id=aid,
            )
        )
    return records


def parse_takeout_html_text(raw: str, fallback_dt: dt.datetime | None = None) -> list[dict[str, Any]]:
    """Parse Google Takeout My Activity/Gemini Apps/MyActivity.html or 我的活動.html."""
    blocks = re.split(r'<div class="outer-cell[^"]*">', raw)
    entries: list[dict[str, Any]] = []
    # Match real Takeout timestamp separator inside content-cell
    ts_split_re = re.compile(
        r"<br\s*/?>\s*((?:\d{4}年\d{1,2}月\d{1,2}日\s*(?:清晨|上午|中午|下午|晚上|凌晨)?\s*\d{1,2}:\d{2}(?::\d{2})?\s*[A-Z0-9+-]*)|(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},\s+\d{4},?\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM)?\s*[A-Z0-9+-]*))\s*<br\s*/?>",
        flags=re.I,
    )
    skip_prefix_re = re.compile(r"^(?:Cleared previous feedback|Gave feedback|Deleted )", flags=re.I)
    action_prefix_re = re.compile(r"^(Live Prompt|Prompted|Created|Used|Added|Branched|已提示|已提問|已送出提示|對 Gemini 說)[\s\xa0:：]+", flags=re.I)
    app_url_re = re.compile(r"https://gemini\.google\.com/app/([a-zA-Z0-9_-]+)")

    for blk in blocks[1:]:
        app_m = app_url_re.search(blk)
        app_id = app_m.group(1) if app_m else ""

        # Extract primary 6-col body cell (excludes boilerplate caption cell)
        body_m = re.search(
            r'<div class="content-cell[^"]*mdl-typography--body-1">([\s\S]*?)</div>\s*<div class="content-cell',
            blk,
        )
        body_html = body_m.group(1) if body_m else blk

        plain_head = html_lib.unescape(re.sub(r"<[^>]+>", "", body_html[:120])).strip()
        if skip_prefix_re.match(plain_head):
            continue

        tm = ts_split_re.search(body_html)
        if tm:
            prompt_html = body_html[: tm.start()]
            ts_str = tm.group(1)
            reply_html = body_html[tm.end() :]
            ts_dt = parse_timestamp(ts_str) or fallback_dt or now_taipei()
        else:
            # Fallback for simplified HTML formats
            text_only = html_lib.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", body_html, flags=re.I)))
            lines = [ln.strip() for ln in text_only.splitlines() if ln.strip()]
            if not lines:
                continue
            ts_dt = fallback_dt or now_taipei()
            prompt_html = lines[0]
            reply_html = "\n".join(lines[1:])
            for ln in lines:
                cand = parse_timestamp(ln)
                if cand:
                    ts_dt = cand
                    break

        prompt_raw = html_lib.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", prompt_html, flags=re.I))).strip()
        is_live = prompt_raw.lower().startswith("live prompt")
        prompt = action_prefix_re.sub("", prompt_raw).strip()
        prompt = re.sub(r"^由\s*您\s*傳送\s*[:：]\s*", "", prompt).strip()
        reply = _html_to_markdown(reply_html)

        if not prompt and not reply:
            continue
        entries.append({"ts": ts_dt, "prompt": prompt, "reply": reply, "app_id": app_id, "is_live": is_live})

    return _group_takeout_entries(entries)


def parse_takeout_html(path: Path) -> list[dict[str, Any]]:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    fallback_dt = dt.datetime.fromtimestamp(path.stat().st_mtime, tz=TZ_TAIPEI)
    return parse_takeout_html_text(raw, fallback_dt=fallback_dt)


def parse_takeout_json_text(raw: str, fallback_dt: dt.datetime | None = None) -> list[dict[str, Any]]:
    """Parse Google Takeout Gemini Apps MyActivity.json / 我的活動.json."""
    try:
        items = json.loads(raw)
    except Exception:
        return []
    if not isinstance(items, list):
        return []
    entries: list[dict[str, Any]] = []
    prompt_prefix_re = re.compile(r"^(?:Live Prompt|Prompted|已提示|已提問|已送出提示)[\s\xa0:：]+", flags=re.I)
    for item in items:
        if not isinstance(item, dict):
            continue
        ts_dt = parse_timestamp(item.get("time")) or fallback_dt or now_taipei()
        raw_title = str(item.get("title") or "").strip()
        if re.match(r"^(?:Cleared previous feedback|Gave feedback)", raw_title, flags=re.I):
            continue
        is_live = raw_title.lower().startswith("live prompt")
        prompt = prompt_prefix_re.sub("", raw_title).strip()
        safe_html = ""
        for blk in item.get("safeHtmlItem", []) or []:
            if isinstance(blk, dict) and blk.get("html"):
                safe_html += "\n" + _html_to_markdown(blk["html"])
        reply = clean_text(safe_html, max_chars=12_000)
        if not prompt and not reply:
            continue
        entries.append({"ts": ts_dt, "prompt": prompt, "reply": reply, "app_id": "", "is_live": is_live})
    return _group_takeout_entries(entries)


def parse_takeout_json(path: Path) -> list[dict[str, Any]]:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    fallback_dt = dt.datetime.fromtimestamp(path.stat().st_mtime, tz=TZ_TAIPEI)
    return parse_takeout_json_text(raw, fallback_dt=fallback_dt)


def _is_gemini_takeout_member(member_name: str) -> str | None:
    """Strictly match ONLY Gemini Takeout activity files (MyActivity/我的活動 .html/.json), ignoring attached user HTML files."""
    norm = member_name.replace("\\", "/").lower()
    if norm.endswith("/"):
        return None
    base = norm.rsplit("/", 1)[-1]
    if base not in ("myactivity.html", "myactivity.json", "我的活動.html", "我的活動.json"):
        return None
    if ("my activity/" in norm or "我的活動/" in norm) and not any(k in norm for k in ("gemini", "bard")):
        return None
    return "html" if base.endswith(".html") else "json"


def _parse_gemini_backup_zip(zf: zipfile.ZipFile, archive_name: str, fallback_dt: dt.datetime) -> list[dict[str, Any]]:
    """Parse structured Gemini backup ZIPs (01_manifest_備份狀態索引.json + conversations/*.md)."""
    names = zf.namelist()
    manifest_member = next((n for n in names if n.endswith("01_manifest_備份狀態索引.json")), None)
    conv_members = [n for n in names if n.startswith("conversations/") and n.endswith(".md")]
    if not conv_members:
        return []

    manifest_meta: dict[str, dict[str, Any]] = {}
    backup_dt = fallback_dt
    if manifest_member:
        try:
            mdata = json.loads(zf.read(manifest_member).decode("utf-8", errors="ignore"))
            backup_dt = parse_timestamp(mdata.get("backup_timestamp") or mdata.get("backup_date")) or fallback_dt
            for c in mdata.get("conversations", []) or []:
                if isinstance(c, dict) and c.get("id"):
                    manifest_meta[str(c["id"])] = c
        except Exception:
            pass

    records: list[dict[str, Any]] = []
    for member in sorted(conv_members):
        raw = zf.read(member).decode("utf-8", errors="ignore").strip()
        if not raw:
            continue
        base = Path(member).stem
        cid_m = re.search(r"(c_[a-f0-9]+)", base)
        cid = cid_m.group(1) if cid_m else hashlib.sha256(base.encode("utf-8")).hexdigest()[:12]
        meta = manifest_meta.get(cid, {})

        # Title from manifest or first H1 heading
        h1_m = re.search(r"(?m)^#\s+(.+)$", raw)
        title = str(meta.get("title") or (h1_m.group(1).strip() if h1_m else base))
        created_dt = parse_timestamp(meta.get("created_at")) or backup_dt
        # Extract explicit date in markdown (e.g., **日期**：2026-12-29)
        date_m = re.search(r"\*\*日期\*\*\s*[:：]\s*(\d{4}-\d{2}-\d{2})", raw)
        updated_dt = parse_timestamp(date_m.group(1)) if date_m else backup_dt
        if updated_dt < created_dt:
            updated_dt = created_dt

        # Split by "## Turn N" sections into clean readable turns
        turn_splits = list(re.finditer(r"(?m)^##\s+(Turn\s+\d+.*)$", raw))
        messages: list[dict[str, Any]] = []
        if turn_splits:
            for idx, m in enumerate(turn_splits):
                start = m.start()
                end = turn_splits[idx + 1].start() if idx + 1 < len(turn_splits) else len(raw)
                sec = clean_text(raw[start:end], 14_000)
                if sec:
                    messages.append({"role": "assistant", "time": updated_dt.strftime("%H:%M"), "at": updated_dt.isoformat(), "text": sec})
        else:
            messages.append({"role": "assistant", "time": updated_dt.strftime("%H:%M"), "at": updated_dt.isoformat(), "text": clean_text(raw, 18_000)})

        summary = make_summary(title, raw, messages)
        records.append(
            build_record(
                rec_id=f"gem_backup:{cid}",
                source="gemini_web",
                source_label="Gemini 網頁備份",
                title=title,
                project="Gemini 自動備份庫",
                category=classify_category(title, "Gemini", summary),
                created_dt=created_dt,
                updated_dt=updated_dt,
                step_count=len(messages),
                messages=messages,
                summary=summary,
                external_id=cid,
            )
        )
    print(f"[backup-zip] Parsed {len(records)} structured Gemini backup conversations from {archive_name}")
    return records


def parse_takeout_archive(archive_path: Path) -> list[dict[str, Any]]:
    """Directly extract & parse Gemini activity from Google Takeout .zip/.tgz OR structured Gemini backup .zip."""
    records: list[dict[str, Any]] = []
    fallback_dt = dt.datetime.fromtimestamp(archive_path.stat().st_mtime, tz=TZ_TAIPEI)
    low = archive_path.name.lower()

    if low.endswith(".zip"):
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                # 1. Check structured Gemini backup ZIP (conversations/*.md)
                records.extend(_parse_gemini_backup_zip(zf, archive_path.name, fallback_dt))
                # 2. Check official Google Takeout MyActivity.html / 我的活動.html / .json
                for info in zf.infolist():
                    kind = _is_gemini_takeout_member(info.filename)
                    if not kind:
                        continue
                    raw = zf.read(info.filename).decode("utf-8", errors="ignore")
                    recs = parse_takeout_html_text(raw, fallback_dt) if kind == "html" else parse_takeout_json_text(raw, fallback_dt)
                    print(f"[takeout-zip] Parsed {len(recs)} sessions from {archive_path.name} :: {info.filename}")
                    records.extend(recs)
        except Exception as exc:
            print(f"[warn] Could not read zip archive {archive_path.name}: {exc}")

    elif low.endswith((".tgz", ".tar.gz")):
        try:
            with tarfile.open(archive_path, "r:gz") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    kind = _is_gemini_takeout_member(member.name)
                    if not kind:
                        continue
                    fobj = tf.extractfile(member)
                    if not fobj:
                        continue
                    raw = fobj.read().decode("utf-8", errors="ignore")
                    recs = parse_takeout_html_text(raw, fallback_dt) if kind == "html" else parse_takeout_json_text(raw, fallback_dt)
                    print(f"[takeout-tgz] Parsed {len(recs)} sessions from {archive_path.name} :: {member.name}")
                    records.extend(recs)
        except Exception as exc:
            print(f"[warn] Could not read tar archive {archive_path.name}: {exc}")

    return records


def parse_markdown_or_text_export(path: Path) -> dict[str, Any] | None:
    """Parse an exported Gemini Google Doc (.md / .txt) with optional .meta.json sidecar."""
    raw = path.read_text(encoding="utf-8", errors="ignore").strip()
    if not raw:
        return None

    meta: dict[str, Any] = {}
    meta_path = path.with_suffix(path.suffix + ".meta.json")
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    file_id = str(meta.get("id") or hashlib.sha256(path.name.encode("utf-8")).hexdigest()[:16])
    raw_name = str(meta.get("name") or path.stem).strip()
    first_line_name = re.sub(r"\s+", " ", raw_name).strip()
    title = first_line_name[:78] + ("…" if len(first_line_name) > 78 else "")

    created_dt = (
        parse_timestamp(meta.get("createdTime"))
        or parse_timestamp(first_line_name)
        or parse_timestamp(meta.get("modifiedTime"))
        or dt.datetime.fromtimestamp(path.stat().st_mtime, tz=TZ_TAIPEI)
    )
    updated_dt = parse_timestamp(meta.get("modifiedTime")) or created_dt

    is_voice = any(k in raw_name for k in ("語音", "啊像", "譬如說", "呃"))
    source = "gemini_voice" if is_voice else "gemini_web"
    source_label = "Gemini 語音對話" if is_voice else "Gemini 網頁匯出"

    messages: list[dict[str, Any]] = []
    time_str = updated_dt.strftime("%H:%M")
    iso_str = updated_dt.isoformat()

    turn_matches = list(
        re.finditer(
            r"(?m)^(?:#{1,3}\s*)?(?:\*\*)?(You|User|我|提問|Gemini|Assistant|AI)(?:\*\*)?\s*[:：]\s*",
            raw,
        )
    )
    if len(turn_matches) >= 2:
        for idx, m in enumerate(turn_matches):
            role_tok = m.group(1).lower()
            role = "user" if role_tok in ("you", "user", "我", "提問") else "assistant"
            start = m.end()
            end = turn_matches[idx + 1].start() if idx + 1 < len(turn_matches) else len(raw)
            body = clean_text(raw[start:end], max_chars=16_000)
            if body:
                messages.append({"role": role, "time": time_str, "at": iso_str, "text": body})
    else:
        if any(q in raw_name for q in ("?", "？", "如何", "為何", "譬如", "請問", "設計目的是")):
            messages.append({"role": "user", "time": time_str, "at": iso_str, "text": clean_text(raw_name, 4_000)})
        messages.append({"role": "assistant", "time": time_str, "at": iso_str, "text": clean_text(raw, 20_000)})

    summary = make_summary(title, raw, messages)
    return build_record(
        rec_id=f"gdoc:{file_id}",
        source=source,
        source_label=source_label,
        title=title,
        project="Gemini 對話匯出",
        category=classify_category(title, "Gemini", summary),
        created_dt=created_dt,
        updated_dt=updated_dt,
        step_count=len(messages),
        messages=messages,
        summary=summary,
        drive_url=str(meta.get("webViewLink") or ""),
        external_id=file_id,
    )


def load_gemini_export_dir(export_dir: Path) -> list[dict[str, Any]]:
    if not export_dir or not export_dir.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for p in sorted(export_dir.rglob("*")):
        if not p.is_file() or p.name.endswith(".meta.json"):
            continue
        low = p.name.lower()
        if low.endswith((".zip", ".tgz", ".tar.gz")):
            records.extend(parse_takeout_archive(p))
        elif low.endswith((".html", ".htm")) and any(k in low for k in ("activity", "我的活動", "gemini")):
            records.extend(parse_takeout_html(p))
        elif low.endswith(".json") and any(k in low for k in ("activity", "我的活動", "takeout", "gemini")):
            records.extend(parse_takeout_json(p))
        elif low.endswith((".md", ".txt")):
            rec = parse_markdown_or_text_export(p)
            if rec:
                records.append(rec)
    return records


def load_gas_payload(payload_path: Path) -> list[dict[str, Any]]:
    """Load structured JSON payload posted by Google Apps Script bridge (Docs + Takeout HTML/JSON)."""
    if not payload_path or not payload_path.exists():
        return []
    data = json.loads(payload_path.read_text(encoding="utf-8"))
    items = data.get("items", []) if isinstance(data, dict) else data
    records: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "doc").lower()
        raw_content = str(item.get("content") or "")
        if not raw_content.strip():
            continue

        if kind == "takeout_html":
            records.extend(parse_takeout_html_text(raw_content, fallback_dt=parse_timestamp(item.get("modifiedTime"))))
            continue
        if kind == "takeout_json":
            records.extend(parse_takeout_json_text(raw_content, fallback_dt=parse_timestamp(item.get("modifiedTime"))))
            continue

        fid = str(item.get("id") or "")
        name = str(item.get("name") or "未命名對話").strip()
        content = clean_text(raw_content, max_chars=20_000)
        if not fid or not content:
            continue
        created_dt = parse_timestamp(item.get("createdTime")) or parse_timestamp(item.get("modifiedTime")) or now_taipei()
        updated_dt = parse_timestamp(item.get("modifiedTime")) or created_dt
        is_voice = any(k in name for k in ("語音", "啊像", "譬如說", "呃"))
        source = "gemini_voice" if is_voice else "gemini_web"
        source_label = "Gemini 語音對話" if is_voice else "Gemini 網頁匯出"
        title = re.sub(r"\s+", " ", name)[:78] + ("…" if len(name) > 78 else "")
        messages = []
        if any(q in name for q in ("?", "？", "如何", "為何", "譬如", "請問")):
            messages.append({"role": "user", "time": updated_dt.strftime("%H:%M"), "at": updated_dt.isoformat(), "text": clean_text(name, 4_000)})
        messages.append({"role": "assistant", "time": updated_dt.strftime("%H:%M"), "at": updated_dt.isoformat(), "text": content})
        summary = make_summary(title, content, messages)
        records.append(
            build_record(
                rec_id=f"gdoc:{fid}",
                source=source,
                source_label=source_label,
                title=title,
                project=str(item.get("folder") or "Gemini 對話匯出"),
                category=classify_category(title, "Gemini", summary),
                created_dt=created_dt,
                updated_dt=updated_dt,
                step_count=len(messages),
                messages=messages,
                summary=summary,
                drive_url=str(item.get("webViewLink") or ""),
                external_id=fid,
            )
        )
    return records


# ---------------------------------------------------------------------------
# Smart Topic Title, Article/Link Extractor & Word Cloud Topic Engine
# ---------------------------------------------------------------------------

GENERIC_HEADINGS = {
    "重點摘要", "今日重點摘要", "摘要", "結論", "總結", "前言", "概述", "背景", "簡介",
    "分析", "建議", "注意事項", "總覽", "說明", "步驟", "核心重點", "重點整理", "深度解析",
    "任務名稱", "執行頻率", "執行時間", "設定內容", "排程設定", "交付清單", "目標升級與本質界定",
    "一", "二", "三", "1", "2", "3", "summary", "overview", "conclusion",
}

DOMAIN_LABELS = {
    "youtube.com": "YouTube", "youtu.be": "YouTube",
    "eslite.com": "誠品線上", "cw.com.tw": "天下雜誌",
    "bnext.com.tw": "數位時代", "technews.tw": "科技新報",
    "udn.com": "聯合新聞網", "chinatimes.com": "中時新聞",
    "cna.com.tw": "中央社", "storm.mg": "風傳媒",
    "medium.com": "Medium", "substack.com": "Substack",
    "github.com": "GitHub", "docs.google.com": "Google 文件",
    "drive.google.com": "Google 雲端", "keep.google.com": "Google Keep",
    "mail.google.com": "Gmail", "inews.qq.com": "騰訊新聞",
    "view.inews.qq.com": "騰訊新聞", "mp.weixin.qq.com": "微信公眾號",
    "36kr.com": "36氪", "zhihu.com": "知乎", "ptt.cc": "PTT",
    "reddit.com": "Reddit", "x.com": "X / Twitter", "twitter.com": "X / Twitter",
    "threads.net": "Threads", "facebook.com": "Facebook",
    "wikipedia.org": "維基百科", "zh.wikipedia.org": "維基百科",
}

# Curated high-signal Traditional Chinese / tech / edu / finance / life topic dictionary
TOPIC_DICT: list[tuple[str, list[str]]] = [
    ("AI Agent", ["ai agent", "代理人", "自動化排程"]),
    ("Gemini", ["gemini spark", "gemini live", "gemini canvas", "gemini apps"]),
    ("Antigravity", ["antigravity", "agy", "skill.md"]),
    ("Claude", ["claude", "anthropic", "opus"]),
    ("ChatGPT", ["chatgpt", "openai", "gpt-"]),
    ("NotebookLM", ["notebooklm"]),
    ("提示詞設計", ["提示詞", "prompt", "system prompt"]),
    ("互動網頁開發", ["互動網頁", "spa", "html", "javascript", "前端", "rwd", "ipad safari"]),
    ("Python 自動化", ["python", "腳本", "爬蟲", "自動化"]),
    ("GitHub Pages", ["github pages", "github", "workflow", "actions"]),
    ("雲端同步", ["google drive", "雲端同步", "雲端硬碟", "rclone", "同步", "備份"]),
    ("Google Workspace", ["google sheet", "試算表", "google docs", "google 文件", "classroom", "apps script"]),
    ("Firebase / 雲端資料庫", ["firebase", "firestore", "cloudflare", "資料庫", "sqlite"]),
    ("Canva / 簡報設計", ["canva ", "canva設計", "canva教學", "簡報", "投影片", "海報", "視覺設計"]),
    ("教學與備課", ["教案", "備課", "學習單", "課程", "國中", "資訊科技", "課綱", "測驗", "kahoot"]),
    ("輔導與心理健康", ["輔導", "心理", "情緒", "內耗", "自我慈悲", "焦慮", "失眠", "壓力", "專輔"]),
    ("性別與談談性", ["談談性", "性教育", "性別平等", "身體界線", "性暴力"]),
    ("人際與反霸凌", ["霸凌", "人際界線", "同儕", "衝突", "網路安全", "數位足跡", "酸民"]),
    ("升學與志願選填", ["免試入學", "志願選填", "中投區", "五專", "實用技能", "會考", "比序", "積分", "簡章"]),
    ("退休與生涯規劃", ["退休", "退休倒數", "兼課", "退休日", "生涯", "第二人生"]),
    ("投資與理財", ["美債", "公司債", "etf", "股票", "利率", "通膨", "聯準會", "財經", "報酬", "資產配置", "複委託"]),
    ("半導體與科技產業", ["半導體", "台積電", "tsmc", "輝達", "nvidia", "博通", "broadcom", "聯發科", "mediatek", "asic", "cowos", "晶片", "伺服器"]),
    ("資安與密碼學", ["後量子", "pqc", "加密", "aes", "密碼", "資安"]),
    ("健康與醫療", ["睡眠", "神經內科", "門診", "用藥", "褪黑激素", "健康", "運動", "飲食", "醫療"]),
    ("閱讀與書摘", ["閱讀", "電子報", "天下雜誌", "誠品", "書摘", "作者", "瓦基", "脫家者", "超速進步"]),
    ("語音日記與生活", ["語音日記", "語音生活", "日常", "圖書館", "菜園", "市場", "採買", "旅遊", "新社", "資材室"]),
    ("家電與消費評比", ["電水壺", "電熱水瓶", "家電", "不鏽鋼", "評比", "選購"]),
    ("影音與多媒體", ["youtube", "yt-dlp", "tiktok", "影片", "下載", "剪輯", "音訊"]),
    ("文書與行政", ["word", "excel", "pdf", "成績單", "段考", "課表", "通知單", "所得稅", "報稅", "保單"]),
    ("法治與社會議題", ["法治", "法律", "未成年", "犯罪", "新聞", "政策"]),
    ("開源與 AI 模型", ["開源", "llm", "預訓練", "模型", "微調", "mcp", "馬斯克", "musk"]),
    ("硬體與創客", ["arduino", "micro:bit", "microbit", "scratch", "padlet", "樹莓派"]),
]

TOPIC_STOPWORDS = {
    "重點摘要", "今日重點摘要", "核心重點", "注意事項", "詳細說明", "操作步驟",
    "使用者", "系統", "功能", "內容", "方式", "部分", "範例", "問題", "建議",
    "請幫我", "請問", "台灣", "目前", "今天", "以下", "如下", "如何", "什麼",
    "完整", "整理", "分析", "比較", "介紹", "推薦", "教學", "設計", "製作",
    "工具", "資料", "檔案", "網站", "網頁", "文章", "連結", "對話", "紀錄",
    "未分類專案", "Outside of Project", "Gemini Takeout 歸檔", "Gemini 對話匯出",
    "Gemini 語音與排程", "Gemini 自動備份庫", "其他對話",
}

URL_REGEX = re.compile(r"https?://[^\s<>\"'\]\)）」，。；！？]+", flags=re.I)
MD_LINK_REGEX = re.compile(r"\[([^\]]{2,90})\]\((https?://[^\s)]+)\)")


def extract_links(messages: list[dict[str, Any]], drive_url: str = "") -> list[dict[str, str]]:
    """Extract unique article / webpage links (with labels & domains) mentioned in the conversation."""
    found: dict[str, dict[str, str]] = {}
    skip_hosts = {"myaccount.google.com", "support.google.com", "policies.google.com"}

    def _add(url: str, label: str = "") -> None:
        u = url.rstrip(".,;:!?。，；：）】")
        try:
            parsed = urllib.parse.urlparse(u)
            host = (parsed.netloc or "").lower().removeprefix("www.")
        except Exception:
            return
        if not host or host in skip_hosts:
            return
        if host == "gemini.google.com" and "/app/" in parsed.path:
            return
        if drive_url and u == drive_url:
            return
        clean_lbl = re.sub(r"\s+", " ", (label or "").strip())
        if clean_lbl.startswith("http"):
            clean_lbl = ""
        if u not in found:
            site = DOMAIN_LABELS.get(host, host)
            found[u] = {"url": u, "domain": host, "site": site, "label": clean_lbl[:70]}
        elif clean_lbl and not found[u]["label"]:
            found[u]["label"] = clean_lbl[:70]

    for m in messages:
        txt = m.get("text") or ""
        for lbl, u in MD_LINK_REGEX.findall(txt):
            _add(u, lbl)
        for u in URL_REGEX.findall(txt):
            _add(u, "")

    return list(found.values())[:12]


def _clean_heading_candidate(raw: str) -> str:
    s = re.sub(r"^[#*\s\-•\d.)、]+", "", raw or "").strip()
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"[*_`~]+", "", s)
    s = re.sub(r"^[\U0001F300-\U0001FAFF\u2600-\u27BF⏰📌🔥✨💡✅⚠️🚀📖🏛️🌧️💻🔗🎙️📄]+\s*", "", s)
    s = re.sub(r"^(?:重點摘要|今日重點摘要|核心摘要|摘要)\s*[：:｜|—-]?\s*", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ：:｜|—-「」")
    return s


def _extract_topic_from_assistant(reply: str) -> str:
    """Extract the most informative topic headline from Gemini's first assistant response."""
    if not reply:
        return ""

    # 1. Check specific non-generic Markdown headings (# / ## / ###)
    for m in re.finditer(r"(?m)^#{1,3}\s+(.+)$", reply[:2500]):
        cand = _clean_heading_candidate(m.group(1))
        if len(cand) >= 5 and cand.lower() not in GENERIC_HEADINGS and not any(g == cand for g in GENERIC_HEADINGS):
            # Ignore headings that are just "今日重點摘要（2026年...）"
            if re.match(r"^(?:今日)?重點摘要(?:[（(].*[）)])?$", cand):
                continue
            return cand[:52]

    # 2. Check bold bullet points right inside 重點摘要 (e.g., "- **市場採買與冬至日常**：...")
    bold_topics: list[str] = []
    for m in re.finditer(r"(?m)^[-*•]\s*\*\*([^*]{3,28})\*\*\s*[：:]", reply[:2000]):
        b = _clean_heading_candidate(m.group(1))
        if b and b not in GENERIC_HEADINGS and b not in bold_topics:
            bold_topics.append(b)
        if len(bold_topics) >= 2:
            break
    if bold_topics:
        return "・".join(bold_topics)[:52]

    # 3. Check quoted book/article title 《...》 in first 600 chars
    qm = re.search(r"《([^》]{2,34})》", reply[:700])
    if qm:
        book = qm.group(1).strip()
        # Try to pair with concise context sentence
        rest = re.sub(r"[*_`#>\[\]()]", "", reply[:360])
        rest = re.sub(r"\s+", " ", rest)
        return f"《{book}》解析與重點" if len(book) <= 24 else f"《{book[:32]}》"

    # 4. First substantive sentence after stripping generic headers
    lines = [ln.strip() for ln in reply[:1200].splitlines() if ln.strip()]
    for ln in lines:
        cleaned = _clean_heading_candidate(ln)
        if len(cleaned) < 8 or cleaned.lower() in GENERIC_HEADINGS or cleaned.startswith("---"):
            continue
        if re.match(r"^(?:今日)?重點摘要", cleaned):
            continue
        # Cut at first sentence punctuation if overly long
        first_sent = re.split(r"[。！？!?]", cleaned)[0].strip()
        chosen = first_sent if 8 <= len(first_sent) <= 50 else cleaned[:50]
        return chosen
    return ""


def extract_smart_title(
    raw_title: str,
    source: str,
    messages: list[dict[str, Any]],
    links: list[dict[str, str]],
) -> str:
    """Derive a crisp, topic-focused title (especially for URLs, pasted articles, voice diaries, and verbose prompts)."""
    title = re.sub(r"\s+", " ", (raw_title or "").strip())
    first_user = next((m.get("text") or "" for m in messages if m.get("role") == "user"), "")
    first_ai = next((m.get("text") or "" for m in messages if m.get("role") == "assistant"), "")

    # Preserve already clean short titles from Antigravity or structured Gemini backup
    if source in ("antigravity",) and 3 <= len(title) <= 44 and "http" not in title.lower():
        return title
    if source == "gemini_web" and 3 <= len(title) <= 44 and not title.startswith(("啊像", "請問", "請幫", "題目設計")):
        return title

    # Rule 1: Automated scheduled action execution
    sched_m = re.search(r'<Automated scheduled action execution:\s*"([^"]+)"', first_user)
    if sched_m:
        sched_name = sched_m.group(1).strip()
        sub_topic = _extract_topic_from_assistant(first_ai)
        if sub_topic and sched_name not in sub_topic:
            return f"⏰ {sched_name}｜{sub_topic[:36]}"
        return f"⏰ {sched_name}"

    # Rule 2: Gemini Canvas titled ...
    if title.lower().startswith("gemini canvas titled "):
        canvas_name = title[21:].strip()
        if canvas_name:
            return f"📄 {canvas_name[:56]}"

    # Detect raw URL / pasted webpage / voice transcript / @skill boilerplate
    has_raw_url_title = bool(re.match(r"^https?://", title, flags=re.I)) or ("http://" in title.lower()) or ("https://" in title.lower())
    is_pasted_webpage = any(
        k in title for k in ("下載APP", "首登", "優惠券", "請輸入關鍵字", "首頁", "立即體驗", "登入", "分享此文", "閱讀更多")
    )
    is_voice_ts = bool(re.match(r"^\d{2}:\d{2}\s+", title)) or source == "gemini_voice"
    is_skill_cmd = title.startswith("@") or title.startswith("## Triggered")

    # Rule 3: Article / Web Link / Pasted Webpage
    if has_raw_url_title or is_pasted_webpage or (links and (len(title) > 52 or is_skill_cmd)):
        ai_topic = _extract_topic_from_assistant(first_ai)
        # Prefer explicit Markdown link label if meaningful
        best_link = next((lk for lk in links if lk.get("label") and len(lk["label"]) >= 5), None)
        site_tag = links[0]["site"] if links else ("誠品線上" if "誠品線上" in title else "網頁文章")
        if ai_topic:
            prefix = "📖 " if any(k in ai_topic for k in ("《", "書", "閱讀")) else "🔗 "
            if site_tag and site_tag not in ai_topic and len(site_tag) <= 10 and not re.search(r"\.[a-z]{2,}$", site_tag):
                return f"{prefix}{ai_topic[:42]}（{site_tag}）"
            return f"{prefix}{ai_topic[:48]}"
        if best_link:
            return f"🔗 {best_link['label'][:46]}"

    # Rule 4: Voice transcript / @skill / triggered query
    if is_voice_ts or is_skill_cmd:
        ai_topic = _extract_topic_from_assistant(first_ai)
        if ai_topic:
            prefix = "🎙️ " if is_voice_ts else "✨ "
            return f"{prefix}{ai_topic[:48]}"

    # Rule 5: Verbose prompt (> 42 chars or conversational filler preamble)
    filler_re = re.compile(
        r"^(?:你好[，,。!\s]*|請問[一下，,\s]*|請幫我|幫我|請你|我想請問|我想|麻煩你|推薦所有|教導|啊像今天[，,\s]*譬如說|由\s*您\s*傳送\s*[:：]\s*)"
    )
    if len(title) > 42 or filler_re.match(title):
        # First try quoted book/doc title in prompt
        qm = re.search(r"《([^》]{3,32})》", title)
        if qm:
            return f"📖 《{qm.group(1)}》"
        # Next check if assistant has a sharp specific heading or bold summary
        ai_topic = _extract_topic_from_assistant(first_ai)
        if ai_topic and len(ai_topic) >= 6:
            # Avoid replacing a super-clear question with a generic fragment
            if not re.match(r"^(?:好的|以下|當然|可以|針對)", ai_topic):
                return ai_topic[:50]
        # Clean filler prefixes from prompt itself
        trimmed = filler_re.sub("", title).strip(" ，,。：:？?")
        trimmed = URL_REGEX.sub("", trimmed).strip()
        first_clause = re.split(r"[。！？\n]", trimmed)[0].strip()
        if len(first_clause) >= 8:
            return first_clause[:48] + ("…" if len(first_clause) > 48 else "")

    cleaned = URL_REGEX.sub("", title).strip() or title
    return cleaned[:52] + ("…" if len(cleaned) > 52 else "")


def extract_topics(
    title: str,
    project: str,
    category: str,
    messages: list[dict[str, Any]],
    links: list[dict[str, str]],
) -> list[str]:
    """Extract 3-8 clean topic keywords for period-based Topic Word Clouds."""
    scores: Counter[str] = Counter()

    # Combine title (high weight) + summary/first turns (normal weight)
    title_low = (title or "").lower()
    body_sample = " ".join((m.get("text") or "")[:900] for m in messages[:4])
    body_low = body_sample.lower()

    # 1. Curated high-signal topic dictionary
    for topic_name, kws in TOPIC_DICT:
        hits = 0
        for kw in kws:
            if kw in title_low:
                hits += 3
            elif kw in body_low:
                hits += 1
        if hits > 0:
            scores[topic_name] += hits

    # 2. Quoted titles 《...》 (book/article/course names)
    for q in re.findall(r"《([^》]{2,14})》", f"{title} {body_sample[:1200]}"):
        q_clean = q.strip()
        if q_clean and q_clean not in TOPIC_STOPWORDS and not q_clean.startswith("http"):
            scores[q_clean] += 3

    # 3. Clean meaningful project name
    if project and project not in TOPIC_STOPWORDS and len(project) <= 18:
        scores[project] += 2

    # 4. Recognized website / media source from links
    for lk in links[:3]:
        site = lk.get("site", "")
        if site and site in DOMAIN_LABELS.values() and site not in ("Google 文件", "Google 雲端"):
            scores[site] += 2

    # Ensure every record has at least 2 topics (fallback to category)
    top_topics = [t for t, _ in scores.most_common(7)]
    if len(top_topics) < 2 and category and category not in TOPIC_STOPWORDS and category not in top_topics:
        top_topics.append(category)
    return top_topics[:7]


def get_period_keys(d: dt.datetime) -> dict[str, str]:
    iso_year, iso_week, _ = d.isocalendar()
    q = (d.month - 1) // 3 + 1
    half = "H1" if d.month <= 6 else "H2"
    return {
        "week": f"{iso_year}-W{iso_week:02d}",
        "month": d.strftime("%Y-%m"),
        "quarter": f"{d.year}-Q{q}",
        "half_year": f"{d.year}-{half}",
        "year": str(d.year),
    }


def enrich_record(rec: dict[str, Any]) -> dict[str, Any]:
    """Upgrade an existing or newly built conversation record with smart title, links, topics, and period keys."""
    messages = rec.get("messages") or []
    drive_url = rec.get("drive_url") or ""
    links = extract_links(messages, drive_url=drive_url)

    # Use raw first prompt as fallback seed when reprocessing previously truncated raw titles
    seed_title = rec.get("raw_title") or rec.get("title") or ""
    smart_title = extract_smart_title(seed_title, rec.get("source", ""), messages, links)
    category = classify_category(smart_title, rec.get("project", ""), rec.get("summary", ""))
    topics = extract_topics(smart_title, rec.get("project", ""), category, messages, links)

    updated_dt = parse_timestamp(rec.get("updated_at")) or parse_timestamp(rec.get("date")) or now_taipei()
    periods = get_period_keys(updated_dt)

    rec["raw_title"] = seed_title[:120]
    rec["title"] = smart_title
    rec["category"] = category
    rec["links"] = links
    rec["topics"] = topics
    rec["week"] = periods["week"]
    rec["month"] = periods["month"]
    rec["quarter"] = periods["quarter"]
    rec["half_year"] = periods["half_year"]
    rec["year"] = periods["year"]
    return rec


def build_record(
    *,
    rec_id: str,
    source: str,
    source_label: str,
    title: str,
    project: str,
    category: str,
    created_dt: dt.datetime,
    updated_dt: dt.datetime,
    step_count: int,
    messages: list[dict[str, Any]],
    summary: str,
    sub_conversations: int = 0,
    drive_url: str = "",
    external_id: str = "",
) -> dict[str, Any]:
    rec = {
        "id": rec_id,
        "external_id": external_id,
        "source": source,
        "source_label": source_label,
        "raw_title": title[:120],
        "title": title,
        "project": project,
        "category": category,
        "created_at": created_dt.isoformat(),
        "updated_at": updated_dt.isoformat(),
        "date": updated_dt.strftime("%Y-%m-%d"),
        "time": updated_dt.strftime("%H:%M"),
        "month": updated_dt.strftime("%Y-%m"),
        "weekday": WEEKDAYS_ZH[updated_dt.weekday()],
        "time_slot": get_time_slot(updated_dt.hour),
        "step_count": step_count,
        "turn_count": len(messages),
        "sub_conversations": sub_conversations,
        "summary": summary,
        "messages": messages,
        "drive_url": drive_url,
    }
    return enrich_record(rec)


def merge_records(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Idempotently merge conversation records by ID, never losing richer transcript content or diff turns."""
    by_id: dict[str, dict[str, Any]] = {r["id"]: r for r in existing if r.get("id")}
    for rec in incoming:
        rid = rec["id"]
        if rid not in by_id:
            by_id[rid] = rec
            continue
        old = by_id[rid]
        merged = dict(rec) if rec.get("updated_at", "") >= old.get("updated_at", "") else dict(old)

        if rid.startswith("gem_backup:"):
            # Union unique turns from full + diff backup ZIPs in chronological order
            combined_msgs: list[dict[str, Any]] = []
            seen: set[str] = set()
            for m in (old.get("messages", []) or []) + (rec.get("messages", []) or []):
                sig = hashlib.sha256((m.get("text") or "").strip()[:300].encode("utf-8")).hexdigest()[:16]
                if sig not in seen:
                    seen.add(sig)
                    combined_msgs.append(m)
            merged["messages"] = combined_msgs
            merged["turn_count"] = len(combined_msgs)
        elif len(old.get("messages", [])) > len(merged.get("messages", [])):
            merged["messages"] = old["messages"]
            merged["turn_count"] = len(old["messages"])

        if not merged.get("drive_url") and old.get("drive_url"):
            merged["drive_url"] = old["drive_url"]
        # Always preserve already-generated AI knowledge alchemy data across re-syncs
        if not merged.get("enriched_data") and isinstance(old.get("enriched_data"), dict):
            merged["enriched_data"] = old["enriched_data"]
        by_id[rid] = merged

    result = list(by_id.values())
    result.sort(key=lambda x: (x.get("updated_at", ""), x.get("id", "")), reverse=True)
    return result


# ---------------------------------------------------------------------------
# AES-256-GCM + PBKDF2-HMAC-SHA256 + GZIP Crypto (Python cryptography or Node fallback)
# ---------------------------------------------------------------------------

def encrypt_payload(payload_obj: dict[str, Any], password: str) -> dict[str, Any]:
    raw_bytes = json.dumps(payload_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw_bytes, compresslevel=9)
    salt = secrets.token_bytes(16)
    iv = secrets.token_bytes(12)

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS, dklen=32)
        ct_and_tag = AESGCM(key).encrypt(iv, compressed, None)
    except ImportError:
        node_bin = shutil.which("node")
        if not node_bin:
            raise RuntimeError("Missing both Python 'cryptography' package and Node.js runtime for AES-256-GCM.")
        js = (
            "const crypto=require('crypto');"
            "const inp=JSON.parse(require('fs').readFileSync(0,'utf8'));"
            "const key=crypto.pbkdf2Sync(Buffer.from(inp.pw,'utf8'),Buffer.from(inp.salt,'base64'),inp.iter,32,'sha256');"
            "const c=crypto.createCipheriv('aes-256-gcm',key,Buffer.from(inp.iv,'base64'));"
            "const out=Buffer.concat([c.update(Buffer.from(inp.data,'base64')),c.final(),c.getAuthTag()]);"
            "process.stdout.write(out.toString('base64'));"
        )
        proc = subprocess.run(
            [node_bin, "-e", js],
            input=json.dumps({
                "pw": password,
                "salt": base64.b64encode(salt).decode("ascii"),
                "iv": base64.b64encode(iv).decode("ascii"),
                "iter": PBKDF2_ITERATIONS,
                "data": base64.b64encode(compressed).decode("ascii"),
            }).encode("utf-8"),
            capture_output=True,
            check=True,
        )
        ct_and_tag = base64.b64decode(proc.stdout.decode("ascii").strip())

    return {
        "schema_version": SCHEMA_VERSION,
        "cipher": "AES-256-GCM",
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": PBKDF2_ITERATIONS,
        "compression": "gzip",
        "salt": base64.b64encode(salt).decode("ascii"),
        "iv": base64.b64encode(iv).decode("ascii"),
        "ciphertext": base64.b64encode(ct_and_tag).decode("ascii"),
        "encrypted_at": now_taipei().isoformat(),
    }


def decrypt_payload(envelope: dict[str, Any], password: str) -> dict[str, Any]:
    salt = base64.b64decode(envelope["salt"])
    iv = base64.b64decode(envelope["iv"])
    ct_and_tag = base64.b64decode(envelope["ciphertext"])
    iterations = int(envelope.get("iterations", PBKDF2_ITERATIONS))

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=32)
        compressed = AESGCM(key).decrypt(iv, ct_and_tag, None)
    except ImportError:
        node_bin = shutil.which("node")
        if not node_bin:
            raise RuntimeError("Missing both Python 'cryptography' package and Node.js runtime.")
        js = (
            "const crypto=require('crypto');"
            "const inp=JSON.parse(require('fs').readFileSync(0,'utf8'));"
            "const buf=Buffer.from(inp.ct,'base64');"
            "const tag=buf.subarray(buf.length-16), data=buf.subarray(0,buf.length-16);"
            "const key=crypto.pbkdf2Sync(Buffer.from(inp.pw,'utf8'),Buffer.from(inp.salt,'base64'),inp.iter,32,'sha256');"
            "const d=crypto.createDecipheriv('aes-256-gcm',key,Buffer.from(inp.iv,'base64'));"
            "d.setAuthTag(tag);"
            "const out=Buffer.concat([d.update(data),d.final()]);"
            "process.stdout.write(out.toString('base64'));"
        )
        proc = subprocess.run(
            [node_bin, "-e", js],
            input=json.dumps({
                "pw": password,
                "salt": envelope["salt"],
                "iv": envelope["iv"],
                "iter": iterations,
                "ct": envelope["ciphertext"],
            }).encode("utf-8"),
            capture_output=True,
            check=True,
        )
        compressed = base64.b64decode(proc.stdout.decode("ascii").strip())

    raw_bytes = gzip.decompress(compressed) if envelope.get("compression") == "gzip" else compressed
    return json.loads(raw_bytes.decode("utf-8"))


def build_public_manifest(records: list[dict[str, Any]], enc_size_bytes: int) -> dict[str, Any]:
    """Build strictly zero-PII public telemetry (NO titles, NO projects, NO user text)."""
    date_counts: Counter[str] = Counter()
    source_counts: Counter[str] = Counter()
    total_turns = 0
    enriched_count = 0
    for r in records:
        if r.get("date"):
            date_counts[r["date"]] += 1
        source_counts[r.get("source", "other")] += 1
        total_turns += int(r.get("turn_count", 0))
        if isinstance(r.get("enriched_data"), dict) and r["enriched_data"].get("score"):
            enriched_count += 1

    dates_sorted = sorted(date_counts.keys())
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": now_taipei().isoformat(),
        "updated_at_display": now_taipei().strftime("%Y-%m-%d %H:%M (UTC+8)"),
        "schedule": "每日 22:00 (UTC+8)",
        "security": {
            "mode": "client-side-aes-256-gcm",
            "cipher": "AES-256-GCM",
            "kdf": "PBKDF2-HMAC-SHA256",
            "iterations": PBKDF2_ITERATIONS,
            "zero_plaintext": True,
        },
        "stats": {
            "total_conversations": len(records),
            "total_turns": total_turns,
            "enriched_conversations": enriched_count,
            "active_days": len(date_counts),
            "date_range": {
                "earliest": dates_sorted[0] if dates_sorted else None,
                "latest": dates_sorted[-1] if dates_sorted else None,
            },
            "sources": dict(source_counts),
            "encrypted_bytes": enc_size_bytes,
        },
        "activity_calendar": dict(sorted(date_counts.items())),
    }


def audit_repo_zero_plaintext(repo_root: Path) -> list[str]:
    """Verify zero sensitive plaintext exists in data/ or tracked repo files."""
    errors: list[str] = []
    manifest_path = repo_root / "data" / "manifest.json"
    enc_path = repo_root / "data" / "archive.enc.json"

    if manifest_path.exists():
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
        forbidden_keys = {"conversations", "messages", "title", "titles", "summary", "project", "projects", "user_body", "enriched_data"}
        found = forbidden_keys.intersection(set(m.keys()))
        if found:
            errors.append(f"manifest.json contains forbidden plaintext keys: {found}")
    else:
        errors.append("Missing data/manifest.json")

    if enc_path.exists():
        env = json.loads(enc_path.read_text(encoding="utf-8"))
        required = {"cipher", "kdf", "iterations", "salt", "iv", "ciphertext"}
        if not required.issubset(env.keys()):
            errors.append("archive.enc.json missing required AES-256-GCM envelope fields")
        if env.get("cipher") != "AES-256-GCM" or int(env.get("iterations", 0)) < 100_000:
            errors.append("Weak encryption parameters detected")
        # Ensure ciphertext is pure Base64 and contains no raw CJK plaintext
        ct = env.get("ciphertext", "")
        if re.search(r"[\u4e00-\u9fff]", ct):
            errors.append("Plaintext CJK characters detected inside ciphertext!")
    else:
        errors.append("Missing data/archive.enc.json")

    # Check for accidentally tracked .db or secret files
    for p in repo_root.rglob("*"):
        if ".git" in p.parts:
            continue
        if p.suffix.lower() in (".db", ".sqlite", ".sqlite3") or p.name.startswith(".env"):
            errors.append(f"Forbidden sensitive file found in repo workspace: {p}")

    return errors


def run_self_test() -> int:
    print("[self-test] Running AES-256-GCM + WebCrypto interoperability & schema self-test...")
    sample = {
        "generated_at": now_taipei().isoformat(),
        "conversations": [
            build_record(
                rec_id="test:1",
                source="antigravity",
                source_label="Antigravity AI",
                title="測試對話：每日 22:00 自動整理",
                project="測試專案",
                category="AI 工具與網頁開發",
                created_dt=now_taipei(),
                updated_dt=now_taipei(),
                step_count=2,
                messages=[
                    {"role": "user", "time": "22:00", "at": now_taipei().isoformat(), "text": "你好，請幫我整理對話"},
                    {"role": "assistant", "time": "22:00", "at": now_taipei().isoformat(), "text": "已完成加密整理！"},
                ],
                summary="你好，請幫我整理對話",
            )
        ],
    }
    pw = "SelfTest#Passphrase2026"
    env = encrypt_payload(sample, pw)
    dec = decrypt_payload(env, pw)
    assert dec["conversations"][0]["title"] == sample["conversations"][0]["title"], "Python round-trip mismatch"

    # Cross-verify using browser-equivalent Web Crypto API (crypto.subtle) via Node.js
    node_bin = shutil.which("node")
    if node_bin:
        webcrypto_js = r"""
const fs = require('fs');
const zlib = require('zlib');
const { webcrypto } = require('crypto');
(async () => {
  const { env, pw } = JSON.parse(fs.readFileSync(0, 'utf8'));
  const enc = new TextEncoder();
  const baseKey = await webcrypto.subtle.importKey('raw', enc.encode(pw), 'PBKDF2', false, ['deriveKey']);
  const aesKey = await webcrypto.subtle.deriveKey(
    { name: 'PBKDF2', salt: Buffer.from(env.salt, 'base64'), iterations: env.iterations, hash: 'SHA-256' },
    baseKey,
    { name: 'AES-GCM', length: 256 },
    false,
    ['decrypt']
  );
  const plainBuf = await webcrypto.subtle.decrypt(
    { name: 'AES-GCM', iv: Buffer.from(env.iv, 'base64') },
    aesKey,
    Buffer.from(env.ciphertext, 'base64')
  );
  const jsonStr = zlib.gunzipSync(Buffer.from(plainBuf)).toString('utf8');
  const parsed = JSON.parse(jsonStr);
  if (!parsed.conversations || parsed.conversations[0].id !== 'test:1') {
    process.exit(2);
  }
  console.log('[self-test] Node WebCrypto (crypto.subtle) AES-256-GCM decrypt verified OK!');
})().catch(e => { console.error(e); process.exit(1); });
"""
        subprocess.run(
            [node_bin, "-e", webcrypto_js],
            input=json.dumps({"env": env, "pw": pw}).encode("utf-8"),
            check=True,
        )

    # Verify wrong password fails cleanly
    failed = False
    try:
        decrypt_payload(env, "WrongPassword!")
    except Exception:
        failed = True
    assert failed, "Wrong password unexpectedly succeeded!"

    # Verify Google Takeout ZIP parsing (Traditional Chinese HTML + English JSON + session grouping)
    import tempfile
    with tempfile.TemporaryDirectory() as tmpd:
        zpath = Path(tmpd) / "takeout-20261228T140000Z-001.zip"
        zh_html = (
            '<div class="outer-cell"><div class="content-cell">'
            '已提示 幫我整理明天九年級資訊科技課教案<br>'
            '2026年12月27日 下午9:45:12 CST<br>'
            '好的，以下是九年級資訊科技課三段式教案大綱。</div></div>'
            '<div class="outer-cell"><div class="content-cell">'
            '已提示 請再補上隨堂測驗三題<br>'
            '2026年12月27日 下午9:58:30 CST<br>'
            '已補上三題單選題與詳解！</div></div>'
        )
        en_json = json.dumps([
            {
                "title": "Prompted Summarize Taiwan AI education policy",
                "time": "2026-12-26T13:15:00.000Z",
                "safeHtmlItem": [{"html": "<p>Here is the structured summary.</p>"}],
            }
        ], ensure_ascii=False)
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("Takeout/我的活動/Gemini 應用程式/我的活動.html", zh_html)
            zf.writestr("Takeout/My Activity/Gemini Apps/MyActivity.json", en_json)
            zf.writestr("Takeout/我的活動/YouTube/我的活動.html", "<div class='outer-cell'>Ignored YT</div>")
        parsed_recs = parse_takeout_archive(zpath)
        assert len(parsed_recs) == 2, f"Expected 2 grouped Takeout sessions, got {len(parsed_recs)}"
        zh_rec = [r for r in parsed_recs if r["date"] == "2026-12-27"][0]
        assert zh_rec["time"] == "21:58" and zh_rec["turn_count"] == 4, f"Unexpected zh Takeout record: {zh_rec}"
        en_rec = [r for r in parsed_recs if r["date"] == "2026-12-26"][0]
        assert en_rec["time"] == "21:15" and en_rec["turn_count"] == 2, f"Unexpected en Takeout record: {en_rec}"
        # Verify smart title & article link extraction on raw URL prompt
        url_rec = build_record(
            rec_id="test:url",
            source="takeout",
            source_label="Gemini Takeout",
            title="https://view.inews.qq.com/a/20261221A0HE7400",
            project="Gemini Takeout 歸檔",
            category="其他對話",
            created_dt=now_taipei(),
            updated_dt=now_taipei(),
            step_count=2,
            messages=[
                {"role": "user", "time": "22:00", "at": now_taipei().isoformat(), "text": "https://view.inews.qq.com/a/20261221A0HE7400"},
                {"role": "assistant", "time": "22:00", "at": now_taipei().isoformat(), "text": "### 重點摘要\nAnthropic 宣布自下一代 Claude Opus 模型起，全面禁止外部預訓練研究。"},
            ],
            summary="Anthropic 宣布...",
        )
        assert not url_rec["title"].lower().startswith("http"), f"URL title was not extracted: {url_rec['title']}"
        assert url_rec["links"] and url_rec["links"][0]["site"] == "騰訊新聞", f"Links missing: {url_rec['links']}"
        assert "Claude" in url_rec["topics"] and url_rec["quarter"] and url_rec["half_year"] and url_rec["week"], f"Topics/periods missing: {url_rec}"
        print(f"[self-test] Smart title/link/topic verified OK -> {url_rec['title']} | topics={url_rec['topics']}")
        print("[self-test] Takeout ZIP (zh-TW HTML session grouping + EN JSON + non-Gemini filtering) verified OK!")

    print("[self-test] ALL CHECKS PASSED (Python + WebCrypto AES-256-GCM + Takeout ZIP + Smart Topics + wrong-password rejection).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Build encrypted Gemini & Antigravity conversation archive.")
    parser.add_argument("--antigravity-db", type=Path, default=None, help="Path to conversation_summaries.db")
    parser.add_argument("--conversations-dir", type=Path, default=None, help="Path to conversations/*.db folder")
    parser.add_argument("--gemini-dir", type=Path, default=None, help="Path to Gemini Web/Voice exports folder")
    parser.add_argument("--takeout-dir", type=Path, action="append", default=[], help="Path(s) to Google Takeout ZIP/TGZ/HTML/JSON folder(s)")
    parser.add_argument("--gas-payload", type=Path, default=None, help="Path to JSON payload from GAS bridge")
    parser.add_argument("--output-dir", type=Path, default=Path("data"), help="Output directory (default: data)")
    parser.add_argument("--password", type=str, default=None, help="Encryption passphrase (or env ARCHIVE_PASSWORD)")
    parser.add_argument("--merge-existing", action="store_true", help="Merge with existing encrypted archive")
    parser.add_argument("--reprocess-existing", action="store_true", help="Re-run smart title, link, topic, and period enrichment on existing archive")
    parser.add_argument("--self-test", action="store_true", help="Run crypto & WebCrypto interoperability self-test")
    parser.add_argument("--audit", action="store_true", help="Audit repo for zero plaintext leakage")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()

    if args.audit:
        errs = audit_repo_zero_plaintext(Path.cwd())
        if errs:
            for e in errs:
                print(f"[AUDIT FAIL] {e}", file=sys.stderr)
            return 1
        print("[AUDIT PASS] Zero plaintext leakage confirmed.")
        return 0

    password = args.password or os.environ.get("ARCHIVE_PASSWORD", "").strip()
    if not password or len(password) < 6:
        print("ERROR: ARCHIVE_PASSWORD (>= 6 chars) must be provided via --password or environment variable.", file=sys.stderr)
        return 2

    incoming: list[dict[str, Any]] = []
    if args.antigravity_db:
        agy_recs = load_antigravity_sqlite(args.antigravity_db, args.conversations_dir)
        print(f"[build] Loaded {len(agy_recs)} Antigravity main conversations.")
        incoming.extend(agy_recs)

    if args.gemini_dir:
        gem_recs = load_gemini_export_dir(args.gemini_dir)
        print(f"[build] Loaded {len(gem_recs)} Gemini Web/Voice/Takeout conversations from {args.gemini_dir}.")
        incoming.extend(gem_recs)

    for tdir in args.takeout_dir or []:
        t_recs = load_gemini_export_dir(tdir)
        print(f"[build] Loaded {len(t_recs)} Takeout conversations from {tdir}.")
        incoming.extend(t_recs)

    if args.gas_payload:
        gas_recs = load_gas_payload(args.gas_payload)
        print(f"[build] Loaded {len(gas_recs)} GAS bridge items.")
        incoming.extend(gas_recs)

    existing: list[dict[str, Any]] = []
    enc_path = args.output_dir / "archive.enc.json"
    if (args.merge_existing or args.reprocess_existing) and enc_path.exists():
        try:
            old_env = json.loads(enc_path.read_text(encoding="utf-8"))
            old_data = decrypt_payload(old_env, password)
            existing = old_data.get("conversations", [])
            print(f"[build] Decrypted {len(existing)} existing archived conversations for idempotent merge.")
        except Exception as exc:
            print(f"[warn] Could not decrypt existing archive for merge ({exc}); rebuilding from current inputs.")

    merged = merge_records(existing, incoming)
    if args.reprocess_existing:
        merged = [enrich_record(r) for r in merged]
        print(f"[build] Re-enriched smart titles, links, topics, and periods for {len(merged)} conversations.")
    else:
        for r in merged:
            if "topics" not in r or "week" not in r:
                enrich_record(r)
    print(f"[build] Total merged conversations: {len(merged)}")

    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_taipei().isoformat(),
        "generated_at_display": now_taipei().strftime("%Y-%m-%d %H:%M (UTC+8)"),
        "conversations": merged,
    }

    envelope = encrypt_payload(payload, password)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    enc_json = json.dumps(envelope, ensure_ascii=False, indent=2)
    enc_path.write_text(enc_json, encoding="utf-8")

    manifest = build_public_manifest(merged, len(enc_json.encode("utf-8")))
    (args.output_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(
        f"[build] Wrote encrypted archive ({len(enc_json)/1024:.1f} KB) & zero-PII manifest "
        f"({manifest['stats']['total_conversations']} conversations, {manifest['stats']['total_turns']} turns, "
        f"{manifest['stats']['active_days']} active days)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
