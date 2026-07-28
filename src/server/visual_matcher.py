from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
import asyncio
import concurrent.futures
import threading
import time
import uuid
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

import database


MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_DOWNLOAD_TIMEOUT_SECONDS = 2.0
DEFAULT_THRESHOLD = 0.79
MAX_RULE_VISUAL_IMAGES = database.RULE_VISUAL_MAX_IMAGES
STATUS_CACHE_TTL_SECONDS = 5.0
MAX_MEMORY_EMBEDDINGS = 512
MAX_RULE_EMBEDDINGS = 256
MIN_EMBEDDING_DIMENSIONS = 64
MAX_EMBEDDING_DIMENSIONS = 4096
PERSISTENT_PRUNE_INTERVAL_SECONDS = 30 * 60
MODEL_RECONCILE_INTERVAL_SECONDS = 10.0
IMAGE_CACHE_KEEP_DAYS = 7
IMAGE_CACHE_KEEP_LATEST = 10000
VISUAL_LOG_KEEP_DAYS = 14
VISUAL_LOG_KEEP_LATEST = 5000
_SESSION_CACHE: dict[str, Any] = {}
_STATUS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_ITEM_EMBEDDING_CACHE: OrderedDict[str, tuple[list[float], str]] = OrderedDict()
_ITEM_HASH_CACHE: OrderedDict[str, str] = OrderedDict()
_RULE_EMBEDDING_CACHE: OrderedDict[str, list[float]] = OrderedDict()
_CLIP_NUMPY_CACHE: dict[str, Any] = {}
_ITEM_INFLIGHT: dict[str, threading.Event] = {}
_RUNTIME_CACHE_LOCK = threading.Lock()
_INFERENCE_CONTROL_LOCK = threading.Lock()
_INFERENCE_SEMAPHORE: threading.BoundedSemaphore | None = None
_INFERENCE_EXECUTOR: concurrent.futures.ThreadPoolExecutor | None = None
_INFERENCE_CONTROL_KEY = ""
_INFERENCE_QUEUE_LOCK = threading.Lock()
_INFERENCE_QUEUE_WAITERS = 0
_STORAGE_PRUNE_LOCK = threading.Lock()
_LAST_STORAGE_PRUNE_AT = 0.0
_LAST_MODEL_RECONCILE_AT = 0.0
AUTO_MODEL_KEY = "clip_vit_b32_int8_auto"
AUTO_MODEL_REPO = "Xenova/clip-vit-base-patch32"
AUTO_MODEL_RELATIVE_PATH = "onnx/vision_model_int8.onnx"
AUTO_MODEL_FILENAME = "vision_model_int8.onnx"
AUTO_MODEL_MIN_BYTES = 10 * 1024 * 1024
AUTO_SETUP_LOCK = threading.Lock()
AUTO_SETUP_JOBS: dict[str, dict[str, Any]] = {}
AUTO_SETUP_CURRENT_JOB_ID = ""
AUTO_SETUP_MAX_JOB_HISTORY = 6
MODEL_VALIDATION_STATE_KEY = "visual_model_validation_status"


class AutoSetupCancelled(RuntimeError):
    pass


class VisualImageInputError(RuntimeError):
    pass


class VisualModelInferenceError(RuntimeError):
    pass


VISUAL_CIRCUIT_FAILURE_LIMIT = 3
VISUAL_CIRCUIT_COOLDOWN_SECONDS = 60
VISUAL_MODEL_CIRCUIT_FAILURE_REASONS = (
    "visual_timeout",
    "visual_exception:",
    "visual_model_failure:",
)
VISUAL_IMAGE_INPUT_FAILURE_REASONS = (
    "image_input_failed:",
    "image_input_timeout",
)
_INFERENCE_CIRCUIT_LOCK = threading.Lock()
_INFERENCE_CIRCUIT = {
    "failures": 0,
    "disabled_until": 0.0,
    "reason": "",
    "last_failure_at": 0.0,
}
_IMAGE_INPUT_FAILURE_LOCK = threading.Lock()
_IMAGE_INPUT_FAILURES = {
    "failures": 0,
    "reason": "",
    "last_failure_at": 0.0,
}
_LOG_THROTTLE_LOCK = threading.Lock()
_LOG_THROTTLE: dict[str, float] = {}


@dataclass
class VisualFilterResult:
    required: bool
    matched: bool
    reason: str
    score: float | None = None
    model_key: str = ""
    model_ready: bool = False
    threshold: float | None = None
    duration_ms: int = 0
    fail_open: bool = False
    cache_hit: bool = False
    image_count: int = 0
    compared_count: int = 0
    best_ref_image_id: int = 0
    detail: str = ""


def _copy_status(status: dict[str, Any]) -> dict[str, Any]:
    return {
        key: (value.copy() if isinstance(value, dict) else value)
        for key, value in status.items()
    }


def _env_bool(name: str, default: bool = False) -> bool:
    value = str(os.environ.get(name) or "").strip().lower()
    if not value:
        return default
    return value in {"1", "true", "yes", "on", "enable", "enabled"}


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        raw = int(str(os.environ.get(name) or "").strip())
    except ValueError:
        return default
    return max(minimum, min(maximum, raw))


def _lru_get(cache: OrderedDict[str, Any], key: str) -> Any:
    with _RUNTIME_CACHE_LOCK:
        if key not in cache:
            return None
        value = cache.pop(key)
        cache[key] = value
        return value


def _lru_put(cache: OrderedDict[str, Any], key: str, value: Any, limit: int) -> None:
    with _RUNTIME_CACHE_LOCK:
        cache.pop(key, None)
        cache[key] = value
        while len(cache) > limit:
            cache.popitem(last=False)


def clear_runtime_caches(*, include_session: bool = False) -> None:
    with _RUNTIME_CACHE_LOCK:
        _STATUS_CACHE.clear()
        _ITEM_EMBEDDING_CACHE.clear()
        _ITEM_HASH_CACHE.clear()
        _RULE_EMBEDDING_CACHE.clear()
        _CLIP_NUMPY_CACHE.clear()
        if include_session:
            _SESSION_CACHE.clear()


def cache_diagnostics() -> dict:
    with _RUNTIME_CACHE_LOCK:
        return {
            "session_entries": len(_SESSION_CACHE),
            "status_entries": len(_STATUS_CACHE),
            "item_embedding_entries": len(_ITEM_EMBEDDING_CACHE),
            "item_hash_entries": len(_ITEM_HASH_CACHE),
            "rule_embedding_entries": len(_RULE_EMBEDDING_CACHE),
            "inflight_item_embeddings": len(_ITEM_INFLIGHT),
            "max_item_embedding_entries": MAX_MEMORY_EMBEDDINGS,
            "max_rule_embedding_entries": MAX_RULE_EMBEDDINGS,
            "status_ttl_seconds": STATUS_CACHE_TTL_SECONDS,
            "circuit": circuit_diagnostics(),
            "image_input": image_input_failure_diagnostics(),
            "queue": inference_queue_diagnostics(),
        }


def prune_persistent_caches(*, force: bool = False) -> dict:
    global _LAST_STORAGE_PRUNE_AT
    now = time.monotonic()
    if not force and now - _LAST_STORAGE_PRUNE_AT < PERSISTENT_PRUNE_INTERVAL_SECONDS:
        return {
            "skipped": True,
            "reason": "interval_not_reached",
            "storage": database.get_visual_storage_stats(),
        }
    with _STORAGE_PRUNE_LOCK:
        now = time.monotonic()
        if not force and now - _LAST_STORAGE_PRUNE_AT < PERSISTENT_PRUNE_INTERVAL_SECONDS:
            return {
                "skipped": True,
                "reason": "interval_not_reached",
                "storage": database.get_visual_storage_stats(),
            }
        deleted_logs = database.prune_visual_match_logs(
            keep_days=VISUAL_LOG_KEEP_DAYS,
            keep_latest=VISUAL_LOG_KEEP_LATEST,
        )
        deleted_embeddings = database.prune_image_embedding_cache(
            keep_days=IMAGE_CACHE_KEEP_DAYS,
            keep_latest=IMAGE_CACHE_KEEP_LATEST,
        )
        _LAST_STORAGE_PRUNE_AT = now
    if deleted_logs or deleted_embeddings:
        logging.info(
            "视觉缓存清理完成: logs=%s embeddings=%s",
            deleted_logs,
            deleted_embeddings,
        )
    return {
        "skipped": False,
        "deleted_visual_logs": deleted_logs,
        "deleted_image_embeddings": deleted_embeddings,
        "storage": database.get_visual_storage_stats(),
    }


def _inference_controls(policy: dict) -> tuple[threading.BoundedSemaphore, concurrent.futures.ThreadPoolExecutor]:
    global _INFERENCE_CONTROL_KEY, _INFERENCE_SEMAPHORE, _INFERENCE_EXECUTOR
    max_concurrency = max(1, min(4, int(policy.get("max_concurrency") or 1)))
    key = f"visual-inference:{max_concurrency}"
    with _INFERENCE_CONTROL_LOCK:
        if _INFERENCE_SEMAPHORE is not None and _INFERENCE_EXECUTOR is not None and _INFERENCE_CONTROL_KEY == key:
            return _INFERENCE_SEMAPHORE, _INFERENCE_EXECUTOR
        old_executor = _INFERENCE_EXECUTOR
        _INFERENCE_SEMAPHORE = threading.BoundedSemaphore(max_concurrency)
        _INFERENCE_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_concurrency,
            thread_name_prefix="visual-infer",
        )
        _INFERENCE_CONTROL_KEY = key
    if old_executor is not None:
        old_executor.shutdown(wait=False, cancel_futures=True)
    return _INFERENCE_SEMAPHORE, _INFERENCE_EXECUTOR


def inference_queue_diagnostics(policy: dict | None = None) -> dict:
    runtime_policy = policy or visual_runtime_policy()
    with _INFERENCE_QUEUE_LOCK:
        waiters = int(_INFERENCE_QUEUE_WAITERS)
    return {
        "waiters": waiters,
        "limit": max(0, int(runtime_policy.get("queue_limit") or 0)),
        "wait_timeout_ms": max(0, int(runtime_policy.get("queue_timeout_ms") or 0)),
        "max_concurrency": max(0, int(runtime_policy.get("max_concurrency") or 0)),
    }


def _reserve_inference_waiter(queue_limit: int) -> bool:
    global _INFERENCE_QUEUE_WAITERS
    with _INFERENCE_QUEUE_LOCK:
        if queue_limit <= 0 or _INFERENCE_QUEUE_WAITERS >= queue_limit:
            return False
        _INFERENCE_QUEUE_WAITERS += 1
        return True


