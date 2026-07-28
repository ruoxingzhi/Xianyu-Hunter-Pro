from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from runtime_paths import app_root, is_frozen


BEIJING_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")


def beijing_now() -> datetime:
    return datetime.now(BEIJING_TZ)


def beijing_run_id() -> str:
    return beijing_now().strftime("%Y%m%d-%H%M%S")


def _logging_beijing_time(*args):
    seconds = args[-1] if args else None
    if seconds is None:
        return beijing_now().timetuple()
    return datetime.fromtimestamp(seconds, BEIJING_TZ).timetuple()


def log_dir() -> Path:
    override = os.environ.get("HUNTER_LOG_DIR")
    if override:
        target = Path(override).expanduser().resolve()
    else:
        target = app_root() / ("data" if is_frozen() else "runtime") / "logs"
    target.mkdir(parents=True, exist_ok=True)
    return target


def new_run_id(suffix: str = "") -> str:
    base = beijing_run_id()
    clean_suffix = str(suffix or "").strip().replace(" ", "-")
    return f"{base}-{clean_suffix}" if clean_suffix else base


def _choose_run_id(run_id: str | None = None, *, restart_index: int | None = None) -> str:
    chosen_id = (
        run_id
        or os.environ.get("HUNTER_RUN_ID")
        or os.environ.get("HUNTER_LAUNCHER_RUN_ID")
        or ""
    ).strip()
    if not chosen_id:
        suffix = f"restart{restart_index}" if restart_index is not None and restart_index > 0 else ""
        chosen_id = new_run_id(suffix)
    os.environ["HUNTER_RUN_ID"] = chosen_id
    os.environ["HUNTER_LAUNCHER_RUN_ID"] = chosen_id
    return chosen_id


def _choose_log_file(run_id: str) -> Path:
    existing = (
        os.environ.get("HUNTER_LOG_FILE")
        or os.environ.get("HUNTER_LAUNCHER_LOG_FILE")
        or os.environ.get("HUNTER_BACKEND_LOG_FILE")
        or ""
    ).strip()
    log_file = Path(existing).expanduser().resolve() if existing else log_dir() / f"runtime-{run_id}.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    os.environ["HUNTER_LOG_FILE"] = str(log_file)
    # Keep legacy names pointing at the same file so older code and support notes still work.
    os.environ["HUNTER_LAUNCHER_LOG_FILE"] = str(log_file)
    os.environ["HUNTER_BACKEND_LOG_FILE"] = str(log_file)
    return log_file


def _configure_logging(role: str, run_id: str | None = None, *, restart_index: int | None = None) -> Path:
    chosen_id = _choose_run_id(run_id, restart_index=restart_index)
    log_file = _choose_log_file(chosen_id)

    current_file = getattr(logging, "_hunter_active_log_file", "")
    if current_file == str(log_file):
        return log_file

    logging.Formatter.converter = _logging_beijing_time
    formatter = logging.Formatter("%(asctime)s +0800 %(levelname)s %(message)s")

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)

    logging.basicConfig(level=logging.INFO, handlers=[stream_handler, file_handler], force=True)
    setattr(logging, "_hunter_active_log_file", str(log_file))
    logging.info("%s logging initialized run_id=%s log_file=%s", role, chosen_id, log_file)
    return log_file


def configure_backend_logging(run_id: str | None = None, *, restart_index: int | None = None) -> Path:
    return _configure_logging("backend", run_id, restart_index=restart_index)


def configure_launcher_logging(run_id: str | None = None) -> Path:
    return _configure_logging("launcher", run_id)


def prepare_backend_log_env(restart_index: int = 0) -> tuple[str, Path]:
    run_id = _choose_run_id(restart_index=restart_index)
    log_file = _choose_log_file(run_id)
    return run_id, log_file
