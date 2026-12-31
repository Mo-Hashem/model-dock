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
MAX_ALIAS_READ_BYTES = 64 * 1024

_NAT_RE = re.compile(r"(\d+)")
_BAT_COMMENT_RE = re.compile(r"^\s*(?:::|@?rem(?:\s|$))", re.IGNORECASE)
_BAT_ECHO_RE = re.compile(r"^\s*@?echo(?:\s|$)", re.IGNORECASE)
_RUN_TOKEN_RE = re.compile(r"(?i)(?:^|(?<=[_\-\s.]))run(?:(?=[_\-\s.\d])|$)")
_ALIAS_FLAGS = ("alias", "model-id", "model")
_ALIAS_PATTERNS = [
    re.compile(
        rf'(?:^|\s)--{re.escape(flag)}(?:\s+|=)(?:"([^"]+)"|\'([^\']+)\'|([^\s"\'^]+))',
        re.IGNORECASE,
    )
    for flag in _ALIAS_FLAGS
]

_ALIAS_CACHE_LOCK = threading.Lock()
_ALIAS_CACHE: dict[str, tuple[int, int, str | None]] = {}


def natural_key(value: str) -> tuple[Any, ...]:
    parts = _NAT_RE.split(value.casefold())
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in parts if part != "")


def _clean_variant(filename: str, extension: str = ".bat") -> str:
    ext = extension or ".bat"
    stem = filename[: -len(ext)] if filename.casefold().endswith(ext.casefold()) else filename
    # Remove the "run" token when standalone or delimited (preserves words like "prune").
    stripped = _RUN_TOKEN_RE.sub(" ", stem)
    cleaned = re.sub(r"[-_]+", " ", stripped)
    return re.sub(r"\s+", " ", cleaned).strip()


def _strip_alias_prefix(variant: str, alias: str) -> str:
    if not variant or not alias:
        return variant
    tokens = [t for t in re.split(r"[^A-Za-z0-9]+", alias) if t]
    if not tokens:
        return variant
    pattern = r"^" + r"[\s\-_]*".join(re.escape(t) for t in tokens) + r"(?:[\s\-_]+|$)"
    trimmed = re.sub(pattern, "", variant, flags=re.IGNORECASE).strip()
    return trimmed


def extract_model_alias(bat_path: str) -> str | None:
    """Best-effort extraction of --alias / --model-id / --model from a .bat launcher."""
    try:
        st = os.stat(bat_path)
    except OSError:
        return None
    cache_key = os.path.normcase(os.path.normpath(bat_path))
    stamp = (int(st.st_mtime_ns), int(st.st_size))
    with _ALIAS_CACHE_LOCK:
        cached = _ALIAS_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp[0] and cached[1] == stamp[1]:
            return cached[2]

    alias: str | None = None
    try:
        with open(bat_path, "rb") as fh:
            raw = fh.read(MAX_ALIAS_READ_BYTES)
        text = raw.decode("utf-8-sig", errors="replace")
        active_lines: list[str] = []
        for line in text.splitlines():
            if _BAT_COMMENT_RE.match(line) or _BAT_ECHO_RE.match(line):
                continue
            stripped = line.rstrip()
            if stripped.endswith("^"):
                stripped = stripped[:-1]
            active_lines.append(stripped)
        command_text = " ".join(active_lines)
        for pattern in _ALIAS_PATTERNS:
            for match in pattern.finditer(command_text):
                value = (match.group(1) or match.group(2) or match.group(3) or "").strip()
                if not value or "%" in value or value.startswith("-"):
                    continue
                alias = value
                break
            if alias is not None:
                break
    except OSError:
        alias = None

    with _ALIAS_CACHE_LOCK:
        if len(_ALIAS_CACHE) > 10000:
            _ALIAS_CACHE.clear()
        _ALIAS_CACHE[cache_key] = (stamp[0], stamp[1], alias)
    return alias


def display_name(filename: str, alias: str | None = None, extension: str = ".bat") -> str:
    """Friendly label composed from the model alias and .bat name without 'run'."""
    ext = extension or ".bat"
    stem = filename[: -len(ext)] if filename.casefold().endswith(ext.casefold()) else filename
    if alias:
        variant = _strip_alias_prefix(_clean_variant(filename, ext), alias)
        if variant:
            return f"{alias} · {variant}"
        return alias
    cleaned = _clean_variant(filename, ext)
    return cleaned or stem


def script_id(rel_path: str) -> str:
    return hashlib.sha1(rel_path.replace("\\", "/").casefold().encode("utf-8")).hexdigest()[:16]


def _normalize_enabled(enabled_folders: list[str] | set[str] | None) -> tuple[list[str] | None, list[str] | None]:
    if enabled_folders is None:
        return None, None
    clean: list[str] = []
    keys: list[str] = []
    seen: set[str] = set()
    for item in enabled_folders:
        if not isinstance(item, str):
            continue
        parts = [p for p in item.replace("\\", "/").split("/") if p]
        if not parts:
            continue
        norm = "/".join(parts)
        key = norm.casefold()
        if key not in seen:
            seen.add(key)
            clean.append(norm)
            keys.append(key)
    clean.sort(key=natural_key)
    keys.sort()
    return clean, keys


