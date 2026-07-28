from pathlib import Path
import asyncio
import base64
import contextlib
from contextvars import ContextVar
import functools
import hashlib
import json
import logging
import re
import threading
import time
import uuid
from datetime import timedelta
from urllib.parse import quote, urlparse

import runtime_logging

runtime_logging.configure_backend_logging()

import jieba
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, model_validator

import database
import launch_intents
import profile_launcher
import runtime_auth
import safe_exit
import service_watchdog
import visual_matcher
from async_keyed_lock import AsyncKeyedLock
from runtime_health import (
    PROFILE_ACTIVITY_MAX_AGE_SECONDS,
    PROFILE_LOGIN_GRACE_SECONDS,
    PROFILE_READY_MAX_AGE_SECONDS,
)
from runtime_paths import admin_html_file, userscript_file
from start_monitor_profile import start_monitor_profile_once

APP_DIR = Path(__file__).resolve().parent
FALLBACK_ITEM_IMAGE = "https://img.alicdn.com/tfs/TB1O4sEwpXXXXbZXpXXXXXXXXXX-200-200.png"
MAX_API_BODY_BYTES = 25_000_000

app = FastAPI(title="闲鱼监控中枢", version="Pro 5.0 状态透传版")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_origin_regex=r"^https?://(?:127\.0\.0\.1|localhost)(?::\d+)?$",
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

_REQUEST_AUTHENTICATED: ContextVar[bool] = ContextVar("request_authenticated", default=False)
_PUBLIC_API_PATHS = frozenset({"/api/auth/pair", "/api/launch_intent"})


@app.middleware("http")
async def authenticate_api_request(request: Request, call_next):
    path = request.url.path
    content_limit = 2_500_000 if path == "/api/cookies/batch_import" else MAX_API_BODY_BYTES
    try:
        content_length = int(request.headers.get("Content-Length") or 0)
    except ValueError:
        return JSONResponse(status_code=400, content={"status": "error", "detail": "invalid content length"})
    if content_length > content_limit:
        return JSONResponse(status_code=413, content={"status": "error", "detail": "request body too large"})
    if request.method == "OPTIONS" or not path.startswith("/api/") or path in _PUBLIC_API_PATHS:
        return await call_next(request)

    token = runtime_auth.extract_bearer_token(request.headers.get("Authorization", ""))
    if not runtime_auth.verify_token(token):
        return JSONResponse(status_code=401, content={"status": "error", "detail": "unauthorized"})

    context_token = _REQUEST_AUTHENTICATED.set(True)
    try:
        return await call_next(request)
    finally:
        _REQUEST_AUTHENTICATED.reset(context_token)


class ItemData(BaseModel):
    item_id: str
    title: str
    price: float
    image_url: str
    want_count: str = "0"


class ScrapePayload(BaseModel):
    auth_token: str
    keyword: str
    item_data: ItemData
    scrape_timestamp: int


class RuleConfig(BaseModel):
    keyword: str
    min_price: float = Field(ge=0)
    max_price: float = Field(ge=0)
    exclude_words: str
    match_mode: str = Field(default="strict", pattern="^(strict|loose)$")

    @model_validator(mode="after")
    def validate_price_range(self):
        if self.min_price > self.max_price:
            raise ValueError("min_price 不能大于 max_price")
        return self


class RuleVisualConfigPayload(BaseModel):
    enabled: bool = True
    threshold: float = Field(default=0.79, ge=0, le=1)


class RuleVisualImagePayload(BaseModel):
    image_base64: str = Field(max_length=20_000_000)
    enabled: bool = True
    threshold: float = Field(default=0.79, ge=0, le=1)
    auth_token: str = ""


class RuleVisualImagesReorderPayload(BaseModel):
    image_ids: list[int] = Field(default_factory=list)
    auth_token: str = ""


class VisualModelConfigPayload(BaseModel):
    model_key: str
    enabled: bool = True
    backend: str = Field(default="onnx", pattern="^onnx$")
    model_path: str = ""
    input_size: int = Field(default=224, ge=64, le=512)
    threshold: float = Field(default=0.79, ge=0, le=1)
    device: str = "cpu"
    timeout_ms: int = Field(default=1200, ge=100, le=10000)
    max_threads: int = Field(default=1, ge=1, le=4)


class VisualModelAutoSetupPayload(BaseModel):
    auth_token: str
    force: bool = False


class VisualModelAutoSetupCancelPayload(BaseModel):
    auth_token: str
    job_id: str = ""


class VisualModelCacheClearPayload(BaseModel):
    auth_token: str
    include_session: bool = False
    include_persistent: bool = False


class VisualModelUninstallPayload(BaseModel):
    auth_token: str


class ProfileCacheCompactPayload(BaseModel):
    auth_token: str
    profile_dir: str = ""
    include_external: bool = True


class SettingsConfig(BaseModel):
    poll_min: int = Field(ge=1)
    poll_max: int = Field(ge=1)
    rest_time: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_poll_range(self):
        if self.poll_min > self.poll_max:
            raise ValueError("poll_min 不能大于 poll_max")
        return self


class CaptchaPayload(BaseModel):
    auth_token: str
    image_base64: str = Field(max_length=20_000_000)


class CaptchaCancelPayload(BaseModel):
    auth_token: str = ""


class AlertPayload(BaseModel):
    auth_token: str
    type: str
    reason: str = ""
    url: str = ""
    timestamp: int = 0


class SyncPayload(BaseModel):
    auth_token: str
    state: str
    keyword: str = ""
    time_left: int = 0
    message: str = ""
    sleep_type: str = ""
    poll_min: int = 0
    poll_max: int = 0
    rest_time: int = 0
    next_index: int = 0
    total_tasks: int = 0


class CrawlerControlPayload(BaseModel):
    auth_token: str
    action: str


class StartMonitorProfilePayload(BaseModel):
    auth_token: str
    force: bool = False


class SafeExitPayload(BaseModel):
    auth_token: str


class FavoritePayload(BaseModel):
    item_id: str
    title: str
    price: float
    image_url: str
    note: str = ""

class CookieImportPayload(BaseModel):
    cookie_text: str = Field(default="", max_length=32768)
    phone_tail: str = Field(default="", max_length=32)
    note: str = Field(default="", max_length=500)
    profile_dir: str = Field(default="", max_length=255)

class CookieBatchPayload(BaseModel):
    data: str = Field(max_length=2_000_000)  # JSON 数组字符串或逐行文本


class CookieFusePayload(BaseModel):
    auth_token: str
    cookie_id: int
    cooling_minutes: int = Field(default=30, ge=1)


class SwitchProfilePayload(BaseModel):
    auth_token: str
    current_profile_id: int | None = None
    return_url: str = "https://www.goofish.com/"
    reason: str = ""


class ProfileHandoffStatusPayload(BaseModel):
    auth_token: str
    handoff_id: str
    current_profile_id: int | None = None


class LaunchIntentAckPayload(BaseModel):
    launch_id: str = ""
    profile_id: int | None = None
    profile_dir: str = ""
    reason: str = "ack"


class AccountRunDurationPayload(BaseModel):
    auth_token: str
    run_duration_seconds: int = Field(default=0, ge=0)


class RuntimeCheckPayload(BaseModel):
    auth_token: str
    profile_id: int


class AccountCheckinPayload(BaseModel):
    auth_token: str = ""
    profile_id: int
    url: str = ""
    page_state: str = "unknown"
    title: str = ""
    script_version: str = "4.8.3"


class QuickLoginClickPayload(BaseModel):
    auth_token: str
    source: str = ""
    phase: str = ""
    status: str = ""
    mode_label: str = ""
    profile_id: int | None = None
    request_id: str = ""
    url: str = ""
    frame_url: str = ""
    page_state: str = ""
    script_version: str = ""
    target: dict = Field(default_factory=dict)
    native_result: dict = Field(default_factory=dict)
    reason: str = ""
    x: float | None = None
    y: float | None = None
    tab_id: int | None = None
    frame_id: int | None = None
    window_id: int | None = None


class NotificationAckPayload(BaseModel):
    notification_id: int | None = None
    item_id: str = ""


class AppConnectionAddressPayload(BaseModel):
    address: str = Field(min_length=1, max_length=255)
    normalized_url: str = Field(default="", max_length=255)


class AuthPairPayload(BaseModel):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    label: str = Field(default="mobile", max_length=80)


def serialize_async(lock: asyncio.Lock):
    def decorate(func):
        @functools.wraps(func)
        async def wrapped(*args, **kwargs):
            async with lock:
                return await func(*args, **kwargs)

        return wrapped

    return decorate


crawler_status = {
    "last_heartbeat": 0,
    "status": "offline",
    "runtime_state": "unknown",
    "keyword": "",
    "time_left": 0,
    "message": "等待节点同步",
    "sleep_type": "",
    "poll_min": 0,
    "poll_max": 0,
    "rest_time": 0,
    "next_index": 0,
    "total_tasks": 0,
    "updated_at": 0,
}

PROFILE_HANDOFF_TTL_SECONDS = 90
# 扩展端收到 close_current 后，留出这段时间主动关闭旧窗口；
# 超时仍未关，后端兜底杀掉旧 profile_dir 的浏览器进程（只杀旧的）。
PROFILE_HANDOFF_CLOSE_GRACE_SECONDS = 8
profile_handoffs: dict[str, dict] = {}
profile_handoff_lock = threading.RLock()
profile_switch_lock = asyncio.Lock()
expired_handoff_new_accounts: dict[int, float] = {}
startup_orphan_profile_dirs: set[str] = set()

# account_runtime/check 在 expired=true 时按 30 秒同账号去重打印。
# 不在常态 expired=false 上打日志（前端每 ~10s 一次，且每个浏览器独立 → 会刷屏）。
_runtime_expired_log_seen: dict[int, float] = {}


def build_handoff_close_token(handoff_id: str, old_profile_id: int | None) -> str:
    return f"{handoff_id}:{int(old_profile_id or 0)}"


def cleanup_profile_handoffs(now: float | None = None) -> dict:
    """清理过期 handoff，并把"换号超时未 READY"的旧账号冷却状态回滚回正常。

    返回 {expired, restored, total}，watchdog 用来记录动作和监控积压。
    """
    now_ts = time.time()
    now_monotonic = float(now if now is not None else time.monotonic())
    launch_diag = launch_intents.diagnostics()
    with profile_handoff_lock:
        expired_pairs = [
            (handoff_id, handoff)
            for handoff_id, handoff in profile_handoffs.items()
            if (
                now_monotonic - float(handoff.get("created_monotonic") or now_monotonic)
                > PROFILE_HANDOFF_TTL_SECONDS
            )
            or (
                not handoff.get("created_monotonic")
                and now_ts - float(handoff.get("created_at") or now_ts)
                > PROFILE_HANDOFF_TTL_SECONDS
            )
        ]
        for handoff_id, _handoff in expired_pairs:
            profile_handoffs.pop(handoff_id, None)
    restored = 0
    for handoff_id, handoff in expired_pairs:
        new_no = int(handoff.get("new_profile_id") or 0)
        if new_no and not handoff.get("ready"):
            with profile_handoff_lock:
                expired_handoff_new_accounts[new_no] = now_monotonic
        logging.warning(
            "profile_handoff expired handoff_id=%s old_profile_id=%s new_profile_id=%s reason=%s ready=%s",
            handoff_id,
            handoff.get("old_profile_id"),
            handoff.get("new_profile_id"),
            handoff.get("reason"),
            bool(handoff.get("ready")),
        )
        # handoff 从未 ready 表示新 Profile 实际没接管：旧账号的"风控冷却中"是冤枉的，回滚。
        # 仅回滚"原本是正常"的账号；其他状态保持原样不动。
        if handoff.get("ready"):
            continue
        old_no = int(handoff.get("old_profile_id") or 0)
        prev_status = str(handoff.get("old_account_status_before") or "")
        if new_no:
            database.clear_profile_lease_by_account_no(new_no)
            try:
                new_runtime = database.get_active_profile_runtime(
                    max_age_seconds=PROFILE_READY_MAX_AGE_SECONDS,
                    account_no=new_no,
                )
                if not new_runtime:
                    new_profile = database.get_profile_account_by_no(new_no) or database.get_cookie_by_account_no(new_no)
                    new_dir = str((new_profile or {}).get("profile_dir") or "").strip()
                    if new_dir:
                        killed = profile_launcher.terminate_profile_processes(new_dir, timeout_seconds=3.0)
                        if killed:
                            logging.warning(
                                "profile_handoff expired without READY, terminated new profile account_no=%s pids=%s",
                                new_no,
                                killed,
                            )
            except Exception:
                logging.exception("清理未 READY 的新 Profile 失败 account_no=%s", new_no)
        if not old_no:
            continue
        try:
            current = database.get_cookie_by_account_no(old_no)
            if current and prev_status == "正常" and str(current.get("status") or "") == "风控冷却中":
                database.update_cookie_status_by_account_no(old_no, "正常", None)
                restored += 1
                try:
                    database.add_audit_log(
                        "INFO",
                        f"换号超时未 READY，已回滚旧账号 {old_no} 的风控冷却状态为正常",
                    )
                except Exception:
                    pass
            if current and prev_status == "正常":
                database.set_runtime_profile_owner(
                    old_no,
                    str(current.get("profile_dir") or ""),
                    "handoff_timeout_rollback",
                )
        except Exception:
            logging.exception("回滚旧账号冷却失败: account_no=%s", old_no)
    with profile_handoff_lock:
        remaining = len(profile_handoffs)
    return {
        "expired": len(expired_pairs),
        "restored": restored,
        "total": remaining,
        "launch_intent_pending": int(launch_diag.get("pending_count") or 0),
    }


def _prune_expired_handoff_ready_candidates(now_ts: float) -> None:
    with profile_handoff_lock:
        stale = [
            account_no
            for account_no, recorded_at in expired_handoff_new_accounts.items()
            if now_ts - float(recorded_at or 0) > 10 * 60
        ]
        for account_no in stale:
            expired_handoff_new_accounts.pop(account_no, None)


def _account_is_active_handoff_old(account_no: int) -> bool:
    target = int(account_no or 0)
    with profile_handoff_lock:
        return bool(
            target
            and any(
                int(handoff.get("old_profile_id") or 0) == target
                for handoff in profile_handoffs.values()
            )
        )


def _handoff_new_profile_dirs() -> set[str]:
    protected: set[str] = set()
    with profile_handoff_lock:
        handoffs = list(profile_handoffs.values())
    for handoff in handoffs:
        new_no = int(handoff.get("new_profile_id") or 0)
        if not new_no:
            continue
        try:
            profile = database.get_profile_account_by_no(new_no) or database.get_cookie_by_account_no(new_no)
        except Exception:
            logging.debug("resolve handoff new profile skipped account_no=%s", new_no, exc_info=True)
            continue
        pdir = str((profile or {}).get("profile_dir") or "").strip()
        if pdir:
            protected.add(pdir)

    try:
        for row in launch_intents.diagnostics().get("pending") or []:
            pdir = str((row or {}).get("profile_dir") or "").strip()
            if pdir:
                protected.add(pdir)
    except Exception:
        logging.debug("resolve launch-intent protected profile dirs skipped", exc_info=True)
    return protected


def mark_profile_handoff_ready(account_no: int):
    now_ts = time.time()
    now_monotonic = time.monotonic()
    _prune_expired_handoff_ready_candidates(now_monotonic)
    cleanup_profile_handoffs(now_monotonic)
    matched = False
    ready_handoffs: list[tuple[str, dict]] = []
    with profile_handoff_lock:
        for handoff_id, handoff in profile_handoffs.items():
            if int(handoff.get("new_profile_id") or 0) == int(account_no):
                handoff["ready"] = True
                handoff["ready_at"] = now_ts
                matched = True
                ready_handoffs.append((handoff_id, dict(handoff)))
    for handoff_id, handoff in ready_handoffs:
        logging.info(
            "profile_handoff ready handoff_id=%s new_profile_id=%s old_profile_id=%s reason=%s",
            handoff_id,
            account_no,
            handoff.get("old_profile_id"),
            handoff.get("reason"),
        )
    if matched:
        return
    if _account_is_active_handoff_old(account_no):
        logging.info(
            "profile_handoff old account READY ignored for orphan cleanup account_no=%s",
            account_no,
        )
        return
    # 兜底：字典已经过期被清，但新 Profile 才 READY（典型场景：换号后新浏览器
    # 卡在 captcha/passport，超过 5 分钟 TTL 字典被清；用户人工介入完成登录，
    # READY 心跳此刻才到——以前这种情况下旧浏览器永远不关）。
    # 只在新账号 == 当前活跃账号时触发，避免被无关 READY 误触发。
    try:
        active = crawler_status.get("current_account") or {}
        is_active = int(active.get("account_no") or 0) == int(account_no)
        with profile_handoff_lock:
            was_expired = int(account_no) in expired_handoff_new_accounts
            if is_active and was_expired:
                expired_handoff_new_accounts.pop(int(account_no), None)
        if is_active and was_expired:
            _terminate_orphan_profiles(except_account_no=int(account_no))
    except Exception:
        logging.exception("延迟 READY 兜底清理失败 account_no=%s", account_no)


