#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI Knowledge Alchemy Module (enrich_knowledge.py)
-------------------------------------------------
Zero third-party dependencies — calls Gemini REST API directly via Python stdlib `urllib`
using `GEMINI_API_KEY` (passed via `x-goog-api-key` header, never logged).

Features:
  - Default model: `gemini-3.5-flash-lite` with automatic fallback chain & backoff
  - Strict structured JSON schema:
      * score            (1-10 integer + one-sentence review)
      * evidence_audit   (facts / inferences / blind_spots)
      * logic_chain      (premise -> evidence -> reasoning -> conclusion)
      * comparison_table (title, headers, 2D rows)
      * mermaid_diagram  (sanitized & syntax-verified `graph TD`)
      * thinking_3d      (altitude / breadth / depth)
      * micro_actions    (2-3 concrete life/work micro-actions)
  - Idempotent checkpointing with atomic write (`os.replace`) after EVERY enriched record
  - Native support for encrypted AES-256-GCM archives (`data/archive.enc.json`) AND plain JSON (`--archive-json`)
  - CLI flags: --limit N, --id <id>, --dry-run, --force, --model <name>, --self-test
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import build_archive as ba  # noqa: E402

TZ_TAIPEI = dt.timezone(dt.timedelta(hours=8))
DEFAULT_MODEL = "gemini-3.5-flash-lite"
FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-flash-lite-latest",
]

REQUIRED_ENRICHED_KEYS = (
    "score",
    "evidence_audit",
    "logic_chain",
    "comparison_table",
    "mermaid_diagram",
    "thinking_3d",
    "micro_actions",
)

SYSTEM_PROMPT = """你是一位精通批判性思考、知識萃取與台灣教育／生活實務的「AI 知識煉金師」。
請閱讀使用者與 AI 的完整對話紀錄，嚴格以繁體中文（台灣慣用語）輸出單一合法 JSON 物件，不得包含任何 Markdown 圍欄或額外說明文字。

JSON 必須嚴格符合以下結構：
{
  "score": {
    "value": 1到10的整數（評估資訊密度、洞見深度與實用價值）,
    "comment": "一句精準有力的短評（20-45字）"
  },
  "evidence_audit": {
    "facts": ["對話中明確可驗證的客觀事實（2-4點）"],
    "inferences": ["對話中的主觀推論、觀點或假設（2-3點）"],
    "blind_spots": ["可能被忽略的風險、限制或潛在盲點（2-3點）"]
  },
  "logic_chain": {
    "premise": "核心前提或問題起點（1-2句）",
    "evidence": "支撐論點的核心依據或資料（1-2句）",
    "reasoning": "關鍵推演過程與取捨邏輯（1-2句）",
    "conclusion": "最終定錨結論與核心洞察（1-2句）"
  },
  "comparison_table": {
    "title": "結構化比較表標題（例如：方案／觀點／工具對照表）",
    "headers": ["比較維度", "選項／面向 A", "選項／面向 B"],
    "rows": [
      ["維度1", "內容A1", "內容B1"],
      ["維度2", "內容A2", "內容B2"],
      ["維度3", "內容A3", "內容B3"]
    ]
  },
  "mermaid_diagram": "以 graph TD 開頭的精簡 Mermaid 流程圖（4-6個節點，每個節點標籤務必用雙引號包住，例如 A[\"核心問題\"] --> B[\"關鍵分析\"]，禁止包含 HTML 標籤或未跳脫的雙引號）",
  "thinking_3d": {
    "altitude": "高度（拉高到戰略、價值觀或長期人生／教育格局怎麼看）",
    "breadth": "廣度（跨領域連結、多元視角或延伸應用場景）",
    "depth": "深度（底層原理、本質拆解或關鍵執行細節）"
  },
  "micro_actions": [
    "今天或本週內 15 分鐘內可立即執行的具體微行動 1",
    "具體微行動 2",
    "具體微行動 3"
  ]
}"""


