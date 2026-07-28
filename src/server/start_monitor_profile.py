from __future__ import annotations

import sys
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SERVER_DIR.parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import database  # type: ignore
import profile_launcher  # type: ignore
from runtime_paths import app_root  # type: ignore


if getattr(sys, "frozen", False):
    PROJECT_ROOT = app_root()


def choose_start_url() -> str:
    """有规则时取第一条规则生成启动页。

    直接打开搜索页可以让浏览器脚本马上进入监控流程；首个页面生命周期结束后，
    脚本会继续走正常的规则轮询。
    """
    try:
        from urllib.parse import quote
        rules = database.get_all_rules()
        for rule in rules:
            keyword = str(rule.get("keyword") or "").strip()
            if keyword:
                return "https://www.goofish.com/search?q=" + quote(keyword)
    except Exception:
        pass
    return "https://www.goofish.com/"


def start_monitor_profile_once(log=print, prefer_account_no: int | None = None) -> int:
    try:
        database.recover_expired_cookies(database.now_beijing_str())
        profile = None
        reused_preferred = False
        # watchdog 自愈重启时会传 prefer_account_no（刚才运行的账号），
        # 优先复用以保证用户设置的运行时长不被随机重选打断。
        # 命中条件：账号仍是 READY、status=正常、lease 不在有效期内（防并发）。
        if prefer_account_no:
            try:
                candidate = database.get_profile_account_by_no(int(prefer_account_no))
            except Exception:
                candidate = None
            if (
                candidate
                and str(candidate.get("status") or "") == "正常"
                and str(candidate.get("last_check_result") or "").startswith("READY|")
                and (candidate.get("profile_dir") or "").strip()
            ):
                lease_until = candidate.get("lease_until")
                if not lease_until:
                    profile = candidate
                    reused_preferred = True
                    log(f"[Profile] prefer recently-active account_no={prefer_account_no}")
        if profile is None:
            profile = database.get_next_normal_profile()
        if not profile:
            log("[ERROR] No READY Profile account is available.")
            log("Run Account-Setup.bat, create a Profile account, log in to goofish, and wait until the account list shows READY.")
            log("The monitor starter will not open a normal goofish window, because that would reuse old Tampermonkey/browser state.")
            return 2

        profile_id = int(profile.get("account_no") or profile["id"])
        profile_db_id = int(profile["id"])
        profile_dir = str(profile.get("profile_dir") or "").strip()
        # 记录启动选号结果，便于核对轮换顺序与账号计时。
        # 用户对账号 N 设了 60 秒，如果启动时选了别的账号，前端 ensureAccountRuntime
        # 永远查不到账号 N，到点不切。这里把选号结果落盘便于复现时直接比对。
        log(
            f"[Profile] selected account_no={profile_id} profile_dir={profile_dir} "
            f"last_check_result={profile.get('last_check_result')!r} "
            f"run_duration_seconds={profile.get('run_duration_seconds')} "
            f"run_started_at={profile.get('run_started_at')!r}"
        )
        if not profile_dir:
            log("[ERROR] Selected account has no profile_dir. Reconfigure it in Account-Setup.bat.")
            return 3

        if not database.lease_profile_account(profile_id):
            log(f"[ERROR] Profile account #{profile_id} was just leased by another starter. Please retry.")
            return 4

        launch_url = profile_launcher.append_profile_id(choose_start_url(), profile_id)
        previous_owner = database.get_runtime_profile_owner()
        database.set_runtime_profile_owner(profile_id, profile_dir, "launch_pending")
        log(f"[Profile] Starting account #{profile_id}: {profile_dir}")
        log(f"[Profile] URL: {launch_url}")
        try:
            profile_launcher.launch_profile(profile_dir, launch_url)
        except Exception:
            database.clear_profile_lease_by_account_no(profile_id)
            if previous_owner:
                database.set_runtime_profile_owner(
                    int(previous_owner.get("account_no") or 0),
                    str(previous_owner.get("profile_dir") or ""),
                    str(previous_owner.get("reason") or "restored_after_launch_failure"),
                )
            else:
                database.clear_runtime_profile_owner(expected_account_no=profile_id)
            raise
        reset_runtime = not reused_preferred
        database.update_cookie_used_time(profile_db_id, reset_runtime=reset_runtime)
        if not reset_runtime:
            database.ensure_run_started_at(profile_id)
        log("[Profile] Monitor browser instance started. If no script status is shown, check browser_extension loading.")
        return 0
    except Exception as exc:
        log(f"[ERROR] Failed to start Profile monitor browser: {exc}")
        return 1


def main() -> int:
    return start_monitor_profile_once()


if __name__ == "__main__":
    raise SystemExit(main())