def adopt_profile_into_crawler_status(profile: dict | None) -> None:
    """把跨进程接管或心跳路径上识别到的 active Profile 同步到 crawler_status。

    修法 H2：之前只有 start_monitor_profile_once / api_switch_profile 主动启动
    Profile 时才会写 crawler_status["current_account"]。startup 跨进程接管旧浏览器、
    /api/monitor/start_profile already_running 分支、watchdog 心跳正常分支都不写。
    结果：mark_profile_handoff_ready 的"延迟 READY 兜底"会因为 active 字典是空的
    而静默失效，旧 chromium 残留进程永远清不掉。
    """
    if not isinstance(profile, dict) or not profile:
        return
    try:
        account_no = int(profile.get("account_no") or profile.get("id") or 0)
    except (TypeError, ValueError):
        return
    if not account_no:
        return
    current = crawler_status.get("current_account") or {}
    # 已经记录的就是同一账号，不要重置成更不完整的快照（profile 可能少 db_id 等字段）。
    if int(current.get("account_no") or 0) == account_no:
        return
    crawler_status["current_account"] = {
        "id": account_no,
        "account_no": account_no,
        "db_id": profile.get("id"),
        "phone_tail": profile.get("phone_tail", ""),
        "note": profile.get("note", ""),
        "profile_dir": profile.get("profile_dir", ""),
        "last_check_result": profile.get("last_check_result", ""),
    }


def _terminate_orphan_profiles(except_account_no: int) -> int:
    """换号超时后才到达的 READY 兜底：清理残留的项目托管浏览器进程。

    严格只动项目 profiles/ 目录下的 chromium 进程，排除：
      - 当前活跃账号 (except_account_no) 自己的 profile_dir
      - profile:Name 形式（系统浏览器命名 Profile，由 list_running_profile_dirs 自然过滤）
      - 已归档的 _deleted/ 目录（list_running_profile_dirs 已过滤）
    """
    try:
        running = profile_launcher.list_running_profile_dirs()
    except Exception:
        logging.exception("枚举运行中浏览器失败")
        return 0
    if not running:
        return 0
    keep_profile_dir = ""
    try:
        keep_profile = (
            database.get_profile_account_by_no(except_account_no)
            or database.get_cookie_by_account_no(except_account_no)
        )
        if keep_profile:
            keep_profile_dir = str(keep_profile.get("profile_dir") or "").strip()
    except Exception:
        logging.exception("查询保留账号 profile_dir 失败 account_no=%s", except_account_no)
    protected_dirs = _handoff_new_profile_dirs()
    seen_dirs: set[str] = set()
    total = 0
    for entry in running:
        pdir = (entry.get("profile_dir") or "").strip()
        if not pdir or pdir == keep_profile_dir or pdir in protected_dirs or pdir in seen_dirs:
            continue
        seen_dirs.add(pdir)
        try:
            killed = profile_launcher.terminate_profile_processes(pdir)
        except Exception:
            logging.exception("延迟 READY 兜底关闭 %s 失败", pdir)
            continue
        if killed:
            total += len(killed)
            try:
                database.add_audit_log(
                    "INFO",
                    f"延迟 READY 兜底：新账号 {except_account_no} 已上线，关闭残留 Profile 进程 {len(killed)} 个 (profile_dir={pdir})",
                )
            except Exception:
                pass
            logging.info(
                "delayed READY fallback killed %d process(es) for orphan profile_dir=%s (active=%s)",
                len(killed), pdir, except_account_no,
            )
    return total


def _cleanup_startup_orphans(except_profile_dir: str = "") -> int:
    """Close profiles left over from a backend restart after the owner is READY."""
    keep_dir = str(except_profile_dir or "").strip()
    killed = 0
    for profile_dir in list(startup_orphan_profile_dirs):
        if not profile_dir or profile_dir == keep_dir:
            startup_orphan_profile_dirs.discard(profile_dir)
            continue
        try:
            killed += len(profile_launcher.terminate_profile_processes(profile_dir))
        except Exception:
            logging.exception("startup orphan Profile 清理失败 profile_dir=%s", profile_dir)
            continue
        startup_orphan_profile_dirs.discard(profile_dir)
    if killed:
        logging.info("startup orphan Profile 已清理进程数=%s owner_profile_dir=%s", killed, keep_dir)
    return killed


def terminate_old_profile_for_handoff(handoff: dict) -> bool:
    """新 Profile 已 READY 且宽限期已过仍未关闭旧窗口时调用，只杀旧 profile_dir 的进程。"""
    if not handoff or handoff.get("old_terminated"):
        return False
    old_dir = str(handoff.get("old_profile_dir") or "").strip()
    if not old_dir:
        handoff["old_terminated"] = True
        return False
    try:
        killed = profile_launcher.terminate_profile_processes(old_dir)
    except Exception:
        logging.exception("兜底关闭旧 Profile 浏览器进程失败: %s", old_dir)
        handoff["old_terminated"] = True
        return False
    handoff["old_terminated"] = True
    if killed:
        try:
            database.add_audit_log(
                "INFO",
                f"换号兜底：扩展未及时关闭旧窗口，已 kill 旧 Profile 进程 {len(killed)} 个 (profile_dir={old_dir})",
            )
        except Exception:
            pass
        logging.info("Handoff fallback killed %d process(es) for old profile_dir=%s", len(killed), old_dir)
    return bool(killed)


def normalize_item_image_url(raw_url: str) -> str:
    url = str(raw_url or "").strip().strip("'\"")
    if not url:
        return FALLBACK_ITEM_IMAGE
    lower = url.lower()
    if (
        lower.startswith("data:image")
        or lower.startswith("blob:")
        or lower.startswith("about:")
        or "transparent" in lower
        or "blank.gif" in lower
        or "placeholder" in lower
    ):
        return FALLBACK_ITEM_IMAGE
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://"):
        return "https://" + url[7:]
    if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}/", url, re.I):
        return "https://" + url
    if not url.startswith("https://"):
        return FALLBACK_ITEM_IMAGE
    return url


def is_fallback_item_image_url(raw_url: str) -> bool:
    url = str(raw_url or "").strip().strip("'\"").lower()
    fallback = FALLBACK_ITEM_IMAGE.lower()
    return not url or url == fallback or "tb1o4sewpxxxxbzxpxxxxxxxxx-200-200" in url


