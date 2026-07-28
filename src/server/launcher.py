from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import runtime_logging
import runtime_auth


def _admin_url() -> str:
    port = int(os.environ.get("HUNTER_PORT", "8000"))
    return f"http://127.0.0.1:{port}/"


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _backend_ready(url: str) -> bool:
    try:
        request = urllib.request.Request(
            f"{url.rstrip('/')}/api/system_status",
            headers={"Authorization": f"Bearer {runtime_auth.master_token()}"},
        )
        with urllib.request.urlopen(request, timeout=0.8) as resp:
            if int(resp.status) != 200:
                return False
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw else {}
            return isinstance(data, dict) and (
                "crawler_online" in data or "cookie_pool" in data or "enabled" in data
            )
    except Exception:
        return False


def _start_monitor_profile_on_backend(url: str) -> None:
    endpoint = f"{url.rstrip('/')}/api/monitor/start_profile"
    token = runtime_auth.master_token()
    payload = json.dumps({"auth_token": token}).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=3) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw) if raw else {}
        status = data.get("status")
        if status == "success":
            logging.info("monitor profile started by existing backend")
            print("Monitor Profile started by the running backend.")
        elif status == "already_running":
            logging.info("monitor profile already running")
            print("Monitor Profile is already running.")
        elif status == "no_profile":
            logging.info("existing backend has no launchable profile")
            print("Backend is running, but no launchable Profile account was found.")
        else:
            logging.warning("backend monitor starter returned unexpected response: %s", data)
            print(f"[WARN] Backend monitor starter returned: {data}")
    except Exception as exc:
        logging.warning("could not ask running backend to start monitor profile: %s", exc)
        print(f"[WARN] Could not ask the running backend to start a monitor Profile: {exc}")


def _open_admin_when_ready(url: str) -> None:
    def worker() -> None:
        for _ in range(80):
            if _backend_ready(url):
                webbrowser.open(url)
                return
            time.sleep(0.5)
        webbrowser.open(url)

    threading.Thread(target=worker, name="open-admin-browser", daemon=True).start()


def _pause_on_direct_error() -> None:
    if sys.stdin and sys.stdin.isatty():
        try:
            input("Press Enter to exit...")
        except EOFError:
            pass


def _print_desktop_banner(url: str) -> None:
    print("==========================================")
    print(" Xianyu Hunter Pro")
    print("==========================================")
    print(f"Admin Center : {url}")
    print("Data Dir     : .\\data")
    print("Startup      : backend + admin console + one READY monitor profile")
    print("Account setup: run Account-Setup.bat or XianyuHunterPro.exe account-setup")
    print()
    print("Keep this window open while using the product.")
    print()


def _run_backend() -> int:
    from run_server import main as run_backend

    try:
        code = int(run_backend())
        logging.info("backend returned code=%s", code)
        return code
    except KeyboardInterrupt:
        logging.info("backend interrupted by keyboard")
        return 0
    except BaseException as exc:
        logging.exception("Backend exited unexpectedly")
        print(f"[ERROR] Backend exited unexpectedly: {exc}")
        return 1


def _run_backend_with_restart() -> int:
    if os.environ.get("HUNTER_BACKEND_RESTART", "1").strip().lower() in {"0", "false", "no", "off"}:
        runtime_logging.prepare_backend_log_env(0)
        return _run_backend()
    try:
        max_restarts = max(1, int(os.environ.get("HUNTER_BACKEND_RESTART_MAX", "5") or "5"))
    except ValueError:
        max_restarts = 5
    restart_count = 0
    port = int(os.environ.get("HUNTER_PORT", "8000"))
    while True:
        run_id, log_file = runtime_logging.prepare_backend_log_env(restart_count)
        logging.info("starting backend run_id=%s restart_count=%s log_file=%s", run_id, restart_count, log_file)
        code = _run_backend()
        runtime_logging.configure_launcher_logging()
        if code == 0:
            logging.info("backend stopped normally run_id=%s", run_id)
            return 0
        restart_count += 1
        if restart_count > max_restarts:
            logging.error("Backend crashed %s times. Stop automatic restart.", restart_count)
            print(f"[ERROR] Backend crashed {restart_count} times. Stop automatic restart.")
            return code
        logging.warning("Backend crashed with code %s. Restarting in 5 seconds (%s/%s).", code, restart_count, max_restarts)
        print(f"[WARN] Backend crashed with code {code}. Restarting in 5 seconds ({restart_count}/{max_restarts})...")
        for _ in range(5):
            time.sleep(1)
        for _ in range(15):
            if not _port_open(port):
                break
            time.sleep(1)


def _has_ready_profile() -> bool:
    try:
        import database

        database.init_db()
        ready = bool(database.has_ready_profile())
        logging.info("ready profile check result=%s", ready)
        return ready
    except Exception as exc:
        logging.warning("could not inspect account database: %s", exc)
        print(f"[WARN] Could not inspect account database: {exc}")
        return False


def _run_account_setup() -> int:
    from account_setup import main as run_account_setup

    run_account_setup()
    return 0


def _run_desktop_start() -> int:
    url = _admin_url()
    port = int(os.environ.get("HUNTER_PORT", "8000"))
    logging.info("desktop start requested url=%s port=%s", url, port)

    if _backend_ready(url):
        logging.info("backend already running; opening admin center")
        print("Backend is already running. Opening admin center and checking monitor Profile...")
        _start_monitor_profile_on_backend(url)
        webbrowser.open(url)
        return 0

    if not _has_ready_profile():
        logging.info("no READY profile; launching account setup")
        print("==========================================")
        print(" Xianyu Hunter Pro - Account Setup Required")
        print("==========================================")
        print("No READY Profile account was found.")
        print("Opening the account setup center only.")
        print("After an account shows READY, close this window and double-click XianyuHunterPro.exe again.")
        print()
        return _run_account_setup()

    _print_desktop_banner(url)

    if _port_open(port):
        logging.error("port %s is already in use by a non-ready backend", port)
        print(f"[ERROR] Port {port} is already in use, but it does not look like Xianyu Hunter Pro.")
        print("Close the process using that port, or set HUNTER_PORT to another port before starting.")
        _pause_on_direct_error()
        return 1

    _open_admin_when_ready(url)
    return _run_backend_with_restart()


def main() -> int:
    runtime_logging.configure_launcher_logging()
    parser = argparse.ArgumentParser(description="Xianyu Hunter Pro unified executable")
    parser.add_argument(
        "mode",
        nargs="?",
        default="start",
        choices=("start", "backend", "account-setup", "setup", "monitor"),
        help="Runtime mode. Default: start",
    )
    args = parser.parse_args()
    logging.info("launcher mode=%s argv=%s", args.mode, sys.argv)

    if args.mode == "start":
        return _run_desktop_start()
    if args.mode == "backend":
        return _run_backend_with_restart()
    if args.mode in {"account-setup", "setup"}:
        return _run_account_setup()
    if args.mode == "monitor":
        from start_monitor_profile import main as run_monitor

        return int(run_monitor())
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
