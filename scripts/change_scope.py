"""Check change size and keep retired runtime files out of source and packages."""

from __future__ import annotations

from pathlib import Path
import subprocess
from zipfile import BadZipFile, ZipFile

RETIREMENT_LIST = Path("scripts/retired_runtime_paths.txt")
UPSTREAM_PYTHON_NET_LIMIT = 80


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ("git", *args), cwd=root, capture_output=True, encoding="utf-8", check=check
    )


def _valid_relative_path(path: str) -> bool:
    return "\\" not in path and ":" not in path and all(
        part not in ("", ".", "..") for part in path.split("/")
    )


def _retired_paths(contents: str, errors: list[str]) -> set[str]:
    paths = set()
    for number, line in enumerate(contents.splitlines(), 1):
        name = line.strip()
        if not name or name.startswith("#"):
            continue
        if not _valid_relative_path(name) or name in paths:
            errors.append(f"{RETIREMENT_LIST.as_posix()}:{number}: invalid or duplicate path")
            continue
        paths.add(name)
    return paths


def check_retired_runtime(
    root: Path, addon: Path, package: Path | None, errors: list[str]
) -> set[str]:
    before = len(errors)
    try:
        contents = (root / RETIREMENT_LIST).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        errors.append(f"Cannot read {RETIREMENT_LIST.as_posix()}")
        return set()

    retired = _retired_paths(contents, errors)
    for name in sorted(retired):
        path = addon / name
        if path.exists() or path.is_symlink():
            errors.append(f"Retired runtime path still present in source: {name}")
    if len(errors) == before:
        print(f"[OK] Retired runtime paths absent from source ({len(retired)} paths)")
    if package is not None:
        _check_package(package, addon.name, retired, errors)
    return retired


def _check_package(package: Path, addon_name: str, retired: set[str], errors: list[str]) -> None:
    before = len(errors)
    prefix = f"{addon_name}/"
    try:
        with ZipFile(package) as archive:
            names = [item.filename for item in archive.infolist() if not item.is_dir()]
            members = set(names)
            if prefix + "addon.xml" not in members:
                errors.append("Release ZIP is missing the addon manifest at the expected path")
            if len(names) != len(members):
                errors.append("Release ZIP contains duplicate file paths")
            for name in sorted(members):
                if not name.startswith(prefix) or not _valid_relative_path(name):
                    errors.append(f"Release ZIP contains an invalid runtime path: {name}")
            for name in sorted(retired):
                if prefix + name in members:
                    errors.append(f"Retired runtime path still present in release ZIP: {name}")
            corrupt = archive.testzip()
            if corrupt is not None:
                errors.append(f"Corrupt release ZIP member: {corrupt}")
    except (OSError, BadZipFile, RuntimeError, NotImplementedError) as exc:
        errors.append(f"Cannot verify release ZIP: {type(exc).__name__}")
        return
    if len(errors) == before:
        print(f"[OK] Release ZIP integrity and retirement checks ({len(names)} files)")


def check_change_scope(
    root: Path, addon: Path, base: str, retired: set[str], errors: list[str]
) -> None:
    before = len(errors)
    try:
        ref = _git(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").stdout.strip()
        scope = ("--no-renames", f"--relative={addon.name}")
        target = (ref, "--", addon.name)
        stats = _git(root, "diff", "--numstat", "-z", *scope, *target).stdout
        deleted = _git(root, "diff", "--name-only", "--diff-filter=D", "-z", *scope, *target).stdout
        untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", addon.name).stdout
        previous = _git(root, "show", f"{ref}:{RETIREMENT_LIST.as_posix()}", check=False)
    except (OSError, UnicodeError, subprocess.CalledProcessError):
        errors.append(f"Cannot check change scope against Git base {base!r}")
        return

    changes = []
    for record in filter(None, stats.split("\0")):
        added, removed, name = record.split("\t", 2)
        if added != "-":
            changes.append((name, int(added) - int(removed)))
    for path in filter(None, untracked.split("\0")):
        name = path[len(addon.name) + 1 :]
        if name.endswith(".py") and not name.startswith("ce_opt/"):
            try:
                growth = len((addon / name).read_bytes().splitlines())
            except OSError:
                errors.append(f"Cannot check untracked Python file: {path}")
                continue
            changes.append((name, growth))
    for name, growth in changes:
        if name.endswith(".py") and not name.startswith("ce_opt/") and growth > UPSTREAM_PYTHON_NET_LIMIT:
            errors.append(
                f"{addon.name}/{name} gained {growth} net lines against {base!r} "
                f"(limit {UPSTREAM_PYTHON_NET_LIMIT}); move custom logic to ce_opt/"
            )

    for name in sorted(set(filter(None, deleted.split("\0"))) - retired):
        errors.append(f"Register deleted runtime path in {RETIREMENT_LIST.as_posix()}: {name}")
    if previous.returncode == 0:
        for name in sorted(_retired_paths(previous.stdout, errors) - retired):
            errors.append(f"Keep previously retired runtime path in {RETIREMENT_LIST.as_posix()}: {name}")
    if len(errors) == before:
        print(f"[OK] Change scope against {base!r}: upstream growth and runtime deletions")
