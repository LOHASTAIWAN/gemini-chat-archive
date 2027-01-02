#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fetch dual-track Gemini, Google Takeout (ZIP/TGZ/HTML/JSON), and Antigravity conversation
sources from Google Drive (supports both pre-authenticated `gdrive` CLI and Google Drive REST API
in GitHub Actions), then invoke build_archive.py to produce AES-256-GCM encrypted output.

Monitored Drive folders for LOHASTAIWAN (lohas007@gmail.com):
  - Antigravity_Sync/memory/conversation_summaries.db : 12PTrIXfIsEMLRnK-BvXIWmwJPNasBeeu
  - Antigravity_Sync/memory/conversations             : 1RSVLBZujioAB_86jN6P-EpVMP9Dc7kaC
  - Gemini_對話匯出                                    : 183APzLFAQpVWAAOZTnjkaDO55trOHLnb
  - Gemini_對話匯出/Takeout_放置區                     : 13w9AANGSD9oBXsVk1aYkapjB9UbtiXUK
  - Takeout (Google Takeout 預設雲端資料夾)            : 1uOwModHvprDQTKCG3GPBLQYp6C0hMBNc_XGWREJNP1TQ7MErlWvzt-lB1mjYROXBqTNntBAB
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
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_SUMMARIES_DB_ID = "12PTrIXfIsEMLRnK-BvXIWmwJPNasBeeu"
DEFAULT_CONVERSATIONS_DIR_ID = "1RSVLBZujioAB_86jN6P-EpVMP9Dc7kaC"
DEFAULT_GEMINI_EXPORT_DIR_ID = "183APzLFAQpVWAAOZTnjkaDO55trOHLnb"
DEFAULT_TAKEOUT_DROP_DIR_ID = "13w9AANGSD9oBXsVk1aYkapjB9UbtiXUK"
DEFAULT_GDRIVE_TAKEOUT_DIR_ID = "1uOwModHvprDQTKCG3GPBLQYp6C0hMBNc_XGWREJNP1TQ7MErlWvzt-lB1mjYROXBqTNntBAB"

# Ignore clearly unrelated huge archives inside the root Takeout folder
UNRELATED_ARCHIVE_KEYWORDS = ("googlephoto", "classic site", "100epa2", "photos-")


def is_candidate_takeout_file(name: str, strict_takeout_folder: bool = False) -> bool:
    low = name.lower()
    if any(bad in low for bad in UNRELATED_ARCHIVE_KEYWORDS):
        return False
    if low.endswith((".html", ".htm", ".json", ".md", ".txt")):
        return True
    if low.endswith((".zip", ".tgz", ".tar.gz")):
        if strict_takeout_folder:
            return ("takeout" in low) or ("gemini" in low) or ("activity" in low) or ("活動" in low)
        return True
    return False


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


def _download_drive_folder_cli(
    folder_id: str,
    dest_dir: Path,
    strict_takeout_folder: bool = False,
    max_archive_mb: float = 2048.0,
) -> int:
    if not folder_id:
        return 0
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        items = json.loads(run_gdrive(["readonly", "ls", folder_id, "--max", "200", "--json"]))
    except Exception as exc:
        print(f"[sync] Warning: cannot list folder {folder_id}: {exc}")
        return 0

    exported = 0
    for it in items:
        fid = it.get("id")
        if not fid:
            continue
        try:
            info = json.loads(run_gdrive(["readonly", "info", fid, "--json"]))
        except Exception:
            continue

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
        size_bytes = int(info.get("size", 0) or 0)

        # Recurse 1 level into subfolders (e.g., Takeout_放置區 or extracted Takeout/我的活動/Gemini 應用程式)
        if mime == "application/vnd.google-apps.folder":
            sub_dir = dest_dir / f"sub_{fid}"
            exported += _download_drive_folder_cli(fid, sub_dir, strict_takeout_folder=False, max_archive_mb=max_archive_mb)
            continue

        target_file: Path | None = None
        if mime == "application/vnd.google-apps.document":
            target_file = dest_dir / f"{fid}.md"
            try:
                run_gdrive(["readonly", "export", fid, str(target_file), "--format", "md"])
            except Exception:
                continue
        elif is_candidate_takeout_file(name, strict_takeout_folder=strict_takeout_folder):
            if size_bytes > int(max_archive_mb * 1024 * 1024):
                print(f"[sync] Skip oversized archive {name} ({size_bytes/1048576:.1f} MB > {max_archive_mb:.0f} MB)")
                continue
            ext = ".tar.gz" if name.lower().endswith(".tar.gz") else Path(name).suffix.lower()
            prefix = "takeout_" if any(k in name.lower() for k in ("activity", "我的活動", "takeout", "gemini")) else ""
            target_file = dest_dir / f"{prefix}{fid}{ext}"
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
    return exported


