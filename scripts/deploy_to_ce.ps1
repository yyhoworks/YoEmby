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

Write-Host "[2/5] Stopping Kodi and creating rotated remote backup on $HostAlias ..." -ForegroundColor Cyan
if ($SkipBackup) {
    ssh -o BatchMode=yes -o ConnectTimeout=5 $HostAlias "systemctl stop kodi && sleep 2"
} else {
    $ts = Get-Date -Format "yyyyMMdd_HHmmss"
    $tailStart = [Math]::Max(2, $KeepBackups + 1)
    $backupCmd = "systemctl stop kodi && sleep 2 && mkdir -p /storage/backup/emby-dev && cp -a /storage/.kodi/addons/plugin.service.emby-next-gen /storage/backup/emby-dev/plugin.service.emby-next-gen.$ts && ls -1dt /storage/backup/emby-dev/plugin.service.emby-next-gen.* 2>/dev/null | tail -n +$tailStart | xargs -r rm -rf"
    ssh -o BatchMode=yes -o ConnectTimeout=5 $HostAlias $backupCmd
}
if ($LASTEXITCODE -ne 0) { throw "Failed to stop Kodi or create backup on $HostAlias." }

Write-Host "[3/5] Uploading verified addon package..." -ForegroundColor Cyan
scp -o BatchMode=yes $TempZip "${HostAlias}:/tmp/yoemby-deploy.zip"
if ($LASTEXITCODE -ne 0) { throw "SCP upload failed." }

Write-Host "[4/5] Atomically installing addon..." -ForegroundColor Cyan
@'
import zipfile, shutil, os
z = "/tmp/yoemby-deploy.zip"
ext = "/tmp/yoemby-ext"
dst = "/storage/.kodi/addons/plugin.service.emby-next-gen"
prev = "/storage/.kodi/addons/.plugin.service.emby-next-gen.prev"
if os.path.exists(ext): shutil.rmtree(ext)
if os.path.exists(prev): shutil.rmtree(prev)
with zipfile.ZipFile(z) as zf:
    zf.extractall(ext)
src = os.path.join(ext, "plugin.service.emby-next-gen")
assert os.path.isdir(src), f"Missing {src}"
had_dst = os.path.exists(dst)
if had_dst:
    os.rename(dst, prev)
try:
    shutil.move(src, dst)
except Exception:
    if had_dst and os.path.exists(prev) and not os.path.exists(dst):
        os.rename(prev, dst)
    raise
finally:
    if os.path.exists(ext): shutil.rmtree(ext, ignore_errors=True)
    if os.path.exists(z): os.remove(z)
if os.path.exists(prev):
    shutil.rmtree(prev, ignore_errors=True)
print("Deployed atomically ->", dst)
'@ | ssh -o BatchMode=yes -o ConnectTimeout=5 $HostAlias "python3 -"
if ($LASTEXITCODE -ne 0) { throw "Remote atomic install failed." }
Remove-Item $TempZip -Force -ErrorAction SilentlyContinue

Write-Host "[5/5] Starting Kodi..." -ForegroundColor Cyan
ssh -o BatchMode=yes -o ConnectTimeout=5 $HostAlias "systemctl start kodi"
Write-Host "Done! Run .\scripts\inspect_ce.ps1 in ~10s to verify logs." -ForegroundColor Green