def build_rule_item_seen_key(keyword: str, item_id: str, rule: dict) -> str:
    """按规则配置隔离商品记忆，避免用户改价格/图片阈值后仍被旧缓存吞掉。"""
    visual = rule.get("visual") or {}
    signature = {
        "min_price": rule.get("min_price"),
        "max_price": rule.get("max_price"),
        "exclude_words": rule.get("exclude_words") or [],
        "match_mode": rule.get("match_mode") or "strict",
        "visual_enabled": bool(visual.get("enabled")),
        "visual_image_hashes": [
            str(item.get("image_hash") or "")
            for item in (visual.get("images") or [])
            if isinstance(item, dict) and item.get("image_hash")
        ] or [visual.get("image_hash") or ""],
        "visual_threshold": float(visual.get("threshold") or 0.79),
    }
    digest = hashlib.sha1(
        json.dumps(signature, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
    return f"{str(keyword or '').strip()}::{digest}::{str(item_id or '').strip()}"


def load_crawler_enabled() -> bool:
    return (database.get_state("crawler_enabled") or "1") != "0"


async def set_crawler_enabled(enabled: bool):
    await asyncio.to_thread(database.set_state, "crawler_enabled", "1" if enabled else "0")
    crawler_running["enabled"] = bool(enabled)


crawler_running = {"enabled": load_crawler_enabled()}
captcha_state = {
    "is_waiting": False,
    "image_base64": "",
    "result": None,
    "cancelled": False,
}
last_search_log: dict[str, float] = {}
_info_log_throttle: dict[str, float] = {}
_log_throttle_lock = threading.Lock()


def _record_throttled(
    timestamps: dict,
    key,
    now: float,
    interval_seconds: float,
    *,
    ttl_seconds: float = 3600,
    max_entries: int = 2048,
) -> bool:
    with _log_throttle_lock:
        if len(timestamps) >= max_entries:
            cutoff = now - max(ttl_seconds, interval_seconds)
            for stale_key, recorded_at in list(timestamps.items()):
                if float(recorded_at or 0) < cutoff:
                    timestamps.pop(stale_key, None)
            if len(timestamps) >= max_entries:
                overflow = len(timestamps) - max_entries + 1
                for stale_key, _recorded_at in sorted(timestamps.items(), key=lambda item: item[1])[:overflow]:
                    timestamps.pop(stale_key, None)
        last = float(timestamps.get(key) or 0)
        if now - last < interval_seconds:
            return False
        timestamps[key] = now
        return True


def log_info_throttled(key: str, interval_seconds: int, message: str, *args):
    now = time.time()
    if not _record_throttled(_info_log_throttle, key, now, interval_seconds):
        return
    logging.info(message, *args)

# 同商品推送短时幂等保护，覆盖前端重试、WebSocket 重连和 DOM 重复抽取。
RECENT_PUSH_TTL_SECONDS = 180
recent_push_cache: dict[str, float] = {}
item_process_locks = AsyncKeyedLock()


def normalize_item_id(raw_item_id: str | int | None) -> str:
    """将商品 ID 清洗为稳定去重键，兼容纯数字、URL、带参数的 itemId/id。"""
    raw = str(raw_item_id or "").strip()
    if not raw:
        return ""

    match = re.search(r"(?:[?&](?:id|itemId)=|/item/)?(\d{6,})", raw)
    return match.group(1) if match else raw


def prune_recent_push_cache(now: float):
    expired_keys = [
        key
        for key, seen_at in recent_push_cache.items()
        if now - seen_at > RECENT_PUSH_TTL_SECONDS
    ]
    for key in expired_keys:
        recent_push_cache.pop(key, None)


def is_recent_push_duplicate(item_key: str, now: float) -> bool:
    prune_recent_push_cache(now)
    seen_at = recent_push_cache.get(item_key)
    return seen_at is not None and now - seen_at <= RECENT_PUSH_TTL_SECONDS


def remember_recent_push(item_key: str, now: float):
    prune_recent_push_cache(now)
    recent_push_cache[item_key] = now


class ConnectionManager:
    def __init__(self):
        self.active_connections: dict[WebSocket, asyncio.Lock] = {}
        self.connections_lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        async with self.connections_lock:
            self.active_connections[websocket] = asyncio.Lock()

    async def disconnect(self, websocket: WebSocket):
        async with self.connections_lock:
            self.active_connections.pop(websocket, None)

    async def send_to(self, websocket: WebSocket, message: dict) -> bool:
        async with self.connections_lock:
            send_lock = self.active_connections.get(websocket)

        if send_lock is None:
            return False

        message_text = json.dumps(message, ensure_ascii=False)
        dead = await self._send_message(websocket, send_lock, message_text)
        if dead is not None:
            try:
                await dead.close()
            except Exception:
                pass
            await self.disconnect(dead)
            return False
        return True

    async def send_raw_to(self, websocket: WebSocket, message_text: str) -> bool:
        async with self.connections_lock:
            send_lock = self.active_connections.get(websocket)

        if send_lock is None:
            return False

        dead = await self._send_message(websocket, send_lock, message_text)
        if dead is not None:
            try:
                await dead.close()
            except Exception:
                pass
            await self.disconnect(dead)
            return False
        return True

    async def _send_message(
        self, websocket: WebSocket, send_lock: asyncio.Lock, message_text: str
    ):
        try:
            async with send_lock:
                await asyncio.wait_for(websocket.send_text(message_text), timeout=3)
            return None
        except Exception as exc:
            logging.error("WebSocket 广播失败: %s", exc)
            return websocket

    async def broadcast(self, message: dict):
        async with self.connections_lock:
            connections = list(self.active_connections.items())

        if not connections:
            return 0

        message_text = json.dumps(message, ensure_ascii=False)
        results = await asyncio.gather(
            *(
                self._send_message(connection, send_lock, message_text)
                for connection, send_lock in connections
            )
        )

        dead_connections = [
            connection for connection in results if connection is not None
        ]
        for dead in dead_connections:
            try:
                await dead.close()
            except Exception:
                pass
            await self.disconnect(dead)
        return len(connections) - len(dead_connections)


manager = ConnectionManager()
admin_manager = ConnectionManager()
monitor_autostart_state = {"attempted": False, "result": None}
visual_validation_kick_state = {"key": "", "at": 0.0}


def require_admin_token(auth_token: str = ""):
    if not _REQUEST_AUTHENTICATED.get() and not runtime_auth.verify_token(auth_token):
        raise HTTPException(status_code=401)


async def authenticate_websocket(websocket: WebSocket) -> bool:
    token = str(websocket.query_params.get("access_token") or "").strip()
    if not token:
        token = runtime_auth.extract_bearer_token(websocket.headers.get("Authorization", ""))
    if runtime_auth.verify_token(token):
        return True
    await websocket.close(code=1008, reason="unauthorized")
    return False


def _short_log_json(value, limit: int = 900) -> str:
    try:
        text = json.dumps(value or {}, ensure_ascii=False, default=str, separators=(",", ":"))
    except Exception:
        text = str(value or "")
    return text if len(text) <= limit else text[:limit] + "..."


def _startup_launch_monitor_profile_sync():
    if monitor_autostart_state["attempted"]:
        return
    monitor_autostart_state["attempted"] = True
    # 先枚举上次 exe 退出时残留的 chromium 子进程。
    # Popen 起的浏览器是 detached 的，backend 异常退出（cmd 关窗、断电、kill 主进程）
    # 不会带走它们；如果不先识别就清 lease，后续 get_active_profile_runtime / get_recent_profile_lease
    # 都会因为 lease 已被清 + 扩展心跳还没赶上 20s/90s 窗口而返回 None，
    # 接着 start_monitor_profile_once() 又起一个新浏览器 → 同时两个实例。
    #
    # 这里的策略：
    #   1) 从残留进程命令行恢复 launch_id，并从持久化 owner 中选出唯一运行账号。
    #   2) 只给该 owner 写 force lease；其余残留窗口记录为待清理 orphan，避免多账号同时写状态。
    #   3) owner READY 后再清理 orphan，给占位页恢复和新窗口启动留出完整时间。
    surviving_account_nos: set[int] = set()
    surviving_profiles: dict[int, tuple[dict, dict]] = {}
    adopted = None
    try:
        running_entries = profile_launcher.list_running_profile_dirs()
    except Exception:
        logging.exception("startup 枚举跨进程残留浏览器失败")
        running_entries = []
    for entry in running_entries:
        pdir = str(entry.get("profile_dir") or "").strip()
        if not pdir:
            continue
        try:
            account_no = database.get_account_no_by_profile_dir(pdir)
        except Exception:
            logging.exception("startup 反查 profile_dir 失败: %s", pdir)
            continue
        if not account_no:
            continue
        try:
            profile = database.get_profile_account_by_no(int(account_no)) or database.get_cookie_by_account_no(int(account_no))
            if not profile:
                continue
            surviving_account_nos.add(int(account_no))
            surviving_profiles[int(account_no)] = (entry, profile)
            launch_id = str(entry.get("launch_id") or "").strip()
            if launch_id:
                stored_url = str(profile.get("current_url") or "").strip()
                fallback_url = stored_url if is_trusted_goofish_url(stored_url) else "https://www.goofish.com/"
                fallback_url = profile_launcher.append_profile_id(fallback_url, int(account_no))
                launch_intents.ensure_recoverable(
                    launch_id,
                    pdir,
                    int(account_no),
                    fallback_url,
                )
        except Exception:
            logging.exception("startup 残留浏览器恢复失败 account_no=%s", account_no)
    if surviving_account_nos:
        persisted_owner = database.get_runtime_profile_owner() or {}
        owner_no = int(persisted_owner.get("account_no") or 0)
        if owner_no not in surviving_account_nos:
            owner_no = 0
        if not owner_no:
            owner_no = max(
                surviving_account_nos,
                key=lambda no: (
                    str(surviving_profiles[no][1].get("last_check_time") or ""),
                    str(surviving_profiles[no][1].get("last_used_time") or ""),
                    int(no),
                ),
            )
        adopted = surviving_profiles.get(owner_no, (None, None))[1]
        if adopted and database.force_lease_profile_account(owner_no):
            database.set_runtime_profile_owner(owner_no, str(adopted.get("profile_dir") or ""), "startup_recovered")
            startup_orphan_profile_dirs.update(
                str(row[1].get("profile_dir") or "").strip()
                for no, row in surviving_profiles.items()
                if no != owner_no and str(row[1].get("profile_dir") or "").strip()
            )
            logging.info(
                "startup: 跨进程接管 account_no=%s profile_dir=%s，其余残留 Profile 等待新账号 READY 后清理",
                owner_no,
                adopted.get("profile_dir"),
            )
    if surviving_account_nos:
        # 只保留唯一运行所有者的租约，避免多个残留窗口同时被认为是活跃实例。
        # 这一步是为了把"上次崩溃前已死掉但 lease 还在"的脏数据清掉，
        # 避免 get_recent_profile_lease 错选到已经死掉的账号。
        try:
            with database.get_db_conn() as _conn:
                _cur = _conn.cursor()
                adopted_no = int((adopted or {}).get("account_no") or 0)
                _cur.execute(
                    "UPDATE cookie_pool SET lease_until=NULL "
                    "WHERE lease_until IS NOT NULL AND account_no <> ?",
                    (adopted_no,),
                )
                cleared = _cur.rowcount
                _conn.commit()
            if cleared:
                logging.info("startup: 已清理非所有者残留 lease %d 个（保留 account_no=%s）",
                             cleared, int((adopted or {}).get("account_no") or 0))
        except Exception:
            logging.exception("startup 选择性清理 lease 失败")
    else:
        # 无残留浏览器时清除全部旧 lease。
        try:
            database.clear_runtime_profile_owner()
            cleared = database.clear_all_profile_leases_on_startup()
            if cleared:
                logging.info("startup: 清理上次崩溃残留的 lease %d 个", cleared)
        except Exception:
            logging.exception("startup 清理残留 lease 失败")
    # 把 handoff 字典维护回调注册给 watchdog，让 watchdog 周期清理过期 handoff、
    # 监控积压、并把"换号超时未 READY"的旧账号冷却状态回滚。
    try:
        service_watchdog.register_handoff_cleanup(cleanup_profile_handoffs)
    except Exception:
        logging.exception("注册 handoff cleanup hook 失败")
    service_watchdog.run_once("startup", auto_start_profile=False)
    # 残留进程分支已经按持久化 owner 完成唯一账号接管；不要再依赖旧的心跳时间窗口，
    # 否则后端重启瞬间容易误判为无浏览器并重复拉起新实例。
    if surviving_account_nos and adopted:
        if adopted:
            monitor_autostart_state["result"] = 0
            logging.info(
                "startup: 跨进程接管残留浏览器 account_no=%s profile_dir=%s，跳过自动启动新浏览器。",
                adopted.get("account_no"), adopted.get("profile_dir"),
            )
            try:
                account_no = int(adopted.get("account_no") or 0)
                if account_no and database.ensure_run_started_at(account_no):
                    logging.info(
                        "startup: 跨进程接管 account_no=%s 已自愈补写 run_started_at",
                        account_no,
                    )
            except Exception:
                logging.exception("startup 跨进程接管补写 run_started_at 失败")
            adopt_profile_into_crawler_status(adopted)
            return
    active_profile = database.get_active_profile_runtime(max_age_seconds=20)
    if active_profile:
        monitor_autostart_state["result"] = 0
        logging.info("检测到已有活跃浏览器 Profile，跳过重复自动启动。")
        # 跨进程接管旧浏览器：此次 exe 启动并没有走 start_monitor_profile_once,
        # 而 start_monitor_profile_once 才是写 run_started_at 的关键路径。
        # 如果这个 active 账号设了 run_duration_seconds 但 run_started_at 是空，
        # 时间切换会永远 expired=false。这里兜底补写一次。
        try:
            account_no = int(active_profile.get("account_no") or 0)
            if account_no and database.ensure_run_started_at(account_no):
                logging.info(
                    "startup: 跨进程接管 active profile #%s，已自愈补写 run_started_at",
                    account_no,
                )
        except Exception:
            logging.exception("startup 跨进程接管补写 run_started_at 失败")
        # 同步到 crawler_status，让 mark_profile_handoff_ready 能识别当前账号。
        adopt_profile_into_crawler_status(active_profile)
        return
    pending_profile = database.get_recent_profile_lease(max_age_seconds=90)
    if pending_profile:
        monitor_autostart_state["result"] = 0
        logging.info("检测到已有浏览器 Profile 正在启动，跳过重复自动启动。")
        # 同上：跳过 start_monitor_profile_once 时也补写一次。
        try:
            account_no = int(pending_profile.get("account_no") or 0)
            if account_no and database.ensure_run_started_at(account_no):
                logging.info(
                    "startup: pending profile #%s 接管，已自愈补写 run_started_at",
                    account_no,
                )
        except Exception:
            logging.exception("startup pending 接管补写 run_started_at 失败")
        # 同步到 crawler_status。
        adopt_profile_into_crawler_status(pending_profile)
        return
    result = start_monitor_profile_once(log=logging.info)
    monitor_autostart_state["result"] = result
    if result == 0:
        database.add_audit_log("INFO", "后端启动后已自动启动一个 READY 浏览器 Profile。")
    elif result == 2:
        logging.info("后端已启动，但没有 READY Profile，暂不自动打开浏览器。")
    else:
        logging.warning("后端启动后自动启动浏览器 Profile 未完成，返回码: %s", result)
        service_watchdog.run_once("startup_recover", auto_start_profile=False)


@app.on_event("startup")
async def startup_launch_monitor_profile():
    await asyncio.to_thread(_startup_launch_monitor_profile_sync)
    service_watchdog.start_background_watchdog()


@app.post("/api/monitor/start_profile")
def api_start_monitor_profile(payload: StartMonitorProfilePayload):
    require_admin_token(payload.auth_token)
    try:
        service_watchdog.run_preflight_cleanup("monitor_start_preflight")
    except Exception:
        logging.exception("monitor/start_profile 预检清理失败，继续按原流程启动")
    if not payload.force:
        active_profile = database.get_active_profile_runtime(max_age_seconds=20)
        if active_profile:
            # 跨进程接管旧浏览器同样要补写 run_started_at，否则时间切换永远不触发。
            try:
                account_no = int(active_profile.get("account_no") or 0)
                if account_no and database.ensure_run_started_at(account_no):
                    logging.info(
                        "monitor/start_profile: active profile #%s 已自愈补写 run_started_at",
                        account_no,
                    )
            except Exception:
                logging.exception("monitor/start_profile active 接管补写 run_started_at 失败")
            # 同步 crawler_status，避免 mark_profile_handoff_ready 失效。
            adopt_profile_into_crawler_status(active_profile)
            return {"status": "already_running", "code": 0, "data": active_profile}
        pending_profile = database.get_recent_profile_lease(max_age_seconds=90)
        if pending_profile:
            try:
                account_no = int(pending_profile.get("account_no") or 0)
                if account_no and database.ensure_run_started_at(account_no):
                    logging.info(
                        "monitor/start_profile: pending profile #%s 已自愈补写 run_started_at",
                        account_no,
                    )
            except Exception:
                logging.exception("monitor/start_profile pending 接管补写 run_started_at 失败")
            # 同步 crawler_status。
            adopt_profile_into_crawler_status(pending_profile)
            return {"status": "already_running", "code": 0, "data": pending_profile, "pending": True}

    result = start_monitor_profile_once(log=logging.info)
    if result == 0:
        return {"status": "success", "code": result}
    if result == 2:
        return {"status": "no_profile", "code": result}
    return {"status": "error", "code": result}


def _profile_account_no(profile: dict | None) -> int | None:
    if not isinstance(profile, dict):
        return None
    try:
        account_no = int(profile.get("account_no") or profile.get("id") or 0)
    except (TypeError, ValueError):
        return None
    return account_no or None


def get_current_profile_snapshot(active_profile: dict | None = None) -> dict | None:
    """构造手机端展示用的当前账号快照。

    这里严格按最近 check-in 时间取账号；active_profile 只用于标记该账号是否 READY。
    不复用 get_recent_profile_activity 的 READY 优先排序，避免 UI 显示的账号不是最新心跳账号。
    """
    if active_profile is None:
        active_profile = database.get_active_profile_runtime(max_age_seconds=PROFILE_READY_MAX_AGE_SECONDS)
    runtime_owner = database.get_runtime_profile_owner()
    latest_profile = database.get_latest_profile_checkin(
        max_age_seconds=PROFILE_ACTIVITY_MAX_AGE_SECONDS,
        account_no=int((runtime_owner or {}).get("account_no") or 0) or None,
    )
    profile = latest_profile or active_profile
    account_no = _profile_account_no(profile)
    if not profile or not account_no:
        return None

    ready_account_no = _profile_account_no(active_profile)
    last_check_result = str(profile.get("last_check_result") or "")
    return {
        "account_no": account_no,
        "profile_dir": profile.get("profile_dir"),
        "status": profile.get("status"),
        "last_check_time": profile.get("last_check_time"),
        "last_check_result": last_check_result,
        "ready": bool(
            ready_account_no
            and ready_account_no == account_no
            and last_check_result.startswith("READY|")
        ),
    }


def get_crawler_status(app_online: bool | None = None):
    status = dict(crawler_status)
    enabled = load_crawler_enabled()
    generic_alive = (time.time() - status["last_heartbeat"]) < PROFILE_ACTIVITY_MAX_AGE_SECONDS
    fuse_until = float(database.get_state("fuse_until") or 0)
    runtime_owner = database.get_runtime_profile_owner()
    owner_no = int((runtime_owner or {}).get("account_no") or 0) or None
    active_profile = database.get_active_profile_runtime(
        max_age_seconds=PROFILE_READY_MAX_AGE_SECONDS,
        account_no=owner_no,
    )
    recent_profile = active_profile or database.get_recent_profile_activity(
        max_age_seconds=PROFILE_ACTIVITY_MAX_AGE_SECONDS,
        account_no=owner_no,
    )
    is_alive = bool(recent_profile or (not runtime_owner and generic_alive))
    status["status"] = "online" if is_alive else "offline"
    current_profile = get_current_profile_snapshot(active_profile=active_profile or {})
    crawler_online = bool(
        enabled
        and is_alive
    )
    status["is_fused"] = time.time() < fuse_until
    status["enabled"] = enabled
    status["crawler_online"] = crawler_online
    if not enabled:
        status["crawler_label"] = "爬虫已停止"
        status["profile_state"] = "stopped"
    elif active_profile:
        status["crawler_label"] = "爬虫在线"
        status["profile_state"] = "ready"
    elif recent_profile:
        status["crawler_label"] = "浏览器回传中"
        status["profile_state"] = "checking"
    else:
        status["crawler_label"] = "爬虫离线"
        status["profile_state"] = "offline"
    status["current_profile"] = current_profile
    status["app_online"] = bool(manager.active_connections) if app_online is None else bool(app_online)
    status["cookie_pool"] = database.get_cookie_pool_stats()
    status["watchdog"] = service_watchdog.get_watchdog_status()
    return status


@app.get("/api/watchdog/status")
async def api_watchdog_status():
    return {"status": "success", "data": service_watchdog.get_watchdog_status()}


@app.get("/api/launch_intent")
def api_launch_intent(launch_id: str = "", reader: str = ""):
    """浏览器扩展冷启动后拉取本次 Profile 的真实启动 URL。

    profile_launcher.launch_profile 走的是 about:blank 命令行（避免 Chromium
    session restore 复现双标签 bug），真实搜索 URL 通过这个接口下发给扩展，
    由扩展执行 chrome.tabs.update 完成跳转 + 关闭多余 about:blank 标签。
    """
    source = (reader or "unknown").strip()[:40]
    if not launch_id:
        return {"status": "empty", "data": None}
    intent = launch_intents.get(launch_id, reader=source)
    if not intent:
        if launch_id:
            logging.warning("launch_intent miss launch_id=%s reader=%s", launch_id, source)
        return {"status": "empty", "data": None}
    response_intent = dict(intent)
    if source == "background":
        response_intent["auth_token"] = runtime_auth.master_token()
    return {"status": "success", "data": response_intent}


@app.get("/api/auth/pairing")
def api_auth_pairing():
    return {"status": "success", "data": runtime_auth.pairing_snapshot()}


@app.post("/api/auth/pair")
def api_auth_pair(payload: AuthPairPayload, request: Request):
    remote = request.client.host if request.client else "unknown"
    try:
        token = runtime_auth.issue_client_token(payload.code, payload.label, remote)
    except PermissionError as exc:
        raise HTTPException(status_code=429, detail="配对尝试过多，请稍后重试") from exc
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="配对码无效或已过期") from exc
    return {"status": "success", "data": {"access_token": token, "token_type": "bearer"}}


@app.post("/api/launch_intent/ack")
def api_launch_intent_ack(payload: LaunchIntentAckPayload):
    removed = launch_intents.ack(
        payload.launch_id,
        profile_id=payload.profile_id,
        profile_dir=payload.profile_dir,
        reason=payload.reason or "ack",
    )
    return {"status": "success", "removed": removed}


@app.get("/api/launch_intent/diagnostics")
def api_launch_intent_diagnostics():
    return {"status": "success", "data": launch_intents.diagnostics()}


@app.get("/launch/{launch_id}", response_class=HTMLResponse)
async def launch_placeholder(launch_id: str):
    """本地启动占位页。浏览器扩展会读取 URL 中的 launch_id 并跳转到真实目标。"""
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", launch_id or "")
    return (
        "<!doctype html><meta charset='utf-8'>"
        "<title>Xianyu Hunter Launch</title>"
        "<style>"
        "html,body{height:100%;margin:0;background:#fff;color:#111827;font-family:Arial,'Microsoft YaHei',sans-serif;}"
        "body{display:flex;align-items:center;justify-content:center;}"
        "#msg{font-size:14px;color:#6b7280;}"
        "</style>"
        f"<body data-launch-id='{safe_id}'><div id='msg'>正在打开监控页面...</div>"
        "<script>"
        "(function(){"
        f"const launchId='{safe_id}';"
        "let attempts=0;"
        "const msg=document.getElementById('msg');"
        "async function tick(){"
        " attempts++;"
        " try{"
        "  const r=await fetch('/api/launch_intent?launch_id='+encodeURIComponent(launchId)+'&reader=placeholder',{cache:'no-store'});"
        "  const j=await r.json();"
        "  if(j&&j.status==='success'&&j.data&&j.data.url){"
        "   location.replace(j.data.url);"
        "   return;"
        "  }"
        " }catch(e){}"
        " if(msg&&attempts>8)msg.textContent='正在恢复启动页面，请稍候...';"
        " if(attempts<90)setTimeout(tick,Math.min(500+attempts*80,2000));"
        " else if(msg)msg.textContent='启动页面恢复超时，请刷新当前页。';"
        "}"
        "tick();"
        "})();"
        "</script></body>"
    )


async def replay_pending_notifications(websocket: WebSocket):
    try:
        pending_notifications = await asyncio.to_thread(database.get_pending_notifications)
        for record in pending_notifications:
            sent = await manager.send_to(websocket, record["payload"])
            if not sent:
                break
            await asyncio.sleep(0.02)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logging.warning("待补发通知回放失败，已跳过: %s", exc)


def is_trusted_goofish_url(raw_url: str) -> bool:
    try:
        parsed = urlparse(raw_url or "")
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    # 只信任 goofish 系子域：监控正常会跳到 s.goofish.com、h5.m.goofish.com 等。
    # 之前严格匹配 {www.goofish.com, goofish.com} 会把这些 READY 误判成
    # ERROR|untrusted_ready_url，导致 lease 不续约 / handoff 不 mark ready。
    return host == "goofish.com" or host.endswith(".goofish.com")


def is_monitor_ready_url(raw_url: str) -> bool:
    try:
        parsed = urlparse(raw_url or "")
    except Exception:
        return False
    if not is_trusted_goofish_url(raw_url):
        return False
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if "passport" in host:
        return False
    if re.search(r"(?:^|[./_-])(login|member|auth|passport|punish|captcha|verify|security|risk)(?:[./?&=_-]|$)", host + "/" + path):
        return False
    return True


WEAK_READY_HEARTBEAT_STATES = {"normal", "loading", "unknown_login_state"}
WAITING_LOGIN_STATES = {
    "quick_login_clicked",
    "quick_login_available",
    "qr_login_required",
    "login_modal_detected",
    "login_required",
}


def build_account_checkin_result(page_state: str, url: str, title: str, script_version: str) -> str:
    if page_state == "normal_or_logged_in" and is_monitor_ready_url(url):
        return f"READY|normal|{title}|{script_version}"
    if page_state in WEAK_READY_HEARTBEAT_STATES and is_monitor_ready_url(url):
        return f"READY|normal|{title}|{script_version}"
    if page_state == "normal_or_logged_in":
        return f"ERROR|untrusted_ready_url|{title}|{script_version}"
    if page_state in {"risk_or_captcha", "blocked"}:
        return f"RISK|{page_state}|{title}|{script_version}"
    if page_state == "abnormal_login_redirect":
        return f"ERROR|{page_state}|{title}|{script_version}"
    if page_state in WAITING_LOGIN_STATES:
        return f"WAITING_LOGIN|{page_state}|{title}|{script_version}"
    return f"ERROR|{page_state}|{title}|{script_version}"


def sync_account_status_from_checkin(
    profile: dict,
    result: str,
    current_status: str,
    state_age_seconds: int = 0,
) -> str:
    cookie_id = int(profile["id"])
    if result.startswith("READY|"):
        if current_status != "正常":
            database.update_cookie_status(cookie_id, "正常")
        return "正常"
    if result.startswith("RISK|"):
        if current_status != "风控冷却中":
            cooling_minutes = int(database.get_state("cookie_cooling_minutes") or 30)
            recovery_time = database.now_beijing() + timedelta(minutes=cooling_minutes)
            database.update_cookie_status(
                cookie_id,
                "风控冷却中",
                recovery_time.strftime("%Y-%m-%d %H:%M:%S"),
            )
        return "风控冷却中"
    if result.startswith("WAITING_LOGIN|"):
        # 登录弹窗和快速进入页面是正常的短暂交接态，不能立即清租约并标记失效。
        # 超过宽限期仍未恢复才进入失效态，避免 watchdog 与交接流程抢占账号。
        if int(state_age_seconds or 0) < PROFILE_LOGIN_GRACE_SECONDS:
            return current_status
        if current_status != "已失效":
            database.update_cookie_status(cookie_id, "已失效")
        return "已失效"
    if result.startswith("ERROR|"):
        if current_status != "已失效":
            database.update_cookie_status(cookie_id, "已失效")
        return "已失效"
    return current_status


@app.post("/api/sync_state")
async def api_sync_state(payload: SyncPayload):
    require_admin_token(payload.auth_token)
    crawler_status["last_heartbeat"] = time.time()
    crawler_status["status"] = "online"
    crawler_status["runtime_state"] = payload.state
    crawler_status["keyword"] = payload.keyword
    crawler_status["time_left"] = payload.time_left
    crawler_status["message"] = payload.message
    crawler_status["sleep_type"] = payload.sleep_type
    crawler_status["poll_min"] = payload.poll_min
    crawler_status["poll_max"] = payload.poll_max
    crawler_status["rest_time"] = payload.rest_time
    crawler_status["next_index"] = payload.next_index
    crawler_status["total_tasks"] = payload.total_tasks
    crawler_status["updated_at"] = time.time()

    await manager.broadcast(
        {
            "action": "crawler_sync",
            "state": payload.state,
            "keyword": payload.keyword,
            "time_left": payload.time_left,
            "message": payload.message,
            "sleep_type": payload.sleep_type,
            "poll_min": payload.poll_min,
            "poll_max": payload.poll_max,
            "rest_time": payload.rest_time,
            "next_index": payload.next_index,
            "total_tasks": payload.total_tasks,
        }
    )
    return {"status": "success"}


@app.post("/api/alert")
async def api_alert(payload: AlertPayload):
    require_admin_token(payload.auth_token)

    alert_type = str(payload.type or "").strip()
    if alert_type in {
        "RENDER_BLANK_RECOVERED",
        "RENDER_BLANK_FAILED",
        "RENDER_BLANK_UNAVAILABLE",
        "DOM_BLANK_RECOVERY",
    }:
        level = "ERROR" if alert_type == "RENDER_BLANK_FAILED" else "WARNING"
        await asyncio.to_thread(
            database.add_audit_log,
            level,
            f"浏览器白屏自愈 [{alert_type}]: {payload.reason}",
        )
        logging.warning("[白屏自愈] %s - %s url=%s", alert_type, payload.reason, payload.url)
        return {"status": "success"}

    await asyncio.to_thread(
        database.add_audit_log,
        "WARNING", f"前端风控警报 [{payload.type}]: {payload.reason}"
    )
    logging.warning("[风控警报] %s - %s", payload.type, payload.reason)

    if payload.type == "API_WAF_BLOCK":
        recent_profile = await asyncio.to_thread(
            database.get_recent_profile_activity,
            max_age_seconds=PROFILE_ACTIVITY_MAX_AGE_SECONDS,
        )
        if payload.reason != "FAIL_SYS_USER_VALIDATE" or not is_trusted_goofish_url(payload.url):
            raise HTTPException(status_code=400, detail="无效的熔断证据")
        if not recent_profile:
            raise HTTPException(status_code=409, detail="没有近期 Profile 心跳，拒绝触发全局熔断")
        fuse_until = time.time() + 7200
        await asyncio.to_thread(database.set_state, "fuse_until", str(fuse_until))
        await asyncio.to_thread(
            database.add_audit_log,
            "ERROR",
            "触发 2 小时熔断保护，暂停接收该节点的数据。",
        )
        logging.error("触发熔断保护，系统已暂时冻结数据接收。")
        await manager.broadcast(
            {
                "action": "fuse_alert",
                "msg": "节点触发深层风控，已执行 2 小时保护性熔断。",
            }
        )

    return {"status": "success"}


@app.post("/api/report_captcha")
async def api_report_captcha(payload: CaptchaPayload):
    require_admin_token(payload.auth_token)
    captcha_state["is_waiting"] = True
    captcha_state["image_base64"] = payload.image_base64
    captcha_state["result"] = None
    captcha_state["cancelled"] = False
    await manager.broadcast(
        {"action": "captcha_required", "image_base64": payload.image_base64}
    )
    await asyncio.to_thread(database.add_audit_log, "INFO", "验证码图片已推送到 App，等待人工处理。")
    return {"status": "success"}


@app.get("/api/get_captcha_result")
async def api_get_captcha_result():
    if captcha_state.get("cancelled"):
        captcha_state["cancelled"] = False
        captcha_state["result"] = None
        captcha_state["is_waiting"] = False
        return {"status": "cancelled"}
    if captcha_state["result"]:
        result = captcha_state["result"]
        captcha_state["result"] = None
        captcha_state["is_waiting"] = False
        return {"status": "solved", "x": result["x"], "y": result["y"]}
    return {"status": "waiting"}


@app.post("/api/captcha/cancel")
async def api_cancel_captcha(payload: CaptchaCancelPayload):
    _optional_admin_token(payload.auth_token)
    captcha_state["cancelled"] = True
    captcha_state["result"] = None
    captcha_state["is_waiting"] = False
    await asyncio.to_thread(database.add_audit_log, "INFO", "验证码处理已由 App 取消。")
    return {"status": "success", "data": {"cancelled": True}}


@app.post("/api/clear_cache")
async def api_clear_cache():
    await asyncio.to_thread(database.clear_seen_items)
    cleared_notifications = await asyncio.to_thread(database.clear_pending_notifications)
    recent_push_cache.clear()
    await asyncio.to_thread(database.add_audit_log, "INFO", "执行了商品缓存清理。")
    logging.info(
        "商品缓存已清空，推送补发队列已清空 %s 条。", cleared_notifications
    )
    return {
        "status": "success",
        "msg": "商品缓存和推送记忆已清空，后续商品会重新进入扫描和推送流程。",
        "data": {"cleared_notifications": cleared_notifications},
    }


@app.post("/api/profiles/compact")
def api_compact_profiles(payload: ProfileCacheCompactPayload):
    require_admin_token(payload.auth_token)
    profile_dir = (payload.profile_dir or "").strip()
    if profile_dir:
        data = profile_launcher.compact_profile_cache(
            profile_dir,
            include_external=payload.include_external,
        )
    else:
        data = profile_launcher.compact_all_profile_caches(
            include_external=payload.include_external,
        )
    freed_bytes = int(data.get("freed_bytes") or 0)
    database.add_audit_log("INFO", f"执行了浏览器 Profile 缓存瘦身，释放 {freed_bytes} 字节。")
    logging.info("Profile cache compact finished: %s", data)
    return {"status": "success", "data": data}


@app.post("/api/heartbeat")
async def receive_heartbeat():
    crawler_status["last_heartbeat"] = time.time()
    crawler_status["status"] = "online"
    return {"status": "ok"}


@app.get("/api/system_status")
async def api_get_system_status():
    status = await asyncio.to_thread(get_crawler_status, bool(manager.active_connections))
    if safe_exit.is_exiting():
        status["safe_exiting"] = True
        status["safe_exit"] = safe_exit.status()
    return status


@app.post("/api/system/safe_exit")
def api_system_safe_exit(payload: SafeExitPayload):
    require_admin_token(payload.auth_token)
    result = safe_exit.schedule_safe_exit()
    return {"status": "success", "msg": "安全退出已开始", "data": result}


@app.get("/api/app_connection_history")
def api_get_app_connection_history(prefix: str = "", limit: int = 10):
    return {"status": "success", "data": database.get_app_connection_history(prefix, limit)}


@app.post("/api/app_connection_history")
def api_save_app_connection_history(payload: AppConnectionAddressPayload):
    saved = database.save_app_connection_address(payload.address, payload.normalized_url)
    return {"status": "success", "saved": saved}


@app.get("/api/overall_stats")
def api_get_overall_stats():
    return {"status": "success", "data": database.get_overall_stats()}


@app.get("/api/search_history")
def api_get_search_history(limit: int = 50, keyword: str | None = None):
    return {"status": "success", "data": database.get_search_history(limit, keyword)}


@app.delete("/api/search_history")
def api_clear_search_history():
    database.clear_search_history()
    return {"status": "success"}


@app.get("/api/popular_keywords")
def api_get_popular_keywords(limit: int = 10):
    return {"status": "success", "data": database.get_popular_keywords(limit)}


@app.post("/api/upload_item")
async def receive_item(payload: ScrapePayload):
    require_admin_token(payload.auth_token)
    if not crawler_running["enabled"]:
        return {"status": "paused", "msg": "爬虫已暂停"}

    fuse_until = float(await asyncio.to_thread(database.get_state, "fuse_until") or 0)
    if time.time() < fuse_until:
        return {"status": "fused"}

    crawler_status["last_heartbeat"] = time.time()
    crawler_status["status"] = "online"

    raw_item_id = payload.item_data.item_id
    item_key = normalize_item_id(raw_item_id)
    if not item_key:
        logging.warning("收到缺少 item_id 的商品，已拒绝: %s", payload.item_data.title[:30])
        return {"status": "bad_item_id"}

    # 后续链路统一使用清洗后的 item_key，同一商品的不同 URL 形态会落到同一个键上。
    payload.item_data.item_id = item_key
    async with item_process_locks.hold(item_key):
        now = time.time()

        if _record_throttled(last_search_log, payload.keyword, now, 60):
            await asyncio.to_thread(database.add_search_history, payload.keyword, 0, 1)

        rules = await asyncio.to_thread(database.get_all_rules)
        current_rule = next(
            (rule for rule in rules if rule["keyword"] == payload.keyword), None
        )
        if not current_rule:
            return {"status": "no_rule"}

        is_match, reason = filter_engine(payload.item_data, current_rule)
        safe_image_url = normalize_item_image_url(payload.item_data.image_url)
        current_time = database.now_beijing_time_str()
        rule_seen_key = build_rule_item_seen_key(payload.keyword, item_key, current_rule)
        notification_key = database.build_keyword_item_seen_key(payload.keyword, item_key)
        if is_recent_push_duplicate(notification_key, now):
            return {"status": "duplicate_recent"}

        visual_config = current_rule.get("visual") or {}
        should_use_visual = bool(visual_config.get("enabled") and visual_config.get("has_image"))
        if is_match and should_use_visual:
            if is_fallback_item_image_url(safe_image_url):
                visual_result = visual_matcher.VisualFilterResult(
                    required=False,
                    matched=True,
                    reason="item_image_missing",
                    model_ready=False,
                    fail_open=True,
                    image_count=int(visual_config.get("image_count") or 0),
                    detail="商品预览图缺失或为占位图，按关键词和价格放过",
                )
            else:
                visual_result = await visual_matcher.evaluate_item_visual_async(safe_image_url, current_rule)
            await asyncio.to_thread(
                database.add_visual_match_log,
                keyword=payload.keyword,
                item_id=item_key,
                title=payload.item_data.title,
                price=payload.item_data.price,
                image_url=safe_image_url,
                rule_has_image=bool(visual_config.get("has_image")),
                visual_enabled=bool(visual_config.get("enabled")),
                required=visual_result.required,
                matched=visual_result.matched,
                fail_open=visual_result.fail_open,
                model_ready=visual_result.model_ready,
                model_key=visual_result.model_key,
                reason=visual_result.reason,
                score=visual_result.score,
                threshold=visual_result.threshold,
                image_count=visual_result.image_count,
                compared_count=visual_result.compared_count,
                best_ref_image_id=visual_result.best_ref_image_id,
                duration_ms=visual_result.duration_ms,
                cache_hit=visual_result.cache_hit,
                detail=visual_result.detail,
            )
            await asyncio.to_thread(visual_matcher.prune_persistent_caches)
            await admin_manager.broadcast(
                {
                    "action": "visual_log",
                    "created_at": database.now_beijing_str(),
                    "keyword": payload.keyword,
                    "item_id": item_key,
                    "title": payload.item_data.title,
                    "price": payload.item_data.price,
                    "image_url": safe_image_url,
                    "required": visual_result.required,
                    "matched": visual_result.matched,
                    "fail_open": visual_result.fail_open,
                    "model_ready": visual_result.model_ready,
                    "reason": visual_result.reason,
                    "score": visual_result.score,
                    "threshold": visual_result.threshold,
                    "image_count": visual_result.image_count,
                    "compared_count": visual_result.compared_count,
                    "best_ref_image_id": visual_result.best_ref_image_id,
                    "duration_ms": visual_result.duration_ms,
                    "cache_hit": visual_result.cache_hit,
                }
            )
            if visual_result.fail_open:
                log_info_throttled(
                    f"visual_fail_open:{payload.keyword}:{visual_result.reason}",
                    60,
                    "视觉识别放过 keyword=%s item_id=%s reason=%s duration_ms=%s",
                    payload.keyword,
                    item_key,
                    visual_result.reason,
                    visual_result.duration_ms,
                )
            if visual_result.required:
                if visual_result.matched:
                    if visual_result.score is not None:
                        reason = f"{reason} + 图片相似 {visual_result.score:.2f}"
                    else:
                        reason = f"{reason} + 图片相似"
                else:
                    is_match = False
                    reason = visual_result.reason

        push_msg = {
            "action": "new_item",
            "data": {
                "item_id": item_key,
                "title": payload.item_data.title,
                "price": payload.item_data.price,
                "image_url": safe_image_url,
                "want_count": payload.item_data.want_count,
                "jump_url_buy": f"fleamarket://item?id={item_key}",
            },
        } if is_match else None
        processing = await asyncio.to_thread(
            database.commit_item_processing,
            rule_seen_key=rule_seen_key,
            title=payload.item_data.title,
            price=payload.item_data.price,
            keyword=payload.keyword,
            is_match=is_match,
            notification_key=notification_key,
            notification_payload=push_msg,
        )
        if processing.get("status") == "duplicate_seen":
            return {"status": "ignored"}
        if processing.get("status") == "duplicate_pushed":
            return {"status": "duplicate_pushed"}

        if is_match:
            push_msg = {
                **(push_msg or {}),
            }

            # 广播前先写入短时推送状态，瞬时重试会被同一个 item_key 吸收。
            remember_recent_push(notification_key, now)
            notification_id = int(processing.get("notification_id") or 0)
            if not notification_id:
                logging.error("商品已提交但通知 ID 缺失 item=%s keyword=%s", item_key, payload.keyword)
                return {"status": "notification_commit_failed"}
            push_msg["notification_id"] = notification_id
            await manager.broadcast(push_msg)
            await admin_manager.broadcast(
                {
                    "time": current_time,
                    "level": "success",
                    "reason": reason,
                    "title": payload.item_data.title,
                    "price": payload.item_data.price,
                }
            )
            await manager.broadcast(
                {
                    "action": "admin_log",
                    "time": current_time,
                    "level": "success",
                    "reason": reason,
                    "title": payload.item_data.title,
                    "price": payload.item_data.price,
                }
            )
            logging.info(
                "[推送] item=%s (%s) %.2f - %s",
                item_key,
                reason,
                payload.item_data.price,
                payload.item_data.title,
            )
            return {"status": "success"}

        await admin_manager.broadcast(
            {
                "time": current_time,
                "level": "warning",
                "reason": reason,
                "title": payload.item_data.title,
                "price": payload.item_data.price,
            }
        )
        await manager.broadcast(
            {
                "action": "admin_log",
                "time": current_time,
                "level": "warning",
                "reason": reason,
                "title": payload.item_data.title,
                "price": payload.item_data.price,
            }
        )
        log_info_throttled(
            f"filtered:{payload.keyword}:{reason}",
            30,
            "[过滤] item=%s %s: %.2f - %s",
            item_key,
            reason,
            payload.item_data.price,
            payload.item_data.title[:15],
        )
        return {"status": "filtered"}


@app.post("/api/crawler_control")
async def api_crawler_control(payload: CrawlerControlPayload):
    require_admin_token(payload.auth_token)

    if payload.action == "stop":
        await set_crawler_enabled(False)
        crawler_status["runtime_state"] = "stopped"
        crawler_status["time_left"] = 0
        crawler_status["message"] = "爬虫已停止，等待启动指令"
        crawler_status["updated_at"] = time.time()
        await asyncio.to_thread(database.add_audit_log, "INFO", "爬虫已被手动停止")
        runtime_status = await asyncio.to_thread(get_crawler_status, bool(manager.active_connections))
        status_payload = {
            "action": "crawler_status",
            "enabled": False,
            "message": crawler_status["message"],
            "current_profile": runtime_status.get("current_profile"),
            "cookie_pool": runtime_status.get("cookie_pool"),
        }
        sync_payload = {
            "action": "crawler_sync",
            "state": "stopped",
            "keyword": "",
            "time_left": 0,
            "message": crawler_status["message"],
            "sleep_type": "manual_stop",
        }
        await manager.broadcast(status_payload)
        await manager.broadcast(sync_payload)
        await admin_manager.broadcast(status_payload)
        response_data = {
            "enabled": False,
            "msg": "爬虫已停止",
            "runtime": runtime_status,
        }
        return {
            "status": "success",
            "enabled": False,
            "msg": "爬虫已停止",
            "data": response_data,
        }

    if payload.action == "start":
        await set_crawler_enabled(True)
        crawler_status["runtime_state"] = "starting"
        crawler_status["time_left"] = 0
        crawler_status["message"] = "爬虫已启动，等待节点恢复扫描"
        crawler_status["updated_at"] = time.time()
        await asyncio.to_thread(database.add_audit_log, "INFO", "爬虫已被手动启动")
        runtime_status = await asyncio.to_thread(get_crawler_status, bool(manager.active_connections))
        status_payload = {
            "action": "crawler_status",
            "enabled": True,
            "message": crawler_status["message"],
            "current_profile": runtime_status.get("current_profile"),
            "cookie_pool": runtime_status.get("cookie_pool"),
        }
        sync_payload = {
            "action": "crawler_sync",
            "state": "starting",
            "keyword": "",
            "time_left": 0,
            "message": crawler_status["message"],
            "sleep_type": "manual_start",
        }
        await manager.broadcast(status_payload)
        await manager.broadcast(sync_payload)
        await admin_manager.broadcast(status_payload)
        response_data = {
            "enabled": True,
            "msg": "爬虫已启动",
            "runtime": runtime_status,
        }
        return {
            "status": "success",
            "enabled": True,
            "msg": "爬虫已启动",
            "data": response_data,
        }

    raise HTTPException(status_code=400, detail="无效操作")


@app.get("/", response_class=HTMLResponse)
def get_admin_page(request: Request):
    remote = request.client.host if request.client else ""
    if remote not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        raise HTTPException(status_code=403, detail="管理后台仅允许在本机打开")
    admin_html = admin_html_file()
    if not admin_html.exists():
        return "<h1>admin.html Not Found</h1>"
    content = admin_html.read_text(encoding="utf-8").replace(
        "__HUNTER_AUTH_TOKEN__",
        runtime_auth.master_token(),
    )
    return HTMLResponse(content=content)


@app.get("/api/rules")
def api_get_rules():
    try:
        all_rules = database.get_all_rules()
        clean_rules = []
        visual_status = visual_matcher.model_status(load_session=False)

        for rule in all_rules:
            keyword = (rule.get("keyword") or "").strip()
            if not keyword:
                continue
            rule["keyword"] = keyword
            if isinstance(rule.get("visual"), dict):
                rule["visual"] = _format_rule_visual_data(keyword, rule["visual"], visual_status)
            clean_rules.append(rule)

        return {"status": "success", "data": clean_rules}
    except Exception as exc:
        logging.exception("读取规则失败: %s", exc)
        raise HTTPException(status_code=500, detail="读取规则失败，请稍后重试") from exc


@app.get("/hunter.user.js")
def get_userscript():
    userscript_path = userscript_file()
    return FileResponse(userscript_path, media_type="application/javascript")


def _find_rule(keyword: str) -> dict | None:
    clean = (keyword or "").strip()
    if not clean:
        return None
    for rule in database.get_all_rules():
        if str(rule.get("keyword") or "").strip() == clean:
            return rule
    return None


def _decode_image_base64(raw: str) -> bytes:
    text = (raw or "").strip()
    if "," in text and text.lower().startswith("data:"):
        text = text.split(",", 1)[1]
    try:
        data = base64.b64decode(text, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="图片 base64 无效") from exc
    if not data:
        raise HTTPException(status_code=400, detail="图片为空")
    if len(data) > visual_matcher.MAX_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="图片过大")
    return data