def atomic_write_text(target: Path, content: str) -> None:
    """Atomically write UTF-8 text via temp file + os.replace to guarantee crash-safe checkpoints."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def has_valid_enriched_data(rec: dict[str, Any]) -> bool:
    """Return True iff the conversation already has a complete, schema-valid enriched_data payload."""
    ed = rec.get("enriched_data")
    if not isinstance(ed, dict):
        return False
    for k in REQUIRED_ENRICHED_KEYS:
        if k not in ed or not ed[k]:
            return False
    score = ed.get("score")
    if not isinstance(score, dict) or not isinstance(score.get("value"), (int, float)):
        return False
    ev = ed.get("evidence_audit")
    if not isinstance(ev, dict) or not (ev.get("facts") or ev.get("inferences")):
        return False
    lc = ed.get("logic_chain")
    if not isinstance(lc, dict) or not lc.get("conclusion"):
        return False
    t3 = ed.get("thinking_3d")
    if not isinstance(t3, dict) or not (t3.get("altitude") and t3.get("depth")):
        return False
    ma = ed.get("micro_actions")
    if not isinstance(ma, list) or len(ma) < 1:
        return False
    md = str(ed.get("mermaid_diagram") or "").strip()
    if not md.startswith("graph "):
        return False
    return True


def _clean_mermaid_label(txt: str) -> str:
    s = re.sub(r"<[^>]+>", "", str(txt or ""))
    s = s.replace('"', "＂").replace("'", "’").replace("\n", " ").replace("\r", " ")
    s = s.replace("[", "【").replace("]", "】").replace("{", "（").replace("}", "）")
    s = s.replace("(", "（").replace(")", "）").replace(";", "；")
    s = re.sub(r"\s+", " ", s).strip()
    return s[:30] + ("…" if len(s) > 30 else "")


def sanitize_and_validate_mermaid(raw_diagram: str, logic_chain: dict[str, str]) -> str:
    """Clean and validate Mermaid `graph TD` syntax; auto-fallback to clean graph from logic_chain if malformed."""
    text = str(raw_diagram or "").strip()
    # Strip markdown fenced code blocks if present
    text = re.sub(r"^```(?:mermaid)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    text = text.replace("\\n", "\n").replace("\r\n", "\n").strip()
    text = re.sub(r"<[^>]+>", "", text)

    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("%%")]
    cleaned_lines: list[str] = []
    if lines and re.match(r"^(?:graph|flowchart)\s+(?:TD|TB|LR)\b", lines[0], flags=re.I):
        cleaned_lines.append("graph TD")
        body_lines = lines[1:]
    else:
        cleaned_lines.append("graph TD")
        body_lines = lines

    edge_count = 0
    for ln in body_lines:
        # Ensure node labels inside [...] are safely double-quoted without raw parentheses/quotes
        if "-->" in ln or "---" in ln or "-.->" in ln:
            def _fix_node(m: re.Match[str]) -> str:
                nid = m.group(1)
                inner = m.group(2).strip().strip('"').strip("'")
                return f'{nid}["{_clean_mermaid_label(inner)}"]'

            fixed = re.sub(r"\b([A-Za-z][A-Za-z0-9_]*)\[([^\]]+)\]", _fix_node, ln)
            # Clean edge labels |...|
            fixed = re.sub(
                r"\|([^|]+)\|",
                lambda m: f"|{_clean_mermaid_label(m.group(1))[:14]}|",
                fixed,
            )
            # Skip lines with broken unmatched brackets/quotes
            if fixed.count("[") == fixed.count("]") and fixed.count('"') % 2 == 0:
                cleaned_lines.append(f"  {fixed}")
                edge_count += 1

    if edge_count >= 2:
        return "\n".join(cleaned_lines[:16])

    # Safe deterministic fallback derived from logic_chain
    p = _clean_mermaid_label(logic_chain.get("premise") or "核心問題起點")
    e = _clean_mermaid_label(logic_chain.get("evidence") or "關鍵依據與事實")
    r = _clean_mermaid_label(logic_chain.get("reasoning") or "核心推理與取捨")
    c = _clean_mermaid_label(logic_chain.get("conclusion") or "定錨結論與行動")
    return "\n".join([
        "graph TD",
        f'  A["前提：{p}"] --> B["依據：{e}"]',
        f'  B --> C["推理：{r}"]',
        f'  C --> D["結論：{c}"]',
    ])


def normalize_enriched_data(raw_obj: dict[str, Any], model_used: str) -> dict[str, Any]:
    """Validate and strictly normalize LLM output into the canonical enriched_data schema."""
    def _as_str(v: Any, fallback: str = "") -> str:
        s = re.sub(r"\s+", " ", str(v or "").strip())
        return s or fallback

    def _as_list(v: Any, limit: int = 5) -> list[str]:
        if isinstance(v, list):
            out = [re.sub(r"\s+", " ", str(x).strip()) for x in v if str(x).strip()]
            return out[:limit]
        if isinstance(v, str) and v.strip():
            return [v.strip()]
        return []

    raw_score = raw_obj.get("score") if isinstance(raw_obj.get("score"), dict) else {}
    try:
        score_val = int(round(float(raw_score.get("value", 7))))
    except (TypeError, ValueError):
        score_val = 7
    score_val = max(1, min(10, score_val))
    score_comment = _as_str(raw_score.get("comment"), "具備實用脈絡與可延伸之知識價值。")

    raw_ev = raw_obj.get("evidence_audit") if isinstance(raw_obj.get("evidence_audit"), dict) else {}
    evidence_audit = {
        "facts": _as_list(raw_ev.get("facts"), 4) or ["對話呈現使用者具體情境與提問需求。"],
        "inferences": _as_list(raw_ev.get("inferences"), 4) or ["AI 依據脈絡提供之方案與推論。"],
        "blind_spots": _as_list(raw_ev.get("blind_spots"), 4) or ["實際落地前仍需依最新環境與個資規範複核。"],
    }

    raw_lc = raw_obj.get("logic_chain") if isinstance(raw_obj.get("logic_chain"), dict) else {}
    logic_chain = {
        "premise": _as_str(raw_lc.get("premise"), "聚焦使用者當下核心任務與痛點。"),
        "evidence": _as_str(raw_lc.get("evidence"), "結合對話資訊與實務原則進行分析。"),
        "reasoning": _as_str(raw_lc.get("reasoning"), "拆解關鍵變因並比較可行路徑。"),
        "conclusion": _as_str(raw_lc.get("conclusion"), "收斂為可立即檢核與執行的行動方案。"),
    }

    raw_tbl = raw_obj.get("comparison_table") if isinstance(raw_obj.get("comparison_table"), dict) else {}
    headers = _as_list(raw_tbl.get("headers"), 5)
    rows_out: list[list[str]] = []
    if isinstance(raw_tbl.get("rows"), list):
        for r in raw_tbl["rows"][:6]:
            if isinstance(r, list) and any(str(c).strip() for c in r):
                row_clean = [re.sub(r"\s+", " ", str(c).strip()) for c in r]
                rows_out.append(row_clean)
    if not headers or not rows_out:
        headers = ["檢核面向", "現況重點", "優化方向"]
        rows_out = [
            ["核心目標", logic_chain["premise"][:42], logic_chain["conclusion"][:42]],
            ["關鍵風險", evidence_audit["blind_spots"][0][:42], "建立清單逐步驗證"],
        ]
    else:
        col_n = len(headers)
        rows_out = [(r + [""] * col_n)[:col_n] for r in rows_out]

    comparison_table = {
        "title": _as_str(raw_tbl.get("title"), "關鍵維度對照表"),
        "headers": headers,
        "rows": rows_out,
    }

    mermaid_diagram = sanitize_and_validate_mermaid(
        str(raw_obj.get("mermaid_diagram") or ""),
        logic_chain,
    )

    raw_3d = raw_obj.get("thinking_3d") if isinstance(raw_obj.get("thinking_3d"), dict) else {}
    thinking_3d = {
        "altitude": _as_str(raw_3d.get("altitude"), "從長期目標與整體系統視角衡量價值。"),
        "breadth": _as_str(raw_3d.get("breadth"), "可橫向遷移至教學、知識管理與日常決策。"),
        "depth": _as_str(raw_3d.get("depth"), "掌握底層邏輯與防呆細節，確保穩定落地。"),
    }

    micro_actions = _as_list(raw_obj.get("micro_actions"), 3)
    if len(micro_actions) < 2:
        micro_actions = [
            "整理本篇核心結論並標記 1 個本週優先執行的項目。",
            "針對潛在盲點設定檢核提醒，於 7 天內回顧實作成效。",
        ]

    return {
        "score": {"value": score_val, "comment": score_comment},
        "evidence_audit": evidence_audit,
        "logic_chain": logic_chain,
        "comparison_table": comparison_table,
        "mermaid_diagram": mermaid_diagram,
        "thinking_3d": thinking_3d,
        "micro_actions": micro_actions[:3],
        "model": model_used,
        "enriched_at": dt.datetime.now(TZ_TAIPEI).isoformat(),
    }


def _build_conversation_digest(conv: dict[str, Any], max_chars: int = 9000) -> str:
    parts = [
        f"標題：{conv.get('title', '')}",
        f"日期時間：{conv.get('date', '')} {conv.get('time', '')} ({conv.get('source_label', '')})",
        f"分類：{conv.get('category', '')} ｜ 專案：{conv.get('project', '')}",
    ]
    if conv.get("links"):
        link_str = "、".join(f"{lk.get('site', '')}({lk.get('label') or lk.get('domain', '')})" for lk in conv["links"][:4])
        parts.append(f"引用連結：{link_str}")
    parts.append("\n--- 對話內容 ---")

    used = sum(len(p) for p in parts)
    msgs = conv.get("messages") or []
    for idx, m in enumerate(msgs[:16], start=1):
        role = "使用者" if m.get("role") == "user" else "AI"
        txt = str(m.get("text") or "").strip()
        if not txt:
            continue
        budget = min(1400, max(200, max_chars - used))
        if budget <= 200 and used >= max_chars:
            break
        snippet = txt[:budget] + ("…" if len(txt) > budget else "")
        line = f"\n[{idx}] {role}：{snippet}"
        parts.append(line)
        used += len(line)
        if used >= max_chars:
            break

    return "\n".join(parts)


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    s = raw_text.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    # Salvage outermost {...}
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        obj = json.loads(s[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError("Model response did not contain a valid JSON object.")


def call_gemini_enrich(
    conv: dict[str, Any],
    api_key: str,
    preferred_model: str = DEFAULT_MODEL,
    timeout_sec: int = 45,
) -> dict[str, Any]:
    """Call Gemini REST API with automatic model fallback & exponential backoff (stdlib urllib only)."""
    models_to_try = [preferred_model] + [m for m in FALLBACK_MODELS if m != preferred_model]
    digest = _build_conversation_digest(conv)

    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": f"請將以下對話進行知識煉金並輸出嚴格 JSON：\n\n{digest}"}]}],
        "generationConfig": {
            "temperature": 0.25,
            "maxOutputTokens": 2048,
            "responseMimeType": "application/json",
        },
    }
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    last_error: Exception | None = None
    for model_name in models_to_try:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        for attempt in range(3):
            req = urllib.request.Request(
                endpoint,
                data=body_bytes,
                method="POST",
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "x-goog-api-key": api_key,
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    resp_json = json.loads(resp.read().decode("utf-8"))
                cands = resp_json.get("candidates") or []
                if not cands:
                    raise RuntimeError(f"Empty candidates from {model_name}")
                parts = (cands[0].get("content") or {}).get("parts") or []
                text_out = "".join(str(p.get("text") or "") for p in parts).strip()
                if not text_out:
                    raise RuntimeError(f"Empty text response from {model_name}")
                parsed = _extract_json_object(text_out)
                return normalize_enriched_data(parsed, model_used=model_name)
            except urllib.error.HTTPError as exc:
                code = exc.code
                last_error = RuntimeError(f"HTTP {code} on model {model_name}")
                if code == 404:
                    print(f"[enrich] Model {model_name} returned 404; switching to fallback model...")
                    break  # immediately try next model
                if code in (429, 500, 502, 503, 504):
                    wait_s = 2.5 * (attempt + 1)
                    print(f"[enrich] Transient HTTP {code} on {model_name} (attempt {attempt + 1}/3); retrying in {wait_s:.1f}s...")
                    time.sleep(wait_s)
                    continue
                raise last_error from None
            except Exception as exc:
                last_error = RuntimeError(f"{type(exc).__name__} on {model_name}: {str(exc)[:140]}")
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break

    raise last_error or RuntimeError("All Gemini fallback models failed.")


def _save_checkpoint_encrypted(
    payload_obj: dict[str, Any],
    enc_path: Path,
    manifest_path: Path,
    password: str,
) -> None:
    payload_obj["generated_at"] = dt.datetime.now(TZ_TAIPEI).isoformat()
    payload_obj["generated_at_display"] = dt.datetime.now(TZ_TAIPEI).strftime("%Y-%m-%d %H:%M (UTC+8)")
    envelope = ba.encrypt_payload(payload_obj, password)
    enc_json = json.dumps(envelope, ensure_ascii=False, indent=2)
    atomic_write_text(enc_path, enc_json)

    manifest = ba.build_public_manifest(payload_obj["conversations"], len(enc_json.encode("utf-8")))
    atomic_write_text(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2))


def _save_checkpoint_plain(data_obj: Any, json_path: Path) -> None:
    atomic_write_text(json_path, json.dumps(data_obj, ensure_ascii=False, indent=2))


def enrich_archive(
    *,
    output_dir: Path = Path("data"),
    archive_json: Path | None = None,
    password: str | None = None,
    api_key: str | None = None,
    model: str = DEFAULT_MODEL,
    limit: int | None = None,
    target_id: str | None = None,
    force: bool = False,
    dry_run: bool = False,
    sleep_sec: float = 0.8,
) -> dict[str, int]:
    """
    Idempotently enrich conversations with AI knowledge alchemy, saving atomically after each item.
    Returns summary counters: {"total", "already_enriched", "selected", "enriched", "failed"}.
    """
    resolved_key = (api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
    if not resolved_key and not dry_run:
        print("[enrich] GEMINI_API_KEY is not set; skipping AI knowledge enrichment cleanly.")
        return {"total": 0, "already_enriched": 0, "selected": 0, "enriched": 0, "failed": 0}

    plain_mode = archive_json is not None
    enc_path = output_dir / "archive.enc.json"
    manifest_path = output_dir / "manifest.json"
    pw = (password or os.environ.get("ARCHIVE_PASSWORD", "")).strip()

    if plain_mode:
        if not archive_json.exists():
            raise FileNotFoundError(f"Archive JSON not found: {archive_json}")
        raw_loaded = json.loads(archive_json.read_text(encoding="utf-8"))
        conversations = raw_loaded["conversations"] if isinstance(raw_loaded, dict) else raw_loaded
        payload_obj = raw_loaded
    else:
        if not enc_path.exists():
            raise FileNotFoundError(f"Encrypted archive not found: {enc_path}")
        if not pw:
            raise ValueError("ARCHIVE_PASSWORD is required to decrypt/re-encrypt archive.enc.json.")
        envelope = json.loads(enc_path.read_text(encoding="utf-8"))
        payload_obj = ba.decrypt_payload(envelope, pw)
        conversations = payload_obj.get("conversations", [])

    already = sum(1 for c in conversations if has_valid_enriched_data(c))
    candidates: list[dict[str, Any]] = []
    for c in conversations:
        if target_id and c.get("id") != target_id and c.get("external_id") != target_id:
            continue
        if not force and has_valid_enriched_data(c):
            continue
        # Prioritize conversations with substantive content (>= 120 chars across turns)
        text_len = sum(len(str(m.get("text") or "")) for m in (c.get("messages") or []))
        if text_len < 60 and not target_id:
            continue
        candidates.append(c)

    if limit is not None and limit >= 0:
        candidates = candidates[:limit]

    print(
        f"[enrich] Total={len(conversations)} | Already enriched={already} | "
        f"Pending this run={len(candidates)} | Model={model} | DryRun={dry_run}"
    )

    if dry_run:
        for idx, c in enumerate(candidates, start=1):
            print(f"  [dry-run #{idx}] {c.get('date')} | {c.get('id')} | {str(c.get('title', ''))[:52]}")
        return {
            "total": len(conversations),
            "already_enriched": already,
            "selected": len(candidates),
            "enriched": 0,
            "failed": 0,
        }

    done = 0
    failed = 0
    for idx, conv in enumerate(candidates, start=1):
        cid = conv.get("id", "?")
        title_short = str(conv.get("title", ""))[:44]
        try:
            enriched = call_gemini_enrich(conv, resolved_key, preferred_model=model)
            conv["enriched_data"] = enriched
            if plain_mode:
                _save_checkpoint_plain(payload_obj, archive_json)  # type: ignore[arg-type]
            else:
                _save_checkpoint_encrypted(payload_obj, enc_path, manifest_path, pw)
            done += 1
            sc = enriched["score"]["value"]
            print(f"[enrich {idx}/{len(candidates)}] OK ({sc}/10 via {enriched['model']}) | {cid} | {title_short}")
            if idx < len(candidates) and sleep_sec > 0:
                time.sleep(sleep_sec)
        except Exception as exc:
            failed += 1
            print(f"[enrich {idx}/{len(candidates)}] FAIL | {cid} | {title_short} -> {exc}", file=sys.stderr)

    print(f"[enrich] Finished: enriched={done}, failed={failed}, total_enriched={already + done}/{len(conversations)}")
    return {
        "total": len(conversations),
        "already_enriched": already,
        "selected": len(candidates),
        "enriched": done,
        "failed": failed,
    }


def run_self_test() -> int:
    print("[self-test] Testing enrich_knowledge.py schema normalization, Mermaid sanitizer, and atomic checkpoint...")
    bad_mermaid = '```mermaid\ngraph TD\nA[問題(核心)] --> B[結論<br>優化]\n```'
    lc = {"premise": "起點", "evidence": "事實", "reasoning": "推演", "conclusion": "結論"}
    clean_m = sanitize_and_validate_mermaid(bad_mermaid, lc)
    assert clean_m.startswith("graph TD"), f"Invalid mermaid header: {clean_m}"
    assert "<br>" not in clean_m and 'A["' in clean_m, f"Unsanitized mermaid: {clean_m}"

    # Malformed mermaid should cleanly fallback to logic_chain graph
    fb = sanitize_and_validate_mermaid("not a valid diagram", lc)
    assert fb.startswith("graph TD") and "-->" in fb, f"Fallback mermaid failed: {fb}"

    norm = normalize_enriched_data(
        {
            "score": {"value": 9, "comment": "深度紮實且可立即實作"},
            "evidence_audit": {"facts": ["事實A"], "inferences": ["推論B"], "blind_spots": ["盲點C"]},
            "logic_chain": lc,
            "comparison_table": {"title": "方案比較", "headers": ["維度", "A", "B"], "rows": [["速度", "快", "慢"]]},
            "mermaid_diagram": bad_mermaid,
            "thinking_3d": {"altitude": "高", "breadth": "廣", "depth": "深"},
            "micro_actions": ["行動1", "行動2"],
        },
        model_used=DEFAULT_MODEL,
    )
    assert has_valid_enriched_data({"enriched_data": norm}), "Normalized record failed validation"
    print("[self-test] enrich_knowledge.py ALL CHECKS PASSED!")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="AI Knowledge Alchemy enrichment for Gemini archive.")
    parser.add_argument("--output-dir", type=Path, default=Path("data"), help="Directory containing archive.enc.json (default: data)")
    parser.add_argument("--archive-json", type=Path, default=None, help="Optional plaintext archive.json path instead of encrypted archive")
    parser.add_argument("--password", type=str, default=None, help="Archive password (or env ARCHIVE_PASSWORD)")
    parser.add_argument("--model", type=str, default=DEFAULT_MODEL, help=f"Gemini model name (default: {DEFAULT_MODEL})")
    parser.add_argument("--limit", type=int, default=10, help="Max conversations to enrich in this run (default: 10; 0=all)")
    parser.add_argument("--id", dest="target_id", type=str, default=None, help="Enrich a specific conversation ID only")
    parser.add_argument("--force", action="store_true", help="Re-enrich even if enriched_data already exists")
    parser.add_argument("--dry-run", action="store_true", help="List candidate conversations without calling Gemini API")
    parser.add_argument("--sleep", type=float, default=0.8, help="Delay between API calls in seconds (default: 0.8)")
    parser.add_argument("--self-test", action="store_true", help="Run offline schema & Mermaid sanitizer self-test")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()

    eff_limit = None if (args.limit == 0 or args.target_id) else args.limit
    res = enrich_archive(
        output_dir=args.output_dir,
        archive_json=args.archive_json,
        password=args.password,
        model=args.model,
        limit=eff_limit,
        target_id=args.target_id,
        force=args.force,
        dry_run=args.dry_run,
        sleep_sec=args.sleep,
    )
    return 1 if (res["failed"] > 0 and res["enriched"] == 0 and res["selected"] > 0) else 0


if __name__ == "__main__":
    raise SystemExit(main())
