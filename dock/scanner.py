"""Depth-limited discovery of launcher .bat files."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from typing import Any

REPARSE_POINT = 0x400
MAX_DIRS_PER_SCAN = 20000
MAX_SCRIPTS_PER_SCAN = 5000
MAX_WARNINGS = 25

_NAT_RE = re.compile(r"(\d+)")


def natural_key(value: str) -> tuple[Any, ...]:
    parts = _NAT_RE.split(value.casefold())
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in parts if part != "")


def display_name(filename: str) -> str:
    """Friendly label derived from a filename without losing meaningful words."""
    stem = filename[:-4] if filename.lower().endswith(".bat") else filename
    name = re.sub(r"[-_]+", " ", stem).strip()
    if name.casefold().startswith("run "):
        trimmed = name[4:].strip()
        if trimmed:
            name = trimmed
    return name or stem


def script_id(rel_path: str) -> str:
    return hashlib.sha1(rel_path.replace("\\", "/").casefold().encode("utf-8")).hexdigest()[:16]


def _is_reparse_dir(entry: os.DirEntry[str]) -> bool:
    try:
        st = entry.stat(follow_symlinks=False)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & REPARSE_POINT)
    except OSError:
        return True


def _warn(warnings: list[str], message: str) -> None:
    if len(warnings) < MAX_WARNINGS:
        warnings.append(message)


def scan_root(
    root: str,
    max_depth: int = 3,
    name_contains: str = "run",
    extension: str = ".bat",
) -> dict[str, Any]:
    """Scan root + max_depth folder levels below it for matching batch files.

    A folder at level N contains files at depth N (root files are level 0).
    Directories are visited through level max_depth; level max_depth+1 is never read.
    """
    scanned_at = time.time()
    warnings: list[str] = []
    folders: list[dict[str, Any]] = []
    needle = name_contains.casefold()
    ext = extension.casefold()

    if not root or not os.path.isdir(root):
        catalog = {
            "root": root,
            "scanDepth": max_depth,
            "scannedAt": scanned_at,
            "revision": hashlib.sha1(f"missing|{root}".encode("utf-8")).hexdigest()[:12],
            "warnings": [f"Root folder is unavailable: {root}"],
            "folders": [],
            "scriptCount": 0,
            "folderCount": 0,
        }
        return catalog

    stack: list[tuple[str, str, int]] = [(root, "", 0)]
    dirs_scanned = 0
    total_scripts = 0
    truncated = False

    while stack:
        abs_dir, rel_dir, depth = stack.pop()
        if dirs_scanned >= MAX_DIRS_PER_SCAN:
            truncated = True
            break
        dirs_scanned += 1
        try:
            entries = list(os.scandir(abs_dir))
        except OSError as exc:
            label = rel_dir or "."
            reason = exc.strerror or str(exc)
            _warn(warnings, f"Cannot read folder {label}: {reason}")
            continue

        subdirs: list[tuple[str, str, int]] = []
        matches: list[dict[str, Any]] = []

        for entry in entries:
            name = entry.name
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth < max_depth and not _is_reparse_dir(entry):
                        subdirs.append(
                            (entry.path, f"{rel_dir}/{name}" if rel_dir else name, depth + 1)
                        )
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue

            lower = name.casefold()
            if not lower.endswith(ext):
                continue
            if needle not in lower:
                continue
            rel_path = f"{rel_dir}/{name}" if rel_dir else name
            matches.append(
                {
                    "id": script_id(rel_path),
                    "filename": name,
                    "name": display_name(name),
                    "relPath": rel_path,
                }
            )

        if matches:
            matches.sort(key=lambda s: natural_key(s["filename"]))
            if total_scripts + len(matches) > MAX_SCRIPTS_PER_SCAN:
                matches = matches[: max(0, MAX_SCRIPTS_PER_SCAN - total_scripts)]
                truncated = True
            if matches:
                total_scripts += len(matches)
                folders.append(
                    {
                        "path": rel_dir,
                        "label": rel_dir if rel_dir else "Root",
                        "depth": depth,
                        "scripts": matches,
                    }
                )

        if len(subdirs) > 1:
            subdirs.sort(key=lambda item: natural_key(item[1]), reverse=True)
        stack.extend(subdirs)

    if truncated:
        _warn(warnings, "Scan stopped early because the folder tree is very large. Narrow the root or reduce folder depth.")

    folders.sort(key=lambda f: (0 if f["path"] == "" else 1, natural_key(f["path"])))

    signature = {
        "root": root,
        "scanDepth": max_depth,
        "folders": [[f["path"], [s["relPath"] for s in f["scripts"]]] for f in folders],
    }
    revision = hashlib.sha1(
        json.dumps(signature, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:12]

    return {
        "root": root,
        "scanDepth": max_depth,
        "scannedAt": scanned_at,
        "revision": revision,
        "warnings": warnings,
        "folders": folders,
        "scriptCount": total_scripts,
        "folderCount": len(folders),
    }


def find_script(catalog: dict[str, Any], sid: str) -> dict[str, Any] | None:
    """Return a copy of a catalog script plus its folder info, or None."""
    for folder in catalog.get("folders", []):
        for script in folder.get("scripts", []):
            if script.get("id") == sid:
                found = dict(script)
                found["folder"] = folder.get("path", "")
                return found
    return None


class CatalogManager:
    """Caches the scan for `max_age` seconds and rescans on demand."""

    def __init__(
        self,
        root: str,
        scan_depth: int,
        name_contains: str = "run",
        extension: str = ".bat",
        max_age: float = 10.0,
    ):
        self._lock = threading.RLock()
        self._root = root
        self._scan_depth = scan_depth
        self._name_contains = name_contains
        self._extension = extension
        self._max_age = max_age
        self._catalog: dict[str, Any] | None = None
        self._last_mono = 0.0

    @property
    def root(self) -> str:
        with self._lock:
            return self._root

    @property
    def scan_depth(self) -> int:
        with self._lock:
            return self._scan_depth

    def configure(self, root: str | None = None, scan_depth: int | None = None) -> None:
        with self._lock:
            if root is not None:
                self._root = root
            if scan_depth is not None:
                self._scan_depth = scan_depth
            self._last_mono = 0.0

    def get(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if force or self._catalog is None or (now - self._last_mono) >= self._max_age:
                self._catalog = scan_root(
                    self._root,
                    self._scan_depth,
                    self._name_contains,
                    self._extension,
                )
                self._last_mono = now
            # Return a shallow copy so callers cannot mutate the cache.
            catalog = dict(self._catalog)
            catalog["warnings"] = list(catalog["warnings"])
            return catalog