def _release_inference_waiter() -> None:
    global _INFERENCE_QUEUE_WAITERS
    with _INFERENCE_QUEUE_LOCK:
        _INFERENCE_QUEUE_WAITERS = max(0, _INFERENCE_QUEUE_WAITERS - 1)


def _acquire_inference_slot(
    semaphore: threading.BoundedSemaphore,
    policy: dict,
) -> str:
    if semaphore.acquire(blocking=False):
        return "acquired"
    queue_limit = max(0, int(policy.get("queue_limit") or 0))
    timeout_seconds = max(0.0, int(policy.get("queue_timeout_ms") or 0) / 1000.0)
    if not _reserve_inference_waiter(queue_limit):
        return "queue_full"
    try:
        return "acquired" if semaphore.acquire(timeout=timeout_seconds) else "timeout"
    finally:
        _release_inference_waiter()


async def _acquire_inference_slot_async(
    semaphore: threading.BoundedSemaphore,
    policy: dict,
) -> str:
    if semaphore.acquire(blocking=False):
        return "acquired"
    queue_limit = max(0, int(policy.get("queue_limit") or 0))
    timeout_seconds = max(0.0, int(policy.get("queue_timeout_ms") or 0) / 1000.0)
    if not _reserve_inference_waiter(queue_limit):
        return "queue_full"
    deadline = time.monotonic() + timeout_seconds
    try:
        while True:
            if semaphore.acquire(blocking=False):
                return "acquired"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timeout"
            await asyncio.sleep(min(0.025, remaining))
    finally:
        _release_inference_waiter()


def _reset_inference_controls(reason: str = "") -> None:
    global _INFERENCE_CONTROL_KEY, _INFERENCE_SEMAPHORE, _INFERENCE_EXECUTOR
    with _INFERENCE_CONTROL_LOCK:
        old_executor = _INFERENCE_EXECUTOR
        _INFERENCE_SEMAPHORE = None
        _INFERENCE_EXECUTOR = None
        _INFERENCE_CONTROL_KEY = ""
    if old_executor is not None:
        old_executor.shutdown(wait=False, cancel_futures=True)
    if reason:
        _log_warning_throttled(
            "visual_inference_executor_reset",
            30,
            "visual inference executor reset: %s",
            reason,
        )


def _result_duration_ms(started_at: float | None) -> int:
    if started_at is None:
        return 0
    return max(0, int((time.monotonic() - started_at) * 1000))


def _pass_result(
    reason: str,
    *,
    model_key: str = "",
    model_ready: bool = False,
    started_at: float | None = None,
    fail_open: bool = False,
    image_count: int = 0,
    compared_count: int = 0,
    best_ref_image_id: int = 0,
    detail: str = "",
) -> VisualFilterResult:
    return VisualFilterResult(
        required=False,
        matched=True,
        reason=reason,
        model_key=model_key,
        model_ready=model_ready,
        duration_ms=_result_duration_ms(started_at),
        fail_open=fail_open,
        image_count=max(0, int(image_count or 0)),
        compared_count=max(0, int(compared_count or 0)),
        best_ref_image_id=max(0, int(best_ref_image_id or 0)),
        detail=detail,
    )


def circuit_diagnostics() -> dict:
    now = time.monotonic()
    with _INFERENCE_CIRCUIT_LOCK:
        disabled_until = float(_INFERENCE_CIRCUIT.get("disabled_until") or 0)
        if disabled_until and disabled_until <= now:
            _INFERENCE_CIRCUIT["failures"] = 0
            _INFERENCE_CIRCUIT["disabled_until"] = 0.0
            _INFERENCE_CIRCUIT["reason"] = ""
            disabled_until = 0.0
        remaining = max(0, int(disabled_until - now))
        return {
            "open": remaining > 0,
            "remaining_seconds": remaining,
            "failures": int(_INFERENCE_CIRCUIT.get("failures") or 0),
            "reason": str(_INFERENCE_CIRCUIT.get("reason") or ""),
        }


def image_input_failure_diagnostics() -> dict:
    with _IMAGE_INPUT_FAILURE_LOCK:
        return {
            "failures": int(_IMAGE_INPUT_FAILURES.get("failures") or 0),
            "reason": str(_IMAGE_INPUT_FAILURES.get("reason") or ""),
            "last_failure_at": float(_IMAGE_INPUT_FAILURES.get("last_failure_at") or 0.0),
        }


def _circuit_open_result(started_at: float) -> VisualFilterResult | None:
    state = circuit_diagnostics()
    if not state["open"]:
        return None
    return _pass_result(
        f"visual_circuit_open:{state['reason'] or 'runtime_unstable'}",
        started_at=started_at,
        fail_open=True,
        detail=f"remaining_seconds={state['remaining_seconds']}",
    )


def _is_model_circuit_failure(reason: str) -> bool:
    clean = str(reason or "")
    return any(marker in clean for marker in VISUAL_MODEL_CIRCUIT_FAILURE_REASONS)


def _is_image_input_failure(reason: str) -> bool:
    clean = str(reason or "")
    return any(marker in clean for marker in VISUAL_IMAGE_INPUT_FAILURE_REASONS)


def _record_circuit_success(result: VisualFilterResult | None = None) -> None:
    if result and result.fail_open and _is_model_circuit_failure(result.reason):
        return
    with _INFERENCE_CIRCUIT_LOCK:
        _INFERENCE_CIRCUIT["failures"] = 0
        _INFERENCE_CIRCUIT["disabled_until"] = 0.0
        _INFERENCE_CIRCUIT["reason"] = ""


def _record_circuit_failure(reason: str) -> None:
    now = time.monotonic()
    with _INFERENCE_CIRCUIT_LOCK:
        failures = int(_INFERENCE_CIRCUIT.get("failures") or 0) + 1
        _INFERENCE_CIRCUIT["failures"] = failures
        _INFERENCE_CIRCUIT["last_failure_at"] = now
        _INFERENCE_CIRCUIT["reason"] = str(reason or "runtime_failure")[:160]
        if failures >= VISUAL_CIRCUIT_FAILURE_LIMIT:
            _INFERENCE_CIRCUIT["disabled_until"] = now + VISUAL_CIRCUIT_COOLDOWN_SECONDS
            logging.warning(
                "visual inference circuit opened for %ss after %s failures: %s",
                VISUAL_CIRCUIT_COOLDOWN_SECONDS,
                failures,
                reason,
            )


def _record_image_input_success() -> None:
    with _IMAGE_INPUT_FAILURE_LOCK:
        _IMAGE_INPUT_FAILURES["failures"] = 0
        _IMAGE_INPUT_FAILURES["reason"] = ""


def _record_image_input_failure(reason: str) -> None:
    with _IMAGE_INPUT_FAILURE_LOCK:
        _IMAGE_INPUT_FAILURES["failures"] = int(_IMAGE_INPUT_FAILURES.get("failures") or 0) + 1
        _IMAGE_INPUT_FAILURES["reason"] = str(reason or "image_input_failure")[:160]
        _IMAGE_INPUT_FAILURES["last_failure_at"] = time.monotonic()


def _record_circuit_result(result: VisualFilterResult) -> None:
    if result.fail_open and _is_model_circuit_failure(result.reason):
        _record_circuit_failure(result.reason)
    elif result.fail_open and _is_image_input_failure(result.reason):
        _record_image_input_failure(result.reason)
    elif result.required or not result.fail_open:
        _record_circuit_success(result)
        _record_image_input_success()


def _log_warning_throttled(key: str, interval_seconds: int, message: str, *args) -> None:
    now = time.monotonic()
    with _LOG_THROTTLE_LOCK:
        if len(_LOG_THROTTLE) >= 512:
            cutoff = now - max(3600, interval_seconds)
            for stale_key, recorded_at in list(_LOG_THROTTLE.items()):
                if float(recorded_at or 0) < cutoff:
                    _LOG_THROTTLE.pop(stale_key, None)
            if len(_LOG_THROTTLE) >= 512:
                overflow = len(_LOG_THROTTLE) - 511
                for stale_key, _recorded_at in sorted(_LOG_THROTTLE.items(), key=lambda item: item[1])[:overflow]:
                    _LOG_THROTTLE.pop(stale_key, None)
        last = float(_LOG_THROTTLE.get(key) or 0)
        if now - last < interval_seconds:
            return
        _LOG_THROTTLE[key] = now
    logging.warning(message, *args)


def rule_image_dir() -> Path:
    path = database.DB_FILE.parent / "rule_images"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _keyword_image_path(keyword: str, suffix: str = ".jpg") -> Path:
    digest = hashlib.sha256(str(keyword or "").strip().encode("utf-8")).hexdigest()[:24]
    return rule_image_dir() / f"{digest}{suffix}"


def _keyword_image_path_for_content(keyword: str, content_digest: str, suffix: str = ".jpg") -> Path:
    keyword_digest = hashlib.sha256(str(keyword or "").strip().encode("utf-8")).hexdigest()[:24]
    clean_digest = "".join(ch for ch in str(content_digest or "") if ch.isalnum())[:16] or uuid.uuid4().hex[:16]
    return rule_image_dir() / f"{keyword_digest}_{clean_digest}{suffix}"


