from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

try:
    import psutil
except Exception:  # pragma: no cover - 运行环境可能没有 psutil
    psutil = None

import launch_intents
from runtime_paths import app_root, browser_extension_dir, profiles_dir


PROJECT_ROOT = app_root()
BROWSER_EXTENSION_DIR = browser_extension_dir()
PROFILES_DIR = profiles_dir()
_psutil_missing_warned = False
PROFILE_DISK_CACHE_SIZE = int(os.environ.get("HUNTER_PROFILE_DISK_CACHE_SIZE", str(50 * 1024 * 1024)))
PROFILE_MEDIA_CACHE_SIZE = int(os.environ.get("HUNTER_PROFILE_MEDIA_CACHE_SIZE", str(10 * 1024 * 1024)))
CACHE_ROOT = Path(
    os.environ.get(
        "HUNTER_BROWSER_CACHE_DIR",
        str(Path(tempfile.gettempdir()) / "XianyuHunterPro" / "browser-cache"),
    )
).expanduser()
PROFILE_CACHE_DIR_NAMES = {
    "Cache",
    "Code Cache",
    "GPUCache",
    "GrShaderCache",
    "ShaderCache",
    "DawnCache",
    "BrowserMetrics",
    "Crashpad",
    "component_crx_cache",
    "extensions_crx_cache",
    "GraphiteDawnCache",
    "optimization_guide_prediction_model_downloads",
}
PROFILE_CACHE_RELATIVE_PATHS = {
    Path("Default") / "Cache",
    Path("Default") / "Code Cache",
    Path("Default") / "GPUCache",
    Path("Default") / "DawnCache",
    Path("Default") / "BrowserMetrics",
    Path("Default") / "optimization_guide_prediction_model_downloads",
}
PROFILE_CACHE_PATH_PARTS = {
    ("Default", "Service Worker", "CacheStorage"),
    ("Default", "Service Worker", "ScriptCache"),
}
# 命令行启动时塞本地占位页，真正的 URL 交给浏览器扩展通过
# GET /api/launch_intent?launch_id=... 拉取再 chrome.tabs.update 设置，
# 这样可以彻底绕开 Chromium 的 session restore 双标签复现路径。


def _warn_psutil_missing() -> None:
    global _psutil_missing_warned
    if _psutil_missing_warned:
        return
    _psutil_missing_warned = True
    logging.error("psutil is not installed; browser Profile process detection and cleanup are disabled.")


def _launch_placeholder_url(launch_id: str) -> str:
    port = int(os.environ.get("HUNTER_PORT", "8000"))
    clean_id = (launch_id or "").strip()
    return f"http://127.0.0.1:{port}/launch/{clean_id}"


def _safe_profile_name(profile_dir: str) -> str:
    clean = (profile_dir or "").strip()
    return clean.replace("/", "_").replace("\\", "_").strip()


def _is_managed_profile(profile_dir: str) -> bool:
    clean = (profile_dir or "").strip()
    return bool(clean and not clean.lower().startswith("profile:"))


def _profile_cache_dir(profile_dir: str) -> Path | None:
    if not _is_managed_profile(profile_dir):
        return None
    safe_name = _safe_profile_name(profile_dir)
    if not safe_name:
        return None
    return CACHE_ROOT / safe_name


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return int(path.stat().st_size)
        except OSError:
            return 0
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += int(item.stat().st_size)
        except OSError:
            continue
    return total


def _safe_remove_path(path: Path, allowed_roots: list[Path]) -> tuple[bool, int, str]:
    try:
        target = path.resolve()
        roots = [root.resolve() for root in allowed_roots]
    except Exception as exc:
        return False, 0, f"resolve_failed:{exc}"
    if not any(target == root or root in target.parents for root in roots):
        return False, 0, f"unsafe_path:{target}"
    size = _dir_size(target)
    try:
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
        return True, size, ""
    except FileNotFoundError:
        return True, 0, ""
    except Exception as exc:
        return False, size, str(exc)


