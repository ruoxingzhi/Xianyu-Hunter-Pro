from __future__ import annotations

import asyncio
import functools
import logging
import os
import threading
import time
from pathlib import Path

import database
from runtime_health import (
    PROFILE_ACTIVITY_MAX_AGE_SECONDS,
    PROFILE_PENDING_LEASE_MAX_AGE_SECONDS as HEALTH_PROFILE_PENDING_LEASE_MAX_AGE_SECONDS,
    WATCHDOG_PROFILE_MISSES_REQUIRED,
)
from runtime_paths import app_root, browser_extension_dir, database_file, profiles_dir


DEFAULT_INTERVAL_SECONDS = 60
PROFILE_HEARTBEAT_MAX_AGE_SECONDS = PROFILE_ACTIVITY_MAX_AGE_SECONDS
PROFILE_PENDING_LEASE_MAX_AGE_SECONDS = HEALTH_PROFILE_PENDING_LEASE_MAX_AGE_SECONDS
PROFILE_STUCK_STARTUP_CLEANUP_SECONDS = 120
PROFILE_AUTOSTART_COOLDOWN_SECONDS = 300
PROFILE_AUTOSTART_MISSES_REQUIRED = WATCHDOG_PROFILE_MISSES_REQUIRED
PROFILE_ZOMBIE_KILL_GRACE_SECONDS = 900
WATCHDOG_AUDIT_COOLDOWN_SECONDS = 300
HANDOFF_BACKLOG_WARN_THRESHOLD = 50
PRUNE_INTERVAL_SECONDS = 3600
_task: asyncio.Task | None = None
_run_lock = threading.Lock()
_last_profile_autostart_at = 0.0
_handoff_cleanup_hook = None  # 由 main 注入：(callable) -> dict
_last_audit_signature = ""
_last_audit_at = 0.0
_last_prune_at = 0.0
_state = {
    "mode": "safe",
    "enabled": True,
    "background_running": False,
    "cleanup_enabled": True,
    "profile_autostart_enabled": True,
    "zombie_cleanup_enabled": False,
    "started_at": 0.0,
    "last_run_at": 0.0,
    "last_reason": "",
    "last_ok": False,
    "last_actions": [],
    "last_errors": [],
    "run_count": 0,
    "profile_autostart_count": 0,
    "last_profile_autostart_at": 0.0,
    "last_profile_autostart_result": None,
    "profile_miss_count": 0,
}


def _serialized_run(func):
    @functools.wraps(func)
    def wrapped(*args, **kwargs):
        with _run_lock:
            return func(*args, **kwargs)

    return wrapped


def _watchdog_mode() -> str:
    raw = os.environ.get("HUNTER_WATCHDOG_MODE", "safe").strip().lower()
    if raw in {"minimal", "status", "readonly", "read-only"}:
        return "minimal"
    if raw in {"full", "legacy"}:
        return "full"
    return "safe"


