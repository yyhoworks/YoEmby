#!/usr/bin/env python3
"""Deterministic release & deployment ZIP packager for YoEmby.

Packages `plugin.service.emby-next-gen/` cleanly (excluding `__pycache__`, `*.pyc`,
`.DS_Store`, `Thumbs.db`), prints member count & SHA-256 digest, and optionally
runs `verify_guardrails.py --package` against the generated archive.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ADDON_DIR = REPO_ROOT / "plugin.service.emby-next-gen"
GUARDRAIL_SCRIPT = Path(__file__).resolve().parent / "verify_guardrails.py"

_EXCLUDED_DIRS = frozenset(("__pycache__", ".git", ".pytest_cache"))
_EXCLUDED_FILES = frozenset((".DS_Store", "Thumbs.db"))
_EXCLUDED_SUFFIXES = (".pyc", ".pyo")


def build_addon_zip(addon_dir: Path, output_zip: Path, compresslevel: int = 6) -> tuple[int, str]:
    """Build a deterministic ZIP archive containing `plugin.service.emby-next-gen/...`."""
    if not addon_dir.is_dir():
        raise FileNotFoundError(f"Addon directory not found: {addon_dir}")

    output_zip.parent.mkdir(parents=True, exist_ok=True)
    base_dir = addon_dir.parent

    entries: list[tuple[str, Path]] = []
    for root, dirs, files in os.walk(addon_dir):
        dirs[:] = sorted(d for d in dirs if d not in _EXCLUDED_DIRS)
        for fname in sorted(files):
            if fname in _EXCLUDED_FILES or fname.lower().endswith(_EXCLUDED_SUFFIXES):
                continue
            full_path = Path(root) / fname
            arcname = full_path.relative_to(base_dir).as_posix()
            entries.append((arcname, full_path))

    tmp_zip = output_zip.with_suffix(output_zip.suffix + ".tmp")
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=compresslevel) as zf:
            for arcname, full_path in entries:
                zf.write(full_path, arcname)
        os.replace(tmp_zip, output_zip)
    except Exception:
        if tmp_zip.exists():
            tmp_zip.unlink(missing_ok=True)
        raise

    sha256 = hashlib.sha256(output_zip.read_bytes()).hexdigest()
    return len(entries), sha256


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Output ZIP file path")
    parser.add_argument("--tag", help="Release tag suffix (e.g. ce11 -> dist/plugin.service.emby-next-gen-12.4.24-yoemby-ce11.zip)")
    parser.add_argument("--base", help="Git base ref forwarded to verify_guardrails.py")
    parser.add_argument("--compresslevel", type=int, default=6, help="Deflate compression level (1-9)")
    parser.add_argument("--no-verify", action="store_true", help="Skip running verify_guardrails.py on output ZIP")
    args = parser.parse_args()

    if args.output:
        out_zip = args.output
    elif args.tag:
        suffix = args.tag.lstrip("v").replace("12.4.24-", "").replace(".", "")
        out_zip = REPO_ROOT / "dist" / f"plugin.service.emby-next-gen-12.4.24-yoemby-{suffix}.zip"
    else:
        out_zip = REPO_ROOT / "dist" / "plugin.service.emby-next-gen-12.4.24-yoemby-dev.zip"

    count, digest = build_addon_zip(ADDON_DIR, out_zip, compresslevel=max(1, min(9, args.compresslevel)))
    print(f"[OK] Packaged {count} files -> {out_zip} (SHA-256: {digest})")

    if not args.no_verify:
        cmd = [sys.executable, str(GUARDRAIL_SCRIPT), "--package", str(out_zip)]
        if args.base:
            cmd.extend(["--base", args.base])
        res = subprocess.run(cmd, cwd=REPO_ROOT, check=False)
        if res.returncode != 0:
            return res.returncode

    return 0


if __name__ == "__main__":
    sys.exit(main())