def append_profile_id(url: str, profile_id: int) -> str:
    """在保留原有查询参数的同时追加 hunter_profile_id。"""
    if not url:
        url = "https://www.goofish.com/"
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["hunter_profile_id"] = str(profile_id)
    return urlunsplit((parts.scheme or "https", parts.netloc or "www.goofish.com", parts.path or "/", urlencode(query), parts.fragment))


def _candidate_browsers() -> list[Path]:
    names = ["msedge", "chrome", "brave", "chromium", "opera"]
    found: list[Path] = []
    for name in names:
        exe = shutil.which(name)
        if exe:
            found.append(Path(exe))

    envs = [os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")]
    rels = [
        r"Microsoft\Edge\Application\msedge.exe",
        r"Google\Chrome\Application\chrome.exe",
        r"BraveSoftware\Brave-Browser\Application\brave.exe",
        r"Chromium\Application\chrome.exe",
        r"Opera\launcher.exe",
    ]
    for base in envs:
        if not base:
            continue
        for rel in rels:
            p = Path(base) / rel
            if p.exists():
                found.append(p)

    unique = []
    seen = set()
    for p in found:
        key = str(p).lower()
        if key not in seen and p.exists():
            unique.append(p)
            seen.add(key)
    return unique


def find_chromium_browser() -> Path:
    browsers = _candidate_browsers()
    if not browsers:
        raise RuntimeError("未找到 Chrome/Edge/Brave/Chromium。Profile 自动配置需要 Chromium 系浏览器。")
    return browsers[0]


def resolve_profile_args(profile_dir: str) -> list[str]:
    clean = (profile_dir or "").strip()
    if not clean:
        raise ValueError("profile_dir 不能为空")

    if clean.lower().startswith("profile:"):
        name = clean.split(":", 1)[1].strip()
        if not name:
            raise ValueError("profile: 后面必须填写浏览器 Profile 名称")
        return [f"--profile-directory={name}"]

    safe_name = _safe_profile_name(clean)
    if not safe_name:
        raise ValueError("profile_dir 无效")
    profile_path = PROFILES_DIR / safe_name
    profile_path.mkdir(parents=True, exist_ok=True)
    return [f"--user-data-dir={profile_path}"]


def _normalize_path_for_compare(value: str) -> str:
    """统一规范化路径文本，便于在子进程 cmdline 中精确匹配。

    Windows 下浏览器进程的 --user-data-dir 可能是大小写、正斜杠/反斜杠混合，
    直接字符串相等会漏匹配。这里走 normcase + normpath 双规范化。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return os.path.normcase(os.path.normpath(text))
    except Exception:
        return text.lower()


def _profile_cmdline_matches(cmdline: list[str], profile_dir: str) -> bool:
    clean = (profile_dir or "").strip()
    if not clean:
        return False
    if clean.lower().startswith("profile:"):
        # profile:Name 走系统浏览器命名 Profile，无独立 user-data-dir 路径。
        name_part = clean.split(":", 1)[1].strip() if ":" in clean else ""
        if not name_part:
            return False
        target_arg = f"--profile-directory={name_part}".lower()
        for arg in cmdline:
            if str(arg or "").strip().lower() == target_arg:
                return True
        return False

    safe_name = _safe_profile_name(clean)
    if not safe_name:
        return False
    profile_path = (PROFILES_DIR / safe_name).resolve()
    target_norm = _normalize_path_for_compare(str(profile_path))
    if not target_norm:
        return False
    for arg in cmdline:
        text = str(arg or "")
        if not text:
            continue
        if "--user-data-dir" not in text.lower():
            continue
        # 兼容 "--user-data-dir=PATH" 和 "--user-data-dir PATH" 两种风格
        if "=" in text:
            value_part = text.split("=", 1)[1]
        else:
            value_part = text
        if _normalize_path_for_compare(value_part) == target_norm:
            return True
    return False


def terminate_profile_processes(profile_dir: str, exclude_pid: int | None = None, timeout_seconds: float = 8.0) -> list[int]:
    """关闭同一个 Profile 对应的残留浏览器进程。"""
    if psutil is None:
        _warn_psutil_missing()
        return []

    matched_root_pids: list[int] = []
    victims: dict[int, object] = {}
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = int(proc.info.get("pid") or proc.pid or 0)
            if exclude_pid and pid == int(exclude_pid):
                continue
            name = str(proc.info.get("name") or "").lower()
            if not any(token in name for token in ("chrome", "msedge", "brave", "chromium", "opera")):
                continue
            cmdline = proc.info.get("cmdline") or []
            if not _profile_cmdline_matches([str(arg) for arg in cmdline], profile_dir):
                continue
            matched_root_pids.append(pid)
            victims[pid] = proc
            for child in proc.children(recursive=True):
                try:
                    victims[int(child.pid)] = child
                except Exception:
                    continue
        except Exception:
            continue

    if not victims:
        return []

    victim_list = list(victims.values())
    for proc in victim_list:
        try:
            proc.terminate()
        except Exception:
            logging.debug(
                "terminate profile process failed pid=%s profile_dir=%s",
                getattr(proc, "pid", ""),
                profile_dir,
                exc_info=True,
            )
    _, alive = psutil.wait_procs(victim_list, timeout=timeout_seconds)
    for proc in alive:
        try:
            proc.kill()
        except Exception:
            logging.debug(
                "kill profile process failed pid=%s profile_dir=%s",
                getattr(proc, "pid", ""),
                profile_dir,
                exc_info=True,
            )
    if alive:
        try:
            psutil.wait_procs(alive, timeout=1.0)
        except Exception:
            logging.debug("wait killed profile processes failed profile_dir=%s", profile_dir, exc_info=True)
    return matched_root_pids


def list_running_profile_dirs() -> list[dict]:
    """枚举当前运行中的 Chromium 系浏览器进程，提取它们绑定的 user-data-dir。

    返回结构：[{"pid": int, "profile_dir": str, "name": str, "launch_id": str}, ...]
    profile_dir 是相对 PROFILES_DIR 的目录名（如 acc_001）；
    无法解析时返回空字符串，watchdog 不应当 kill 这种进程。
    """
    if psutil is None:
        _warn_psutil_missing()
        return []

    try:
        root = PROFILES_DIR.resolve()
    except Exception:
        root = PROFILES_DIR
    root_norm = _normalize_path_for_compare(str(root))
    results: list[dict] = []

    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = str(proc.info.get("name") or "").lower()
            if not any(token in name for token in ("chrome", "msedge", "brave", "chromium", "opera")):
                continue
            cmdline = proc.info.get("cmdline") or []
            user_data_value = ""
            launch_id = ""
            for raw in cmdline:
                text = str(raw or "")
                lower = text.lower()
                launch_match = re.search(r"https?://(?:127\.0\.0\.1|localhost):\d+/launch/([a-zA-Z0-9_-]+)", text, re.I)
                if launch_match:
                    launch_id = launch_match.group(1)
                if "--user-data-dir" not in lower:
                    continue
                if "=" in text:
                    user_data_value = text.split("=", 1)[1]
                else:
                    user_data_value = text
                break
            if not user_data_value:
                continue
            user_norm = _normalize_path_for_compare(user_data_value)
            # 只关心项目托管的 profiles/ 目录下的进程，绝不动用户其他 Chrome。
            if not user_norm or not user_norm.startswith(root_norm):
                continue
            try:
                rel = Path(user_data_value).resolve().relative_to(root)
                profile_dir_name = rel.parts[0] if rel.parts else ""
            except Exception:
                profile_dir_name = ""
            if not profile_dir_name:
                continue
            # 归档目录不是当前活跃 Profile，不在 watchdog 兜底范围
            if profile_dir_name.startswith("_"):
                continue
            results.append({
                "pid": int(proc.info.get("pid") or 0),
                "profile_dir": profile_dir_name,
                "name": name,
                "launch_id": launch_id,
            })
        except Exception:
            continue
    return results


def _resolve_user_data_dir(profile_dir: str) -> Path | None:
    """根据 profile_dir 还原磁盘上的 user-data-dir 路径；profile:Name 形式不归我们管。"""
    clean = (profile_dir or "").strip()
    if not clean or clean.lower().startswith("profile:"):
        return None
    safe_name = _safe_profile_name(clean)
    if not safe_name:
        return None
    return PROFILES_DIR / safe_name


def _scrub_session_state(profile_dir: str) -> None:
    """删掉 Chromium session restore 用到的会话快照文件。

    Chromium 在退出时如果 profile.exit_type != "Normal"，下一次启动会按
    Sessions/Current Tabs 重建标签页；命令行同时传了一个 URL 时，最终结果
    是新窗口里既出现命令行 URL 又出现上次的 Tab，表现就是"双标签"。
    我们在每次拉起前把这些快照清掉，等同于"干净启动"。
    """
    user_data_dir = _resolve_user_data_dir(profile_dir)
    if user_data_dir is None or not user_data_dir.exists():
        return
    default_dir = user_data_dir / "Default"
    targets: list[Path] = [
        default_dir / "Sessions",
        default_dir / "Current Tabs",
        default_dir / "Last Tabs",
        default_dir / "Current Session",
        default_dir / "Last Session",
    ]
    for target in targets:
        try:
            if not target.exists():
                continue
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            else:
                target.unlink()
        except Exception:
            logging.debug("scrub session state skipped: %s", target, exc_info=True)


def _patch_preferences(profile_dir: str) -> None:
    """把 Preferences 改成"开新标签页 + 干净退出"，从 JSON 层面阻止 session restore。

    - session.restore_on_startup = 5（NewTabPage）
    - session.startup_urls = []
    - profile.exit_type = "Normal"
    - profile.exited_cleanly = True
    Preferences 缺失或无法解析时静默跳过；不破坏用户已有偏好。
    """
    user_data_dir = _resolve_user_data_dir(profile_dir)
    if user_data_dir is None:
        return
    pref_path = user_data_dir / "Default" / "Preferences"
    if not pref_path.exists():
        return
    try:
        data = json.loads(pref_path.read_text(encoding="utf-8"))
    except Exception:
        logging.debug("preferences load failed: %s", pref_path, exc_info=True)
        return
    if not isinstance(data, dict):
        return
    session = data.setdefault("session", {})
    if isinstance(session, dict):
        session["restore_on_startup"] = 5
        session["startup_urls"] = []
    profile = data.setdefault("profile", {})
    if isinstance(profile, dict):
        profile["exit_type"] = "Normal"
        profile["exited_cleanly"] = True
    try:
        tmp_path = pref_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp_path), str(pref_path))
    except Exception:
        logging.debug("preferences write failed: %s", pref_path, exc_info=True)


def profile_process_is_running(profile_dir: str) -> bool:
    clean = (profile_dir or "").strip()
    if not clean:
        return False
    return any(str(entry.get("profile_dir") or "").strip() == clean for entry in list_running_profile_dirs())


def _profile_cache_args(profile_dir: str) -> list[str]:
    cache_dir = _profile_cache_dir(profile_dir)
    if cache_dir is None:
        return []
    cache_dir.mkdir(parents=True, exist_ok=True)
    return [
        f"--disk-cache-dir={cache_dir}",
        f"--disk-cache-size={max(0, PROFILE_DISK_CACHE_SIZE)}",
        f"--media-cache-size={max(0, PROFILE_MEDIA_CACHE_SIZE)}",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-features=OptimizationHints,MediaRouter,Translate,CalculateNativeWinOcclusion",
    ]


def compact_profile_cache(profile_dir: str, *, include_external: bool = True, deep_scan: bool = True) -> dict:
    clean = (profile_dir or "").strip()
    result = {
        "profile_dir": clean,
        "running": False,
        "deleted_paths": [],
        "failed_paths": [],
        "freed_bytes": 0,
        "skipped": "",
    }
    if not _is_managed_profile(clean):
        result["skipped"] = "not_managed_profile"
        return result
    if profile_process_is_running(clean):
        result["running"] = True
        result["skipped"] = "profile_running"
        return result

    user_data_dir = _resolve_user_data_dir(clean)
    allowed_roots: list[Path] = []
    if user_data_dir is not None:
        allowed_roots.append(user_data_dir)
    cache_dir = _profile_cache_dir(clean)
    if include_external and cache_dir is not None:
        allowed_roots.append(CACHE_ROOT)
    if not allowed_roots:
        result["skipped"] = "no_profile_path"
        return result

    candidates: list[Path] = []
    if user_data_dir is not None and user_data_dir.exists():
        for rel in PROFILE_CACHE_RELATIVE_PATHS:
            candidates.append(user_data_dir / rel)
        if deep_scan:
            for item in user_data_dir.rglob("*"):
                try:
                    if not item.exists():
                        continue
                    if item.name in PROFILE_CACHE_DIR_NAMES:
                        candidates.append(item)
                        continue
                    parts = item.relative_to(user_data_dir).parts
                    if parts in PROFILE_CACHE_PATH_PARTS:
                        candidates.append(item)
                except Exception:
                    continue
    if include_external and cache_dir is not None:
        candidates.append(cache_dir)

    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate).lower()
        if key in seen or not candidate.exists():
            continue
        seen.add(key)
        ok, freed, err = _safe_remove_path(candidate, allowed_roots)
        result["freed_bytes"] += int(freed)
        display_path = str(candidate)
        try:
            if user_data_dir is not None and candidate.resolve().is_relative_to(user_data_dir.resolve()):
                display_path = str(candidate.resolve().relative_to(user_data_dir.resolve()))
        except Exception:
            pass
        if ok:
            result["deleted_paths"].append(display_path)
        else:
            result["failed_paths"].append({"path": display_path, "error": err})

    return result


def compact_all_profile_caches(*, include_external: bool = True) -> dict:
    profile_dirs: set[str] = set()
    if PROFILES_DIR.exists():
        for item in PROFILES_DIR.iterdir():
            if item.is_dir() and not item.name.startswith("_"):
                profile_dirs.add(item.name)
    if include_external and CACHE_ROOT.exists():
        for item in CACHE_ROOT.iterdir():
            if item.is_dir():
                profile_dirs.add(item.name)

    profiles = []
    total = 0
    for profile_dir in sorted(profile_dirs):
        info = compact_profile_cache(profile_dir, include_external=include_external)
        total += int(info.get("freed_bytes") or 0)
        profiles.append(info)
    return {"profiles": profiles, "freed_bytes": total}


def launch_profile(profile_dir: str, url: str, *, use_extension_handoff: bool = True) -> subprocess.Popen:
    """拉起一个 Profile。

    流程：
      1) 终止同 profile_dir 残留进程
      2) 清掉 session restore 快照 + 修正 Preferences 退出标志（双标签 bug 根因 1）
      3) 命令行 URL 选择：
         - use_extension_handoff=True（默认，监控流程）→ 命令行只走 about:blank，
           真实 URL 通过 launch_intents 寄存，由扩展端 GET /api/launch_intent 拉取
           后用 chrome.tabs.update 跳转。彻底规避命令行 URL + session 复合恢复
           造成的双标签问题。
         - use_extension_handoff=False（账号登录配置等跨进程场景）→ 命令行直接传
           真实 URL；这些场景由用户人工操作，session 快照已被 _scrub_session_state
           清掉，不会再出现双标签。
    """
    started = time.monotonic()
    browser = find_chromium_browser()
    stage_started = time.monotonic()
    terminated = terminate_profile_processes(profile_dir)
    logging.info(
        "Profile launch stage terminate complete profile_dir=%s terminated=%s elapsed_ms=%d",
        profile_dir,
        len(terminated),
        int((time.monotonic() - stage_started) * 1000),
    )
    try:
        stage_started = time.monotonic()
        compact_info = compact_profile_cache(profile_dir, include_external=True, deep_scan=False)
        freed = int(compact_info.get("freed_bytes") or 0)
        if freed > 0:
            logging.info("Profile cache compact before launch profile_dir=%s freed_bytes=%s", profile_dir, freed)
        logging.info(
            "Profile launch stage compact complete profile_dir=%s skipped=%s failed=%s elapsed_ms=%d",
            profile_dir,
            compact_info.get("skipped") or "",
            len(compact_info.get("failed_paths") or []),
            int((time.monotonic() - stage_started) * 1000),
        )
    except Exception:
        logging.debug("Profile cache compact before launch skipped: %s", profile_dir, exc_info=True)

    real_url = url or "https://www.goofish.com/"
    stage_started = time.monotonic()
    _scrub_session_state(profile_dir)
    _patch_preferences(profile_dir)
    logging.info(
        "Profile launch stage session patch complete profile_dir=%s elapsed_ms=%d",
        profile_dir,
        int((time.monotonic() - stage_started) * 1000),
    )

    intent_registered = False
    if use_extension_handoff:
        profile_id = None
        try:
            for key, value in parse_qsl(urlsplit(real_url).query, keep_blank_values=True):
                if key == "hunter_profile_id" and str(value).strip():
                    profile_id = int(value)
                    break
        except (TypeError, ValueError):
            profile_id = None
        launch_id = launch_intents.register(profile_dir, real_url, profile_id)
        intent_registered = True
    else:
        launch_id = ""

    args = [
        str(browser),
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-session-crashed-bubble",
        "--restore-last-session=false",
        "--disable-extensions-except=" + str(BROWSER_EXTENSION_DIR),
        "--new-window",
    ]
    args.extend(resolve_profile_args(profile_dir))
    args.extend(_profile_cache_args(profile_dir))
    if BROWSER_EXTENSION_DIR.exists():
        args.append(f"--load-extension={BROWSER_EXTENSION_DIR}")
    args.append(_launch_placeholder_url(launch_id) if use_extension_handoff else real_url)
    try:
        stage_started = time.monotonic()
        proc = subprocess.Popen(args, cwd=str(PROJECT_ROOT))
        logging.info(
            "Profile launch Popen complete profile_dir=%s pid=%s launch_id=%s elapsed_ms=%d total_ms=%d",
            profile_dir,
            getattr(proc, "pid", ""),
            launch_id,
            int((time.monotonic() - stage_started) * 1000),
            int((time.monotonic() - started) * 1000),
        )
        return proc
    except Exception:
        if intent_registered:
            launch_intents.discard(launch_id or profile_dir)
        raise


def archive_profile(profile_dir: str) -> Path | None:
    """把项目托管的 Profile 目录移入 profiles/_deleted。

    acc_002 这类名称会被释放，account_no/profile_dir 可以重新使用；
    profile:Name 形式的系统浏览器 Profile 不在项目管理范围内。
    """
    clean = (profile_dir or "").strip()
    if not clean or clean.lower().startswith("profile:"):
        return None
    safe_name = _safe_profile_name(clean)
    if not safe_name:
        return None
    src = PROFILES_DIR / safe_name
    if not src.exists():
        return None
    deleted_dir = PROFILES_DIR / "_deleted"
    deleted_dir.mkdir(parents=True, exist_ok=True)
    from datetime import datetime, timedelta, timezone

    beijing_now = datetime.now(timezone(timedelta(hours=8)))
    target = deleted_dir / f"{safe_name}_{beijing_now.strftime('%Y%m%d_%H%M%S')}"
    idx = 1
    final_target = target
    while final_target.exists():
        idx += 1
        final_target = deleted_dir / f"{target.name}_{idx}"
    shutil.move(str(src), str(final_target))
    return final_target


def delete_profile(profile_dir: str) -> bool:
    """彻底删除项目托管的 Profile 目录。

    profile:Name 形式的系统浏览器 Profile 不在项目管理范围内。
    """
    clean = (profile_dir or "").strip()
    if not clean or clean.lower().startswith("profile:"):
        return False
    safe_name = clean.replace("/", "_").replace("\\", "_").strip()
    if not safe_name:
        return False
    src = (PROFILES_DIR / safe_name).resolve()
    root = PROFILES_DIR.resolve()
    if src == root or root not in src.parents:
        raise ValueError(f"Refusing to delete unsafe profile path: {src}")
    deleted_profile = False
    if src.exists():
        if src.is_dir():
            shutil.rmtree(src)
        else:
            src.unlink()
        deleted_profile = True
    cache_info = compact_profile_cache(clean, include_external=True)
    if cache_info.get("failed_paths"):
        logging.warning("Profile cache cleanup had failures: %s", cache_info)
    return bool(deleted_profile or cache_info.get("deleted_paths"))
