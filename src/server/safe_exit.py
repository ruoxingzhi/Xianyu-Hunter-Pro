from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None

import database
import profile_launcher
import service_watchdog
import visual_matcher
from runtime_paths import app_root


_EXIT_LOCK = threading.Lock()
_EXIT_STARTED = False
_EXIT_RESULT: dict[str, Any] = {}


def is_exiting() -> bool:
    with _EXIT_LOCK:
        return _EXIT_STARTED


def status() -> dict[str, Any]:
    with _EXIT_LOCK:
        return dict(_EXIT_RESULT) if _EXIT_RESULT else {"exiting": _EXIT_STARTED}


def _path_under(path: Path, root: Path) -> bool:
    try:
        resolved = path.resolve()
        root_resolved = root.resolve()
        return resolved == root_resolved or root_resolved in resolved.parents
    except Exception:
        return False


def _cmdline_text(proc: Any) -> str:
    try:
        return " ".join(str(part) for part in (proc.cmdline() or []))
    except Exception:
        return ""


def _text_contains_path(text: str, path: Path) -> bool:
    try:
        normalized_text = str(text or "").replace("/", "\\").lower()
        normalized_path = str(path.resolve()).replace("/", "\\").lower()
        return normalized_path in normalized_text
    except Exception:
        return False


def _cwd(proc: Any) -> Path | None:
    try:
        return Path(proc.cwd()).resolve()
    except Exception:
        return None


def _project_processes(root: Path, current_pid: int) -> list[Any]:
    if psutil is None:
        return []
    found: dict[int, Any] = {}
    root = root.resolve()
    markers = (
        "XianyuHunterPro.exe",
        "Start-Backend.bat",
        "Account-Setup.bat",
        "launcher.py",
        "run_server.py",
        "main:app",
    )
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = int(proc.info.get("pid") or proc.pid)
            if pid == current_pid:
                continue
            name = str(proc.info.get("name") or "").lower()
            cmd_text = _cmdline_text(proc)
            if any(token in name for token in ("chrome", "msedge", "brave", "chromium", "opera")):
                continue
            related = any(marker.lower() in cmd_text.lower() for marker in markers) and _text_contains_path(cmd_text, root)
            if not related:
                try:
                    exe_path = Path(proc.exe())
                except Exception:
                    exe_path = Path()
                related = bool(exe_path and _path_under(exe_path, root) and name == "xianyuhunterpro.exe")
            if not related:
                continue
            if name in {"explorer.exe"}:
                continue
            found[pid] = proc
        except Exception:
            continue
    return list(found.values())


def _parent_shells(root: Path, current_pid: int) -> list[Any]:
    if psutil is None:
        return []
    shells: list[Any] = []
    try:
        proc = psutil.Process(current_pid)
        parent = proc.parent()
    except Exception:
        return shells
    while parent is not None:
        try:
            name = parent.name().lower()
            cwd = _cwd(parent)
            cmd_text = _cmdline_text(parent)
            if name in {"cmd.exe", "powershell.exe", "pwsh.exe"}:
                has_project_command = any(
                    marker.lower() in cmd_text.lower()
                    for marker in ("XianyuHunterPro.exe", "Start-Backend.bat", "Account-Setup.bat")
                )
                if has_project_command and ((cwd and _path_under(cwd, root)) or _text_contains_path(cmd_text, root)):
                    shells.append(parent)
            parent = parent.parent()
        except Exception:
            break
    return shells


def _terminate_processes(processes: list[Any], *, timeout_seconds: float = 3.0) -> dict:
    if psutil is None:
        return {"terminated_pids": [], "killed_pids": [], "failed": [], "psutil_missing": True}
    unique: dict[int, Any] = {}
    for proc in processes:
        try:
            unique[int(proc.pid)] = proc
        except Exception:
            continue
    terminated: list[int] = []
    killed: list[int] = []
    failed: list[dict[str, str]] = []
    current_pid = os.getpid()
    victims = [proc for pid, proc in unique.items() if pid != current_pid]
    for proc in victims:
        try:
            proc.terminate()
            terminated.append(int(proc.pid))
        except psutil.NoSuchProcess:
            pass
        except Exception as exc:
            failed.append({"pid": str(getattr(proc, "pid", "")), "error": str(exc)})
    gone, alive = psutil.wait_procs(victims, timeout=timeout_seconds)
    for proc in alive:
        try:
            proc.kill()
            killed.append(int(proc.pid))
        except psutil.NoSuchProcess:
            pass
        except Exception as exc:
            failed.append({"pid": str(getattr(proc, "pid", "")), "error": str(exc)})
    return {"terminated_pids": terminated, "killed_pids": killed, "failed": failed, "psutil_missing": False}