def _optional_admin_token(auth_token: str = "") -> None:
    token = str(auth_token or "").strip()
    if token:
        require_admin_token(token)


def _rule_visual_image_url(keyword: str, visual: dict | None = None, image: dict | None = None) -> str:
    current = image if image is not None else (visual if visual is not None else database.get_rule_visual_ref(keyword))
    if not current or not current.get("image_path"):
        return ""
    stamp = quote(str(current.get("updated_at") or database.now_beijing_str()), safe="")
    image_id = int(current.get("id") or 0)
    if image_id > 0:
        return f"/api/rules/{quote(str(keyword or ''), safe='')}/visual_images/{image_id}?ts={stamp}"
    return f"/api/rules/{quote(str(keyword or ''), safe='')}/visual_image?ts={stamp}"


def _visual_status_text(status_code: str, reason: str = "") -> str:
    if status_code == "no_image":
        return "未配置图片"
    if status_code == "disabled":
        return "图片识别未启用"
    if status_code == "effective":
        return "图片识别生效中"
    if status_code == "circuit_open":
        return "图片识别临时降级"
    if reason.startswith("missing_dependencies"):
        return "缺少推理依赖"
    if reason == "not_validated":
        return "图片已配置，模型待验证"
    if status_code == "local_model_detected":
        return "模型文件已识别，等待配置生效"
    if status_code == "model_file_incomplete":
        return "模型文件不完整，需要重新配置"
    if reason == "no_enabled_model":
        return "模型未配置"
    if reason in {"hardware_too_low", "visual_disabled"} or "hardware_too_low" in reason:
        return "机器配置过低，图片识别已关闭"
    if "model file not found" in reason:
        return "模型文件不存在"
    return "图片已配置，模型未就绪"