def fetch_via_gdrive_cli(
    stage_dir: Path,
    summaries_db_id: str,
    conversations_dir_id: str,
    gemini_export_dir_id: str,
    takeout_dir_ids: list[str],
    max_conv_dbs: int = 90,
    max_conv_mb: float = 12.0,
) -> tuple[Path | None, Path | None, Path | None, Path | None]:
    agy_dir = stage_dir / "antigravity"
    conv_dir = agy_dir / "conversations"
    gem_dir = stage_dir / "gemini_exports"
    takeout_dir = stage_dir / "takeout_exports"
    conv_dir.mkdir(parents=True, exist_ok=True)
    gem_dir.mkdir(parents=True, exist_ok=True)
    takeout_dir.mkdir(parents=True, exist_ok=True)

    summaries_path = agy_dir / "conversation_summaries.db"
    if summaries_db_id:
        print(f"[sync] Downloading conversation_summaries.db ({summaries_db_id})...")
        run_gdrive(["readonly", "download", summaries_db_id, "-o", str(summaries_path)])
        try:
            db_info = json.loads(run_gdrive(["readonly", "info", summaries_db_id, "--json"]))
            parent_ids = db_info.get("parents") or []
            if parent_ids:
                mem_items = json.loads(run_gdrive(["readonly", "ls", parent_ids[0], "--max", "50", "--json"]))
                for sidecar in ("conversation_summaries.db-wal", "conversation_summaries.db-shm"):
                    match = next((x for x in mem_items if x.get("name") == sidecar and x.get("id")), None)
                    if match:
                        out_sidecar = agy_dir / sidecar
                        run_gdrive(["readonly", "download", match["id"], "-o", str(out_sidecar)])
                        sz = out_sidecar.stat().st_size if out_sidecar.exists() else 0
                        print(f"[sync] Downloaded {sidecar} ({sz} bytes)")
        except Exception as exc:
            print(f"[sync] Warning: could not fetch WAL/SHM sidecars: {exc}")

    if max_conv_dbs > 0 and conversations_dir_id:
        print(f"[sync] Listing conversations folder ({conversations_dir_id})...")
        listing = json.loads(run_gdrive(["readonly", "ls", conversations_dir_id, "--max", "250", "--json"]))
        db_items = [
            it for it in listing
            if str(it.get("name", "")).endswith(".db")
            and int(it.get("size", 0) or 0) <= int(max_conv_mb * 1024 * 1024)
        ]
        db_items.sort(key=lambda x: str(x.get("modifiedTime", "")), reverse=True)
        db_items = db_items[:max_conv_dbs]
        print(f"[sync] Downloading {len(db_items)} conversation .db files (<= {max_conv_mb:.0f} MB each) in parallel...")

        def _dl_one(item: dict[str, Any]) -> bool:
            try:
                run_gdrive(["readonly", "download", item["id"], "-o", str(conv_dir / Path(item["name"]).name)])
                return True
            except Exception:
                return False

        ok = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            for success in ex.map(_dl_one, db_items):
                if success:
                    ok += 1
        print(f"[sync] Downloaded {ok}/{len(db_items)} individual conversation DBs.")

    if gemini_export_dir_id:
        print(f"[sync] Scanning Gemini_對話匯出 ({gemini_export_dir_id})...")
        cnt = _download_drive_folder_cli(gemini_export_dir_id, gem_dir, strict_takeout_folder=False)
        print(f"[sync] Exported {cnt} files from Gemini_對話匯出 (including Takeout_放置區).")

    t_total = 0
    for tid in takeout_dir_ids:
        if not tid or tid == gemini_export_dir_id:
            continue
        print(f"[sync] Scanning Google Takeout folder ({tid})...")
        t_total += _download_drive_folder_cli(tid, takeout_dir / tid, strict_takeout_folder=True)
    if takeout_dir_ids:
        print(f"[sync] Downloaded {t_total} Gemini Takeout candidate files from Takeout folders.")
    else:
        print("[sync] Skipped root Takeout folder scan (--skip-takeout).")

    return summaries_path if summaries_path.exists() else None, conv_dir, gem_dir, takeout_dir


