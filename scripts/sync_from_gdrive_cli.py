#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fetch dual-track Gemini & Antigravity conversation sources from Google Drive
(supports both pre-authenticated `gdrive` CLI and Google Drive API via Service Account / OAuth
in GitHub Actions), then invoke build_archive.py to produce AES-256-GCM encrypted output.

All temporary downloads are staged strictly outside the Git repository (/tmp/gemini_archive_stage)
and wiped immediately upon completion.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# Canonical Drive IDs for LOHASTAIWAN (lohas007@gmail.com)
DEFAULT_SUMMARIES_DB_ID = "12PTrIXfIsEMLRnK-BvXIWmwJPNasBeeu"
DEFAULT_CONVERSATIONS_DIR_ID = "1RSVLBZujioAB_86jN6P-EpVMP9Dc7kaC"
DEFAULT_GEMINI_EXPORT_DIR_ID = "183APzLFAQpVWAAOZTnjkaDO55trOHLnb"


import time

def run_gdrive(args: list[str], retries: int = 4) -> str:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            proc = subprocess.run(
                ["gdrive", *args],
                capture_output=True,
                text=True,
                check=True,
            )
            return proc.stdout
        except subprocess.CalledProcessError as exc:
            last_err = exc
            if attempt + 1 < retries:
                time.sleep(2.0 * (attempt + 1))
    raise last_err  # type: ignore[misc]