def _env_enabled(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() not in {"0", "false", "no", "off"}


def _cleanup_enabled(mode: str | None = None) -> bool:
    if _disabled():
        return False
    return (mode or _watchdog_mode()) in {"safe", "full"}


def _profile_autostart_enabled(mode: str | None = None) -> bool:
    if not _cleanup_enabled(mode):
        return False
    return _env_enabled("HUNTER_WATCHDOG_PROFILE_AUTOSTART", True)


def _zombie_cleanup_enabled(mode: str | None = None) -> bool:
    if _disabled():
        return False
    current_mode = mode or _watchdog_mode()
    if current_mode == "full":
        return _env_enabled("HUNTER_WATCHDOG_ZOMBIE_KILL", True)
    if current_mode == "safe":
        # Safe 模式默认不 kill 进程。只有显式设置为 1/true/on 才启用。
        return _env_enabled("HUNTER_WATCHDOG_ZOMBIE_KILL", False)
    return False


def register_handoff_cleanup(fn):
    """主程序注册一个 handoff 字典维护回调。
    返回结构 {restored, expired, total} 用于 watchdog 记录动作。
    """
    global _handoff_cleanup_hook
    _handoff_cleanup_hook = fn


def _terminate_zombie_browsers(actions: list[str], errors: list[str]):
    """扫描运行中的浏览器进程，把没有 lease 保护的项目托管 Profile 兜底关闭。

    严格双重保险：
      - profile_launcher.list_running_profile_dirs 只返回项目 profiles/ 目录下的进程
      - database.get_lease_protected_profile_dirs 提供受保护清单（含正在启动的）
    用户手动开的其他浏览器不会被误杀。
    """
    if os.environ.get("HUNTER_WATCHDOG_ZOMBIE_KILL", "1").strip().lower() in {"0", "false", "no", "off"}:
        _record_action(actions, "僵尸浏览器清理已禁用")
        return
    now = time.time()
    if (
        _last_profile_autostart_at
        and now - _last_profile_autostart_at < PROFILE_ZOMBIE_KILL_GRACE_SECONDS
    ):
        _record_action(actions, "浏览器刚经历自愈启动，延后僵尸进程清理")
        return

    try:
        import profile_launcher

        running = profile_launcher.list_running_profile_dirs()
    except Exception as exc:
        logging.exception("枚举浏览器进程失败")
        errors.append(f"僵尸进程巡检失败: {exc}")
        return
    if not running:
        return
    try:
        protected = database.get_lease_protected_profile_dirs()
    except Exception as exc:
        logging.exception("读取受保护 profile 集合失败")
        errors.append(f"僵尸进程受保护集合读取失败: {exc}")
        return
    by_dir: dict[str, list[int]] = {}
    for entry in running:
        pdir = (entry.get("profile_dir") or "").strip()
        pid = int(entry.get("pid") or 0)
        if not pdir or not pid:
            continue
        if pdir in protected:
            continue
        try:
            account_no = database.get_account_no_by_profile_dir(pdir)
            account = database.get_cookie_by_account_no(account_no) if account_no else None
            last_used_raw = str((account or {}).get("last_used_time") or "")
            last_check_raw = str((account or {}).get("last_check_time") or "")
            recent_raw = max(last_used_raw, last_check_raw)
            if recent_raw:
                from datetime import datetime

                recent_at = datetime.strptime(recent_raw, "%Y-%m-%d %H:%M:%S")
                age = (database.now_beijing() - recent_at).total_seconds()
                if age < PROFILE_ZOMBIE_KILL_GRACE_SECONDS:
                    _record_action(actions, f"Profile {pdir} 最近仍在启动/回传窗口内，跳过僵尸清理")
                    continue
        except Exception:
            logging.debug("watchdog zombie grace check skipped for profile_dir=%s", pdir, exc_info=True)
        by_dir.setdefault(pdir, []).append(pid)
    if not by_dir:
        return
    total_killed = 0
    for pdir, pids in by_dir.items():
        try:
            killed = profile_launcher.terminate_profile_processes(pdir)
            if killed:
                total_killed += len(killed)
                _record_action(
                    actions,
                    f"已兜底关闭僵尸浏览器进程 (profile_dir={pdir}, pid≈{pids}, killed={len(killed)})",
                )
                try:
                    database.add_audit_log(
                        "INFO",
                        f"看门狗兜底 kill 僵尸 Profile 进程 {len(killed)} 个 (profile_dir={pdir})",
                    )
                except Exception:
                    pass
        except Exception as exc:
            logging.exception("兜底关闭僵尸浏览器失败: %s", pdir)
            errors.append(f"僵尸进程关闭异常 ({pdir}): {exc}")
    if total_killed:
        logging.info("Watchdog terminated %d zombie browser process(es).", total_killed)


def _disabled() -> bool:
    return os.environ.get("HUNTER_WATCHDOG_DISABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def _record_action(actions: list[str], message: str):
    actions.append(message)


def _reset_profile_miss_count() -> None:
    _state["profile_miss_count"] = 0


def _increment_profile_miss_count() -> int:
    count = int(_state.get("profile_miss_count") or 0) + 1
    _state["profile_miss_count"] = count
    return count


def _profile_process_is_running(profile_dir: str) -> bool | None:
    clean = str(profile_dir or "").strip()
    if not clean:
        return None
    try:
        import profile_launcher

        running = profile_launcher.list_running_profile_dirs()
    except Exception:
        logging.exception("watchdog 检查 Profile 进程失败")
        return None
    return any(str(entry.get("profile_dir") or "").strip() == clean for entry in running)


def _write_watchdog_audit(level: str, message: str) -> None:
    global _last_audit_signature, _last_audit_at
    now = time.time()
    signature = f"{level}|{message}"
    if signature == _last_audit_signature and now - _last_audit_at < WATCHDOG_AUDIT_COOLDOWN_SECONDS:
        return
    database.add_audit_log(level, message)
    _last_audit_signature = signature
    _last_audit_at = now


def _ensure_dir(path: Path, actions: list[str], label: str):
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True)
        _record_action(actions, f"创建{label}: {path}")


def _check_browser_extension(actions: list[str], errors: list[str]):
    ext_dir = browser_extension_dir()
    required = ("manifest.json", "content.js", "background.js", "close_bridge.js")
    for name in required:
        target = ext_dir / name
        if not target.exists():
            errors.append(f"浏览器插件缺少文件: {target}")
    if not errors:
        _record_action(actions, "浏览器插件文件完整")


def _check_release_acl(actions: list[str]):
    root = app_root()
    release_root = root / "artifacts" / "release"
    if not (root / "src").exists():
        return
    if not release_root.exists():
        return
    try:
        list(release_root.iterdir())
    except PermissionError:
        _record_action(actions, f"发布目录权限异常，当前发布请使用 artifacts/release_fixed: {release_root}")


def _crawler_enabled() -> bool:
    return (database.get_state("crawler_enabled") or "1") != "0"


def _run_low_risk_cleanup(actions: list[str], errors: list[str], *, include_prune: bool = True) -> None:
    global _last_prune_at

    _ensure_dir(database_file().parent, actions, "数据库目录")
    _ensure_dir(profiles_dir(), actions, "Profile 目录")

    stale = database.clear_stale_profile_leases()
    if stale:
        _record_action(actions, f"已释放过期 Profile 租约 {stale} 个")

    stuck = database.clear_stuck_starting_leases(max_age_seconds=PROFILE_STUCK_STARTUP_CLEANUP_SECONDS)
    if stuck:
        _record_action(actions, f"已释放启动失败残留租约 {stuck} 个")

    recent = database.clear_recent_profile_leases(max_age_seconds=PROFILE_STUCK_STARTUP_CLEANUP_SECONDS)
    if recent:
        _record_action(actions, f"已释放超时未回传租约 {recent} 个")

    try:
        database.recover_expired_cookies(database.now_beijing_str())
    except Exception as exc:
        logging.exception("恢复到期冷却账号失败")
        errors.append(f"恢复到期冷却账号异常: {exc}")

    if callable(_handoff_cleanup_hook):
        try:
            stat = _handoff_cleanup_hook() or {}
            expired = int(stat.get("expired") or 0)
            restored = int(stat.get("restored") or 0)
            total = int(stat.get("total") or 0)
            if expired:
                _record_action(actions, f"已清理过期 handoff {expired} 个")
            if restored:
                _record_action(actions, f"已回滚换号失败账号状态 {restored} 个")
            if total >= HANDOFF_BACKLOG_WARN_THRESHOLD:
                errors.append(f"handoff 字典积压异常 (当前 {total} 项 ≥ {HANDOFF_BACKLOG_WARN_THRESHOLD})")
        except Exception as exc:
            logging.exception("handoff 字典维护回调失败")
            errors.append(f"handoff 字典维护异常: {exc}")

    now = time.time()
    if include_prune and (now - _last_prune_at >= PRUNE_INTERVAL_SECONDS):
        try:
            pruned = database.prune_delivered_notifications()
            if pruned:
                _record_action(actions, f"已清理历史推送回执 {pruned} 条")
        except Exception as exc:
            logging.exception("清理推送回执失败")
            errors.append(f"推送回执清理异常: {exc}")
        try:
            audit_pruned = database.prune_audit_logs()
            if audit_pruned:
                _record_action(actions, f"已清理过期审计日志 {audit_pruned} 条")
        except Exception as exc:
            logging.exception("清理审计日志失败")
            errors.append(f"审计日志清理异常: {exc}")
        try:
            history_pruned = database.prune_runtime_history()
            total_history_pruned = sum(int(value or 0) for value in history_pruned.values())
            if total_history_pruned:
                _record_action(actions, f"已清理运行历史 {total_history_pruned} 条")
        except Exception as exc:
            logging.exception("清理运行历史失败")
            errors.append(f"运行历史清理异常: {exc}")
        _last_prune_at = now


@_serialized_run
def run_preflight_cleanup(reason: str = "preflight") -> dict:
    """只做低风险 DB/内存清理，不启动浏览器、不关闭进程。"""
    actions: list[str] = []
    errors: list[str] = []
    started = time.time()
    if _disabled():
        return get_watchdog_status()
    try:
        _run_low_risk_cleanup(actions, errors, include_prune=False)
    except Exception as exc:
        logging.exception("preflight cleanup failed")
        errors.append(str(exc))
    if not actions:
        actions.append("预检清理完成，未发现需要修复的问题")
    _state.update({
        "mode": _watchdog_mode(),
        "enabled": True,
        "background_running": bool(_task and not _task.done()),
        "cleanup_enabled": _cleanup_enabled(),
        "profile_autostart_enabled": _profile_autostart_enabled(),
        "zombie_cleanup_enabled": _zombie_cleanup_enabled(),
        "last_run_at": started,
        "last_reason": reason,
        "last_ok": not errors,
        "last_actions": actions[-20:],
        "last_errors": errors[-20:],
        "run_count": int(_state.get("run_count") or 0) + 1,
    })
    return get_watchdog_status()


def _auto_start_profile_if_needed(actions: list[str], errors: list[str], reason: str):
    global _last_profile_autostart_at

    if reason == "startup":
        return
    if not _profile_autostart_enabled():
        return
    if not _crawler_enabled():
        _record_action(actions, "爬虫已暂停，跳过浏览器实例自愈")
        return
    owner = database.get_runtime_profile_owner() or {}
    owner_no = int(owner.get("account_no") or 0) or None
    active = database.get_active_profile_runtime(
        max_age_seconds=PROFILE_HEARTBEAT_MAX_AGE_SECONDS,
        account_no=owner_no,
    )
    if active:
        _reset_profile_miss_count()
        _record_action(actions, "浏览器 Profile 心跳正常")
        # 心跳正常说明该账号确实在跑，但如果 run_started_at 仍是空
        # （跨进程接管 / 手动启动浏览器 / 历史脏数据），时间切换永远 expired=false。
        # watchdog 每 60 秒兜底补写一次，不依赖前端何时第一次问起。
        try:
            account_no = int(active.get("account_no") or 0)
            if account_no and database.ensure_run_started_at(account_no):
                _record_action(actions, f"已为 active profile #{account_no} 自愈补写 run_started_at")
        except Exception as exc:
            logging.exception("watchdog 兜底补写 run_started_at 失败")
            errors.append(f"补写 run_started_at 异常: {exc}")
        return
    recent_activity = database.get_recent_profile_activity(
        max_age_seconds=PROFILE_HEARTBEAT_MAX_AGE_SECONDS,
        account_no=owner_no,
    )
    if recent_activity:
        _reset_profile_miss_count()
        account_no = int(recent_activity.get("account_no") or 0)
        result = str(recent_activity.get("last_check_result") or "")
        _record_action(actions, f"浏览器 Profile 最近仍有回传，等待 READY 状态 (account_no={account_no}, result={result})")
        try:
            if account_no and database.ensure_run_started_at(account_no):
                _record_action(actions, f"已为 recent profile #{account_no} 自愈补写 run_started_at")
        except Exception as exc:
            logging.exception("watchdog 兜底补写 recent run_started_at 失败")
            errors.append(f"补写 recent run_started_at 异常: {exc}")
        return
    pending = database.get_recent_profile_lease(max_age_seconds=PROFILE_PENDING_LEASE_MAX_AGE_SECONDS)
    if pending:
        _reset_profile_miss_count()
        _record_action(actions, "已有浏览器 Profile 正在启动或等待回传")
        try:
            account_no = int(pending.get("account_no") or 0)
            if account_no and database.ensure_run_started_at(account_no):
                _record_action(actions, f"已为 pending profile #{account_no} 自愈补写 run_started_at")
        except Exception as exc:
            logging.exception("watchdog 兜底补写 pending run_started_at 失败")
            errors.append(f"补写 pending run_started_at 异常: {exc}")
        return

    active_lease = database.get_active_profile_lease()
    if active_lease:
        account_no = int(active_lease.get("account_no") or 0)
        profile_dir = str(active_lease.get("profile_dir") or "")
        process_alive = _profile_process_is_running(profile_dir)
        if process_alive is not False:
            _reset_profile_miss_count()
            suffix = "进程存在" if process_alive else "进程状态未知"
            _record_action(
                actions,
                f"Profile 租约仍有效且{suffix}，延后浏览器自愈 (account_no={account_no}, profile_dir={profile_dir})",
            )
            try:
                if account_no and database.ensure_run_started_at(account_no):
                    _record_action(actions, f"已为 leased profile #{account_no} 自愈补写 run_started_at")
            except Exception as exc:
                logging.exception("watchdog 兜底补写 leased run_started_at 失败")
                errors.append(f"补写 leased run_started_at 异常: {exc}")
            return
        if account_no:
            database.clear_profile_lease_by_account_no(account_no)
            _record_action(actions, f"Profile 租约有效但进程不存在，已释放租约 (account_no={account_no})")

    if database.count_ready_profiles() <= 0:
        _record_action(actions, "没有 READY Profile，无法自动拉起浏览器")
        return

    now = time.time()
    if now - _last_profile_autostart_at < PROFILE_AUTOSTART_COOLDOWN_SECONDS:
        left = int(PROFILE_AUTOSTART_COOLDOWN_SECONDS - (now - _last_profile_autostart_at))
        _record_action(actions, f"浏览器自愈冷却中，{left} 秒后可再次尝试")
        return

    miss_count = _increment_profile_miss_count()
    if miss_count < PROFILE_AUTOSTART_MISSES_REQUIRED:
        _record_action(
            actions,
            f"浏览器 Profile 暂无心跳，等待连续确认 ({miss_count}/{PROFILE_AUTOSTART_MISSES_REQUIRED})",
        )
        return

    try:
        from start_monitor_profile import start_monitor_profile_once

        # 自愈重启时优先复用刚才运行的账号，保持账号级计时语义。
        # 没有合适候选时（账号被 risk/失效/lease 占用）自然回退到随机。
        prefer_no: int | None = None
        try:
            recent = database.get_recent_active_profile_for_restart(max_age_seconds=600, account_no=owner_no)
            if recent:
                prefer_no = int(recent.get("account_no") or 0) or None
        except Exception:
            logging.exception("查询最近活跃 Profile 失败，回退随机选号")
        result = start_monitor_profile_once(log=logging.info, prefer_account_no=prefer_no)
        _state["last_profile_autostart_result"] = result
        if result == 0:
            _reset_profile_miss_count()
            _last_profile_autostart_at = now
            _state["last_profile_autostart_at"] = now
            _state["profile_autostart_count"] = int(_state.get("profile_autostart_count") or 0) + 1
            if prefer_no:
                _record_action(
                    actions,
                    f"检测到浏览器 Profile 无心跳，已优先复用最近活跃账号 #{prefer_no}",
                )
                database.add_audit_log(
                    "INFO",
                    f"看门狗检测到浏览器 Profile 无心跳，已优先复用最近活跃账号 #{prefer_no}",
                )
            else:
                _record_action(actions, "检测到浏览器 Profile 无心跳，已自动拉起一个 READY Profile")
                database.add_audit_log("INFO", "看门狗检测到浏览器 Profile 无心跳，已自动拉起一个 READY Profile")
        elif result == 2:
            _record_action(actions, "浏览器自愈未启动：没有 READY Profile")
        elif result == 4:
            _record_action(actions, "浏览器自愈未启动：Profile 已被其他流程租约占用")
        else:
            errors.append(f"浏览器自愈启动失败，返回码: {result}")
    except Exception as exc:
        logging.exception("浏览器 Profile 自愈启动失败")
        errors.append(f"浏览器自愈启动异常: {exc}")


@_serialized_run
def run_once(reason: str = "manual", *, auto_start_profile: bool = True) -> dict:
    actions: list[str] = []
    errors: list[str] = []
    started = time.time()
    mode = _watchdog_mode()

    if _disabled():
        _state.update({
            "mode": "disabled",
            "enabled": False,
            "background_running": False,
            "cleanup_enabled": False,
            "profile_autostart_enabled": False,
            "zombie_cleanup_enabled": False,
            "last_run_at": started,
            "last_reason": reason,
            "last_ok": True,
            "last_actions": ["看门狗已被环境变量关闭"],
            "last_errors": [],
            "run_count": int(_state.get("run_count") or 0) + 1,
        })
        return get_watchdog_status()

    try:
        if mode == "minimal":
            _state.update({
                "mode": "minimal",
                "enabled": True,
                "background_running": False,
                "cleanup_enabled": False,
                "profile_autostart_enabled": False,
                "zombie_cleanup_enabled": False,
                "started_at": _state.get("started_at") or started,
                "last_run_at": started,
                "last_reason": reason,
                "last_ok": True,
                "last_actions": ["看门狗处于最小状态模式，仅提供状态，不执行自恢复"],
                "last_errors": [],
                "run_count": int(_state.get("run_count") or 0) + 1,
            })
            return get_watchdog_status()

        _run_low_risk_cleanup(actions, errors)

        if mode == "full":
            if database.normalize_settings():
                _record_action(actions, "已修正轮询配置")

            repaired = database.repair_cookie_pool()
            if repaired:
                _record_action(actions, f"已修复账号池记录 {repaired} 处")

            imported = database.import_profile_accounts_from_disk()
            if imported:
                _record_action(actions, f"已自动登记磁盘 Profile {imported} 个")

            released = database.release_expired_runtime_leases()
            if released:
                _record_action(actions, f"已释放到期运行租约 {released} 个")

        if _zombie_cleanup_enabled(mode):
            _terminate_zombie_browsers(actions, errors)
        elif mode == "safe":
            _record_action(actions, "安全模式默认不关闭僵尸浏览器进程")

        _check_browser_extension(actions, errors)
        if mode == "full":
            _check_release_acl(actions)
        if auto_start_profile and _profile_autostart_enabled(mode):
            _auto_start_profile_if_needed(actions, errors, reason)
    except Exception as exc:
        logging.exception("项目看门狗执行失败")
        errors.append(str(exc))

    if not actions:
        actions.append("运行状态正常，未发现需要修复的问题")

    _state.update({
        "mode": mode,
        "enabled": True,
        "background_running": bool(_task and not _task.done()),
        "cleanup_enabled": _cleanup_enabled(mode),
        "profile_autostart_enabled": _profile_autostart_enabled(mode),
        "zombie_cleanup_enabled": _zombie_cleanup_enabled(mode),
        "started_at": _state.get("started_at") or started,
        "last_run_at": started,
        "last_reason": reason,
        "last_ok": not errors,
        "last_actions": actions[-20:],
        "last_errors": errors[-20:],
        "run_count": int(_state.get("run_count") or 0) + 1,
    })
    if errors:
        _write_watchdog_audit("WARNING", "看门狗发现异常: " + "；".join(errors[:3]))
    elif reason in {"startup", "manual"}:
        _write_watchdog_audit("INFO", "看门狗巡检完成: " + "；".join(actions[:3]))
    return get_watchdog_status()


def _resolve_watchdog_interval(interval_seconds: int | None) -> int:
    """解析巡检间隔。环境变量解析失败时回退默认值，避免 watchdog 协程崩溃。"""
    raw = interval_seconds if interval_seconds is not None else os.environ.get("HUNTER_WATCHDOG_INTERVAL", "")
    try:
        value = int(str(raw).strip()) if str(raw).strip() else DEFAULT_INTERVAL_SECONDS
    except (ValueError, TypeError):
        value = DEFAULT_INTERVAL_SECONDS
    return max(15, value)


async def watchdog_loop(interval_seconds: int | None = None):
    interval = _resolve_watchdog_interval(interval_seconds)
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(run_once, "interval")
        except Exception:
            logging.exception("看门狗 interval 巡检异常，已记录但继续运行")


def start_background_watchdog() -> bool:
    global _task
    mode = _watchdog_mode()
    if _disabled():
        _state["mode"] = "disabled"
        _state["enabled"] = False
        _state["background_running"] = False
        _state["cleanup_enabled"] = False
        _state["profile_autostart_enabled"] = False
        _state["zombie_cleanup_enabled"] = False
        return False
    if mode == "minimal":
        _state["mode"] = "minimal"
        _state["enabled"] = True
        _state["background_running"] = False
        _state["cleanup_enabled"] = False
        _state["profile_autostart_enabled"] = False
        _state["zombie_cleanup_enabled"] = False
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    if _task and not _task.done():
        _state["background_running"] = True
        return True
    _state["started_at"] = time.time()
    _task = loop.create_task(watchdog_loop())
    _state.update({
        "mode": mode,
        "enabled": True,
        "background_running": True,
        "cleanup_enabled": _cleanup_enabled(mode),
        "profile_autostart_enabled": _profile_autostart_enabled(mode),
        "zombie_cleanup_enabled": _zombie_cleanup_enabled(mode),
    })
    return True


def stop_background_watchdog() -> bool:
    global _task
    stopped = False
    if _task and not _task.done():
        _task.cancel()
        stopped = True
    _task = None
    _state["mode"] = "disabled" if _disabled() else _watchdog_mode()
    _state["enabled"] = False
    _state["background_running"] = False
    _state["cleanup_enabled"] = False
    _state["profile_autostart_enabled"] = False
    _state["zombie_cleanup_enabled"] = False
    _state["last_reason"] = "safe_exit"
    _state["last_actions"] = ["安全退出已停止看门狗"]
    _state["last_errors"] = []
    return stopped


def get_watchdog_status() -> dict:
    disabled = _disabled()
    mode = "disabled" if disabled else _watchdog_mode()
    status = dict(_state)
    background_running = bool(_task and not _task.done())
    stopped_for_exit = status.get("last_reason") == "safe_exit" and not background_running
    status["mode"] = mode
    status["enabled"] = not disabled and not stopped_for_exit
    status["background_running"] = background_running
    status["cleanup_enabled"] = _cleanup_enabled(mode) and not stopped_for_exit
    status["profile_autostart_enabled"] = _profile_autostart_enabled(mode) and not stopped_for_exit
    status["zombie_cleanup_enabled"] = _zombie_cleanup_enabled(mode) and not stopped_for_exit
    return status
