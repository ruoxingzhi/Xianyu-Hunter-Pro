from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """发布版返回 exe 所在目录，源码运行时返回项目根目录。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def resource_root() -> Path:
    """打包进 exe 的只读资源目录。"""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return app_root()


def database_file() -> Path:
    override = os.environ.get("HUNTER_DB_FILE")
    if override:
        path = Path(override).expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    default_dir = app_root() / "data" if is_frozen() else app_root() / "runtime" / "data"
    data_dir = Path(os.environ.get("HUNTER_DATA_DIR", default_dir))
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "xianyu.db"


def runtime_state_file(filename: str) -> Path:
    """Return a writable state file next to the runtime database."""
    safe_name = Path(str(filename or "").strip()).name
    if not safe_name:
        raise ValueError("filename is required")
    return database_file().parent / safe_name


def profiles_dir() -> Path:
    default_dir = app_root() / "profiles" if is_frozen() else app_root() / "runtime" / "profiles"
    path = Path(os.environ.get("HUNTER_PROFILES_DIR", default_dir))
    path.mkdir(parents=True, exist_ok=True)
    return path


def browser_extension_dir() -> Path:
    default_dir = app_root() / "browser_extension" if is_frozen() else app_root() / "src" / "browser_extension"
    return Path(os.environ.get("HUNTER_EXTENSION_DIR", default_dir))


def admin_html_file() -> Path:
    candidates = [
        app_root() / "server" / "admin.html",
        app_root() / "src" / "server" / "admin.html",
        resource_root() / "server" / "admin.html",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[-1]


def userscript_file() -> Path:
    candidates = [
        app_root() / "browser_extension" / "content.js",
        app_root() / "src" / "browser_extension" / "content.js",
        app_root() / "archive" / "legacy_browser_scripts" / "browser-scripts-legacy" / "4.8.3.js",
        resource_root() / "browser_extension" / "content.js",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]
