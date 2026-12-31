"""Model Dock configuration loading, validation and persistence."""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path
from typing import Any


def _default_app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


APP_DIR = _default_app_dir()
DEFAULT_CONFIG_PATH = APP_DIR / "config.json"
DEFAULT_LAUNCHERS_DIR = APP_DIR / "launchers"

DEFAULT_CONFIG: dict[str, Any] = {
    "root": "",
    "host": "0.0.0.0",
    "port": 8765,
    "scanDepth": 3,
    "nameContains": "run",
    "extension": ".bat",
    "enabledFolders": None,
    "vramWarnPercent": 85,
    "monitorIntervalSeconds": 2,
    "auth": {"enabled": True, "token": ""},
}


class ConfigError(ValueError):
    """A configuration value is invalid. `field` names the offending setting."""

    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.field = field
        self.message = message


# ---------------------------------------------------------------------------
# Tokens


def normalize_token(value: str) -> str:
    return re.sub(r"[\s\-]+", "", value or "").upper()


def format_token(value: str) -> str:
    norm = normalize_token(value)
    return "-".join(norm[i : i + 4] for i in range(0, len(norm), 4))


def new_token() -> str:
    return format_token(secrets.token_hex(10).upper())


# ---------------------------------------------------------------------------
# Field validators


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_root(value: Any, field: str = "root") -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("Root folder is required.", field)
    raw = os.path.expandvars(os.path.expanduser(value.strip()))
    if raw.startswith("\\\\") or raw.startswith("//"):
        raise ConfigError("Use a local drive path; UNC network paths are not supported.", field)
    if not os.path.isabs(raw):
        raise ConfigError("Root folder must be an absolute path (for example D:\\LLM\\launchers).", field)
    path = os.path.normpath(raw)
    if not os.path.isdir(path):
        raise ConfigError(f"Root folder does not exist: {path}", field)
    return path


def validate_port(value: Any, field: str = "port") -> int:
    if not _is_int(value) or not (1 <= value <= 65535):
        raise ConfigError("Port must be a whole number between 1 and 65535.", field)
    return value


def validate_scan_depth(value: Any, field: str = "scanDepth") -> int:
    if not _is_int(value) or not (0 <= value <= 10):
        raise ConfigError("Folder depth must be a whole number between 0 and 10.", field)
    return value


def validate_vram_warn(value: Any, field: str = "vramWarnPercent") -> int:
    if not _is_int(value) or not (0 <= value <= 100):
        raise ConfigError("VRAM warning threshold must be a whole number between 0 and 100 (0 disables it).", field)
    return value


def validate_monitor_interval(value: Any, field: str = "monitorIntervalSeconds") -> int:
    if not _is_int(value) or not (1 <= value <= 10):
        raise ConfigError("Monitor interval must be a whole number between 1 and 10 seconds.", field)
    return value


def validate_pattern(value: Any, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ConfigError(f"{field} must be a non-empty string.", field)
    return value.strip()


def validate_enabled_folders(value: Any, field: str = "enabledFolders") -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise ConfigError("enabledFolders must be a list of relative folder paths (or null for all).", field)
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise ConfigError("Each enabled folder path must be a string.", field)
        raw = item.strip()
        if not raw:
            continue
        if raw.startswith(("/", "\\")) or os.path.isabs(raw) or re.match(r"^[A-Za-z]:", raw):
            raise ConfigError(f"Enabled folder must be relative to root: {raw}", field)
        parts = [p for p in raw.replace("\\", "/").split("/") if p]
        if not parts or any(p in (".", "..") for p in parts):
            raise ConfigError(f"Invalid enabled folder path: {raw}", field)
        norm = "/".join(parts)
        key = norm.casefold()
        if key not in seen:
            seen.add(key)
            result.append(norm)
    result.sort(key=str.casefold)
    return result


# ---------------------------------------------------------------------------
# Load / save


def _normalize_loaded(data: dict[str, Any]) -> dict[str, Any]:
    """Validate a config dict (file contents merged over defaults)."""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    cfg.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})

    cfg["root"] = validate_root(cfg["root"])
    cfg["host"] = validate_pattern(cfg.get("host"), "host")
    cfg["port"] = validate_port(cfg.get("port"))
    cfg["scanDepth"] = validate_scan_depth(cfg.get("scanDepth"))
    cfg["vramWarnPercent"] = validate_vram_warn(cfg.get("vramWarnPercent"))
    cfg["monitorIntervalSeconds"] = validate_monitor_interval(cfg.get("monitorIntervalSeconds"))
    cfg["nameContains"] = validate_pattern(cfg.get("nameContains"), "nameContains")

    ext = validate_pattern(cfg.get("extension"), "extension")
    if not ext.startswith("."):
        raise ConfigError("extension must start with a dot, for example .bat.", "extension")
    cfg["extension"] = ext
    cfg["enabledFolders"] = validate_enabled_folders(cfg.get("enabledFolders"))

    auth_raw = cfg.get("auth") if isinstance(cfg.get("auth"), dict) else {}
    enabled = auth_raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("auth.enabled must be true or false.", "auth.enabled")
    token = auth_raw.get("token", "")
    if not isinstance(token, str):
        raise ConfigError("auth.token must be a string.", "auth.token")
    cfg["auth"] = {"enabled": enabled, "token": format_token(token) if normalize_token(token) else ""}
    return cfg


