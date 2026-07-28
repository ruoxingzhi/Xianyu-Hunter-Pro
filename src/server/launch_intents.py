from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from typing import Optional

from runtime_paths import runtime_state_file


_DEFAULT_TTL_SECONDS = 5 * 60.0
_RECOVERY_RETENTION_SECONDS = 24 * 60 * 60.0
_STATE_FILE = runtime_state_file("launch_intents.json")
_lock = threading.Lock()
_intents: dict[str, dict] = {}
_loaded = False


def _now() -> float:
    return time.time()


def _public_payload(launch_id: str, payload: dict) -> dict:
    return {
        "launch_id": launch_id,
        "profile_dir": payload.get("profile_dir") or "",
        "url": payload.get("url") or "",
        "profile_id": payload.get("profile_id"),
        "read_count": int(payload.get("read_count") or 0),
        "created_at": _safe_float(payload.get("created_at"), 0.0),
        "expires_at": _safe_float(payload.get("expires_at"), 0.0),
    }


def _persist_locked() -> None:
    payload = {
        "version": 1,
        "saved_at": _now(),
        "intents": {launch_id: dict(value) for launch_id, value in _intents.items()},
    }
    _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_path = _STATE_FILE.with_suffix(_STATE_FILE.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(str(temp_path), str(_STATE_FILE))


def _load_locked() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    if not _STATE_FILE.exists():
        return
    try:
        raw = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        rows = raw.get("intents") if isinstance(raw, dict) else None
        if not isinstance(rows, dict):
            raise ValueError("invalid launch intent state")
        cutoff = _now() - _RECOVERY_RETENTION_SECONDS
        for launch_id, payload in rows.items():
            if not isinstance(payload, dict):
                continue
            clean_id = str(launch_id or "").strip()
            profile_dir = str(payload.get("profile_dir") or "").strip()
            real_url = str(payload.get("url") or "").strip()
            expires_at = _safe_float(payload.get("expires_at"), 0.0)
            if not clean_id or not profile_dir or not real_url or expires_at <= cutoff:
                continue
            _intents[clean_id] = dict(payload)
    except Exception:
        logging.exception("launch_intent state load failed path=%s", _STATE_FILE)


def _prune_locked(now_ts: float | None = None) -> int:
    now_value = _now() if now_ts is None else now_ts
    expired = [
        launch_id
        for launch_id, payload in _intents.items()
        if _safe_float(payload.get("expires_at"), 0.0) <= now_value
    ]
    for launch_id in expired:
        payload = _intents.pop(launch_id, None) or {}
        logging.warning(
            "launch_intent expired launch_id=%s profile_id=%s profile_dir=%s read_count=%s",
            launch_id,
            payload.get("profile_id"),
            payload.get("profile_dir"),
            payload.get("read_count"),
        )
    return len(expired)


def _safe_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def register(profile_dir: str, url: str, profile_id: Optional[int] = None,
             ttl_seconds: float = _DEFAULT_TTL_SECONDS) -> str:
    profile_key = (profile_dir or "").strip()
    real_url = (url or "").strip()
    if not profile_key or not real_url:
        return ""
    launch_id = uuid.uuid4().hex
    now_ts = _now()
    with _lock:
        _load_locked()
        _prune_locked(now_ts)
        _intents[launch_id] = {
            "profile_dir": profile_key,
            "url": real_url,
            "profile_id": int(profile_id) if profile_id else None,
            "created_at": now_ts,
            "expires_at": now_ts + max(30.0, float(ttl_seconds)),
            "read_count": 0,
            "last_read_at": 0.0,
            "last_reader": "",
        }
        _persist_locked()
    logging.info(
        "launch_intent registered launch_id=%s profile_id=%s profile_dir=%s url=%s",
        launch_id,
        profile_id,
        profile_key,
        real_url,
    )
    return launch_id


def get(launch_id: str, *, reader: str = "") -> Optional[dict]:
    clean_id = (launch_id or "").strip()
    if not clean_id:
        return None
    now_ts = _now()
    with _lock:
        _load_locked()
        if _prune_locked(now_ts):
            _persist_locked()
        payload = _intents.get(clean_id)
        if not payload:
            return None
        payload["read_count"] = int(payload.get("read_count") or 0) + 1
        payload["last_read_at"] = now_ts
        payload["last_reader"] = (reader or "").strip()[:40]
        result = _public_payload(clean_id, payload)
    if result["read_count"] == 1 or result["read_count"] % 10 == 0:
        logging.info(
            "launch_intent read launch_id=%s profile_id=%s reader=%s read_count=%s",
            clean_id,
            result.get("profile_id"),
            reader or "unknown",
            result["read_count"],
        )
    return result


def get_any(*, reader: str = "") -> Optional[dict]:
    now_ts = _now()
    with _lock:
        _load_locked()
        if _prune_locked(now_ts):
            _persist_locked()
        if not _intents:
            return None
        launch_id, _ = max(
            _intents.items(),
            key=lambda kv: _safe_float(kv[1].get("created_at") or kv[1].get("expires_at"), 0.0),
        )
    return get(launch_id, reader=reader)


def ack(launch_id: str = "", *, profile_id: int | None = None,
        profile_dir: str = "", reason: str = "ack") -> bool:
    clean_id = (launch_id or "").strip()
    clean_dir = (profile_dir or "").strip()
    removed_id = ""
    removed_payload: dict | None = None
    with _lock:
        _load_locked()
        _prune_locked()
        if clean_id:
            removed_payload = _intents.pop(clean_id, None)
            removed_id = clean_id if removed_payload else ""
        if removed_payload is None and (profile_id or clean_dir):
            for candidate_id, payload in list(_intents.items()):
                same_profile = profile_id and int(payload.get("profile_id") or 0) == int(profile_id)
                same_dir = clean_dir and str(payload.get("profile_dir") or "") == clean_dir
                if same_profile or same_dir:
                    removed_payload = _intents.pop(candidate_id, None)
                    removed_id = candidate_id
                    break
        if removed_payload is not None:
            _persist_locked()
    if removed_payload is None:
        return False
    logging.info(
        "launch_intent ack launch_id=%s profile_id=%s profile_dir=%s reason=%s read_count=%s",
        removed_id,
        removed_payload.get("profile_id"),
        removed_payload.get("profile_dir"),
        reason,
        removed_payload.get("read_count"),
    )
    return True


def pop(launch_id: str) -> Optional[dict]:
    # Backward-compatible name. This intentionally no longer consumes the intent.
    return get(launch_id, reader="legacy_pop")


def pop_any() -> Optional[dict]:
    # Backward-compatible name. This intentionally no longer consumes the intent.
    return get_any(reader="legacy_pop_any")


def discard(profile_dir: str) -> bool:
    key = (profile_dir or "").strip()
    if not key:
        return False
    return ack(key, profile_dir=key, reason="discard")


def ensure_recoverable(
    launch_id: str,
    profile_dir: str,
    profile_id: int | None = None,
    fallback_url: str = "",
    ttl_seconds: float = _DEFAULT_TTL_SECONDS,
) -> Optional[dict]:
    """Restore the exact launch id used by a surviving placeholder tab."""
    clean_id = str(launch_id or "").strip()
    clean_dir = str(profile_dir or "").strip()
    real_url = str(fallback_url or "").strip()
    if not clean_id or not clean_dir:
        return None
    now_ts = _now()
    with _lock:
        _load_locked()
        payload = _intents.get(clean_id)
        if payload is not None:
            stored_dir = str(payload.get("profile_dir") or "").strip()
            if stored_dir and stored_dir != clean_dir:
                logging.error(
                    "launch_intent recovery rejected launch_id=%s stored_profile_dir=%s requested_profile_dir=%s",
                    clean_id,
                    stored_dir,
                    clean_dir,
                )
                return None
            stored_url = str(payload.get("url") or "").strip()
            if stored_url:
                real_url = stored_url
        if not real_url:
            return None
        restored = dict(payload or {})
        restored.update(
            {
                "profile_dir": clean_dir,
                "url": real_url,
                "profile_id": int(profile_id) if profile_id else restored.get("profile_id"),
                "created_at": _safe_float(restored.get("created_at"), now_ts),
                "expires_at": now_ts + max(30.0, float(ttl_seconds)),
                "read_count": int(restored.get("read_count") or 0),
                "last_read_at": _safe_float(restored.get("last_read_at"), 0.0),
                "last_reader": str(restored.get("last_reader") or ""),
            }
        )
        _intents[clean_id] = restored
        _persist_locked()
        result = _public_payload(clean_id, restored)
    logging.warning(
        "launch_intent recovered launch_id=%s profile_id=%s profile_dir=%s url=%s",
        clean_id,
        profile_id,
        clean_dir,
        real_url,
    )
    return result


def pending_count() -> int:
    now_ts = _now()
    with _lock:
        _load_locked()
        if _prune_locked(now_ts):
            _persist_locked()
        return len(_intents)


def diagnostics() -> dict:
    now_ts = _now()
    with _lock:
        _load_locked()
        if _prune_locked(now_ts):
            _persist_locked()
        rows = []
        for launch_id, payload in _intents.items():
            rows.append({
                **_public_payload(launch_id, payload),
                "last_read_at": _safe_float(payload.get("last_read_at"), 0.0),
                "last_reader": payload.get("last_reader") or "",
                "remaining_seconds": max(0, int(_safe_float(payload.get("expires_at"), 0.0) - now_ts)),
            })
    return {"pending": rows, "pending_count": len(rows)}
