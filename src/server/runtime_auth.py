from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

from runtime_paths import runtime_state_file


PAIRING_WINDOW_SECONDS = 300
PAIRING_MAX_FAILURES = 6
PAIRING_FAILURE_WINDOW_SECONDS = 300
MAX_CLIENT_TOKENS = 24

_STATE_LOCK = threading.RLock()
_PAIR_FAILURES: dict[str, list[float]] = {}
_STATE_CACHE: dict | None = None


def _state_file() -> Path:
    return runtime_state_file("auth.json")


def _token_hash(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def _default_state() -> dict:
    return {
        "version": 1,
        "master_token": secrets.token_urlsafe(36),
        "clients": [],
    }


def _write_state_locked(state: dict) -> None:
    global _STATE_CACHE
    target = _state_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, target)
    _STATE_CACHE = state


def _load_state_locked() -> dict:
    global _STATE_CACHE
    if _STATE_CACHE is not None:
        return _STATE_CACHE
    target = _state_file()
    if target.is_file():
        try:
            state = json.loads(target.read_text(encoding="utf-8"))
            token = str(state.get("master_token") or "").strip()
            clients = state.get("clients")
            if token and isinstance(clients, list):
                _STATE_CACHE = state
                return state
        except (OSError, ValueError, TypeError):
            pass

    state = _default_state()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        _write_state_locked(state)
    else:
        try:
            with target.open("x", encoding="utf-8") as handle:
                json.dump(state, handle, ensure_ascii=False, indent=2)
            _STATE_CACHE = state
        except FileExistsError:
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
                if existing.get("master_token") and isinstance(existing.get("clients"), list):
                    _STATE_CACHE = existing
                    return existing
            except (OSError, ValueError, TypeError):
                pass
            _write_state_locked(state)
    return state


def master_token() -> str:
    configured = str(os.environ.get("HUNTER_ADMIN_TOKEN") or "").strip()
    if configured:
        if len(configured) < 24:
            raise RuntimeError("HUNTER_ADMIN_TOKEN must contain at least 24 characters")
        return configured
    with _STATE_LOCK:
        return str(_load_state_locked()["master_token"])


def verify_token(token: str) -> bool:
    clean = str(token or "").strip()
    if not clean:
        return False
    if hmac.compare_digest(clean, master_token()):
        return True
    digest = _token_hash(clean)
    with _STATE_LOCK:
        clients = _load_state_locked().get("clients") or []
        return any(
            hmac.compare_digest(digest, str(client.get("token_hash") or ""))
            for client in clients
            if isinstance(client, dict)
        )


def extract_bearer_token(authorization: str) -> str:
    scheme, _, value = str(authorization or "").strip().partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return value.strip()


def pairing_snapshot(now: float | None = None) -> dict:
    now_ts = float(now if now is not None else time.time())
    window = int(now_ts // PAIRING_WINDOW_SECONDS)
    digest = hmac.new(
        master_token().encode("utf-8"),
        f"mobile-pair:{window}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    code = f"{int.from_bytes(digest[:4], 'big') % 1_000_000:06d}"
    expires_in = PAIRING_WINDOW_SECONDS - int(now_ts % PAIRING_WINDOW_SECONDS)
    return {"code": code, "expires_in": max(1, expires_in)}


def _prune_pair_failures_locked(now_ts: float) -> None:
    cutoff = now_ts - PAIRING_FAILURE_WINDOW_SECONDS
    for remote, attempts in list(_PAIR_FAILURES.items()):
        fresh = [attempt for attempt in attempts if attempt >= cutoff]
        if fresh:
            _PAIR_FAILURES[remote] = fresh
        else:
            _PAIR_FAILURES.pop(remote, None)


def issue_client_token(code: str, label: str, remote: str) -> str:
    now_ts = time.time()
    remote_key = str(remote or "unknown")[:120]
    with _STATE_LOCK:
        _prune_pair_failures_locked(now_ts)
        failures = _PAIR_FAILURES.setdefault(remote_key, [])
        if len(failures) >= PAIRING_MAX_FAILURES:
            raise PermissionError("pairing temporarily locked")

        expected = pairing_snapshot(now_ts)["code"]
        if not hmac.compare_digest(str(code or "").strip(), expected):
            failures.append(now_ts)
            raise ValueError("invalid pairing code")

        _PAIR_FAILURES.pop(remote_key, None)
        token = secrets.token_urlsafe(36)
        state = _load_state_locked()
        clients = [client for client in state.get("clients") or [] if isinstance(client, dict)]
        clients.append(
            {
                "token_hash": _token_hash(token),
                "label": str(label or "mobile")[:80],
                "created_at": int(now_ts),
            }
        )
        state["clients"] = clients[-MAX_CLIENT_TOKENS:]
        _write_state_locked(state)
        return token