def fetch_via_gdrive_cli(
    stage_dir: Path,
    summaries_db_id: str,
    conversations_dir_id: str,
    gemini_export_dir_id: str,
    max_conv_dbs: int = 90,
    max_conv_mb: float = 12.0,
) -> tuple[Path | None, Path | None, Path | None]:
    agy_dir = stage_dir / "antigravity"
    conv_dir = agy_dir / "conversations"
    gem_dir = stage_dir / "gemini_exports"
    conv_dir.mkdir(parents=True, exist_ok=True)
    gem_dir.mkdir(parents=True, exist_ok=True)

    # 1. Download conversation_summaries.db
    summaries_path = agy_dir / "conversation_summaries.db"
    print(f"[sync] Downloading conversation_summaries.db ({summaries_db_id})...")
    run_gdrive(["readonly", "download", summaries_db_id, "-o", str(summaries_path)])

    # 2. Download individual conversations/*.db (skip huge >max_conv_mb blobs to keep sync fast & reliable)
    if max_conv_dbs > 0 and conversations_dir_id:
        print(f"[sync] Listing conversations folder ({conversations_dir_id})...")
        listing = json.loads(run_gdrive(["readonly", "ls", conversations_dir_id, "--max", "250", "--json"]))
        db_items = [
            it for it in listing
            if str(it.get("name", "")).endswith(".db")
            and int(it.get("size", 0) or 0) <= int(max_conv_mb * 1024 * 1024)
        ]
        # Prioritize newest modified conversations first
        db_items.sort(key=lambda x: str(x.get("modifiedTime", "")), reverse=True)
        db_items = db_items[:max_conv_dbs]
        print(f"[sync] Downloading {len(db_items)} conversation .db files (<= {max_conv_mb:.0f} MB each) in parallel...")

        def _dl_one(item: dict[str, Any]) -> bool:
            fid = item["id"]
            fname = Path(item["name"]).name
            out = conv_dir / fname
            try:
                run_gdrive(["readonly", "download", fid, "-o", str(out)])
                return True
            except Exception:
                return False

        ok = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            for success in ex.map(_dl_one, db_items):
                if success:
                    ok += 1
        print(f"[sync] Downloaded {ok}/{len(db_items)} individual conversation DBs.")

    # 3. Export / download all items (including shortcuts!) in Gemini_對話匯出
    if gemini_export_dir_id:
        print(f"[sync] Scanning Gemini_對話匯出 ({gemini_export_dir_id})...")
        items = json.loads(run_gdrive(["readonly", "ls", gemini_export_dir_id, "--max", "200", "--json"]))
        exported = 0
        for it in items:
            fid = it.get("id")
            if not fid:
                continue
            try:
                info = json.loads(run_gdrive(["readonly", "info", fid, "--json"]))
            except Exception:
                continue

            # Resolve Google Drive shortcuts transparently without touching originals
            if info.get("mimeType") == "application/vnd.google-apps.shortcut":
                target_id = (info.get("shortcutDetails") or {}).get("targetId")
                if not target_id:
                    continue
                try:
                    info = json.loads(run_gdrive(["readonly", "info", target_id, "--json"]))
                    fid = target_id
                except Exception:
                    continue

            mime = str(info.get("mimeType", ""))
            name = str(info.get("name", fid))
            safe_stem = fid  # Use Drive ID for filename safety; original name lives in .meta.json

            target_file: Path | None = None
            if mime == "application/vnd.google-apps.document":
                target_file = gem_dir / f"{safe_stem}.md"
                try:
                    run_gdrive(["readonly", "export", fid, str(target_file), "--format", "md"])
                except Exception:
                    continue
            elif name.lower().endswith((".md", ".txt", ".html", ".json")):
                ext = Path(name).suffix.lower()
                # Preserve hint for takeout filenames
                prefix = "takeout_" if ("activity" in name.lower() or "takeout" in name.lower()) else ""
                target_file = gem_dir / f"{prefix}{safe_stem}{ext}"
                try:
                    run_gdrive(["readonly", "download", fid, "-o", str(target_file)])
                except Exception:
                    continue
            else:
                continue

            if target_file and target_file.exists():
                meta_out = target_file.with_suffix(target_file.suffix + ".meta.json")
                meta_out.write_text(
                    json.dumps(
                        {
                            "id": fid,
                            "name": name,
                            "mimeType": mime,
                            "createdTime": info.get("createdTime"),
                            "modifiedTime": info.get("modifiedTime"),
                            "webViewLink": info.get("webViewLink", ""),
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                exported += 1
        print(f"[sync] Exported {exported} Gemini Web/Voice/Takeout files from Drive.")

    return summaries_path if summaries_path.exists() else None, conv_dir, gem_dir


def get_oauth_access_token_from_env() -> str | None:
    """Mint an access token using GDRIVE_OAUTH_REFRESH_TOKEN + CLIENT_ID + CLIENT_SECRET."""
    refresh = os.environ.get("GDRIVE_REFRESH_TOKEN", "").strip()
    cid = os.environ.get("GDRIVE_CLIENT_ID", "").strip()
    csec = os.environ.get("GDRIVE_CLIENT_SECRET", "").strip()
    if not (refresh and cid and csec):
        return None
    body = urllib.parse.urlencode(
        {
            "client_id": cid,
            "client_secret": csec,
            "refresh_token": refresh,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=body, method="POST")
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data.get("access_token")


def fetch_via_drive_rest_api(
    token: str,
    stage_dir: Path,
    summaries_db_id: str,
    gemini_export_dir_id: str,
) -> tuple[Path | None, Path | None, Path | None]:
    """Lightweight stdlib Google Drive v3 fetcher for GitHub Actions."""
    agy_dir = stage_dir / "antigravity"
    gem_dir = stage_dir / "gemini_exports"
    agy_dir.mkdir(parents=True, exist_ok=True)
    gem_dir.mkdir(parents=True, exist_ok=True)

    headers = {"Authorization": f"Bearer {token}"}

    def api_get(url: str) -> bytes:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=45) as resp:
            return resp.read()

    summaries_path = agy_dir / "conversation_summaries.db"
    if summaries_db_id:
        try:
            data = api_get(f"https://www.googleapis.com/drive/v3/files/{summaries_db_id}?alt=media")
            summaries_path.write_bytes(data)
            print(f"[api] Downloaded conversation_summaries.db ({len(data)/1024:.1f} KB)")
        except Exception as exc:
            print(f"[api] Warning: failed downloading summaries DB: {exc}")

    if gemini_export_dir_id:
        q = urllib.parse.quote(f"'{gemini_export_dir_id}' in parents and trashed = false")
        fields = urllib.parse.quote("files(id,name,mimeType,createdTime,modifiedTime,webViewLink,shortcutDetails)")
        listing = json.loads(
            api_get(f"https://www.googleapis.com/drive/v3/files?q={q}&fields={fields}&pageSize=200").decode("utf-8")
        )
        exported = 0
        for item in listing.get("files", []):
            fid = item["id"]
            mime = item.get("mimeType", "")
            info = item
            if mime == "application/vnd.google-apps.shortcut":
                tid = (item.get("shortcutDetails") or {}).get("targetId")
                if not tid:
                    continue
                f2 = urllib.parse.quote("id,name,mimeType,createdTime,modifiedTime,webViewLink")
                info = json.loads(api_get(f"https://www.googleapis.com/drive/v3/files/{tid}?fields={f2}").decode("utf-8"))
                fid = tid
                mime = info.get("mimeType", "")

            name = info.get("name", fid)
            out_file: Path | None = None
            if mime == "application/vnd.google-apps.document":
                out_file = gem_dir / f"{fid}.md"
                try:
                    raw = api_get(f"https://www.googleapis.com/drive/v3/files/{fid}/export?mimeType=text/markdown")
                except Exception:
                    raw = api_get(f"https://www.googleapis.com/drive/v3/files/{fid}/export?mimeType=text/plain")
                out_file.write_bytes(raw)
            elif name.lower().endswith((".md", ".txt", ".html", ".json")):
                ext = Path(name).suffix.lower()
                prefix = "takeout_" if ("activity" in name.lower() or "takeout" in name.lower()) else ""
                out_file = gem_dir / f"{prefix}{fid}{ext}"
                out_file.write_bytes(api_get(f"https://www.googleapis.com/drive/v3/files/{fid}?alt=media"))

            if out_file and out_file.exists():
                out_file.with_suffix(out_file.suffix + ".meta.json").write_text(
                    json.dumps(info, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                exported += 1
        print(f"[api] Exported {exported} Gemini Drive documents.")

    return summaries_path if summaries_path.exists() else None, None, gem_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync Gemini & Antigravity records from Google Drive and build encrypted archive.")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--summaries-db-id", default=os.environ.get("AGY_SUMMARIES_DB_ID", DEFAULT_SUMMARIES_DB_ID))
    parser.add_argument("--conversations-dir-id", default=os.environ.get("AGY_CONVERSATIONS_DIR_ID", DEFAULT_CONVERSATIONS_DIR_ID))
    parser.add_argument("--gemini-export-dir-id", default=os.environ.get("GEMINI_EXPORT_DIR_ID", DEFAULT_GEMINI_EXPORT_DIR_ID))
    parser.add_argument("--max-conv-dbs", type=int, default=90)
    parser.add_argument("--max-conv-mb", type=float, default=12.0)
    parser.add_argument("--merge-existing", action="store_true", default=True)
    args = parser.parse_args()

    password = os.environ.get("ARCHIVE_PASSWORD", "").strip()
    if not password:
        print("ERROR: ARCHIVE_PASSWORD environment variable is required.", file=sys.stderr)
        return 2

    stage_dir = Path(tempfile.mkdtemp(prefix="gemini_archive_stage_"))
    try:
        summaries_path = conv_dir = gem_dir = None
        if shutil.which("gdrive"):
            summaries_path, conv_dir, gem_dir = fetch_via_gdrive_cli(
                stage_dir,
                args.summaries_db_id,
                args.conversations_dir_id,
                args.gemini_export_dir_id,
                max_conv_dbs=args.max_conv_dbs,
                max_conv_mb=args.max_conv_mb,
            )
        else:
            token = get_oauth_access_token_from_env()
            if not token:
                print("[sync] Neither `gdrive` CLI nor GDRIVE_REFRESH_TOKEN is configured. Skipping Drive fetch.")
                return 0
            summaries_path, conv_dir, gem_dir = fetch_via_drive_rest_api(
                token, stage_dir, args.summaries_db_id, args.gemini_export_dir_id
            )

        cmd = [
            sys.executable,
            str(args.repo_root / "scripts" / "build_archive.py"),
            "--output-dir",
            str(args.repo_root / "data"),
        ]
        if summaries_path:
            cmd.extend(["--antigravity-db", str(summaries_path)])
        if conv_dir and conv_dir.exists():
            cmd.extend(["--conversations-dir", str(conv_dir)])
        if gem_dir and gem_dir.exists():
            cmd.extend(["--gemini-dir", str(gem_dir)])
        if args.merge_existing:
            cmd.append("--merge-existing")

        subprocess.run(cmd, check=True)
        subprocess.run(
            [sys.executable, str(args.repo_root / "scripts" / "build_archive.py"), "--audit"],
            cwd=str(args.repo_root),
            check=True,
        )
        return 0
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
