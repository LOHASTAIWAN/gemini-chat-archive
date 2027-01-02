#Requires -Version 5.1
<#
.SYNOPSIS
  LOHASTAIWAN Gemini、Google Takeout 與 Antigravity 對話紀錄每日 22:00 本機加密同步主控腳本
.DESCRIPTION
  1. 自動讀取本機 Antigravity 對話資料庫（或雲端 H:\我的雲端硬碟\Antigravity_Sync\memory）
  2. 自動掃描 Google Drive 指定資料夾：
     - H:\我的雲端硬碟\Gemini_對話匯出（含子資料夾 Takeout_放置區）
     - H:\我的雲端硬碟\Takeout（Google Takeout「新增至雲端硬碟」預設資料夾）
     支援直接讀取未解壓的 takeout-*.zip / *.tgz，以及已解壓的 我的活動.html / MyActivity.json / .md / .txt！
  3. 透過 build_archive.py 進行 PBKDF2-SHA256 + AES-256-GCM 加密與零明文安全稽核
  4. 若有新增或異動，自動 git commit & push 更新獨立 GitHub Pages 網站
  * 全程僅需一般使用者權限，絕不刪除或覆蓋任何原始對話檔。
#>

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoDir = Join-Path $env:USERPROFILE "LOHASTAIWAN\gemini-chat-archive"
$ConfigFile = Join-Path $ScriptDir "archive_config.json"

if (-not $env:ARCHIVE_PASSWORD) {
    if (Test-Path $ConfigFile) {
        $cfg = Get-Content $ConfigFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($cfg.archive_password) { $env:ARCHIVE_PASSWORD = $cfg.archive_password }
        if ($cfg.repo_dir)         { $RepoDir = $cfg.repo_dir }
    }
}

if (-not $env:ARCHIVE_PASSWORD) {
    Write-Host "[ERROR] ARCHIVE_PASSWORD not found. Please set it in archive_config.json or environment." -ForegroundColor Red
    exit 2
}

if (-not (Test-Path (Join-Path $RepoDir ".git"))) {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $RepoDir) | Out-Null
    git clone "https://github.com/LOHASTAIWAN/gemini-chat-archive.git" $RepoDir
} else {
    Push-Location $RepoDir
    git pull --rebase --autostash
    Pop-Location
}

$CandidateSummaryDBs = @(
    (Join-Path $env:USERPROFILE ".gemini\antigravity\conversation_summaries.db"),
    "H:\我的雲端硬碟\Antigravity_Sync\memory\conversation_summaries.db",
    "G:\我的雲端硬碟\Antigravity_Sync\memory\conversation_summaries.db"
)
$SummariesDB = $CandidateSummaryDBs | Where-Object { Test-Path $_ } | Select-Object -First 1

$CandidateConvDirs = @(
    (Join-Path $env:USERPROFILE ".gemini\antigravity\conversations"),
    "H:\我的雲端硬碟\Antigravity_Sync\memory\conversations",
    "G:\我的雲端硬碟\Antigravity_Sync\memory\conversations"
)
$ConvDir = $CandidateConvDirs | Where-Object { Test-Path $_ } | Select-Object -First 1

$CandidateGeminiDirs = @(
    "H:\我的雲端硬碟\Gemini_對話匯出",
    "G:\我的雲端硬碟\Gemini_對話匯出"
)
$GeminiDir = $CandidateGeminiDirs | Where-Object { Test-Path $_ } | Select-Object -First 1

$CandidateTakeoutDirs = @(
    "H:\我的雲端硬碟\Takeout",
    "G:\我的雲端硬碟\Takeout"
)
$TakeoutDir = $CandidateTakeoutDirs | Where-Object { Test-Path $_ } | Select-Object -First 1

Push-Location $RepoDir
try {
    $PyArgs = @("scripts\build_archive.py", "--output-dir", "data", "--merge-existing")
    if ($SummariesDB) { $PyArgs += @("--antigravity-db", $SummariesDB) }
    if ($ConvDir)     { $PyArgs += @("--conversations-dir", $ConvDir) }
    if ($GeminiDir)   { $PyArgs += @("--gemini-dir", $GeminiDir) }
    if ($TakeoutDir)  { $PyArgs += @("--takeout-dir", $TakeoutDir) }

    Write-Host "[SYNC] Scanning Antigravity + Gemini_對話匯出 + Takeout (ZIP/TGZ/HTML/JSON)..." -ForegroundColor Cyan
    & python @PyArgs
    if ($LASTEXITCODE -ne 0) { throw "build_archive.py failed with exit code $LASTEXITCODE" }

    if ($env:GEMINI_API_KEY -and (Test-Path "scripts\enrich_knowledge.py")) {
        Write-Host "[ENRICH] Running incremental AI Knowledge Alchemy (up to 10 conversations)..." -ForegroundColor Yellow
        & python "scripts\enrich_knowledge.py" "--output-dir" "data" "--limit" "10"
    }

    & python "scripts\build_archive.py" "--audit"
    if ($LASTEXITCODE -ne 0) { throw "Zero-plaintext security audit failed!" }

    $Status = git status --porcelain data/manifest.json data/archive.enc.json
    if ($Status) {
        $Stamp = (Get-Date).ToString("yyyy-MM-dd HH:mm")
        git add data/manifest.json data/archive.enc.json
        git commit -m "chore(pc-sync): encrypted Gemini & Takeout archive update ($Stamp UTC+8)"
        git push
        Write-Host "[OK] Encrypted archive pushed to GitHub Pages ($Stamp)!" -ForegroundColor Green
    } else {
        Write-Host "[OK] Archive is already up to date. No changes to push." -ForegroundColor Green
    }
} finally {
    Pop-Location
}