def get_oauth_access_token_from_env() -> str | None:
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
        return json.loads(resp.read().decode("utf-8")).get("access_token")


def fetch_via_drive_rest_api(
    token: str,
    stage_dir: Path,
    summaries_db_id: str,
    gemini_export_dir_id: str,
    takeout_dir_ids: list[str],
) -> tuple[Path | None, Path | None, Path | None, Path | None]:
    agy_dir = stage_dir / "antigravity"
    gem_dir = stage_dir / "gemini_exports"
    takeout_dir = stage_dir / "takeout_exports"
    agy_dir.mkdir(parents=True, exist_ok=True)
    gem_dir.mkdir(parents=True, exist_ok=True)
    takeout_dir.mkdir(parents=True, exist_ok=True)
    headers = {"Authorization": f"Bearer {token}"}

    def api_get(url: str) -> bytes:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()

    summaries_path = agy_dir / "conversation_summaries.db"
    if summaries_db_id:
        try:
            data = api_get(f"https://www.googleapis.com/drive/v3/files/{summaries_db_id}?alt=media")
            summaries_path.write_bytes(data)
            print(f"[api] Downloaded conversation_summaries.db ({len(data)/1024:.1f} KB)")
        except Exception as exc:
            print(f"[api] Warning: failed downloading summaries DB: {exc}")

    def pull_folder(folder_id: str, dest: Path, strict_takeout: bool = False) -> int:
        if not folder_id:
            return 0
        dest.mkdir(parents=True, exist_ok=True)
        q = urllib.parse.quote(f"'{folder_id}' in parents and trashed = false")
        fields = urllib.parse.quote("files(id,name,mimeType,size,createdTime,modifiedTime,webViewLink,shortcutDetails)")
        listing = json.loads(
            api_get(f"https://www.googleapis.com/drive/v3/files?q={q}&fields={fields}&pageSize=200").decode("utf-8")
        )
        cnt = 0
        for item in listing.get("files", []):
            fid = item["id"]
            mime = item.get("mimeType", "")
            info = item
            if mime == "application/vnd.google-apps.shortcut":
                tid = (item.get("shortcutDetails") or {}).get("targetId")
                if not tid:
                    continue
                f2 = urllib.parse.quote("id,name,mimeType,size,createdTime,modifiedTime,webViewLink")
                info = json.loads(api_get(f"https://www.googleapis.com/drive/v3/files/{tid}?fields={f2}").decode("utf-8"))
                fid = tid
                mime = info.get("mimeType", "")

            name = info.get("name", fid)
            size_bytes = int(info.get("size", 0) or 0)
            if mime == "application/vnd.google-apps.folder":
                cnt += pull_folder(fid, dest / f"sub_{fid}", strict_takeout=False)
                continue

            out_file: Path | None = None
            if mime == "application/vnd.google-apps.document":
                out_file = dest / f"{fid}.md"
                try:
                    raw = api_get(f"https://www.googleapis.com/drive/v3/files/{fid}/export?mimeType=text/markdown")
                except Exception:
                    raw = api_get(f"https://www.googleapis.com/drive/v3/files/{fid}/export?mimeType=text/plain")
                out_file.write_bytes(raw)
            elif is_candidate_takeout_file(name, strict_takeout_folder=strict_takeout):
                if size_bytes > 2048 * 1024 * 1024:
                    continue
                ext = ".tar.gz" if name.lower().endswith(".tar.gz") else Path(name).suffix.lower()
                prefix = "takeout_" if any(k in name.lower() for k in ("activity", "我的活動", "takeout", "gemini")) else ""
                out_file = dest / f"{prefix}{fid}{ext}"
                out_file.write_bytes(api_get(f"https://www.googleapis.com/drive/v3/files/{fid}?alt=media"))

            if out_file and out_file.exists():
                out_file.with_suffix(out_file.suffix + ".meta.json").write_text(
                    json.dumps(info, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                cnt += 1
        return cnt

    g_cnt = pull_folder(gemini_export_dir_id, gem_dir, strict_takeout=False)
    print(f"[api] Exported {g_cnt} items from Gemini_對話匯出.")
    t_cnt = 0
    for tid in takeout_dir_ids:
        if tid and tid != gemini_export_dir_id:
            t_cnt += pull_folder(tid, takeout_dir / tid, strict_takeout=True)
    print(f"[api] Exported {t_cnt} Takeout candidate items.")
    return summaries_path if summaries_path.exists() else None, None, gem_dir, takeout_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync Gemini, Takeout ZIP, and Antigravity records from Google Drive.")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--summaries-db-id", default=os.environ.get("AGY_SUMMARIES_DB_ID", DEFAULT_SUMMARIES_DB_ID))
    parser.add_argument("--conversations-dir-id", default=os.environ.get("AGY_CONVERSATIONS_DIR_ID", DEFAULT_CONVERSATIONS_DIR_ID))
    parser.add_argument("--gemini-export-dir-id", default=os.environ.get("GEMINI_EXPORT_DIR_ID", DEFAULT_GEMINI_EXPORT_DIR_ID))
    parser.add_argument(
        "--takeout-dir-id",
        action="append",
        default=None,
        help="Additional Google Drive Takeout folder ID(s) to scan",
    )
    parser.add_argument("--max-conv-dbs", type=int, default=90)
    parser.add_argument("--max-conv-mb", type=float, default=12.0)
    parser.add_argument("--skip-takeout", action="store_true", help="Skip downloading root Takeout folder (preserves existing merged Takeout records)")
    parser.add_argument("--merge-existing", action="store_true", default=True)
    parser.add_argument("--skip-enrich", action="store_true", help="Skip AI knowledge alchemy enrichment step")
    parser.add_argument("--enrich-limit", type=int, default=15, help="Max new conversations to enrich per sync run (default: 15)")
    args = parser.parse_args()

    password = os.environ.get("ARCHIVE_PASSWORD", "").strip()
    if not password:
        print("ERROR: ARCHIVE_PASSWORD environment variable is required.", file=sys.stderr)
        return 2

    if args.skip_takeout:
        takeout_ids: list[str] = []
    else:
        env_takeout = [x.strip() for x in os.environ.get("TAKEOUT_DIR_IDS", "").split(",") if x.strip()]
        takeout_ids = args.takeout_dir_id if args.takeout_dir_id is not None else (
            env_takeout or [DEFAULT_GDRIVE_TAKEOUT_DIR_ID]
        )

    stage_dir = Path(tempfile.mkdtemp(prefix="gemini_archive_stage_"))
    try:
        summaries_path = conv_dir = gem_dir = takeout_dir = None
        if shutil.which("gdrive"):
            summaries_path, conv_dir, gem_dir, takeout_dir = fetch_via_gdrive_cli(
                stage_dir,
                args.summaries_db_id,
                args.conversations_dir_id,
                args.gemini_export_dir_id,
                takeout_ids,
                max_conv_dbs=args.max_conv_dbs,
                max_conv_mb=args.max_conv_mb,
            )
        else:
            token = get_oauth_access_token_from_env()
            if not token:
                print("[sync] Neither `gdrive` CLI nor GDRIVE_REFRESH_TOKEN is configured. Skipping Drive fetch.")
                return 0
            summaries_path, conv_dir, gem_dir, takeout_dir = fetch_via_drive_rest_api(
                token, stage_dir, args.summaries_db_id, args.gemini_export_dir_id, takeout_ids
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
        if takeout_dir and takeout_dir.exists():
            cmd.extend(["--takeout-dir", str(takeout_dir)])
        if args.merge_existing:
            cmd.append("--merge-existing")

        subprocess.run(cmd, check=True)

        enrich_script = args.repo_root / "scripts" / "enrich_knowledge.py"
        if not args.skip_enrich and enrich_script.exists():
            if os.environ.get("GEMINI_API_KEY", "").strip():
                subprocess.run(
                    [
                        sys.executable,
                        str(enrich_script),
                        "--output-dir",
                        str(args.repo_root / "data"),
                        "--limit",
                        str(args.enrich_limit),
                    ],
                    cwd=str(args.repo_root),
                    check=False,
                )
            else:
                print("[sync] GEMINI_API_KEY not set; skipping AI knowledge enrichment (schedule unaffected).")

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