def _format_rule_visual_data(
    keyword: str,
    visual: dict | None,
    visual_status: dict | None = None,
) -> dict:
    data = dict(visual or {})
    data.setdefault("keyword", keyword)
    data.setdefault("enabled", False)
    data.setdefault("image_path", "")
    data.setdefault("image_hash", "")
    data.setdefault("content_hash", "")
    data.setdefault("model_key", "")
    data.setdefault("threshold", 0.79)
    data.setdefault("updated_at", "")
    raw_images = data.get("images") if isinstance(data.get("images"), list) else []
    images = []
    for image in raw_images:
        if not isinstance(image, dict):
            continue
        item = dict(image)
        resolved_path = database.resolve_rule_visual_image_path(str(item.get("image_path") or ""))
        if not resolved_path:
            continue
        item["image_path"] = str(resolved_path)
        item["image_url"] = _rule_visual_image_url(keyword, data, item)
        item["embedding_ready"] = bool(item.get("embedding_json") and item.get("model_key"))
        images.append(item)
    legacy_path = database.resolve_rule_visual_image_path(str(data.get("image_path") or ""))
    if not images and legacy_path:
        data["image_path"] = str(legacy_path)
        images = [{
            "id": 0,
            "keyword": keyword,
            "image_path": str(legacy_path),
            "image_hash": data.get("image_hash", ""),
            "content_hash": data.get("content_hash", ""),
            "embedding_json": data.get("embedding_json", ""),
            "model_key": data.get("model_key", ""),
            "sort_order": 0,
            "updated_at": data.get("updated_at", ""),
            "image_url": _rule_visual_image_url(keyword, data),
            "embedding_ready": bool(data.get("embedding_json") and data.get("model_key")),
        }]
    data["images"] = images
    data["image_count"] = len(images)
    data["max_images"] = database.RULE_VISUAL_MAX_IMAGES
    data["has_image"] = bool(images)
    data["should_use_visual"] = bool(data.get("enabled") and data.get("has_image"))
    if images:
        first = images[0]
        data["image_path"] = first.get("image_path", "")
        data["image_hash"] = first.get("image_hash", "")
        data["content_hash"] = first.get("content_hash", "")
        data["embedding_json"] = first.get("embedding_json", "")
        data["model_key"] = first.get("model_key", "")
        data["image_url"] = first.get("image_url", "")
    else:
        data["image_url"] = ""
    if visual_status is None:
        return data

    model = visual_status.get("model") or {}
    policy = visual_status.get("policy") or {}
    reason = str(visual_status.get("reason") or "")
    model_ready = bool(visual_status.get("ready"))
    target_model = visual_status.get("target_model") or {}
    configured_model = bool(visual_status.get("configured") or model)
    detected_local_model = bool(visual_status.get("detected_local_model") or target_model.get("valid"))
    circuit = visual_matcher.circuit_diagnostics()
    effective = False
    if not data["has_image"]:
        status_code = "no_image"
    elif not data.get("enabled"):
        status_code = "disabled"
    elif circuit.get("open"):
        status_code = "circuit_open"
    elif model_ready:
        status_code = "effective"
        effective = True
    elif reason == "not_validated":
        status_code = "not_validated"
    elif not configured_model and detected_local_model:
        status_code = "local_model_detected"
    elif not configured_model and target_model.get("exists"):
        status_code = "model_file_incomplete"
    else:
        status_code = reason or "model_not_ready"

    data["model_ready"] = model_ready
    data["model_reason"] = reason
    data["model_validated"] = bool(visual_status.get("validated"))
    data["model_validation"] = visual_status.get("validation")
    data["active_model_key"] = model.get("model_key", "") if isinstance(model, dict) else ""
    data["detected_local_model"] = detected_local_model
    data["target_model"] = target_model
    data["policy_profile"] = policy.get("profile", "") if isinstance(policy, dict) else ""
    data["circuit_open"] = bool(circuit.get("open"))
    data["circuit_remaining_seconds"] = int(circuit.get("remaining_seconds") or 0)
    data["effective"] = effective
    data["status_code"] = status_code
    data["status_text"] = _visual_status_text(status_code, reason)
    return data


def _read_rule_visual_image_path(keyword: str, image_id: int | None = None) -> Path:
    if image_id is not None:
        visual = database.get_rule_visual_image(keyword, image_id)
    else:
        visual = database.get_rule_visual_ref(keyword)
    if not visual or not visual.get("image_path"):
        raise HTTPException(status_code=404, detail="规则图片不存在")
    target = database.resolve_rule_visual_image_path(str(visual.get("image_path") or ""))
    if not target:
        raise HTTPException(status_code=404, detail="规则图片不存在")
    return target


def _precompute_rule_visual_embedding(keyword: str) -> None:
    try:
        refreshed = _find_rule(keyword)
        if not refreshed:
            return
        visual_matcher.reconcile_visual_model_config(force=False)
        status = visual_matcher.model_status()
        if status.get("ready"):
            visual_matcher.ensure_rule_embeddings(refreshed, status["model"])
    except Exception:
        logging.exception("规则图片 embedding 后台预计算失败 keyword=%s", keyword)


async def _validate_visual_model_background(config: dict) -> None:
    try:
        status = await asyncio.to_thread(visual_matcher.model_status, config, validate=True)
        logging.info(
            "visual model healthcheck completed: ready=%s reason=%s",
            status.get("ready"),
            status.get("reason"),
        )
    except Exception:
        logging.exception("visual model background healthcheck failed")
    finally:
        await manager.broadcast({"action": "rules_updated"})
        await admin_manager.broadcast({"action": "rules_updated"})


def _maybe_schedule_visual_validation(
    status: dict,
    background_tasks: BackgroundTasks,
) -> None:
    if status.get("reason") != "not_validated" or not isinstance(status.get("model"), dict):
        return
    model = status["model"]
    key = "|".join(
        [
            str(model.get("model_key") or ""),
            str(model.get("model_path") or ""),
            str(model.get("input_size") or ""),
            str(model.get("max_threads") or ""),
        ]
    )
    now = time.time()
    if visual_validation_kick_state["key"] == key and now - float(visual_validation_kick_state["at"] or 0) < 30:
        return
    visual_validation_kick_state["key"] = key
    visual_validation_kick_state["at"] = now
    background_tasks.add_task(_validate_visual_model_background, model)