def _open_image(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    return ImageOps.exif_transpose(image).convert("RGB")


def save_rule_image(keyword: str, data: bytes) -> dict:
    if not data:
        raise ValueError("empty image")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("image is too large")
    image = _open_image(data)
    image.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
    content_digest = hashlib.sha256(data).hexdigest()
    target = _keyword_image_path_for_content(keyword, content_digest)
    image.save(target, format="JPEG", quality=88, optimize=True)
    return {
        "image_path": str(target),
        "image_hash": dhash(image),
        "content_hash": content_digest,
    }


def delete_rule_image(path: str) -> None:
    raw = str(path or "").strip()
    if not raw:
        return
    target = database.resolve_rule_visual_image_path(raw)
    if not target:
        return
    target.unlink(missing_ok=True)


def dhash(image: Image.Image) -> str:
    gray = image.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    pixels = list(gray.getdata())
    bits: list[str] = []
    for row in range(8):
        start = row * 9
        for col in range(8):
            bits.append("1" if pixels[start + col] > pixels[start + col + 1] else "0")
    return f"{int(''.join(bits), 2):016x}"


def hamming_hex(left: str, right: str) -> int:
    try:
        return (int(left or "0", 16) ^ int(right or "0", 16)).bit_count()
    except ValueError:
        return 64


def model_storage_dir() -> Path:
    path = database.DB_FILE.parent / "models" / "clip-vit-base-patch32"
    path.mkdir(parents=True, exist_ok=True)
    return path


def model_target_path() -> Path:
    return database.DB_FILE.parent / "models" / "clip-vit-base-patch32" / AUTO_MODEL_FILENAME


def _detect_total_memory_gb() -> float:
    try:
        import psutil  # type: ignore

        return float(psutil.virtual_memory().total) / (1024**3)
    except Exception:
        pass

    try:
        import ctypes

        class MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatusEx()
        status.dwLength = ctypes.sizeof(MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return float(status.ullTotalPhys) / (1024**3)
    except Exception:
        pass
    return 0.0


def _select_auto_model_preset() -> dict:
    cpu_count = max(1, os.cpu_count() or 1)
    memory_gb = _detect_total_memory_gb()
    force_enable = _env_bool("HUNTER_VISUAL_FORCE_ENABLE")
    force_disable = _env_bool("HUNTER_VISUAL_DISABLE")
    hardware_too_low = cpu_count <= 1 or (0 < memory_gb < 3.5)
    visual_enabled = not force_disable and (force_enable or not hardware_too_low)
    disabled_reason = ""
    if force_disable:
        disabled_reason = "disabled_by_env"
    elif hardware_too_low and not force_enable:
        disabled_reason = "hardware_too_low"

    low_end = cpu_count <= 2 or (0 < memory_gb < 6)
    high_end = cpu_count >= 8 and (memory_gb == 0 or memory_gb >= 16)

    if not visual_enabled:
        profile = "disabled"
        max_threads = 1
        max_concurrency = 0
        timeout_ms = 0
        queue_timeout_ms = 0
        threshold = DEFAULT_THRESHOLD
    elif low_end:
        profile = "low_end"
        max_threads = 1
        max_concurrency = 1
        timeout_ms = 3200
        queue_timeout_ms = 1200
        threshold = DEFAULT_THRESHOLD
    elif high_end:
        profile = "performance"
        max_threads = min(4, max(2, cpu_count // 4))
        max_concurrency = 3
        timeout_ms = 1300
        queue_timeout_ms = 700
        threshold = DEFAULT_THRESHOLD
    else:
        profile = "balanced"
        max_threads = min(2, max(1, cpu_count // 2))
        max_concurrency = 2
        timeout_ms = 1800
        queue_timeout_ms = 900
        threshold = DEFAULT_THRESHOLD

    if visual_enabled:
        max_concurrency = _env_int("HUNTER_VISUAL_MAX_CONCURRENCY", max_concurrency, 1, 4)
        timeout_ms = _env_int("HUNTER_VISUAL_TIMEOUT_MS", timeout_ms, 300, 10000)
        queue_timeout_ms = _env_int("HUNTER_VISUAL_QUEUE_TIMEOUT_MS", queue_timeout_ms, 50, 3000)
        queue_limit = _env_int("HUNTER_VISUAL_QUEUE_LIMIT", max(2, max_concurrency * 4), 1, 32)
    else:
        queue_limit = 0

    return {
        "profile": profile,
        "cpu_count": cpu_count,
        "memory_gb": round(memory_gb, 1) if memory_gb else None,
        "visual_enabled": visual_enabled,
        "disabled_reason": disabled_reason,
        "model_key": AUTO_MODEL_KEY,
        "model_name": "CLIP ViT-B/32 ONNX int8",
        "backend": "onnx",
        "device": "cpu",
        "input_size": 224,
        "threshold": threshold,
        "timeout_ms": timeout_ms,
        "max_threads": max_threads,
        "max_concurrency": max_concurrency,
        "queue_timeout_ms": queue_timeout_ms,
        "queue_limit": queue_limit,
        "source_policy": "domestic_mirror_only",
    }


def visual_runtime_policy(config: dict | None = None) -> dict:
    preset = _select_auto_model_preset()
    timeout_ms = int(preset.get("timeout_ms") or 0)
    if preset.get("visual_enabled") and config:
        try:
            configured_timeout = int(config.get("timeout_ms") or 0)
        except (TypeError, ValueError):
            configured_timeout = 0
        if configured_timeout > 0:
            if preset.get("profile") == "low_end":
                timeout_ms = max(timeout_ms, configured_timeout)
            else:
                timeout_ms = configured_timeout
    preset["effective_timeout_ms"] = max(0, min(10000, timeout_ms))
    return preset


def _candidate_from_base(base: str) -> str:
    clean = str(base or "").strip()
    if not clean:
        return ""
    if "{repo}" in clean or "{path}" in clean or "{file}" in clean:
        return clean.format(
            repo=AUTO_MODEL_REPO,
            path=AUTO_MODEL_RELATIVE_PATH,
            file=AUTO_MODEL_FILENAME,
        )
    lower = clean.lower()
    if lower.startswith("file:") or lower.endswith(".onnx") or "/resolve/" in lower:
        return clean
    return f"{clean.rstrip('/')}/{AUTO_MODEL_REPO}/resolve/main/{AUTO_MODEL_RELATIVE_PATH}?download=true"


def _model_download_candidates() -> list[dict[str, str]]:
    candidates: list[dict[str, str]] = []
    exact = str(os.environ.get("HUNTER_VISUAL_MODEL_URL") or "").strip()
    if exact:
        candidates.append({"label": "env:HUNTER_VISUAL_MODEL_URL", "url": exact})

    for env_name in ("HUNTER_VISUAL_MODEL_MIRROR", "HUNTER_MODEL_MIRROR", "HUNTER_MODEL_PROXY_BASE"):
        url = _candidate_from_base(os.environ.get(env_name) or "")
        if url:
            candidates.append({"label": f"env:{env_name}", "url": url})

    candidates.extend(
        [
            {
                "label": "hf-mirror",
                "url": f"https://hf-mirror.com/{AUTO_MODEL_REPO}/resolve/main/{AUTO_MODEL_RELATIVE_PATH}?download=true",
            },
            {
                "label": "modelscope",
                "url": f"https://modelscope.cn/models/{AUTO_MODEL_REPO}/resolve/master/{AUTO_MODEL_RELATIVE_PATH}",
            },
        ]
    )

    deduped: list[dict[str, str]] = []
    seen: set[str] = set()
    for candidate in candidates:
        url = candidate["url"].strip()
        if url and url not in seen:
            deduped.append({"label": candidate["label"], "url": url})
            seen.add(url)
    return deduped


def _configured_proxy() -> tuple[str, str]:
    for env_name in ("HUNTER_VISUAL_MODEL_PROXY", "HUNTER_MODEL_PROXY", "HUNTER_DOMESTIC_PROXY"):
        value = str(os.environ.get(env_name) or "").strip()
        if value:
            return value, env_name
    return "", ""


def _download_opener() -> tuple[Any, str]:
    proxy_url, proxy_env = _configured_proxy()
    if proxy_url:
        handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        return urllib.request.build_opener(handler), proxy_env
    return urllib.request.build_opener(urllib.request.ProxyHandler({})), ""


def _redact_url(url: str) -> str:
    clean = str(url or "").strip()
    if not clean:
        return ""
    if "://" not in clean:
        return clean
    scheme, rest = clean.split("://", 1)
    if "@" in rest:
        rest = "***@" + rest.rsplit("@", 1)[1]
    if "?" in rest:
        rest = rest.split("?", 1)[0] + "?..."
    return f"{scheme}://{rest}"


def _module_status(import_name: str, label: str | None = None) -> dict:
    try:
        module = __import__(import_name)
    except Exception as exc:
        return {
            "name": label or import_name,
            "installed": False,
            "version": "",
            "error": str(exc),
        }
    version = str(getattr(module, "__version__", "") or "")
    return {
        "name": label or import_name,
        "installed": True,
        "version": version,
        "error": "",
    }


def visual_dependency_statuses() -> dict:
    return {
        "pillow": _module_status("PIL", "Pillow"),
        "numpy": _module_status("numpy"),
        "onnxruntime": _module_status("onnxruntime"),
    }


def _missing_runtime_dependencies(dependencies: dict | None = None) -> list[str]:
    deps = dependencies or visual_dependency_statuses()
    return [
        name
        for name in ("numpy", "onnxruntime")
        if not bool((deps.get(name) or {}).get("installed"))
    ]


def runtime_diagnostics() -> dict:
    policy = visual_runtime_policy()
    dependencies = visual_dependency_statuses()
    return {
        "policy": policy,
        "dependencies": dependencies,
        "missing_dependencies": _missing_runtime_dependencies(dependencies),
        "active_model": database.get_active_visual_model_config(),
        "health": model_status(load_session=False),
        "cache": cache_diagnostics(),
        "circuit": circuit_diagnostics(),
        "image_input": image_input_failure_diagnostics(),
        "queue": inference_queue_diagnostics(policy),
        "storage": database.get_visual_storage_stats(),
    }


def _is_valid_model_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size >= AUTO_MODEL_MIN_BYTES
    except OSError:
        return False


def local_model_diagnostics(path: Path | None = None) -> dict[str, Any]:
    """Return the runtime-local auto model file state used by setup/status UI."""
    target = path or model_target_path()
    exists = False
    size_bytes = 0
    try:
        exists = target.is_file()
        size_bytes = int(target.stat().st_size) if exists else 0
    except OSError:
        exists = False
        size_bytes = 0
    valid = bool(exists and size_bytes >= AUTO_MODEL_MIN_BYTES)
    if valid:
        reason = "ok"
    elif exists:
        reason = f"file_too_small:{size_bytes}"
    else:
        reason = "not_found"
    return {
        "path": str(target),
        "exists": exists,
        "size_bytes": size_bytes,
        "min_valid_size_bytes": AUTO_MODEL_MIN_BYTES,
        "valid": valid,
        "reason": reason,
    }


def _with_local_model_fields(status: dict[str, Any], target: dict[str, Any] | None = None) -> dict[str, Any]:
    target_info = target or local_model_diagnostics()
    status["target_model"] = target_info
    status["detected_local_model"] = bool(target_info.get("valid"))
    status["configured"] = bool(status.get("model"))
    return status


def reconcile_visual_model_config(*, force: bool = True) -> dict:
    """Detect a valid local auto model and make DB state match runtime truth."""
    global _LAST_MODEL_RECONCILE_AT
    now = time.monotonic()
    if not force and now - float(_LAST_MODEL_RECONCILE_AT or 0.0) < MODEL_RECONCILE_INTERVAL_SECONDS:
        return {
            "changed": False,
            "active": database.get_active_visual_model_config(),
            "source": "throttled",
            "target_model": local_model_diagnostics(),
        }
    _LAST_MODEL_RECONCILE_AT = now
    active = database.get_active_visual_model_config()
    target = model_target_path()
    target_info = local_model_diagnostics(target)
    changed = False
    if active:
        active_path = Path(str(active.get("model_path") or "")).expanduser()
        if _is_valid_model_file(active_path):
            return {
                "changed": False,
                "active": active,
                "source": active.get("installed_source") or "database",
                "target_model": target_info,
            }

    if bool(target_info.get("valid")):
        preset = _select_auto_model_preset()
        if preset.get("visual_enabled", True):
            active = database.upsert_visual_model_config(
                model_key=preset["model_key"],
                enabled=True,
                backend=preset["backend"],
                model_path=str(target),
                input_size=preset["input_size"],
                threshold=DEFAULT_THRESHOLD,
                device=preset["device"],
                timeout_ms=preset["timeout_ms"],
                max_threads=preset["max_threads"],
                installed_source="local_existing",
                managed_by_auto_setup=True,
            )
            clear_runtime_caches(include_session=True)
            changed = True
    return {
        "changed": changed,
        "active": active,
        "source": (active or {}).get("installed_source") or "",
        "target_model": target_info,
    }


def get_auto_setup_plan() -> dict:
    reconcile_visual_model_config(force=True)
    preset = visual_runtime_policy()
    target = model_target_path()
    proxy_url, proxy_env = _configured_proxy()
    candidates = _model_download_candidates()
    target_info = local_model_diagnostics(target)
    return {
        "preset": preset,
        "target": target_info,
        "sources": [
            {
                "label": item["label"],
                "url": _redact_url(item["url"]),
                "from_env": item["label"].startswith("env:"),
            }
            for item in candidates
        ],
        "proxy": {
            "enabled": bool(proxy_url),
            "env_name": proxy_env,
        },
        "runtime": runtime_diagnostics(),
        "current_job": get_auto_setup_status(),
    }


def _snapshot_auto_setup_job(job: dict[str, Any] | None) -> dict[str, Any]:
    if not job:
        return {
            "job_id": "",
            "status": "idle",
            "stage": "idle",
            "percent": 0,
            "message": "尚未执行一键配置模型",
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "started_at": "",
            "finished_at": "",
            "error": "",
        }
    return {
        key: (value.copy() if isinstance(value, dict) else value)
        for key, value in job.items()
    }


def _trim_auto_setup_jobs_locked() -> None:
    while len(AUTO_SETUP_JOBS) > AUTO_SETUP_MAX_JOB_HISTORY:
        for job_id, job in list(AUTO_SETUP_JOBS.items()):
            if job_id != AUTO_SETUP_CURRENT_JOB_ID and job.get("status") not in {"queued", "running", "cancelling"}:
                del AUTO_SETUP_JOBS[job_id]
                break
        else:
            return


def _update_auto_setup_job(job_id: str, **updates: Any) -> dict[str, Any]:
    with AUTO_SETUP_LOCK:
        job = AUTO_SETUP_JOBS.get(job_id)
        if not job:
            return {}
        job.update(updates)
        job["updated_at"] = database.now_beijing_str()
        return _snapshot_auto_setup_job(job)


def _auto_setup_cancel_requested(job_id: str) -> bool:
    with AUTO_SETUP_LOCK:
        job = AUTO_SETUP_JOBS.get(job_id)
        return bool(job and job.get("cancel_requested"))


def _raise_if_auto_setup_cancelled(job_id: str) -> None:
    if _auto_setup_cancel_requested(job_id):
        raise AutoSetupCancelled("auto setup cancelled")


def get_auto_setup_status(job_id: str | None = None) -> dict[str, Any]:
    with AUTO_SETUP_LOCK:
        target_id = str(job_id or "").strip() or AUTO_SETUP_CURRENT_JOB_ID
        return _snapshot_auto_setup_job(AUTO_SETUP_JOBS.get(target_id))


def start_auto_setup(force: bool = False) -> dict[str, Any]:
    global AUTO_SETUP_CURRENT_JOB_ID
    previous_config = database.get_visual_model_config(AUTO_MODEL_KEY) or {}
    with AUTO_SETUP_LOCK:
        current = AUTO_SETUP_JOBS.get(AUTO_SETUP_CURRENT_JOB_ID)
        if current and current.get("status") in {"queued", "running", "cancelling"}:
            return _snapshot_auto_setup_job(current)

        job_id = uuid.uuid4().hex[:12]
        AUTO_SETUP_CURRENT_JOB_ID = job_id
        AUTO_SETUP_JOBS[job_id] = {
            "job_id": job_id,
            "status": "queued",
            "stage": "queued",
            "percent": 1,
            "message": "准备检测本机配置",
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "force": bool(force),
            "selected_profile": None,
            "selected_source": "",
            "target_path": "",
            "ready": False,
            "warning": "",
            "error": "",
            "cancel_requested": False,
            "target_created_by_job": False,
            "previous_config": previous_config,
            "started_at": database.now_beijing_str(),
            "updated_at": database.now_beijing_str(),
            "finished_at": "",
        }
        _trim_auto_setup_jobs_locked()
        snapshot = _snapshot_auto_setup_job(AUTO_SETUP_JOBS[job_id])

    thread = threading.Thread(
        target=_run_auto_setup,
        args=(job_id, bool(force)),
        daemon=True,
        name="visual-model-auto-setup",
    )
    thread.start()
    return snapshot


def _cleanup_auto_setup_artifacts(
    target: Path | None = None,
    *,
    delete_target: bool = True,
    delete_config: bool = True,
    previous_config: dict | None = None,
) -> dict:
    target_path = target or model_target_path()
    paths = [target_path.with_suffix(target_path.suffix + ".download")]
    if delete_target:
        paths.insert(0, target_path)
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    for path in paths:
        try:
            resolved = path.resolve()
            root = model_storage_dir().resolve()
            if resolved != root and root not in resolved.parents:
                failed.append({"path": str(path), "error": "unsafe_path"})
                continue
            if resolved.exists():
                if resolved.is_dir():
                    continue
                resolved.unlink()
                deleted.append(str(resolved))
        except Exception as exc:
            failed.append({"path": str(path), "error": str(exc)})
    try:
        storage = model_storage_dir().resolve()
        if storage.exists() and not any(storage.iterdir()):
            storage.rmdir()
            deleted.append(str(storage))
        models_root = database.DB_FILE.parent / "models"
        if models_root.exists() and models_root.is_dir() and not any(models_root.iterdir()):
            models_root.rmdir()
            deleted.append(str(models_root.resolve()))
    except Exception as exc:
        failed.append({"path": str(model_storage_dir()), "error": str(exc)})
    if delete_config:
        try:
            database.delete_visual_model_config(AUTO_MODEL_KEY)
        except Exception as exc:
            failed.append({"path": f"visual_model_config:{AUTO_MODEL_KEY}", "error": str(exc)})
    if previous_config:
        try:
            previous_path = Path(str(previous_config.get("model_path") or ""))
            if previous_path.is_file():
                database.upsert_visual_model_config(
                    model_key=str(previous_config.get("model_key") or AUTO_MODEL_KEY),
                    enabled=bool(previous_config.get("enabled", True)),
                    backend=str(previous_config.get("backend") or "onnx"),
                    model_path=str(previous_path),
                    input_size=int(previous_config.get("input_size") or 224),
                    threshold=float(previous_config.get("threshold") or DEFAULT_THRESHOLD),
                    device=str(previous_config.get("device") or "cpu"),
                    timeout_ms=int(previous_config.get("timeout_ms") or 1200),
                    max_threads=int(previous_config.get("max_threads") or 1),
                    installed_source=str(previous_config.get("installed_source") or ""),
                    managed_by_auto_setup=bool(previous_config.get("managed_by_auto_setup")),
                )
        except Exception as exc:
            failed.append({"path": f"restore_visual_model_config:{AUTO_MODEL_KEY}", "error": str(exc)})
    clear_runtime_caches(include_session=True)
    return {"deleted_paths": deleted, "failed_paths": failed}


def _job_previous_config(job: dict[str, Any] | None) -> dict | None:
    value = (job or {}).get("previous_config")
    return value if isinstance(value, dict) and value else None


def cancel_auto_setup(job_id: str | None = None) -> dict:
    with AUTO_SETUP_LOCK:
        target_id = str(job_id or "").strip() or AUTO_SETUP_CURRENT_JOB_ID
        job = AUTO_SETUP_JOBS.get(target_id)
        if not job:
            cleanup = _cleanup_auto_setup_artifacts(delete_target=False, delete_config=False)
            return {
                "job_id": target_id,
                "status": "cancelled",
                "stage": "cancelled",
                "percent": 0,
                "message": "没有正在配置的模型任务，已清理临时下载文件",
                "cleanup": cleanup,
            }
        if job.get("status") in {"done", "error", "cancelled"}:
            cleanup = _cleanup_auto_setup_artifacts(
                Path(str(job.get("target_path") or model_target_path())),
                delete_target=bool(job.get("target_created_by_job")),
                previous_config=_job_previous_config(job),
            )
            job.update({
                "status": "cancelled",
                "stage": "cancelled",
                "percent": max(0, min(100, int(job.get("percent") or 0))),
                "message": "已取消模型配置并清理本次下载文件",
                "cancel_requested": True,
                "cleanup": cleanup,
                "ready": False,
                "finished_at": database.now_beijing_str(),
                "updated_at": database.now_beijing_str(),
            })
            return _snapshot_auto_setup_job(job)
        job["cancel_requested"] = True
        job["status"] = "cancelling"
        job["stage"] = "cancel"
        job["message"] = "正在取消模型配置并清理本次下载文件"
        job["updated_at"] = database.now_beijing_str()
        return _snapshot_auto_setup_job(job)


def uninstall_visual_model_config() -> dict:
    active = database.get_active_visual_model_config()
    configs = database.get_visual_model_configs()
    paths: list[Path] = [model_target_path(), model_target_path().with_suffix(model_target_path().suffix + ".download")]
    if active and active.get("model_path"):
        paths.append(Path(str(active.get("model_path") or "")).expanduser())

    deleted_paths: list[str] = []
    failed_paths: list[dict[str, str]] = []
    models_root = (database.DB_FILE.parent / "models").resolve()
    for path in paths:
        try:
            resolved = path.resolve()
            if resolved != models_root and models_root not in resolved.parents:
                failed_paths.append({"path": str(path), "error": "unsafe_path"})
                continue
            if resolved.exists() and resolved.is_file():
                resolved.unlink()
                deleted_paths.append(str(resolved))
        except Exception as exc:
            failed_paths.append({"path": str(path), "error": str(exc)})

    deleted_configs = 0
    for config in configs:
        deleted_configs += database.delete_visual_model_config(str(config.get("model_key") or ""))
    deleted_embeddings = database.clear_image_embedding_cache()
    cleared_rule_embeddings = database.clear_rule_visual_image_embeddings()
    database.set_state(MODEL_VALIDATION_STATE_KEY, "")
    clear_runtime_caches(include_session=True)
    with AUTO_SETUP_LOCK:
        for job in AUTO_SETUP_JOBS.values():
            if job.get("status") in {"queued", "running", "cancelling"}:
                job["cancel_requested"] = True
                job["status"] = "cancelling"
                job["stage"] = "cancel"
                job["message"] = "正在卸载模型配置并停止自动配置任务"
                job["updated_at"] = database.now_beijing_str()
    return {
        "deleted_paths": deleted_paths,
        "failed_paths": failed_paths,
        "deleted_model_configs": deleted_configs,
        "deleted_image_embeddings": deleted_embeddings,
        "cleared_rule_embeddings": cleared_rule_embeddings,
        "active_model_before": active,
        "storage": database.get_visual_storage_stats(),
    }


def _download_auto_model(url: str, label: str, target: Path, job_id: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target.with_suffix(target.suffix + ".download")
    temp_path.unlink(missing_ok=True)
    _raise_if_auto_setup_cancelled(job_id)

    opener, proxy_env = _download_opener()
    proxy_text = f"，代理={proxy_env}" if proxy_env else ""
    _update_auto_setup_job(
        job_id,
        status="running",
        stage="download",
        percent=20,
        message=f"正在通过 {label} 下载模型{proxy_text}",
        selected_source=label,
    )

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 XianyuHunterPro/1.0",
            "Accept": "application/octet-stream,*/*;q=0.8",
        },
    )
    downloaded = 0
    last_update = 0.0
    try:
        with opener.open(request, timeout=8) as response:
            raw_total = response.headers.get("Content-Length") or ""
            try:
                total = int(raw_total)
            except ValueError:
                total = 0
            _update_auto_setup_job(job_id, total_bytes=total, downloaded_bytes=0)
            with temp_path.open("wb") as file:
                while True:
                    _raise_if_auto_setup_cancelled(job_id)
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    file.write(chunk)
                    downloaded += len(chunk)
                    _raise_if_auto_setup_cancelled(job_id)
                    now = time.monotonic()
                    if now - last_update >= 0.35:
                        if total > 0:
                            percent = 20 + min(60, int((downloaded / total) * 60))
                        else:
                            percent = 20 + min(60, int((downloaded / (90 * 1024 * 1024)) * 60))
                        _update_auto_setup_job(
                            job_id,
                            percent=percent,
                            downloaded_bytes=downloaded,
                            total_bytes=total,
                            message=f"已下载 {downloaded // (1024 * 1024)}MB",
                        )
                        last_update = now
    except AutoSetupCancelled:
        temp_path.unlink(missing_ok=True)
        raise
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise

    if downloaded < AUTO_MODEL_MIN_BYTES:
        temp_path.unlink(missing_ok=True)
        raise RuntimeError(f"downloaded file is too small: {downloaded} bytes")
    _raise_if_auto_setup_cancelled(job_id)
    temp_path.replace(target)
    _update_auto_setup_job(
        job_id,
        percent=82,
        downloaded_bytes=downloaded,
        total_bytes=downloaded,
        target_created_by_job=True,
        message=f"模型下载完成 {downloaded // (1024 * 1024)}MB",
    )


def _run_auto_setup(job_id: str, force: bool) -> None:
    try:
        _raise_if_auto_setup_cancelled(job_id)
        _update_auto_setup_job(
            job_id,
            status="running",
            stage="hardware",
            percent=5,
            message="正在检测 CPU 和内存",
        )
        preset = _select_auto_model_preset()
        target = model_storage_dir() / AUTO_MODEL_FILENAME
        _raise_if_auto_setup_cancelled(job_id)
        _update_auto_setup_job(
            job_id,
            stage="select",
            percent=12,
            selected_profile=preset,
            target_path=str(target),
            message=f"已选择 {preset['profile']} 参数：CPU {preset['max_threads']} 线程",
        )
        if not preset.get("visual_enabled", True):
            _raise_if_auto_setup_cancelled(job_id)
            warning = f"当前机器配置过低，已保持图片识别关闭：{preset.get('disabled_reason') or 'disabled'}"
            _update_auto_setup_job(
                job_id,
                status="done",
                stage="done",
                percent=100,
                ready=False,
                warning=warning,
                message=warning,
                finished_at=database.now_beijing_str(),
            )
            return

        dependencies = visual_dependency_statuses()
        missing = _missing_runtime_dependencies(dependencies)
        _raise_if_auto_setup_cancelled(job_id)
        _update_auto_setup_job(
            job_id,
            stage="dependency",
            percent=16,
            dependencies=dependencies,
            message="正在检查图片识别推理依赖",
        )
        if missing:
            readable = ", ".join(missing)
            raise RuntimeError(
                f"图片识别推理依赖缺失：{readable}。请安装 requirements.txt 后重新启动，或使用包含推理依赖的新发布包。"
            )

        if target.is_file() and target.stat().st_size >= AUTO_MODEL_MIN_BYTES and not force:
            _raise_if_auto_setup_cancelled(job_id)
            _update_auto_setup_job(
                job_id,
                stage="reuse",
                percent=82,
                downloaded_bytes=target.stat().st_size,
                total_bytes=target.stat().st_size,
                selected_source="local_cache",
                message="检测到本地模型文件，跳过下载",
            )
        else:
            errors: list[str] = []
            for candidate in _model_download_candidates():
                try:
                    _raise_if_auto_setup_cancelled(job_id)
                    _download_auto_model(candidate["url"], candidate["label"], target, job_id)
                    break
                except Exception as exc:
                    if isinstance(exc, AutoSetupCancelled):
                        raise
                    errors.append(f"{candidate['label']}: {exc}")
                    logging.warning("visual model download failed from %s: %s", candidate["label"], exc)
                    _update_auto_setup_job(
                        job_id,
                        percent=20,
                        message=f"{candidate['label']} 下载失败，正在尝试下一个国内源",
                        error=str(exc),
                    )
            else:
                raise RuntimeError("; ".join(errors) or "no domestic model source configured")

        _raise_if_auto_setup_cancelled(job_id)
        _update_auto_setup_job(job_id, stage="configure", percent=90, message="正在写入模型配置")
        current_job = get_auto_setup_status(job_id)
        config = database.upsert_visual_model_config(
            model_key=preset["model_key"],
            enabled=True,
            backend=preset["backend"],
            model_path=str(target),
            input_size=preset["input_size"],
            threshold=preset["threshold"],
            device=preset["device"],
            timeout_ms=preset["timeout_ms"],
            max_threads=preset["max_threads"],
            installed_source=str(current_job.get("selected_source") or "auto_setup"),
            managed_by_auto_setup=True,
        )
        clear_runtime_caches(include_session=True)

        _raise_if_auto_setup_cancelled(job_id)
        _update_auto_setup_job(job_id, stage="healthcheck", percent=96, message="正在验证模型可用性")
        health = model_status(config, validate=True)
        ready = bool(health.get("ready"))
        warning = "" if ready else f"模型文件已配置，但运行时不可用：{health.get('reason')}"
        _update_auto_setup_job(
            job_id,
            status="done",
            stage="done",
            percent=100,
            message="视觉模型已配置完成" if ready else warning,
            ready=ready,
            warning=warning,
            error="",
            health=health,
            finished_at=database.now_beijing_str(),
        )
    except AutoSetupCancelled:
        logging.info("visual model auto setup cancelled: job_id=%s", job_id)
        current = get_auto_setup_status(job_id)
        target_text = str(current.get("target_path") or "")
        cleanup = _cleanup_auto_setup_artifacts(
            Path(target_text) if target_text else None,
            delete_target=bool(current.get("target_created_by_job")),
            previous_config=_job_previous_config(current),
        )
        _update_auto_setup_job(
            job_id,
            status="cancelled",
            stage="cancelled",
            percent=max(0, min(100, int(current.get("percent") or 0))),
            message="已取消模型配置并清理本次下载文件",
            ready=False,
            warning="",
            error="",
            cleanup=cleanup,
            finished_at=database.now_beijing_str(),
        )
    except Exception as exc:
        logging.exception("visual model auto setup failed")
        current = get_auto_setup_status(job_id)
        _update_auto_setup_job(
            job_id,
            status="error",
            stage="error",
            percent=max(1, int(current.get("percent") or 1)),
            message="视觉模型自动配置失败",
            error=str(exc),
            finished_at=database.now_beijing_str(),
        )


def download_image(url: str, timeout_seconds: float = IMAGE_DOWNLOAD_TIMEOUT_SECONDS) -> tuple[Image.Image, bytes]:
    clean = str(url or "").strip()
    if not clean.startswith(("http://", "https://")):
        raise ValueError("invalid image url")
    request = urllib.request.Request(
        clean,
        headers={
            "User-Agent": "Mozilla/5.0 XianyuHunterPro/1.0",
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        },
    )
    timeout = max(0.5, min(8.0, float(timeout_seconds or IMAGE_DOWNLOAD_TIMEOUT_SECONDS)))
    with urllib.request.urlopen(request, timeout=timeout) as response:
        content_length = response.headers.get("Content-Length")
        if content_length and int(content_length) > MAX_IMAGE_BYTES:
            raise ValueError("remote image is too large")
        data = response.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("remote image is too large")
    return _open_image(data), data


def _cache_key(model_key: str, image_url: str) -> str:
    raw = f"{model_key}\n{image_url}".encode("utf-8", errors="ignore")
    return hashlib.sha256(raw).hexdigest()


def _embedding_to_json(vector: list[float]) -> str:
    return json.dumps([round(float(value), 6) for value in vector], separators=(",", ":"))


def _embedding_from_json(raw: str) -> list[float] | None:
    try:
        value = json.loads(raw or "")
    except Exception:
        return None
    if not isinstance(value, list) or not value:
        return None
    try:
        vector = [float(item) for item in value]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in vector):
        return None
    norm = math.sqrt(sum(item * item for item in vector))
    if not math.isfinite(norm) or norm <= 0:
        return None
    return [item / norm for item in vector]


def cosine_similarity(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    return sum(a * b for a, b in zip(left, right))


def _model_identity(config: dict) -> str:
    model_path = Path(str(config.get("model_path") or "")).expanduser()
    try:
        stat = model_path.stat()
        model_version = f"{stat.st_size}:{stat.st_mtime_ns}"
    except OSError:
        model_version = "missing"
    return "|".join(
        [
            str(config.get("model_key") or ""),
            str(model_path),
            model_version,
            str(config.get("input_size") or 224),
            str(config.get("max_threads") or 1),
        ]
    )


def _embedding_model_key(config: dict) -> str:
    model_key = str(config.get("model_key") or "visual_model")
    revision = hashlib.sha256(_model_identity(config).encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"{model_key}@{revision}"


def _status_cache_get(key: str) -> dict[str, Any] | None:
    with _RUNTIME_CACHE_LOCK:
        cached = _STATUS_CACHE.get(key)
        if not cached:
            return None
        expires_at, status = cached
        if expires_at <= time.monotonic():
            _STATUS_CACHE.pop(key, None)
            return None
        return _copy_status(status)


def _status_cache_put(key: str, status: dict[str, Any]) -> dict[str, Any]:
    with _RUNTIME_CACHE_LOCK:
        _STATUS_CACHE[key] = (time.monotonic() + STATUS_CACHE_TTL_SECONDS, _copy_status(status))
    return status


def _load_validation_record(identity: str) -> dict[str, Any] | None:
    raw = database.get_state(MODEL_VALIDATION_STATE_KEY)
    if not raw:
        return None
    try:
        record = json.loads(raw)
    except Exception:
        return None
    if not isinstance(record, dict) or record.get("identity") != identity:
        return None
    return record


def _store_validation_record(identity: str, status: dict[str, Any]) -> None:
    record = {
        "identity": identity,
        "ready": bool(status.get("ready")),
        "reason": str(status.get("reason") or ""),
        "model_key": ((status.get("model") or {}).get("model_key", "") if isinstance(status.get("model"), dict) else ""),
        "embedding_dimension": int(status.get("embedding_dimension") or 0),
        "validated_at": database.now_beijing_str(),
    }
    try:
        database.set_state(MODEL_VALIDATION_STATE_KEY, json.dumps(record, ensure_ascii=False))
        if record["model_key"]:
            database.update_visual_model_check_result(
                record["model_key"],
                ok=record["ready"],
                reason=record["reason"],
            )
        with _RUNTIME_CACHE_LOCK:
            _STATUS_CACHE.clear()
    except Exception:
        logging.exception("failed to persist visual model validation status")


def _load_onnx_session(config: dict):
    try:
        import onnxruntime as ort  # type: ignore
    except Exception as exc:
        raise RuntimeError("onnxruntime is not installed") from exc

    model_path = Path(str(config.get("model_path") or "")).expanduser()
    if not model_path.is_file():
        raise RuntimeError(f"model file not found: {model_path}")

    key = _model_identity(config)
    cached = _SESSION_CACHE.get(key)
    if cached is not None:
        return cached

    options = ort.SessionOptions()
    options.intra_op_num_threads = max(1, min(4, int(config.get("max_threads") or 1)))
    options.inter_op_num_threads = 1
    try:
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.enable_mem_pattern = True
        options.enable_cpu_mem_arena = True
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        options.add_session_config_entry("session.inter_op.allow_spinning", "0")
    except Exception:
        logging.debug("onnxruntime optimization flags are not fully supported", exc_info=True)
    session = ort.InferenceSession(str(model_path), sess_options=options, providers=["CPUExecutionProvider"])
    with _RUNTIME_CACHE_LOCK:
        _SESSION_CACHE.clear()
        _SESSION_CACHE[key] = session
    return session


def model_status(
    config: dict | None = None,
    *,
    validate: bool = False,
    load_session: bool = True,
) -> dict:
    policy = visual_runtime_policy(config)
    target_info = local_model_diagnostics()
    if not policy.get("visual_enabled", True):
        status = {
            "ready": False,
            "reason": policy.get("disabled_reason") or "visual_disabled",
            "model": config or database.get_active_visual_model_config(),
            "policy": policy,
        }
        suffix = "-validated" if validate else ("-loaded" if load_session else "-light")
        status = _with_local_model_fields(status, target_info)
        return _status_cache_put(("active-disabled" if config is None else "config-disabled") + suffix, status)

    if config is None:
        active = database.get_active_visual_model_config()
        active_path = Path(str((active or {}).get("model_path") or "")).expanduser() if active else None
        if bool(target_info.get("valid")) and (not active or not _is_valid_model_file(active_path)):
            reconcile = reconcile_visual_model_config(force=True)
            active = reconcile.get("active") or database.get_active_visual_model_config()
            target_info = reconcile.get("target_model") or target_info
        active_identity = _model_identity(active) if active else "none"
        active_cache_key = f"active-{'validated' if validate else ('loaded' if load_session else 'light')}|{active_identity}"
        cached_active = _status_cache_get(active_cache_key)
        if cached_active is not None:
            return _with_local_model_fields(cached_active, target_info)
    else:
        active = config
    if not active:
        status = {"ready": False, "reason": "no_enabled_model", "model": None, "policy": policy}
        status = _with_local_model_fields(status, target_info)
        return _status_cache_put(active_cache_key if config is None else "none", status)

    mode = "validated" if validate else ("loaded" if load_session else "light")
    cache_key = active_cache_key if config is None else f"config-{mode}|" + _model_identity(active)
    cached = _status_cache_get(cache_key)
    if cached is not None:
        return _with_local_model_fields(cached, target_info)

    if str(active.get("backend") or "onnx").lower() != "onnx":
        status = {"ready": False, "reason": "unsupported_backend", "model": active, "policy": policy}
        status = _with_local_model_fields(status, target_info)
        return _status_cache_put(cache_key, status)
    dependencies = visual_dependency_statuses()
    missing = _missing_runtime_dependencies(dependencies)
    if missing:
        status = {
            "ready": False,
            "reason": "missing_dependencies:" + ",".join(missing),
            "model": active,
            "policy": policy,
            "dependencies": dependencies,
            "missing_dependencies": missing,
        }
        status = _with_local_model_fields(status, target_info)
        return _status_cache_put(cache_key, status)
    identity = _model_identity(active)
    if not validate and not load_session:
        model_path = Path(str(active.get("model_path") or "")).expanduser()
        if not model_path.is_file():
            status = {"ready": False, "reason": f"model file not found: {model_path}", "model": active, "policy": policy, "dependencies": dependencies}
            status = _with_local_model_fields(status, target_info)
            return _status_cache_put(cache_key, status)
        validation = _load_validation_record(identity)
        if validation is None:
            status = {
                "ready": False,
                "reason": "not_validated",
                "model": active,
                "policy": policy,
                "dependencies": dependencies,
                "embedding_dimension": 0,
                "validated": False,
                "session_loaded": False,
                "configured": True,
                "validation": None,
            }
            status = _with_local_model_fields(status, target_info)
            return _status_cache_put(cache_key, status)
        status = {
            "ready": bool(validation.get("ready")),
            "reason": str(validation.get("reason") or ("ok" if validation.get("ready") else "validation_failed")),
            "model": active,
            "policy": policy,
            "dependencies": dependencies,
            "embedding_dimension": int(validation.get("embedding_dimension") or 0),
            "validated": True,
            "session_loaded": False,
            "configured": True,
            "validation": validation,
        }
        status = _with_local_model_fields(status, target_info)
        return _status_cache_put(cache_key, status)
    try:
        _load_onnx_session(active)
        embedding_dimension = 0
        if validate:
            test_image = Image.new("RGB", (max(64, min(512, int(active.get("input_size") or 224))),) * 2, (127, 127, 127))
            embedding_dimension = len(encode_image(test_image, active))
    except Exception as exc:
        status = {
            "ready": False,
            "reason": str(exc),
            "model": active,
            "policy": policy,
            "dependencies": dependencies,
            "validated": bool(validate),
            "session_loaded": False,
        }
        if validate:
            _store_validation_record(identity, status)
            status["validation"] = _load_validation_record(identity)
        status = _with_local_model_fields(status, target_info)
        return _status_cache_put(cache_key, status)
    status = {
        "ready": True,
        "reason": "ok",
        "model": active,
        "policy": policy,
        "dependencies": dependencies,
        "embedding_dimension": embedding_dimension,
        "validated": bool(validate),
        "session_loaded": True,
    }
    if validate:
        _store_validation_record(identity, status)
        status["validation"] = _load_validation_record(identity)
    status = _with_local_model_fields(status, target_info)
    return _status_cache_put(cache_key, status)


def _clip_numpy_state():
    try:
        import numpy as np  # type: ignore
    except Exception as exc:
        raise RuntimeError("numpy is not installed") from exc

    with _RUNTIME_CACHE_LOCK:
        if _CLIP_NUMPY_CACHE.get("module") is np:
            return np, _CLIP_NUMPY_CACHE["mean"], _CLIP_NUMPY_CACHE["std"]
        mean = np.asarray([0.48145466, 0.4578275, 0.40821073], dtype="float32")
        std = np.asarray([0.26862954, 0.26130258, 0.27577711], dtype="float32")
        _CLIP_NUMPY_CACHE["module"] = np
        _CLIP_NUMPY_CACHE["mean"] = mean
        _CLIP_NUMPY_CACHE["std"] = std
        return np, mean, std


def _preprocess_for_clip(image: Image.Image, size: int):
    np, mean, std = _clip_numpy_state()
    rgb = ImageOps.fit(image.convert("RGB"), (size, size), method=Image.Resampling.BICUBIC)
    arr = np.asarray(rgb).astype("float32") / 255.0
    arr = (arr - mean) / std
    return arr.transpose(2, 0, 1)[None, ...]


def _candidate_output_priority(name: str) -> int:
    lower = str(name or "").lower()
    if "image_embeds" in lower or "image_embedding" in lower:
        return 0
    if "embed" in lower or "projection" in lower:
        return 1
    if "pooler" in lower:
        return 2
    if "last_hidden_state" in lower:
        return 5
    return 10


def _coerce_embedding_candidate(output: Any, np: Any):
    arr = np.asarray(output)
    if arr.size <= 0:
        return None
    if arr.ndim == 1:
        vector = arr
    elif arr.ndim == 2:
        vector = arr[0] if arr.shape[0] >= 1 else None
    elif arr.ndim == 3:
        vector = arr[0, 0, :] if arr.shape[0] >= 1 and arr.shape[1] >= 1 else None
    else:
        return None
    if vector is None:
        return None
    vector = np.asarray(vector).reshape(-1)
    if not (MIN_EMBEDDING_DIMENSIONS <= int(vector.size) <= MAX_EMBEDDING_DIMENSIONS):
        return None
    return vector.astype("float32")


def _select_embedding_vector(outputs: list[Any], output_defs: list[Any], np: Any):
    candidates: list[tuple[int, int, str, Any]] = []
    for index, output in enumerate(outputs):
        name = str(getattr(output_defs[index], "name", f"output_{index}") if index < len(output_defs) else f"output_{index}")
        vector = _coerce_embedding_candidate(output, np)
        if vector is not None:
            candidates.append((_candidate_output_priority(name), index, name, vector))
    if not candidates:
        descriptions = []
        for index, output in enumerate(outputs):
            name = str(getattr(output_defs[index], "name", f"output_{index}") if index < len(output_defs) else f"output_{index}")
            descriptions.append(f"{name}:{tuple(np.asarray(output).shape)}")
        raise RuntimeError("model returned no supported embedding output: " + ", ".join(descriptions[:6]))
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][3]


def encode_image(image: Image.Image, config: dict) -> list[float]:
    session = _load_onnx_session(config)
    inputs = session.get_inputs()
    if not inputs:
        raise RuntimeError("model has no inputs")
    size = max(64, min(512, int(config.get("input_size") or 224)))
    tensor = _preprocess_for_clip(image, size)
    np, _, _ = _clip_numpy_state()
    outputs = session.run(None, {inputs[0].name: tensor})
    vector = _select_embedding_vector(outputs, session.get_outputs(), np)
    norm = float(np.linalg.norm(vector))
    if not math.isfinite(norm) or norm <= 0:
        raise RuntimeError("model returned invalid embedding")
    vector = vector / norm
    return [float(value) for value in vector.tolist()]


def _hash_matches(rule_hash: str, item_hash: str) -> bool:
    return bool(rule_hash and item_hash and hamming_hex(rule_hash, item_hash) <= 4)


def _rule_image_refs(rule: dict) -> list[dict]:
    visual = rule.get("visual") or {}
    refs = visual.get("images")
    if isinstance(refs, list) and refs:
        normalized: list[dict] = []
        for item in refs:
            if isinstance(item, dict) and str(item.get("image_path") or "").strip():
                normalized.append(item)
        return normalized[:MAX_RULE_VISUAL_IMAGES]
    if str(visual.get("image_path") or "").strip():
        return [
            {
                "id": 0,
                "keyword": rule.get("keyword") or "",
                "image_path": visual.get("image_path") or "",
                "image_hash": visual.get("image_hash") or "",
                "embedding_json": visual.get("embedding_json") or "",
                "model_key": visual.get("model_key") or "",
                "sort_order": 0,
            }
        ]
    return []


def _rule_embedding_cache_key(rule: dict, config: dict, image_ref: dict | None = None) -> str:
    visual = rule.get("visual") or {}
    ref = image_ref or visual
    raw = "|".join(
        [
            str(rule.get("keyword") or ""),
            str(ref.get("id") or ""),
            _embedding_model_key(config),
            str(ref.get("image_path") or ""),
            str(ref.get("image_hash") or ""),
            str(ref.get("model_key") or ""),
            hashlib.sha256(str(ref.get("embedding_json") or "").encode("utf-8")).hexdigest(),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()


def ensure_rule_image_embedding(
    rule: dict,
    image_ref: dict,
    config: dict,
    trace: dict[str, str] | None = None,
) -> list[float] | None:
    model_key = _embedding_model_key(config)
    cache_key = _rule_embedding_cache_key(rule, config, image_ref)
    cached_vector = _lru_get(_RULE_EMBEDDING_CACHE, cache_key)
    if cached_vector:
        return cached_vector

    existing = _embedding_from_json(str(image_ref.get("embedding_json") or ""))
    if existing and str(image_ref.get("model_key") or "") == model_key:
        _lru_put(_RULE_EMBEDDING_CACHE, cache_key, existing, MAX_RULE_EMBEDDINGS)
        return existing

    image_path = database.resolve_rule_visual_image_path(str(image_ref.get("image_path") or ""))
    if not image_path:
        return None
    image_ref["image_path"] = str(image_path)
    if trace is not None:
        trace["stage"] = "rule_input"
    with image_path.open("rb") as file:
        image = _open_image(file.read())
    if trace is not None:
        trace["stage"] = "rule_inference"
    try:
        vector = encode_image(image, config)
    except Exception as exc:
        raise VisualModelInferenceError(str(exc)) from exc
    embedding_json = _embedding_to_json(vector)
    image_id = int(image_ref.get("id") or 0)
    if image_id > 0:
        database.update_rule_visual_image_embedding(image_id, embedding_json, model_key)
    else:
        database.update_rule_visual_embedding(rule["keyword"], embedding_json, model_key)
    image_ref["embedding_json"] = embedding_json
    image_ref["model_key"] = model_key
    _lru_put(_RULE_EMBEDDING_CACHE, _rule_embedding_cache_key(rule, config, image_ref), vector, MAX_RULE_EMBEDDINGS)
    return vector


def ensure_rule_embedding(rule: dict, config: dict) -> list[float] | None:
    refs = _rule_image_refs(rule)
    if not refs:
        return None
    return ensure_rule_image_embedding(rule, refs[0], config)


def ensure_rule_embeddings(
    rule: dict,
    config: dict,
    trace: dict[str, str] | None = None,
) -> list[tuple[dict, list[float]]]:
    vectors: list[tuple[dict, list[float]]] = []
    for image_ref in _rule_image_refs(rule):
        try:
            vector = ensure_rule_image_embedding(rule, image_ref, config, trace=trace)
        except VisualModelInferenceError:
            raise
        except Exception as exc:
            _log_warning_throttled(
                f"rule_image_embedding_failed:{rule.get('keyword')}:{image_ref.get('id')}:{type(exc).__name__}",
                120,
                "rule image embedding skipped for rule=%s image_id=%s: %s",
                rule.get("keyword"),
                image_ref.get("id"),
                exc,
            )
            continue
        if vector:
            vectors.append((image_ref, vector))
    return vectors


def _lookup_cached_item_embedding(cache_key: str, shortcut_hash: str = "") -> tuple[list[float] | None, str, bool, bool] | None:
    memory_cached = _lru_get(_ITEM_EMBEDDING_CACHE, cache_key)
    if memory_cached:
        vector, image_hash = memory_cached
        return (None, image_hash, True, True) if _hash_matches(shortcut_hash, image_hash) else (vector, image_hash, False, True)

    hash_cached = _lru_get(_ITEM_HASH_CACHE, cache_key)
    if hash_cached and _hash_matches(shortcut_hash, hash_cached):
        return None, hash_cached, True, True

    cached = database.get_image_embedding_cache(cache_key)
    if cached:
        image_hash = cached.get("image_hash") or ""
        if image_hash:
            _lru_put(_ITEM_HASH_CACHE, cache_key, image_hash, MAX_MEMORY_EMBEDDINGS)
        if _hash_matches(shortcut_hash, image_hash):
            return None, image_hash, True, True
        vector = _embedding_from_json(cached.get("embedding_json") or "")
        if vector:
            _lru_put(_ITEM_EMBEDDING_CACHE, cache_key, (vector, image_hash), MAX_MEMORY_EMBEDDINGS)
            return vector, image_hash, False, True
    return None


def cached_item_embedding(
    image_url: str,
    config: dict,
    shortcut_hash: str = "",
    trace: dict[str, str] | None = None,
) -> tuple[list[float] | None, str, bool, bool]:
    model_key = _embedding_model_key(config)
    cache_key = _cache_key(model_key, image_url)
    cached = _lookup_cached_item_embedding(cache_key, shortcut_hash)
    if cached:
        return cached

    owner = False
    with _RUNTIME_CACHE_LOCK:
        event = _ITEM_INFLIGHT.get(cache_key)
        if event is None:
            event = threading.Event()
            _ITEM_INFLIGHT[cache_key] = event
            owner = True
    if not owner:
        wait_seconds = max(0.3, min(10.0, (int(config.get("timeout_ms") or 1200) / 1000.0) + 0.5))
        if event.wait(wait_seconds):
            cached = _lookup_cached_item_embedding(cache_key, shortcut_hash)
            if cached:
                return cached
        raise TimeoutError("image embedding wait timeout")

    try:
        cached = _lookup_cached_item_embedding(cache_key, shortcut_hash)
        if cached:
            return cached

        image_timeout = float(config.get("image_download_timeout_seconds") or IMAGE_DOWNLOAD_TIMEOUT_SECONDS)
        if trace is not None:
            trace["stage"] = "item_download"
        try:
            image, _ = download_image(image_url, timeout_seconds=image_timeout)
        except Exception as exc:
            raise VisualImageInputError(str(exc)) from exc
        image_hash = dhash(image)
        if image_hash:
            _lru_put(_ITEM_HASH_CACHE, cache_key, image_hash, MAX_MEMORY_EMBEDDINGS)
        if _hash_matches(shortcut_hash, image_hash):
            database.save_image_embedding_cache(
                cache_key=cache_key,
                image_url=image_url,
                model_key=model_key,
                embedding_json="",
                image_hash=image_hash,
            )
            return None, image_hash, True, False

        if trace is not None:
            trace["stage"] = "item_inference"
        try:
            vector = encode_image(image, config)
        except Exception as exc:
            raise VisualModelInferenceError(str(exc)) from exc
        if not vector:
            raise VisualModelInferenceError("model returned empty embedding")
        embedding_json = _embedding_to_json(vector)
        database.save_image_embedding_cache(
            cache_key=cache_key,
            image_url=image_url,
            model_key=model_key,
            embedding_json=embedding_json,
            image_hash=image_hash,
        )
        _lru_put(_ITEM_EMBEDDING_CACHE, cache_key, (vector, image_hash), MAX_MEMORY_EMBEDDINGS)
        return vector, image_hash, False, False
    finally:
        with _RUNTIME_CACHE_LOCK:
            current = _ITEM_INFLIGHT.pop(cache_key, None)
        if current is not None:
            current.set()


def _evaluate_item_visual_core(
    item_image_url: str,
    rule: dict,
    started_at: float | None = None,
    trace: dict[str, str] | None = None,
) -> VisualFilterResult:
    started_at = started_at or time.monotonic()
    visual = rule.get("visual") or {}
    image_refs = _rule_image_refs(rule)
    image_count = len(image_refs)
    if not visual.get("enabled") or not image_refs:
        return _pass_result("no_rule_image", started_at=started_at)

    status = model_status()
    if not status.get("ready"):
        reason = f"visual_model_unavailable:{status.get('reason')}"
        _log_warning_throttled(
            f"visual_model_unavailable:{rule.get('keyword')}:{status.get('reason')}",
            120,
            "visual filter skipped for rule=%s: %s",
            rule.get("keyword"),
            reason,
        )
        return _pass_result(reason, model_ready=False, started_at=started_at, fail_open=True, image_count=image_count)

    config = status["model"]
    policy = visual_runtime_policy(config)
    if not policy.get("visual_enabled", True):
        reason = f"visual_disabled:{policy.get('disabled_reason') or 'policy'}"
        return _pass_result(reason, model_ready=False, started_at=started_at, fail_open=True, image_count=image_count, detail=str(policy))
    effective_timeout_ms = int(policy.get("effective_timeout_ms") or config.get("timeout_ms") or 1200)
    image_timeout = max(0.8, min(IMAGE_DOWNLOAD_TIMEOUT_SECONDS, (effective_timeout_ms / 1000.0) * 0.8))
    config = {
        **config,
        "timeout_ms": effective_timeout_ms,
        "image_download_timeout_seconds": image_timeout,
    }
    model_key = str(config.get("model_key") or "")
    existing_refs = []
    for ref in image_refs:
        resolved_path = database.resolve_rule_visual_image_path(str(ref.get("image_path") or ""))
        if not resolved_path:
            continue
        item_ref = dict(ref)
        item_ref["image_path"] = str(resolved_path)
        existing_refs.append(item_ref)
    if not existing_refs:
        return _pass_result("rule_image_missing", model_key=model_key, model_ready=True, started_at=started_at, fail_open=True, image_count=image_count)
    first_hash = str((existing_refs[0] or {}).get("image_hash") or "")

    try:
        if trace is not None:
            trace["stage"] = "item_cache"
        item_vector, item_hash, hash_matched, cache_hit = cached_item_embedding(
            item_image_url,
            config,
            shortcut_hash=first_hash,
            trace=trace,
        )
        if hash_matched:
            best_id = int(existing_refs[0].get("id") or 0)
            return VisualFilterResult(
                required=True,
                matched=True,
                reason="image_hash_match",
                score=1.0,
                model_key=model_key,
                model_ready=True,
                threshold=float(visual.get("threshold") or config.get("threshold") or DEFAULT_THRESHOLD),
                duration_ms=_result_duration_ms(started_at),
                cache_hit=cache_hit,
                image_count=image_count,
                compared_count=1,
                best_ref_image_id=best_id,
                detail=json.dumps(
                    {
                        "image_count": image_count,
                        "compared_count": 1,
                        "best_ref_image_id": best_id,
                        "item_hash": item_hash,
                    },
                    ensure_ascii=False,
                ),
            )
        for ref in existing_refs:
            if _hash_matches(str(ref.get("image_hash") or ""), item_hash):
                best_id = int(ref.get("id") or 0)
                return VisualFilterResult(
                    required=True,
                    matched=True,
                    reason="image_hash_match",
                    score=1.0,
                    model_key=model_key,
                    model_ready=True,
                    threshold=float(visual.get("threshold") or config.get("threshold") or DEFAULT_THRESHOLD),
                    duration_ms=_result_duration_ms(started_at),
                    cache_hit=cache_hit,
                    image_count=image_count,
                    compared_count=1,
                    best_ref_image_id=best_id,
                    detail=json.dumps(
                        {
                            "image_count": image_count,
                            "compared_count": 1,
                            "best_ref_image_id": best_id,
                            "item_hash": item_hash,
                        },
                        ensure_ascii=False,
                    ),
                )
        if not item_vector:
            return _pass_result("item_embedding_missing", model_key=model_key, model_ready=True, started_at=started_at, fail_open=True, image_count=image_count)
        rule_vectors = ensure_rule_embeddings(
            {**rule, "visual": {**visual, "images": existing_refs}},
            config,
            trace=trace,
        )
        if not rule_vectors:
            return _pass_result(
                "rule_image_embedding_missing",
                model_key=model_key,
                model_ready=True,
                started_at=started_at,
                fail_open=True,
                image_count=image_count,
                detail=f"image_count={image_count}",
            )
    except VisualImageInputError as exc:
        reason = f"image_input_failed:{exc}"
        _log_warning_throttled(
            f"visual_image_input_failed:{rule.get('keyword')}:{type(exc.__cause__).__name__}",
            60,
            "visual image input failed for rule=%s url=%s: %s",
            rule.get("keyword"),
            item_image_url,
            exc,
        )
        return _pass_result(
            reason,
            model_key=model_key,
            model_ready=True,
            started_at=started_at,
            fail_open=True,
            image_count=image_count,
            detail=str(exc),
        )
    except VisualModelInferenceError as exc:
        reason = f"visual_model_failure:{exc}"
        _log_warning_throttled(
            f"visual_model_failure:{rule.get('keyword')}:{type(exc.__cause__).__name__}",
            60,
            "visual model inference failed for rule=%s: %s",
            rule.get("keyword"),
            exc,
        )
        return _pass_result(
            reason,
            model_key=model_key,
            model_ready=True,
            started_at=started_at,
            fail_open=True,
            image_count=image_count,
            detail=str(exc),
        )
    except Exception as exc:
        _log_warning_throttled(
            f"visual_filter_failed:{rule.get('keyword')}:{type(exc).__name__}",
            60,
            "visual filter failed for rule=%s url=%s: %s",
            rule.get("keyword"),
            item_image_url,
            exc,
        )
        return _pass_result(
            f"visual_pipeline_failed:{exc}",
            model_key=model_key,
            model_ready=True,
            started_at=started_at,
            fail_open=True,
            image_count=image_count,
            detail=str(exc),
        )

    if trace is not None:
        trace["stage"] = "similarity"
    threshold = float(visual.get("threshold") or config.get("threshold") or DEFAULT_THRESHOLD)
    best_score = float("-inf")
    best_ref: dict | None = None
    compared_count = 0
    for ref, rule_vector in rule_vectors:
        score = cosine_similarity(rule_vector, item_vector)
        if not math.isfinite(score):
            continue
        compared_count += 1
        if score > best_score:
            best_score = score
            best_ref = ref
    if not best_ref or not math.isfinite(best_score):
        return _pass_result("image_similarity_invalid", model_key=model_key, model_ready=True, started_at=started_at, fail_open=True, image_count=image_count, compared_count=compared_count)
    matched = best_score >= threshold
    best_ref_id = int(best_ref.get("id") or 0)
    reason = f"image_similarity_best:{best_score:.3f}/{threshold:.3f}"
    return VisualFilterResult(
        required=True,
        matched=matched,
        reason=reason,
        score=best_score,
        model_key=model_key,
        model_ready=True,
        threshold=threshold,
        duration_ms=_result_duration_ms(started_at),
        cache_hit=cache_hit,
        image_count=image_count,
        compared_count=compared_count,
        best_ref_image_id=best_ref_id,
        detail=json.dumps(
            {
                "image_count": image_count,
                "compared_count": compared_count,
                "best_ref_image_id": best_ref_id,
                "threshold": threshold,
                "best_score": best_score,
                "item_hash": item_hash,
            },
            ensure_ascii=False,
        ),
    )


def evaluate_item_visual(item_image_url: str, rule: dict) -> VisualFilterResult:
    started_at = time.monotonic()
    policy = visual_runtime_policy()
    if not policy.get("visual_enabled", True):
        return _pass_result(
            f"visual_disabled:{policy.get('disabled_reason') or 'policy'}",
            started_at=started_at,
            fail_open=True,
            detail=str(policy),
        )
    circuit_result = _circuit_open_result(started_at)
    if circuit_result:
        return circuit_result
    semaphore, _ = _inference_controls(policy)
    acquire_status = _acquire_inference_slot(semaphore, policy)
    if acquire_status != "acquired":
        return _pass_result(
            "visual_queue_full" if acquire_status == "queue_full" else "visual_queue_timeout",
            started_at=started_at,
            fail_open=True,
            detail=json.dumps(inference_queue_diagnostics(policy), ensure_ascii=False),
        )
    try:
        reconcile_visual_model_config(force=False)
        result = _evaluate_item_visual_core(item_image_url, rule, started_at=started_at, trace={})
        _record_circuit_result(result)
        return result
    except Exception as exc:
        _log_warning_throttled(
            f"visual_filter_sync_exception:{rule.get('keyword')}:{type(exc).__name__}",
            60,
            "visual filter failed open for rule=%s url=%s: %s",
            rule.get("keyword"),
            item_image_url,
            exc,
        )
        _record_circuit_failure(f"visual_exception:{exc}")
        return _pass_result(f"visual_exception:{exc}", started_at=started_at, fail_open=True, detail=str(exc))
    finally:
        semaphore.release()


async def evaluate_item_visual_async(item_image_url: str, rule: dict) -> VisualFilterResult:
    started_at = time.monotonic()
    policy = visual_runtime_policy()
    if not policy.get("visual_enabled", True):
        return _pass_result(
            f"visual_disabled:{policy.get('disabled_reason') or 'policy'}",
            started_at=started_at,
            fail_open=True,
            detail=str(policy),
        )
    circuit_result = _circuit_open_result(started_at)
    if circuit_result:
        return circuit_result
    timeout_seconds = max(0.1, (int(policy.get("effective_timeout_ms") or policy.get("timeout_ms") or 1200) / 1000.0))
    semaphore, executor = _inference_controls(policy)
    acquire_status = await _acquire_inference_slot_async(semaphore, policy)
    if acquire_status != "acquired":
        return _pass_result(
            "visual_queue_full" if acquire_status == "queue_full" else "visual_queue_timeout",
            started_at=started_at,
            fail_open=True,
            detail=json.dumps(inference_queue_diagnostics(policy), ensure_ascii=False),
        )

    loop = asyncio.get_running_loop()
    trace: dict[str, str] = {"stage": "queued_worker"}
    try:
        future = loop.run_in_executor(executor, _evaluate_item_visual_core, item_image_url, rule, started_at, trace)
    except Exception:
        semaphore.release()
        raise
    released = False

    def release_semaphore(_future: asyncio.Future) -> None:
        nonlocal released
        if released:
            return
        released = True
        try:
            semaphore.release()
        except ValueError:
            pass

    future.add_done_callback(release_semaphore)
    try:
        remaining_seconds = max(0.1, timeout_seconds - (time.monotonic() - started_at))
        result = await asyncio.wait_for(asyncio.shield(future), timeout=remaining_seconds)
        _record_circuit_result(result)
        return result
    except asyncio.TimeoutError:
        # ONNX/urllib work runs in a native thread and cannot be force-killed safely.
        # Keep its semaphore slot occupied until the real future completes; resetting
        # the executor and releasing early would create unbounded stuck threads.
        _log_warning_throttled(
            f"visual_timeout:{rule.get('keyword')}",
            60,
            "visual filter timed out after %.2fs for rule=%s url=%s; worker slot remains reserved until completion",
            timeout_seconds,
            rule.get("keyword"),
            item_image_url,
        )
        stage = str(trace.get("stage") or "unknown")
        reason = "image_input_timeout" if stage in {"item_download", "rule_input"} else "visual_timeout"
        result = _pass_result(reason, started_at=started_at, fail_open=True, detail=f"stage={stage}")
        _record_circuit_result(result)
        return result
    except Exception as exc:
        _log_warning_throttled(
            f"visual_filter_async_exception:{rule.get('keyword')}:{type(exc).__name__}",
            60,
            "visual filter async failed open for rule=%s url=%s: %s",
            rule.get("keyword"),
            item_image_url,
            exc,
        )
        _record_circuit_failure(f"visual_exception:{exc}")
        return _pass_result(f"visual_exception:{exc}", started_at=started_at, fail_open=True, detail=str(exc))
