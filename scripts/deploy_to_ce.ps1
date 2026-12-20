param(
    [string]$HostAlias = "yoplayer-ce",
    [switch]$SkipBackup,
    [int]$KeepBackups = 5
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$TempZip  = Join-Path $env:TEMP "yoemby-deploy.zip"
$PackageScript = Join-Path $PSScriptRoot "package_release.py"

Write-Host "[1/5] Packaging & running YoEmby guardrails, ZIP integrity & unit tests..." -ForegroundColor Cyan
if (Test-Path $TempZip) { Remove-Item $TempZip -Force }
python $PackageScript --output $TempZip --compresslevel 1
if ($LASTEXITCODE -ne 0) { throw "YoEmby packaging or guardrail check failed. Deployment aborted." }

Write-Host "[2/5] Uploading verified addon package (while Kodi is still running)..." -ForegroundColor Cyan
scp -o BatchMode=yes $TempZip "${HostAlias}:/tmp/yoemby-deploy.zip"
if ($LASTEXITCODE -ne 0) {
    Remove-Item $TempZip -Force -ErrorAction SilentlyContinue
    throw "SCP upload failed. Kodi was not stopped."
}
Remove-Item $TempZip -Force -ErrorAction SilentlyContinue

Write-Host "[3/5] Stopping Kodi and creating rotated remote backup on $HostAlias ..." -ForegroundColor Cyan
$kodiStopped = $false
try {
    if ($SkipBackup) {
        ssh -o BatchMode=yes -o ConnectTimeout=5 $HostAlias "systemctl stop kodi && sleep 2"
        if ($LASTEXITCODE -ne 0) { throw "Failed to stop Kodi on $HostAlias." }
        $kodiStopped = $true
    } else {
        ssh -o BatchMode=yes -o ConnectTimeout=5 $HostAlias "systemctl stop kodi && sleep 2"
        if ($LASTEXITCODE -ne 0) { throw "Failed to stop Kodi on $HostAlias." }
        $kodiStopped = $true
        $ts = Get-Date -Format "yyyyMMdd_HHmmss"
        $tailStart = [Math]::Max(2, $KeepBackups + 1)
        $backupCmd = "mkdir -p /storage/backup/emby-dev && cp -a /storage/.kodi/addons/plugin.service.emby-next-gen /storage/backup/emby-dev/plugin.service.emby-next-gen.$ts && ls -1dt /storage/backup/emby-dev/plugin.service.emby-next-gen.* 2>/dev/null | tail -n +$tailStart | xargs -r rm -rf"
        ssh -o BatchMode=yes -o ConnectTimeout=5 $HostAlias $backupCmd
        if ($LASTEXITCODE -ne 0) { throw "Remote backup failed on $HostAlias." }
    }

    Write-Host "[4/5] Atomically staging & swapping addon on destination filesystem..." -ForegroundColor Cyan
    @'
import zipfile, shutil, os
z = "/tmp/yoemby-deploy.zip"
addons_root = "/storage/.kodi/addons"
stage_root = os.path.join(addons_root, ".plugin.service.emby-next-gen.stage")
dst = os.path.join(addons_root, "plugin.service.emby-next-gen")
prev = os.path.join(addons_root, ".plugin.service.emby-next-gen.prev")

if os.path.exists(stage_root): shutil.rmtree(stage_root)
if os.path.exists(prev): shutil.rmtree(prev)

moved_prev = False
try:
    with zipfile.ZipFile(z) as zf:
        zf.extractall(stage_root)
    staged_addon = os.path.join(stage_root, "plugin.service.emby-next-gen")
    assert os.path.isdir(staged_addon), f"Missing {staged_addon}"
    assert os.path.isfile(os.path.join(staged_addon, "addon.xml")), "Missing addon.xml in stage"

    if os.path.exists(dst):
        os.rename(dst, prev)
        moved_prev = True
    # Same filesystem (/storage): os.rename is atomic
    os.rename(staged_addon, dst)
except Exception:
    if moved_prev and os.path.exists(prev):
        if os.path.exists(dst):
            shutil.rmtree(dst, ignore_errors=True)
        os.rename(prev, dst)
    raise
finally:
    if os.path.exists(stage_root): shutil.rmtree(stage_root, ignore_errors=True)
    if os.path.exists(z): os.remove(z)

if os.path.exists(prev):
    shutil.rmtree(prev, ignore_errors=True)
print("Deployed atomically ->", dst)
'@ | ssh -o BatchMode=yes -o ConnectTimeout=5 $HostAlias "python3 -"
    if ($LASTEXITCODE -ne 0) { throw "Remote atomic install failed." }
} finally {
    if ($kodiStopped) {
        Write-Host "[5/5] Starting Kodi..." -ForegroundColor Cyan
        ssh -o BatchMode=yes -o ConnectTimeout=5 $HostAlias "systemctl start kodi"
    }
}

Write-Host "Done! Run .\scripts\inspect_ce.ps1 in ~10s to verify logs." -ForegroundColor Green