def _save_rule_visual_image_bytes_sync(
    keyword: str,
    image_data: bytes,
    *,
    enabled: bool,
    threshold: float,
    source: str,
    replace_existing: bool = False,
    replace_first: bool = False,
    sort_order: int | None = None,
    background_tasks: BackgroundTasks | None = None,
    schedule_precompute: bool = True,
) -> dict:
    rule = _find_rule(keyword)
    if not rule:
        raise HTTPException(status_code=404, detail="规则不存在")
    if not image_data:
        raise HTTPException(status_code=400, detail="图片为空")
    if len(image_data) > visual_matcher.MAX_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="图片过大")
    if not replace_existing and not replace_first and len(database.get_rule_visual_images(keyword)) >= database.RULE_VISUAL_MAX_IMAGES:
        raise HTTPException(status_code=400, detail=f"每个规则最多上传 {database.RULE_VISUAL_MAX_IMAGES} 张图片")
    try:
        image_info = visual_matcher.save_rule_image(keyword, image_data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    existing_images_before = database.get_rule_visual_images(keyword) if replace_first or sort_order is not None else []
    removed_images: list[dict] = []
    if replace_existing:
        removed_images = database.delete_rule_visual_images(keyword)
    database.upsert_rule_visual_ref(
        keyword,
        enabled=enabled,
        image_path="",
        image_hash="",
        embedding_json="",
        model_key="",
        threshold=threshold,
    )
    try:
        saved_image = database.add_rule_visual_image(
            keyword,
            image_path=image_info["image_path"],
            image_hash=image_info["image_hash"],
            content_hash=image_info.get("content_hash", ""),
            sort_order=sort_order,
            allow_overwrite=replace_existing or replace_first,
        )
    except ValueError as exc:
        with contextlib.suppress(Exception):
            visual_matcher.delete_rule_image(image_info["image_path"])
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if replace_first and existing_images_before:
        first_existing = existing_images_before[0]
        saved_image_id = int(saved_image.get("id") or 0)
        first_existing_id = int(first_existing.get("id") or 0)
        if saved_image_id != first_existing_id:
            current_images = database.get_rule_visual_images(keyword)
            ordered_ids = [saved_image_id]
            ordered_ids.extend(
                int(image.get("id") or 0)
                for image in current_images
                if int(image.get("id") or 0) not in {saved_image_id, first_existing_id}
            )
            database.reorder_rule_visual_images(keyword, ordered_ids)
            database.delete_rule_visual_image(keyword, first_existing_id)
            with contextlib.suppress(Exception):
                visual_matcher.delete_rule_image(str(first_existing.get("image_path") or ""))
    elif sort_order is not None and not replace_existing and not replace_first and not saved_image.get("duplicate"):
        ordered_ids = [int(saved_image.get("id") or 0)]
        ordered_ids.extend(
            int(image.get("id") or 0)
            for image in existing_images_before
            if int(image.get("id") or 0) not in ordered_ids
        )
        database.reorder_rule_visual_images(keyword, ordered_ids)
    if saved_image.get("duplicate") and saved_image.get("image_path") != image_info["image_path"]:
        with contextlib.suppress(Exception):
            visual_matcher.delete_rule_image(image_info["image_path"])
    for image in removed_images:
        if image.get("image_path") and image.get("image_path") != saved_image.get("image_path"):
            with contextlib.suppress(Exception):
                visual_matcher.delete_rule_image(image["image_path"])
    visual_matcher.clear_runtime_caches(include_session=False)
    if background_tasks is not None and schedule_precompute:
        background_tasks.add_task(_precompute_rule_visual_embedding, keyword)
    database.add_audit_log("INFO", f"规则 [{keyword}] 已上传图片识别参考图，来源={source}")
    visual = database.get_rule_visual_ref(keyword)
    return _format_rule_visual_data(keyword, visual)


async def _save_rule_visual_image_bytes(
    keyword: str,
    image_data: bytes,
    *,
    enabled: bool,
    threshold: float,
    source: str,
    replace_existing: bool = False,
    replace_first: bool = False,
    sort_order: int | None = None,
    background_tasks: BackgroundTasks | None = None,
    schedule_precompute: bool = True,
) -> dict:
    visual = await asyncio.to_thread(
        _save_rule_visual_image_bytes_sync,
        keyword,
        image_data,
        enabled=enabled,
        threshold=threshold,
        source=source,
        replace_existing=replace_existing,
        replace_first=replace_first,
        sort_order=sort_order,
        background_tasks=background_tasks,
        schedule_precompute=schedule_precompute,
    )
    await manager.broadcast({"action": "rules_updated"})
    await admin_manager.broadcast({"action": "rules_updated"})
    return visual


@app.post("/api/rules")
async def api_save_rule(rule: RuleConfig):
    # 关键词在后端再清洗一遍，空字符串不会进入规则表。
    clean_keyword = rule.keyword.strip()
    if not clean_keyword:
        raise HTTPException(status_code=400, detail="非法关键词：不能为空")

    rule.keyword = clean_keyword

    words_list = [word.strip() for word in rule.exclude_words.split(",") if word.strip()]
    await asyncio.to_thread(
        database.add_or_update_rule,
        rule.keyword, rule.min_price, rule.max_price, words_list, rule.match_mode
    )
    await asyncio.to_thread(
        database.add_audit_log,
        "INFO", f"部署了新规则: [{rule.keyword}] {rule.min_price}-{rule.max_price}"
    )
    await manager.broadcast({"action": "rules_updated"})
    await admin_manager.broadcast({"action": "rules_updated"})
    return {"status": "success"}


@app.delete("/api/rules/{keyword}")
async def api_delete_rule(keyword: str):
    existing_visual = await asyncio.to_thread(database.delete_rule, keyword)
    for image in (existing_visual or {}).get("images") or []:
        try:
            await asyncio.to_thread(visual_matcher.delete_rule_image, image.get("image_path", ""))
        except Exception:
            logging.exception("规则删除时清理图片失败 keyword=%s", keyword)
    if existing_visual and existing_visual.get("image_path") and not (existing_visual.get("images") or []):
        try:
            await asyncio.to_thread(visual_matcher.delete_rule_image, existing_visual["image_path"])
        except Exception:
            logging.exception("规则删除时清理旧图片失败 keyword=%s", keyword)
    await asyncio.to_thread(visual_matcher.clear_runtime_caches, include_session=False)
    await asyncio.to_thread(database.add_audit_log, "INFO", f"规则 [{keyword}] 已删除，并清理图片识别配置和记录")
    await manager.broadcast({"action": "rules_updated"})
    await admin_manager.broadcast({"action": "rules_updated"})
    return {"status": "success"}


@app.get("/api/rules/{keyword}/visual")
def api_get_rule_visual(keyword: str):
    if not _find_rule(keyword):
        raise HTTPException(status_code=404, detail="规则不存在")
    visual = database.get_rule_visual_ref(keyword)
    status = visual_matcher.model_status(load_session=False)
    return {
        "status": "success",
        "data": {
            "visual": _format_rule_visual_data(keyword, visual, status),
            "model_ready": bool(status.get("ready")),
            "active_model": status.get("model"),
            "model_reason": status.get("reason"),
            "model_validated": bool(status.get("validated")),
            "model_validation": status.get("validation"),
        },
    }


@app.get("/api/rules/visual_configs")
def api_get_rule_visual_configs():
    status = visual_matcher.model_status(load_session=False)
    rules = database.get_all_rules()
    return {
        "status": "success",
        "data": {
            "model_ready": bool(status.get("ready")),
            "active_model": status.get("model"),
            "model_reason": status.get("reason"),
            "model_validated": bool(status.get("validated")),
            "model_validation": status.get("validation"),
            "rules": [
                {
                    "keyword": rule.get("keyword", ""),
                    "visual": _format_rule_visual_data(rule.get("keyword", ""), rule.get("visual") or {}, status),
                }
                for rule in rules
            ],
        },
    }


@app.post("/api/rules/{keyword}/visual")
async def api_save_rule_visual(keyword: str, payload: RuleVisualConfigPayload):
    rule = await asyncio.to_thread(_find_rule, keyword)
    if not rule:
        raise HTTPException(status_code=404, detail="规则不存在")
    existing = await asyncio.to_thread(database.get_rule_visual_ref, keyword) or {}
    await asyncio.to_thread(
        database.upsert_rule_visual_ref,
        keyword,
        enabled=payload.enabled,
        image_path=existing.get("image_path", ""),
        image_hash=existing.get("image_hash", ""),
        embedding_json=existing.get("embedding_json", ""),
        model_key=existing.get("model_key", ""),
        threshold=payload.threshold,
    )
    await manager.broadcast({"action": "rules_updated"})
    await admin_manager.broadcast({"action": "rules_updated"})
    status = await asyncio.to_thread(visual_matcher.model_status, load_session=False)
    visual = await asyncio.to_thread(database.get_rule_visual_ref, keyword)
    return {"status": "success", "data": _format_rule_visual_data(keyword, visual, status)}


@app.post("/api/rules/{keyword}/visual_image")
async def api_upload_rule_visual_image(
    keyword: str,
    payload: RuleVisualImagePayload,
    background_tasks: BackgroundTasks,
):
    _optional_admin_token(payload.auth_token)
    data = await _save_rule_visual_image_bytes(
        keyword,
        await asyncio.to_thread(_decode_image_base64, payload.image_base64),
        enabled=payload.enabled,
        threshold=payload.threshold,
        source="base64",
        replace_existing=False,
        replace_first=True,
        sort_order=0,
        background_tasks=background_tasks,
    )
    return {"status": "success", "data": data}


@app.post("/api/rules/{keyword}/visual_image/upload")
async def api_upload_rule_visual_image_file(
    keyword: str,
    background_tasks: BackgroundTasks,
    image: UploadFile | None = File(default=None),
    file: UploadFile | None = File(default=None),
    enabled: bool = Form(default=True),
    threshold: float = Form(default=0.79),
    auth_token: str = Form(default=""),
):
    _optional_admin_token(auth_token)
    upload = image or file
    if upload is None:
        raise HTTPException(status_code=400, detail="请上传图片文件，字段名支持 image 或 file")
    if upload.content_type and not str(upload.content_type).lower().startswith("image/"):
        raise HTTPException(status_code=400, detail="上传文件不是图片")
    image_data = await upload.read(visual_matcher.MAX_IMAGE_BYTES + 1)
    data = await _save_rule_visual_image_bytes(
        keyword,
        image_data,
        enabled=enabled,
        threshold=threshold,
        source="multipart",
        replace_existing=False,
        replace_first=True,
        sort_order=0,
        background_tasks=background_tasks,
    )
    return {"status": "success", "data": data}


@app.get("/api/rules/{keyword}/visual_images")
def api_get_rule_visual_images(keyword: str):
    if not _find_rule(keyword):
        raise HTTPException(status_code=404, detail="规则不存在")
    status = visual_matcher.model_status(load_session=False)
    visual_ref = database.get_rule_visual_ref(keyword)
    visual = _format_rule_visual_data(keyword, visual_ref, status)
    return {"status": "success", "data": visual}


@app.post("/api/rules/{keyword}/visual_images/upload")
async def api_upload_rule_visual_images_file(
    keyword: str,
    background_tasks: BackgroundTasks,
    images: list[UploadFile] | None = File(default=None),
    image: list[UploadFile] | None = File(default=None),
    file: list[UploadFile] | None = File(default=None),
    enabled: bool = Form(default=True),
    threshold: float = Form(default=0.79),
    auth_token: str = Form(default=""),
):
    _optional_admin_token(auth_token)
    uploads = [item for group in (images, image, file) for item in (group or []) if item is not None]
    if not uploads:
        raise HTTPException(status_code=400, detail="请上传图片文件，字段名支持 images、image 或 file")
    results = []
    errors = []
    for index, upload in enumerate(uploads):
        try:
            if upload.content_type and not str(upload.content_type).lower().startswith("image/"):
                raise HTTPException(status_code=400, detail="上传文件不是图片")
            image_data = await upload.read(visual_matcher.MAX_IMAGE_BYTES + 1)
            data = await _save_rule_visual_image_bytes(
                keyword,
                image_data,
                enabled=enabled,
                threshold=threshold,
                source="multipart-multi",
                replace_existing=False,
                background_tasks=background_tasks,
                schedule_precompute=False,
            )
            results.append({"index": index, "filename": upload.filename or "", "visual": data})
        except HTTPException as exc:
            errors.append({"index": index, "filename": upload.filename or "", "error": exc.detail})
        except Exception as exc:
            logging.exception("规则多图上传失败 keyword=%s filename=%s", keyword, upload.filename)
            errors.append({"index": index, "filename": upload.filename or "", "error": str(exc)})
    if not results:
        detail = errors[0]["error"] if errors else "图片上传失败"
        raise HTTPException(status_code=400, detail=detail)
    background_tasks.add_task(_precompute_rule_visual_embedding, keyword)
    status = await asyncio.to_thread(visual_matcher.model_status, load_session=False)
    visual_ref = await asyncio.to_thread(database.get_rule_visual_ref, keyword)
    visual = _format_rule_visual_data(keyword, visual_ref, status)
    return {"status": "success", "data": visual, "results": results, "errors": errors}


@app.get("/api/rules/{keyword}/visual_images/{image_id}")
def api_get_rule_visual_image_by_id(keyword: str, image_id: int):
    if not _find_rule(keyword):
        raise HTTPException(status_code=404, detail="规则不存在")
    target = _read_rule_visual_image_path(keyword, image_id)
    return FileResponse(target, media_type="image/jpeg")


@app.delete("/api/rules/{keyword}/visual_images/{image_id}")
async def api_delete_rule_visual_image_by_id(keyword: str, image_id: int):
    if not await asyncio.to_thread(_find_rule, keyword):
        raise HTTPException(status_code=404, detail="规则不存在")
    existing = await asyncio.to_thread(database.delete_rule_visual_image, keyword, image_id)
    if not existing:
        raise HTTPException(status_code=404, detail="规则图片不存在")
    try:
        await asyncio.to_thread(visual_matcher.delete_rule_image, existing["image_path"])
    except Exception:
        logging.exception("规则图片文件删除失败 keyword=%s image_id=%s", keyword, image_id)
    await asyncio.to_thread(visual_matcher.clear_runtime_caches, include_session=False)
    await asyncio.to_thread(database.add_audit_log, "INFO", f"规则 [{keyword}] 已删除图片识别参考图 #{image_id}")
    await manager.broadcast({"action": "rules_updated"})
    await admin_manager.broadcast({"action": "rules_updated"})
    status = await asyncio.to_thread(visual_matcher.model_status, load_session=False)
    visual = await asyncio.to_thread(database.get_rule_visual_ref, keyword)
    return {"status": "success", "data": _format_rule_visual_data(keyword, visual, status)}


@app.delete("/api/rules/{keyword}/visual_images")
async def api_delete_rule_visual_images(keyword: str):
    if not await asyncio.to_thread(_find_rule, keyword):
        raise HTTPException(status_code=404, detail="规则不存在")
    existing_images = await asyncio.to_thread(database.delete_rule_visual_images, keyword)
    for image in existing_images:
        try:
            await asyncio.to_thread(visual_matcher.delete_rule_image, image.get("image_path", ""))
        except Exception:
            logging.exception("规则图片文件删除失败 keyword=%s image_id=%s", keyword, image.get("id"))
    await asyncio.to_thread(visual_matcher.clear_runtime_caches, include_session=False)
    await asyncio.to_thread(database.add_audit_log, "INFO", f"规则 [{keyword}] 已删除全部图片识别参考图")
    await manager.broadcast({"action": "rules_updated"})
    await admin_manager.broadcast({"action": "rules_updated"})
    status = await asyncio.to_thread(visual_matcher.model_status, load_session=False)
    visual = await asyncio.to_thread(database.get_rule_visual_ref, keyword)
    return {"status": "success", "data": _format_rule_visual_data(keyword, visual, status)}


@app.post("/api/rules/{keyword}/visual_images/reorder")
async def api_reorder_rule_visual_images(keyword: str, payload: RuleVisualImagesReorderPayload):
    _optional_admin_token(payload.auth_token)
    if not await asyncio.to_thread(_find_rule, keyword):
        raise HTTPException(status_code=404, detail="规则不存在")
    await asyncio.to_thread(database.reorder_rule_visual_images, keyword, payload.image_ids)
    await asyncio.to_thread(visual_matcher.clear_runtime_caches, include_session=False)
    await manager.broadcast({"action": "rules_updated"})
    await admin_manager.broadcast({"action": "rules_updated"})
    status = await asyncio.to_thread(visual_matcher.model_status, load_session=False)
    visual = await asyncio.to_thread(database.get_rule_visual_ref, keyword)
    return {"status": "success", "data": _format_rule_visual_data(keyword, visual, status)}


@app.get("/api/rules/{keyword}/visual_image")
def api_get_rule_visual_image(keyword: str):
    if not _find_rule(keyword):
        raise HTTPException(status_code=404, detail="规则不存在")
    target = _read_rule_visual_image_path(keyword)
    return FileResponse(target, media_type="image/jpeg")


@app.delete("/api/rules/{keyword}/visual_image")
async def api_delete_rule_visual_image(keyword: str):
    if not await asyncio.to_thread(_find_rule, keyword):
        raise HTTPException(status_code=404, detail="规则不存在")
    existing = await asyncio.to_thread(database.delete_rule_visual_ref, keyword)
    for image in (existing or {}).get("images") or []:
        try:
            await asyncio.to_thread(visual_matcher.delete_rule_image, image.get("image_path", ""))
        except Exception:
            logging.exception("规则图片文件删除失败 keyword=%s", keyword)
    if existing and existing.get("image_path") and not (existing.get("images") or []):
        try:
            await asyncio.to_thread(visual_matcher.delete_rule_image, existing["image_path"])
        except Exception:
            logging.exception("规则旧图片文件删除失败 keyword=%s", keyword)
    await asyncio.to_thread(visual_matcher.clear_runtime_caches, include_session=False)
    await asyncio.to_thread(database.add_audit_log, "INFO", f"规则 [{keyword}] 已删除图片识别参考图")
    await manager.broadcast({"action": "rules_updated"})
    await admin_manager.broadcast({"action": "rules_updated"})
    return {"status": "success"}


@app.get("/api/visual_models")
def api_get_visual_models(background_tasks: BackgroundTasks):
    reconcile = visual_matcher.reconcile_visual_model_config()
    status = visual_matcher.model_status(load_session=False)
    _maybe_schedule_visual_validation(status, background_tasks)
    runtime = visual_matcher.runtime_diagnostics()
    return {
        "status": "success",
        "data": {
            "models": database.get_visual_model_configs(),
            "active": status.get("model"),
            "ready": bool(status.get("ready")),
            "reason": status.get("reason"),
            "validated": bool(status.get("validated")),
            "validation": status.get("validation"),
            "configured": bool(status.get("configured")),
            "detected_local_model": bool(status.get("detected_local_model")),
            "target_model": status.get("target_model") or {},
            "dependencies": runtime.get("dependencies", {}),
            "missing_dependencies": runtime.get("missing_dependencies", []),
            "circuit": runtime.get("circuit", {}),
            "policy": runtime.get("policy", {}),
            "storage": runtime.get("storage", {}),
            "cache": runtime.get("cache", {}),
            "reconcile": reconcile,
        },
    }


@app.get("/api/visual_models/runtime")
def api_get_visual_model_runtime():
    return {"status": "success", "data": visual_matcher.runtime_diagnostics()}


@app.get("/api/visual_match_logs")
def api_get_visual_match_logs(keyword: str = "", item_id: str = "", limit: int = 100):
    return {
        "status": "success",
        "data": database.get_visual_match_logs(keyword=keyword, item_id=item_id, limit=limit),
    }


@app.post("/api/visual_models/cache/clear")
def api_clear_visual_model_cache(payload: VisualModelCacheClearPayload):
    require_admin_token(payload.auth_token)
    visual_matcher.clear_runtime_caches(include_session=payload.include_session)
    persistent = {}
    if payload.include_persistent:
        persistent = {
            "deleted_image_embeddings": database.clear_image_embedding_cache(),
            "storage": database.get_visual_storage_stats(),
        }
    return {
        "status": "success",
        "data": {
            "memory": visual_matcher.cache_diagnostics(),
            "persistent": persistent,
        },
    }


@app.post("/api/visual_models/cache/prune")
def api_prune_visual_model_cache(payload: VisualModelCacheClearPayload):
    require_admin_token(payload.auth_token)
    result = visual_matcher.prune_persistent_caches(force=True)
    return {"status": "success", "data": result}


@app.post("/api/visual_models/config")
async def api_save_visual_model_config(
    payload: VisualModelConfigPayload,
    background_tasks: BackgroundTasks,
):
    config = await asyncio.to_thread(
        database.upsert_visual_model_config,
        model_key=payload.model_key,
        enabled=payload.enabled,
        backend=payload.backend,
        model_path=payload.model_path,
        input_size=payload.input_size,
        threshold=payload.threshold,
        device=payload.device,
        timeout_ms=payload.timeout_ms,
        max_threads=payload.max_threads,
    )
    await asyncio.to_thread(visual_matcher.clear_runtime_caches, include_session=True)
    background_tasks.add_task(_validate_visual_model_background, config)
    await manager.broadcast({"action": "rules_updated"})
    await admin_manager.broadcast({"action": "rules_updated"})
    status = await asyncio.to_thread(visual_matcher.model_status, config, load_session=False)
    return {"status": "success", "data": config, "model_status": status}


@app.post("/api/visual_models/healthcheck")
async def api_visual_model_healthcheck():
    await asyncio.to_thread(visual_matcher.reconcile_visual_model_config)
    status = await asyncio.to_thread(visual_matcher.model_status, validate=True)
    await manager.broadcast({"action": "rules_updated"})
    await admin_manager.broadcast({"action": "rules_updated"})
    return {"status": "success", "data": status}


@app.post("/api/visual_models/uninstall")
async def api_visual_model_uninstall(payload: VisualModelUninstallPayload):
    require_admin_token(payload.auth_token)
    result = await asyncio.to_thread(visual_matcher.uninstall_visual_model_config)
    await manager.broadcast({"action": "rules_updated"})
    await admin_manager.broadcast({"action": "rules_updated"})
    return {"status": "success", "data": result}


@app.post("/api/visual_models/auto_setup")
def api_visual_model_auto_setup(payload: VisualModelAutoSetupPayload):
    require_admin_token(payload.auth_token)
    job = visual_matcher.start_auto_setup(force=payload.force)
    return {"status": "success", "data": job}


@app.post("/api/visual_models/auto_setup/cancel")
def api_visual_model_auto_setup_cancel(payload: VisualModelAutoSetupCancelPayload):
    require_admin_token(payload.auth_token)
    job = visual_matcher.cancel_auto_setup(payload.job_id or None)
    return {"status": "success", "data": job}


@app.get("/api/visual_models/auto_setup/plan")
def api_visual_model_auto_setup_plan():
    return {"status": "success", "data": visual_matcher.get_auto_setup_plan()}


@app.get("/api/visual_models/auto_setup/status")
def api_visual_model_auto_setup_status(job_id: str = ""):
    job = visual_matcher.get_auto_setup_status(job_id or None)
    return {"status": "success", "data": job}


@app.get("/api/settings")
def api_get_settings():
    return {"status": "success", "data": database.get_settings()}


@app.post("/api/settings")
def api_save_settings(settings: SettingsConfig):
    database.update_settings(settings.poll_min, settings.poll_max, settings.rest_time)
    logging.info(
        "频率配置已更新: %s-%s 秒, 轮休 %s 秒",
        settings.poll_min,
        settings.poll_max,
        settings.rest_time,
    )
    return {"status": "success"}


def filter_engine(item: ItemData, rule: dict) -> tuple[bool, str]:
    """基础规则判断，保持高级筛选加入前的命中语义。

    价格位于规则区间内，标题避开排除词。strict 模式按空格拆分关键词，
    所有核心词都出现在标题中才算命中；loose 模式使用 jieba 分词，
    任意关键词命中即可。
    """
    if not (rule["min_price"] <= item.price <= rule["max_price"]):
        return False, "价格不符"

    title_lower = item.title.lower()
    for ex_word in rule["exclude_words"]:
        if ex_word and ex_word.lower() in title_lower:
            return False, f"含排除词:[{ex_word}]"

    if rule.get("match_mode") == "loose":
        words = list(jieba.cut(title_lower))
        key_words = list(jieba.cut(rule["keyword"].lower()))
        if not any(keyword in words or keyword in title_lower for keyword in key_words):
            return False, "名称不符(无分词)"
    else:
        keywords = [
            keyword.strip()
            for keyword in rule["keyword"].lower().split()
            if keyword.strip()
        ]
        if not all(keyword in title_lower for keyword in keywords):
            return False, "名称不符(缺核心词)"

    mode_str = "精准命中" if rule.get("match_mode") == "strict" else "模糊命中"
    return True, mode_str


@app.get("/api/keyword_stats")
def api_get_keyword_stats(keyword: str | None = None):
    return {"status": "success", "data": database.get_keyword_stats(keyword)}


@app.get("/api/favorites")
def api_get_favorites():
    return {"status": "success", "data": database.get_all_favorites()}


@app.post("/api/favorites")
def api_add_favorite(payload: FavoritePayload):
    database.add_favorite(
        payload.item_id, payload.title, payload.price, payload.image_url, payload.note
    )
    return {"status": "success"}


@app.delete("/api/favorites/{item_id}")
def api_remove_favorite(item_id: str):
    database.remove_favorite(item_id)
    return {"status": "success"}


@app.put("/api/favorites/{item_id}")
def api_update_favorite_note(item_id: str, note: str):
    database.update_favorite_note(item_id, note)
    return {"status": "success"}


@app.websocket("/ws/app")
async def websocket_endpoint(websocket: WebSocket):
    if not await authenticate_websocket(websocket):
        return
    await manager.connect(websocket)
    replay_task = asyncio.create_task(replay_pending_notifications(websocket))
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await manager.send_raw_to(websocket, "pong")
                continue

            try:
                payload = json.loads(data)
            except json.JSONDecodeError:
                continue

            if payload.get("action") == "captcha_solve":
                captcha_state["result"] = {
                    "x": payload.get("x"),
                    "y": payload.get("y"),
                }
                captcha_state["cancelled"] = False
                captcha_state["is_waiting"] = False
                await asyncio.to_thread(database.add_audit_log, "SUCCESS", "收到 App 坐标回传。")
            elif payload.get("action") == "captcha_cancel":
                captcha_state["cancelled"] = True
                captcha_state["result"] = None
                captcha_state["is_waiting"] = False
                await asyncio.to_thread(database.add_audit_log, "INFO", "验证码处理已由 App 取消。")
            elif payload.get("action") == "notification_ack":
                notification_id = payload.get("notification_id")
                item_id = normalize_item_id(payload.get("item_id"))
                if notification_id:
                    await asyncio.to_thread(database.mark_notifications_delivered, [int(notification_id)])
                elif item_id:
                    await asyncio.to_thread(database.mark_notification_delivered_by_item_id, item_id)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logging.error(f"App WebSocket 异常中断: {e}")
    finally:
        replay_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await replay_task
        await manager.disconnect(websocket)


@app.websocket("/ws/admin")
async def admin_websocket_endpoint(websocket: WebSocket):
    if not await authenticate_websocket(websocket):
        return
    await admin_manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await admin_manager.send_raw_to(websocket, "pong")
    except WebSocketDisconnect:
        pass
    finally:
        await admin_manager.disconnect(websocket)

# ======================== Cookie 池管理 API ========================

@app.get("/api/cookie_pool_stats")
def api_cookie_pool_stats():
    """供 App 端显示的账号池概况"""
    database.recover_expired_cookies(database.now_beijing_str())
    return {"status": "success", "data": database.get_cookie_pool_stats()}


@app.get("/api/cookies")
def api_get_cookies():
    """管理页面获取所有 cookie"""
    database.recover_expired_cookies(database.now_beijing_str())
    data = database.get_all_cookies()
    return {"status": "success", "data": data}


@app.post("/api/cookies")
def api_add_cookie(payload: CookieImportPayload):
    """添加单个账号：兼容旧 cookie 模式和新 Profile 模式。"""
    cookie_text = (payload.cookie_text or "").strip()
    profile_dir = (payload.profile_dir or "").strip()
    if not cookie_text and not profile_dir:
        raise HTTPException(status_code=400, detail="cookie_text 和 profile_dir 至少填写一个")
    cookie_id = database.add_cookie(cookie_text, payload.phone_tail, payload.note, profile_dir)
    account = database.get_cookie_by_id(cookie_id) or {}
    return {"status": "success", "id": cookie_id, "account_no": account.get("account_no", cookie_id)}


@app.post("/api/cookies/batch_import")
def api_batch_import(payload: CookieBatchPayload):
    """
    批量导入cookie
    支持两种格式:
    1. JSON数组: [{"cookie_text":"...", "phone_tail":"...", "note":"..."}, ...]
    2. 纯文本: 每行一个完整的cookie字符串
    """
    raw = payload.data.strip()
    if not raw:
        raise HTTPException(status_code=400, detail="内容为空")

    parsed_json = False
    try:
        items = json.loads(raw)
        parsed_json = True
        if isinstance(items, list):
            if len(items) > 500:
                raise HTTPException(status_code=400, detail="单次最多导入 500 个账号")
            normalized_items: list[tuple[str, str, str, str]] = []
            for item in items:
                if not isinstance(item, dict):
                    raise HTTPException(status_code=400, detail="JSON 数组中的每一项必须是对象")
                cookie_text = str(item.get("cookie_text", "")).strip()
                profile_dir = str(item.get("profile_dir", "")).strip()
                phone_tail = str(item.get("phone_tail", "")).strip()
                note = str(item.get("note", "")).strip()
                if len(cookie_text) > 32768 or len(profile_dir) > 255:
                    raise HTTPException(status_code=400, detail="Cookie 或 Profile 路径过长")
                if len(phone_tail) > 32 or len(note) > 500:
                    raise HTTPException(status_code=400, detail="手机号尾号或备注过长")
                if cookie_text or profile_dir:
                    normalized_items.append((cookie_text, phone_tail, note, profile_dir))
            imported = database.add_cookies_batch(normalized_items)
            return {"status": "success", "imported": imported}
    except json.JSONDecodeError:
        pass
    if parsed_json:
        raise HTTPException(status_code=400, detail="JSON 批量导入内容必须是数组")

    # 普通文本按行导入，每行视作一个完整 cookie。
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(lines) > 500:
        raise HTTPException(status_code=400, detail="单次最多导入 500 个账号")
    if any(len(line) > 32768 for line in lines):
        raise HTTPException(status_code=400, detail="单条 Cookie 长度不能超过 32768 字符")
    normalized_lines: list[tuple[str, str, str, str]] = []
    for line in lines:
        if line.startswith("cookie:"):  # 兼容常见导出格式。
            line = line[len("cookie:"):].strip()
        if len(line) > 20:  # 宽松过滤明显无效的短文本。
            normalized_lines.append((line, "", "", ""))
    imported = database.add_cookies_batch(normalized_lines)
    return {"status": "success", "imported": imported}


@app.delete("/api/cookies/{cookie_id}")
def api_delete_cookie(cookie_id: int):
    cookie = database.get_cookie_by_id(cookie_id)
    if not cookie:
        raise HTTPException(status_code=404, detail="账号不存在")
    profile_dir = str(cookie.get("profile_dir") or "").strip()
    if profile_dir:
        try:
            profile_launcher.terminate_profile_processes(profile_dir, timeout_seconds=3.0)
            profile_launcher.delete_profile(profile_dir)
        except Exception as exc:
            raise HTTPException(status_code=409, detail=f"Profile 文件删除失败: {exc}") from exc
    database.delete_cookie(cookie_id)
    return {"status": "success"}


@app.post("/api/cookies/{cookie_id}/unfreeze")
def api_unfreeze_cookie(cookie_id: int):
    """手动恢复账号状态为正常"""
    cookie = database.get_cookie_by_id(cookie_id)
    if not cookie:
        raise HTTPException(status_code=404, detail="账号不存在")
    # 解冻时同步重置 last_check_result，避免 status=正常 但回传栏仍卡在
    # RISK|risk_or_captcha / ERROR|... 的不同步现象（Round 11 R1 修复）。
    database.update_cookie_status(cookie_id, "正常", reset_check_result=True)
    return {"status": "success"}


@app.get("/api/random_cookie")
def api_get_random_cookie():
    """
    随机获取一个正常账号供脚本换号使用。
    同时自动记录最后使用时间。
    """
    # 取号前恢复已过冷却期的账号。
    now_str = database.now_beijing_str()
    database.recover_expired_cookies(now_str)

    cookie = database.get_random_normal_cookie()
    if not cookie:
        raise HTTPException(status_code=404, detail="没有可用的账号")

    database.update_cookie_used_time(cookie["id"])
    return {"status": "success", "data": {
        "id": cookie["id"],
        "account_no": cookie.get("account_no", cookie.get("id")),
        "cookie_text": cookie.get("cookie_text", ""),
        "phone_tail": cookie.get("phone_tail", ""),
        "note": cookie.get("note", ""),
        "profile_dir": cookie.get("profile_dir", "")
    }}



@app.post("/api/switch_profile")
@serialize_async(profile_switch_lock)
async def api_switch_profile(payload: SwitchProfilePayload):
    """切换到下一个可用浏览器 Profile。用于替代 JS 写 cookie 的主换号方案。"""
    require_admin_token(payload.auth_token)

    now_str = database.now_beijing_str()
    await asyncio.to_thread(database.recover_expired_cookies, now_str)

    current_account_no = int(payload.current_profile_id or 0) or None
    runtime_owner = await asyncio.to_thread(database.get_runtime_profile_owner)
    owner_no = int((runtime_owner or {}).get("account_no") or 0)
    if owner_no and current_account_no and owner_no != current_account_no:
        logging.warning(
            "switch_profile: 忽略非所有者换号请求 current_account_no=%s owner_account_no=%s",
            current_account_no,
            owner_no,
        )
        raise HTTPException(status_code=409, detail="当前 Profile 已完成交接，请关闭旧窗口")
    logging.info(
        "switch_profile: 请求换号 current_profile_id=%s reason=%s",
        current_account_no, payload.reason,
    )
    if payload.reason == "runtime_expired":
        await asyncio.to_thread(
            database.release_expired_runtime_leases,
            exclude_account_no=current_account_no,
        )
    profile = await asyncio.to_thread(database.lease_next_profile_account, current_account_no)
    if not profile and payload.reason == "runtime_expired" and current_account_no:
        await asyncio.to_thread(database.clear_profile_lease_by_account_no, current_account_no)
        profile = await asyncio.to_thread(database.lease_next_profile_account)
    if not profile:
        logging.warning(
            "switch_profile: 没有可用的 Profile 账号 current_profile_id=%s reason=%s",
            current_account_no, payload.reason,
        )
        raise HTTPException(status_code=404, detail="没有可用的 Profile 账号")

    account_no = int(profile.get("account_no") or profile.get("id"))
    logging.info(
        "switch_profile: 选号成功 from=%s to=%s reason=%s profile_dir=%s",
        current_account_no, account_no, payload.reason, profile.get("profile_dir"),
    )
    await asyncio.to_thread(cleanup_profile_handoffs)
    handoff_id = uuid.uuid4().hex
    launch_url = profile_launcher.append_profile_id(payload.return_url, account_no)
    logging.info(
        "switch_profile: launch request from=%s to=%s handoff_id=%s return_url=%s launch_url=%s",
        current_account_no,
        account_no,
        handoff_id,
        payload.return_url,
        launch_url,
    )
    # 旧 Profile 的 profile_dir 用于兜底 kill 进程；新 Profile launch 失败时也要回滚 crawler_status。
    previous_account_snapshot = dict(crawler_status.get("current_account") or {})
    previous_runtime_owner = await asyncio.to_thread(database.get_runtime_profile_owner)
    old_profile_dir = ""
    old_account_status_before = ""
    if current_account_no:
        old_profile = await asyncio.to_thread(
            lambda: database.get_profile_account_by_no(current_account_no)
            or database.get_cookie_by_account_no(current_account_no)
        )
        if old_profile:
            old_profile_dir = str(old_profile.get("profile_dir") or "").strip()
            old_account_status_before = str(old_profile.get("status") or "").strip()
    # Set ownership before Popen so a very fast new browser cannot race the first heartbeat.
    await asyncio.to_thread(
        database.set_runtime_profile_owner,
        account_no,
        str(profile.get("profile_dir") or ""),
        "handoff_pending",
    )
    try:
        await asyncio.to_thread(profile_launcher.launch_profile, str(profile.get("profile_dir") or ""), launch_url)
    except Exception as exc:
        # 启动失败：释放新 Profile 租约并恢复前端识别的当前账号，避免前端循环触发同一换号。
        # launch 失败时旧账号冷却尚未写入（写入在 launch 之后），因此无需回滚冷却。
        logging.exception(
            "switch_profile: launch_profile 失败 account_no=%s profile_dir=%s reason=%s err=%s",
            account_no, profile.get("profile_dir"), payload.reason, exc,
        )
        await asyncio.to_thread(database.clear_profile_lease_by_account_no, account_no)
        if previous_runtime_owner:
            await asyncio.to_thread(
                database.set_runtime_profile_owner,
                int(previous_runtime_owner.get("account_no") or 0),
                str(previous_runtime_owner.get("profile_dir") or ""),
                str(previous_runtime_owner.get("reason") or "restored_after_launch_failure"),
            )
        else:
            await asyncio.to_thread(
                database.clear_runtime_profile_owner,
                expected_account_no=account_no,
            )
        if previous_account_snapshot:
            crawler_status["current_account"] = previous_account_snapshot
        raise
    await asyncio.to_thread(database.update_cookie_used_time, int(profile["id"]))
    crawler_status["current_account"] = {
        "id": account_no,
        "account_no": account_no,
        "db_id": profile.get("id"),
        "phone_tail": profile.get("phone_tail", ""),
        "note": profile.get("note", ""),
        "profile_dir": profile.get("profile_dir", ""),
        "last_check_result": profile.get("last_check_result", ""),
    }
    handoff = {
        "old_profile_id": current_account_no,
        "old_profile_dir": old_profile_dir,
        "old_account_status_before": old_account_status_before,
        "new_profile_id": account_no,
        "reason": payload.reason,
        "created_at": time.time(),
        "created_monotonic": time.monotonic(),
        "ready": False,
        "ready_at": 0,
        "first_close_signal_at": 0.0,
        "first_close_signal_monotonic": 0.0,
        "old_terminated": False,
        "close_token": build_handoff_close_token(handoff_id, current_account_no),
    }
    with profile_handoff_lock:
        profile_handoffs[handoff_id] = handoff
    logging.info(
        "profile_handoff created handoff_id=%s old_profile_id=%s new_profile_id=%s old_profile_dir=%s reason=%s",
        handoff_id,
        current_account_no,
        account_no,
        old_profile_dir,
        payload.reason,
    )

    if current_account_no and payload.reason != "runtime_expired":
        cooling_minutes = int(
            await asyncio.to_thread(database.get_state, "cookie_cooling_minutes") or "30"
        )
        recovery_time = database.now_beijing() + timedelta(minutes=cooling_minutes)
        await asyncio.to_thread(
            database.update_cookie_status_by_account_no,
            current_account_no,
            "风控冷却中",
            recovery_time.strftime("%Y-%m-%d %H:%M:%S")
        )
    elif current_account_no:
        await asyncio.to_thread(database.clear_profile_lease_by_account_no, current_account_no)

    return {"status": "success", "data": {
        "id": account_no,
        "account_no": account_no,
        "db_id": profile.get("id"),
        "profile_dir": profile.get("profile_dir", ""),
        "phone_tail": profile.get("phone_tail", ""),
        "note": profile.get("note", ""),
        "url": launch_url,
        "handoff_id": handoff_id,
        "close_old_after_ready": True,
        "handoff_timeout_seconds": PROFILE_HANDOFF_TTL_SECONDS
    }}


@app.post("/api/profile_handoff/status")
async def api_profile_handoff_status(payload: ProfileHandoffStatusPayload):
    require_admin_token(payload.auth_token)
    await asyncio.to_thread(cleanup_profile_handoffs)
    with profile_handoff_lock:
        handoff = profile_handoffs.get((payload.handoff_id or "").strip())
    if not handoff:
        logging.warning(
            "profile_handoff status expired handoff_id=%s current_profile_id=%s",
            payload.handoff_id,
            payload.current_profile_id,
        )
        return {"status": "expired", "ready": False, "close_current": False}
    old_profile_id = int(handoff.get("old_profile_id") or 0)
    if payload.current_profile_id and old_profile_id and int(payload.current_profile_id) != old_profile_id:
        logging.warning(
            "profile_handoff status ignored handoff_id=%s current_profile_id=%s expected_old=%s",
            payload.handoff_id,
            payload.current_profile_id,
            old_profile_id,
        )
        return {"status": "ignored", "ready": False, "close_current": False}
    if handoff.get("ready"):
        now_ts = time.time()
        now_monotonic = time.monotonic()
        # 首次返回 close_current 时打时间戳；扩展端正常会自己关，宽限期之后兜底杀旧进程。
        if not float(handoff.get("first_close_signal_at") or 0):
            handoff["first_close_signal_at"] = now_ts
            handoff["first_close_signal_monotonic"] = now_monotonic
            logging.info(
                "profile_handoff close signal handoff_id=%s old_profile_id=%s new_profile_id=%s",
                payload.handoff_id,
                old_profile_id,
                handoff.get("new_profile_id"),
            )
        else:
            first_signal_monotonic = float(handoff.get("first_close_signal_monotonic") or 0)
            elapsed = (
                now_monotonic - first_signal_monotonic
                if first_signal_monotonic
                else now_ts - float(handoff.get("first_close_signal_at") or now_ts)
            )
            if elapsed >= PROFILE_HANDOFF_CLOSE_GRACE_SECONDS and not handoff.get("old_terminated"):
                await asyncio.to_thread(terminate_old_profile_for_handoff, handoff)
                # 兜底杀完旧进程后清掉记录，下次扩展再查就走 expired。
                with profile_handoff_lock:
                    profile_handoffs.pop(payload.handoff_id, None)
        return {
            "status": "ready",
            "ready": True,
            "close_current": True,
            "new_profile_id": handoff.get("new_profile_id"),
            "ready_at": handoff.get("ready_at"),
            "close_token": handoff.get("close_token"),
        }
    return {"status": "pending", "ready": False, "close_current": False}


@app.get("/api/accounts/{account_no}/run_duration")
def api_get_account_run_duration(account_no: int):
    runtime = database.get_account_runtime(account_no)
    if not runtime:
        raise HTTPException(status_code=404, detail="账号不存在")
    return {"status": "success", "data": runtime}


@app.post("/api/accounts/{account_no}/run_duration")
def api_set_account_run_duration(account_no: int, payload: AccountRunDurationPayload):
    require_admin_token(payload.auth_token)
    if not database.set_account_run_duration(account_no, payload.run_duration_seconds):
        raise HTTPException(status_code=404, detail="账号不存在")
    # 把设置值与写入后的 run_started_at 一并记录，便于核对计时基线。
    # 便于复现"到点不切"时直接看日志比对。
    try:
        runtime_after = database.get_account_runtime(account_no) or {}
        logging.info(
            "set_account_run_duration: account_no=%s seconds=%s run_started_at=%s",
            account_no,
            payload.run_duration_seconds,
            runtime_after.get("run_started_at"),
        )
    except Exception:
        logging.exception("set_account_run_duration 诊断日志失败 account_no=%s", account_no)
    return {"status": "success"}


@app.post("/api/account_runtime/check")
async def api_account_runtime_check(payload: RuntimeCheckPayload):
    require_admin_token(payload.auth_token)
    runtime_owner = await asyncio.to_thread(database.get_runtime_profile_owner)
    owner_no = int((runtime_owner or {}).get("account_no") or 0)
    if owner_no and owner_no != int(payload.profile_id or 0):
        return {
            "status": "success",
            "data": {
                "account_no": int(payload.profile_id or 0),
                "run_duration_seconds": 0,
                "run_started_at": "",
                "elapsed_seconds": 0,
                "remaining_seconds": 0,
                "expired": False,
                "stale_profile": True,
                "active_account_no": owner_no,
            },
        }
    runtime = await asyncio.to_thread(database.get_account_runtime, payload.profile_id)
    if not runtime:
        raise HTTPException(status_code=404, detail="账号不存在")

    duration = int(runtime.get("run_duration_seconds") or 0)
    started_at_raw = str(runtime.get("run_started_at") or "")
    # 自愈兜底：duration>0 但 run_started_at 为空（账号从未经历过
    # start_monitor_profile_once / switch_profile 路径，例如 exe 重启时跨进程接管
    # 了旧浏览器），把 run_started_at 写成 NOW，让本次问起就开始计时。
    # 之前这种情况会让 expired 永远是 false，时间切换功能静默失效。
    if duration > 0 and not started_at_raw:
        try:
            if await asyncio.to_thread(database.ensure_run_started_at, int(runtime["account_no"])):
                runtime = await asyncio.to_thread(database.get_account_runtime, payload.profile_id) or runtime
                started_at_raw = str(runtime.get("run_started_at") or "")
                logging.info(
                    "account_runtime/check: 为账号 %s 自愈补写 run_started_at=%s",
                    runtime.get("account_no"),
                    started_at_raw,
                )
        except Exception:
            logging.exception("自愈补写 run_started_at 失败 account_no=%s", runtime.get("account_no"))
    elapsed = 0
    expired = False
    if duration > 0 and started_at_raw:
        try:
            started_at = database.parse_beijing_datetime(started_at_raw)
            if started_at is None:
                raise ValueError(f"无法解析 run_started_at: {started_at_raw}")
            elapsed = max(0, int((database.now_beijing() - started_at).total_seconds()))
            expired = elapsed >= duration
        except ValueError:
            elapsed = 0
    # expired=true 时按 30 秒同账号去重打印，避免轮询刷屏。
    # 不打 expired=false 的常态请求（每秒可能多次会刷屏）。
    if expired:
        try:
            account_no_for_log = int(runtime.get("account_no") or 0)
            now_ts = time.time()
            if _record_throttled(
                _runtime_expired_log_seen,
                account_no_for_log,
                now_ts,
                30,
            ):
                logging.info(
                    "account_runtime/check: account_no=%s 已过期 elapsed=%s duration=%s run_started_at=%s",
                    account_no_for_log, elapsed, duration, started_at_raw,
                )
        except Exception:
            logging.exception("account_runtime/check expired 诊断日志失败")
    return {
        "status": "success",
        "data": {
            "account_no": runtime["account_no"],
            "run_duration_seconds": duration,
            "run_started_at": started_at_raw,
            "elapsed_seconds": elapsed,
            "remaining_seconds": max(0, duration - elapsed) if duration > 0 else 0,
            "expired": expired,
        },
    }


@app.post("/api/account_checkin")
async def api_account_checkin(payload: AccountCheckinPayload):
    """浏览器 Profile 中的脚本/扩展启动后回传，用于确认脚本已运行。"""
    require_admin_token(payload.auth_token)
    account_no = int(payload.profile_id or 0)
    profile = await asyncio.to_thread(
        lambda: database.get_profile_account_by_no(account_no) or database.get_cookie_by_account_no(account_no)
    )
    if not profile:
        raise HTTPException(status_code=404, detail="账号不存在")
    owner = await asyncio.to_thread(database.get_runtime_profile_owner)
    owner_no = int((owner or {}).get("account_no") or 0)
    if owner_no and owner_no != account_no:
        log_info_throttled(
            f"stale_account_checkin:{account_no}:{owner_no}",
            30,
            "account_checkin 忽略非当前所有者 account_no=%s owner_account_no=%s page_state=%s",
            account_no,
            owner_no,
            payload.page_state,
        )
        return {"status": "stale_profile", "ready": False, "active_account_no": owner_no}
    if not owner_no:
        owner = await asyncio.to_thread(
            database.claim_runtime_profile_owner,
            account_no,
            str(profile.get("profile_dir") or ""),
            "first_checkin",
        )
        if not owner:
            owner = await asyncio.to_thread(database.get_runtime_profile_owner)
            owner_no = int((owner or {}).get("account_no") or 0)
            if owner_no and owner_no != account_no:
                log_info_throttled(
                    f"stale_account_checkin:{account_no}:{owner_no}",
                    30,
                    "account_checkin 首次所有权竞争失败 account_no=%s owner_account_no=%s",
                    account_no,
                    owner_no,
                )
                return {"status": "stale_profile", "ready": False, "active_account_no": owner_no}
    page_state = str(payload.page_state or "unknown")
    title = str(payload.title or "")[:60]
    result = build_account_checkin_result(page_state, payload.url, title, str(payload.script_version or ""))
    checkin_state = await asyncio.to_thread(
        database.update_profile_checkin,
        int(profile["id"]),
        payload.url,
        result,
    ) or {}
    account_status = str(profile.get("status") or "")
    if account_status == "风控冷却中":
        # 人工介入完成登录后，浏览器会回传 normal_or_logged_in。
        # 之前直接 return 'cooling' 会让 update_profile_checkin / lease 续约 /
        # mark_profile_handoff_ready 全部跳过，旧浏览器永远不关。
        # 这里检测到可信 READY 心跳就主动解冷却，让标准流程接管。
        if result.startswith("READY|"):
            try:
                await asyncio.to_thread(database.update_cookie_status, int(profile["id"]), "正常")
                await asyncio.to_thread(
                    database.add_audit_log,
                    "INFO",
                    f"账号 {account_no} 人工恢复检测到可信 READY 心跳，已自动解除风控冷却",
                )
            except Exception:
                logging.exception("自动解除风控冷却失败 account_no=%s", account_no)
                return {"status": "cooling", "ready": False}
            account_status = "正常"
        else:
            return {"status": "cooling", "ready": False}
    account_status = await asyncio.to_thread(
        sync_account_status_from_checkin,
        profile,
        result,
        account_status,
        int(checkin_state.get("state_age_seconds") or 0),
    )
    if result.startswith("READY|"):
        await asyncio.to_thread(
            launch_intents.ack,
            profile_id=account_no,
            reason="ready_checkin",
        )
        await asyncio.to_thread(database.extend_profile_lease_by_account_no, account_no)
        await asyncio.to_thread(mark_profile_handoff_ready, account_no)
        try:
            if await asyncio.to_thread(database.ensure_run_started_at, account_no):
                logging.info("account_checkin: 已为 account_no=%s 自愈补写 run_started_at", account_no)
        except Exception:
            logging.exception("account_checkin 自愈补写 run_started_at 失败 account_no=%s", account_no)
    crawler_status["current_account"] = {
        "id": account_no,
        "account_no": account_no,
        "db_id": profile.get("id"),
        "phone_tail": profile.get("phone_tail", ""),
        "note": profile.get("note", ""),
        "profile_dir": profile.get("profile_dir", ""),
        "last_check_result": result,
    }
    try:
        await manager.broadcast(
            {
                "action": "profile_status",
                "current_profile": await asyncio.to_thread(get_current_profile_snapshot),
                "cookie_pool": await asyncio.to_thread(database.get_cookie_pool_stats),
            }
        )
    except Exception:
        logging.exception("account_checkin 当前账号状态广播失败 account_no=%s", account_no)
    if result.startswith("READY|"):
        await asyncio.to_thread(_cleanup_startup_orphans, str(profile.get("profile_dir") or ""))
    return {"status": "success", "ready": result.startswith("READY|")}


@app.post("/api/quick_login_click")
def api_quick_login_click(payload: QuickLoginClickPayload):
    require_admin_token(payload.auth_token)
    logging.info(
        "quick_login_click: source=%s phase=%s status=%s mode=%s profile_id=%s request_id=%s page_state=%s reason=%s x=%s y=%s tab=%s frame=%s window=%s url=%s frame_url=%s target=%s native=%s",
        payload.source,
        payload.phase,
        payload.status,
        payload.mode_label,
        payload.profile_id,
        payload.request_id,
        payload.page_state,
        payload.reason,
        payload.x,
        payload.y,
        payload.tab_id,
        payload.frame_id,
        payload.window_id,
        payload.url,
        payload.frame_url,
        _short_log_json(payload.target),
        _short_log_json(payload.native_result),
    )
    return {"status": "success"}


@app.post("/api/cookie_fuse")
def api_cookie_fuse(payload: CookieFusePayload):
    """
    脚本报告当前账号触发风控，将其状态改为冷却中。
    cooling_minutes: 冷却时长（分钟），可在配置中调整。
    """
    require_admin_token(payload.auth_token)
    cookie = database.get_cookie_by_id(payload.cookie_id)
    if not cookie:
        raise HTTPException(status_code=404, detail="账号不存在")

    cooling_minutes = int(database.get_state("cookie_cooling_minutes") or payload.cooling_minutes or 30)
    recovery_time = database.now_beijing() + timedelta(minutes=cooling_minutes)
    database.update_cookie_status(
        payload.cookie_id,
        "风控冷却中",
        recovery_time.strftime("%Y-%m-%d %H:%M:%S")
    )
    return {"status": "success", "recovery_time": recovery_time.strftime("%Y-%m-%d %H:%M:%S")}


@app.get("/api/settings/cookie_cooling")
def api_get_cookie_cooling():
    """获取 cookie 冷却时长（分钟）"""
    # 默认值为 30 分钟，持久配置存放在 system_state。
    cooling = database.get_state("cookie_cooling_minutes") or "30"
    return {"status": "success", "data": int(cooling)}


@app.post("/api/settings/cookie_cooling")
def api_set_cookie_cooling(minutes: int = 30):
    """设置 cookie 冷却时长（分钟）"""
    if minutes < 1:
        raise HTTPException(status_code=400, detail="cookie 冷却时长必须大于 0 分钟")
    database.set_state("cookie_cooling_minutes", str(minutes))
    return {"status": "success"}
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