def close_managed_browsers() -> dict:
    entries = profile_launcher.list_running_profile_dirs()
    closed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        profile_dir = str(entry.get("profile_dir") or "").strip()
        if not profile_dir or profile_dir in seen:
            continue
        seen.add(profile_dir)
        pids = profile_launcher.terminate_profile_processes(profile_dir, timeout_seconds=3.0)
        closed.append({"profile_dir": profile_dir, "pids": pids})
        try:
            account_no = database.get_account_no_by_profile_dir(profile_dir)
            if account_no:
                database.clear_profile_lease_by_account_no(int(account_no))
        except Exception:
            logging.debug("safe_exit clear profile lease skipped: %s", profile_dir, exc_info=True)
    return {"running_profiles": entries, "closed_profiles": closed}


def _cancel_visual_auto_setup() -> dict:
    try:
        job = visual_matcher.get_auto_setup_status()
        status_text = str(job.get("status") or "")
        if status_text in {"queued", "running", "cancelling"}:
            return visual_matcher.cancel_auto_setup(str(job.get("job_id") or "") or None)
        return {"status": "skipped", "reason": status_text or "idle"}
    except Exception as exc:
        logging.exception("safe_exit visual setup cancel failed")
        return {"status": "error", "error": str(exc)}


def _wait_for_visual_auto_setup_stop(timeout_seconds: float = 45.0) -> dict:
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    last_job: dict[str, Any] = {}
    active_states = {"queued", "running", "cancelling"}
    while time.monotonic() < deadline:
        try:
            last_job = visual_matcher.get_auto_setup_status()
            if str(last_job.get("status") or "") not in active_states:
                return {"stopped": True, "job": last_job}
        except Exception as exc:
            return {"stopped": False, "error": str(exc), "job": last_job}
        time.sleep(0.25)
    try:
        last_job = visual_matcher.get_auto_setup_status()
    except Exception:
        pass
    return {"stopped": False, "timeout": True, "job": last_job}


def schedule_safe_exit(delay_seconds: float = 2.0) -> dict:
    global _EXIT_STARTED, _EXIT_RESULT
    with _EXIT_LOCK:
        if _EXIT_STARTED:
            return dict(_EXIT_RESULT) if _EXIT_RESULT else {"scheduled": False, "already_started": True, "pid": os.getpid()}
        _EXIT_STARTED = True

    root = app_root().resolve()
    current_pid = os.getpid()
    result: dict[str, Any] = {
        "scheduled": True,
        "already_started": False,
        "pid": current_pid,
        "project_root": str(root),
        "watchdog_stopped": False,
        "exiting": True,
    }

    try:
        result["watchdog_stopped"] = service_watchdog.stop_background_watchdog()
    except Exception as exc:
        result["watchdog_error"] = str(exc)

    result["visual_setup_cancel"] = _cancel_visual_auto_setup()
    result["browser_cleanup"] = {"scheduled": True}

    with _EXIT_LOCK:
        _EXIT_RESULT = dict(result)

    def worker() -> None:
        time.sleep(max(0.1, float(delay_seconds)))
        process_result: dict[str, Any] = {}
        try:
            root_path = app_root().resolve()
            current = os.getpid()
            visual_wait = _wait_for_visual_auto_setup_stop()
            logging.info("safe_exit visual setup stop wait: %s", visual_wait)
            try:
                browser_cleanup = close_managed_browsers()
                logging.info("safe_exit browser cleanup: %s", browser_cleanup)
                with _EXIT_LOCK:
                    _EXIT_RESULT["browser_cleanup"] = browser_cleanup
            except Exception as exc:
                logging.exception("safe_exit browser cleanup failed")
                with _EXIT_LOCK:
                    _EXIT_RESULT["browser_cleanup_error"] = str(exc)
            victims = _project_processes(root_path, current)
            victims.extend(_parent_shells(root_path, current))
            process_result = _terminate_processes(victims, timeout_seconds=2.0)
            logging.info("safe_exit terminated project processes: %s", process_result)
        except Exception:
            logging.exception("safe_exit process cleanup failed")
        finally:
            try:
                logging.info("safe_exit exiting current backend pid=%s", os.getpid())
                logging.shutdown()
            finally:
                os._exit(0)

    threading.Thread(target=worker, name="safe-exit-worker", daemon=True).start()
    return result