def _write_config(path: Path, cfg: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {k: cfg[k] for k in DEFAULT_CONFIG}
    payload["auth"] = {
        "enabled": bool(cfg["auth"]["enabled"]),
        "token": format_token(cfg["auth"]["token"]),
    }
    fd, tmp_name = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def save_config(path: str | os.PathLike[str], cfg: dict[str, Any]) -> None:
    _write_config(Path(path), cfg)


def load_config(
    path: str | os.PathLike[str] | None = None,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Load config.json, creating it on first run, then apply CLI overrides.

    A generated file stores the effective values, including a fresh access token.
    CLI overrides are applied for this run; a later Settings save persists them.
    """
    cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
    cfg_path = cfg_path.expanduser().resolve()
    overrides = overrides or {}
    created = False
    changed = False

    if not cfg_path.exists():
        root = overrides.get("root")
        if root is None:
            DEFAULT_LAUNCHERS_DIR.mkdir(parents=True, exist_ok=True)
            root = str(DEFAULT_LAUNCHERS_DIR)
        raw = json.loads(json.dumps(DEFAULT_CONFIG))
        raw["root"] = validate_root(root)
        raw["auth"] = {"enabled": True, "token": new_token()}
        for key in ("host", "port", "scanDepth", "vramWarnPercent"):
            if key in overrides and overrides[key] is not None:
                raw[key] = overrides[key]
        if "auth_enabled" in overrides and overrides["auth_enabled"] is not None:
            raw["auth"]["enabled"] = bool(overrides["auth_enabled"])
        cfg = _normalize_loaded(raw)
        _write_config(cfg_path, cfg)
        created = True
    else:
        try:
            with cfg_path.open("r", encoding="utf-8-sig") as fh:
                raw = json.load(fh)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"config.json is not valid JSON: {exc}", None) from exc
        except OSError as exc:
            raise ConfigError(f"Cannot read config file {cfg_path}: {exc}", None) from exc
        if not isinstance(raw, dict):
            raise ConfigError("config.json must contain a JSON object.", None)
        cfg = _normalize_loaded(raw)
        if not cfg["auth"]["token"]:
            cfg["auth"]["token"] = new_token()
            changed = True

    # CLI / runtime overrides
    if overrides.get("root") is not None:
        cfg["root"] = validate_root(overrides["root"])
    if overrides.get("host") is not None:
        cfg["host"] = validate_pattern(overrides["host"], "host")
    if overrides.get("port") is not None:
        cfg["port"] = validate_port(overrides["port"])
    if overrides.get("scanDepth") is not None:
        cfg["scanDepth"] = validate_scan_depth(overrides["scanDepth"])
    if overrides.get("vramWarnPercent") is not None:
        cfg["vramWarnPercent"] = validate_vram_warn(overrides["vramWarnPercent"])
    if overrides.get("auth_enabled") is not None:
        cfg["auth"]["enabled"] = bool(overrides["auth_enabled"])

    if changed:
        _write_config(cfg_path, cfg)
    cfg["_path"] = str(cfg_path)
    cfg["_created"] = created
    return cfg


def apply_settings(cfg: dict[str, Any], payload: Any) -> tuple[dict[str, Any], list[str]]:
    """Validate and apply a Settings update. Returns (new_config, changed_keys)."""
    if not isinstance(payload, dict):
        raise ConfigError("Settings payload must be a JSON object.")
    allowed = {"root", "scanDepth", "port", "vramWarnPercent", "enabledFolders"}
    unknown = [k for k in payload if k not in allowed]
    if unknown:
        raise ConfigError(f"Unknown setting: {unknown[0]}.", unknown[0])

    new_cfg = json.loads(json.dumps({k: v for k, v in cfg.items() if not k.startswith("_")}))
    changed: list[str] = []

    if "root" in payload:
        value = validate_root(payload["root"])
        if value != cfg["root"]:
            new_cfg["root"] = value
            changed.append("root")
    if "scanDepth" in payload:
        value = validate_scan_depth(payload["scanDepth"])
        if value != cfg["scanDepth"]:
            new_cfg["scanDepth"] = value
            changed.append("scanDepth")
    if "port" in payload:
        value = validate_port(payload["port"])
        if value != cfg["port"]:
            new_cfg["port"] = value
            changed.append("port")
    if "vramWarnPercent" in payload:
        value = validate_vram_warn(payload["vramWarnPercent"])
        if value != cfg["vramWarnPercent"]:
            new_cfg["vramWarnPercent"] = value
            changed.append("vramWarnPercent")
    if "enabledFolders" in payload:
        value = validate_enabled_folders(payload["enabledFolders"])
        old_val = cfg.get("enabledFolders")
        old_keys = None if old_val is None else [p.casefold() for p in old_val]
        new_keys = None if value is None else [p.casefold() for p in value]
        if new_keys != old_keys:
            new_cfg["enabledFolders"] = value
            changed.append("enabledFolders")

    return new_cfg, changed


def public_settings(cfg: dict[str, Any], active_port: int, urls: list[str] | None = None) -> dict[str, Any]:
    return {
        "root": cfg["root"],
        "host": cfg["host"],
        "port": cfg["port"],
        "activePort": active_port,
        "scanDepth": cfg["scanDepth"],
        "nameContains": cfg["nameContains"],
        "extension": cfg["extension"],
        "enabledFolders": None if cfg.get("enabledFolders") is None else list(cfg["enabledFolders"]),
        "vramWarnPercent": cfg["vramWarnPercent"],
        "monitorIntervalSeconds": cfg["monitorIntervalSeconds"],
        "authEnabled": bool(cfg["auth"]["enabled"]),
        "urls": urls or [],
    }