def is_folder_enabled(rel_dir: str, enabled_keys: list[str] | set[str] | None) -> bool:
    if not rel_dir:
        return True
    if enabled_keys is None:
        return True
    if not enabled_keys:
        return False
    norm = rel_dir.replace("\\", "/").strip("/").casefold()
    if not norm:
        return True
    for enabled in enabled_keys:
        e = enabled.replace("\\", "/").strip("/").casefold()
        if not e:
            continue
        if norm == e or norm.startswith(e + "/"):
            return True
    return False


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
    enabled_folders: list[str] | set[str] | None = None,
) -> dict[str, Any]:
    """Scan root + max_depth folder levels below it for matching batch files.

    A folder at level N contains files at depth N (root files are level 0).
    Directories are visited through level max_depth; level max_depth+1 is never read.
    When `enabled_folders` is a list (whitelist), only those subfolders and their
    descendants appear in `folders`, `scriptCount`, and `folderCount` (Root stays
    visible), while all discovered folders remain in `allFolders` for Settings.
    When `enabled_folders` is None, all discovered folders are visible.
    """
    scanned_at = time.time()
    warnings: list[str] = []
    all_folders: list[dict[str, Any]] = []
    needle = name_contains.casefold()
    ext = extension.casefold()
    enabled_clean, enabled_keys = _normalize_enabled(enabled_folders)
    rev_filter = "*" if enabled_keys is None else ",".join(enabled_keys)

    if not root or not os.path.isdir(root):
        catalog = {
            "root": root,
            "scanDepth": max_depth,
            "scannedAt": scanned_at,
            "revision": hashlib.sha1(f"missing|{root}|{rev_filter}".encode("utf-8")).hexdigest()[:12],
            "warnings": [f"Root folder is unavailable: {root}"],
            "folders": [],
            "allFolders": [],
            "enabledFolders": enabled_clean,
            "scriptCount": 0,
            "folderCount": 0,
        }
        return catalog

    stack: list[tuple[str, str, int]] = [(root, "", 0)]
    dirs_scanned = 0
    total_found_scripts = 0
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
            alias = extract_model_alias(entry.path)
            variant = _strip_alias_prefix(_clean_variant(name, extension), alias) if alias else _clean_variant(name, extension)
            matches.append(
                {
                    "id": script_id(rel_path),
                    "filename": name,
                    "name": display_name(name, alias=alias, extension=extension),
                    "alias": alias,
                    "variant": variant,
                    "relPath": rel_path,
                }
            )

        if matches:
            matches.sort(key=lambda s: natural_key(s["filename"]))
            if total_found_scripts + len(matches) > MAX_SCRIPTS_PER_SCAN:
                matches = matches[: max(0, MAX_SCRIPTS_PER_SCAN - total_found_scripts)]
                truncated = True
            if matches:
                total_found_scripts += len(matches)
                all_folders.append(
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

    all_folders.sort(key=lambda f: (0 if f["path"] == "" else 1, natural_key(f["path"])))

    visible_folders: list[dict[str, Any]] = []
    folder_summaries: list[dict[str, Any]] = []
    visible_scripts = 0
    for folder in all_folders:
        enabled = is_folder_enabled(folder["path"], enabled_keys)
        folder_summaries.append(
            {
                "path": folder["path"],
                "label": folder["label"],
                "depth": folder["depth"],
                "scriptCount": len(folder["scripts"]),
                "enabled": enabled,
                "disabled": not enabled,
            }
        )
        if enabled:
            visible_folders.append(folder)
            visible_scripts += len(folder["scripts"])

    signature = {
        "root": root,
        "scanDepth": max_depth,
        "enabledFolders": enabled_keys,
        "folders": [[f["path"], [[s["relPath"], s["name"]] for s in f["scripts"]]] for f in visible_folders],
        "allFolders": [[f["path"], f["scriptCount"], f["disabled"]] for f in folder_summaries],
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
        "folders": visible_folders,
        "allFolders": folder_summaries,
        "enabledFolders": enabled_clean,
        "scriptCount": visible_scripts,
        "folderCount": len(visible_folders),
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


_UNSET: Any = object()


class CatalogManager:
    """Caches the scan for `max_age` seconds and rescans on demand."""

    def __init__(
        self,
        root: str,
        scan_depth: int,
        name_contains: str = "run",
        extension: str = ".bat",
        enabled_folders: list[str] | None = None,
        max_age: float = 10.0,
    ):
        self._lock = threading.RLock()
        self._root = root
        self._scan_depth = scan_depth
        self._name_contains = name_contains
        self._extension = extension
        self._enabled_folders: list[str] | None = None if enabled_folders is None else list(enabled_folders)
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

    @property
    def enabled_folders(self) -> list[str] | None:
        with self._lock:
            return None if self._enabled_folders is None else list(self._enabled_folders)

    def configure(
        self,
        root: str | None = None,
        scan_depth: int | None = None,
        enabled_folders: Any = _UNSET,
    ) -> None:
        with self._lock:
            if root is not None:
                self._root = root
            if scan_depth is not None:
                self._scan_depth = scan_depth
            if enabled_folders is not _UNSET:
                self._enabled_folders = None if enabled_folders is None else list(enabled_folders)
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
                    self._enabled_folders,
                )
                self._last_mono = now
            # Return a shallow copy so callers cannot mutate the cache.
            catalog = dict(self._catalog)
            catalog["warnings"] = list(catalog["warnings"])
            catalog["folders"] = list(catalog["folders"])
            catalog["allFolders"] = list(catalog.get("allFolders", []))
            ef = catalog.get("enabledFolders")
            catalog["enabledFolders"] = None if ef is None else list(ef)
            return catalog
