import sqlite3
import json
import hashlib
import os
from contextlib import contextmanager
from pathlib import Path
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from runtime_health import PROFILE_LOGIN_GRACE_SECONDS

from runtime_paths import database_file, profiles_dir

BEIJING_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")
BEIJING_SQL_NOW = "datetime('now', '+8 hours')"
BEIJING_SQL_DATE_NOW = "date('now', '+8 hours')"
BEIJING_MIGRATION_STATE_KEY = "time_zone_migrated_to_beijing_v1"
RULE_VISUAL_DEFAULT_THRESHOLD = 0.79
RULE_VISUAL_MAX_IMAGES = 10
_COOKIE_POOL_SCHEMA_LOCK = threading.Lock()
_COOKIE_POOL_SCHEMA_READY: set[str] = set()


def _logging_beijing_time(*args):
    seconds = args[-1] if args else None
    if seconds is None:
        return datetime.now(BEIJING_TZ).timetuple()
    return datetime.fromtimestamp(seconds, BEIJING_TZ).timetuple()


logging.Formatter.converter = _logging_beijing_time
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)
DB_FILE = database_file()


def now_beijing() -> datetime:
    """Return a naive Beijing-time datetime for DB strings and runtime math."""
    return datetime.now(BEIJING_TZ).replace(tzinfo=None)


def now_beijing_str() -> str:
    return now_beijing().strftime("%Y-%m-%d %H:%M:%S")


def now_beijing_time_str() -> str:
    return now_beijing().strftime("%H:%M:%S")


# SQLite 连接保留较长等待时间，缓解并发写入时的锁冲突。
@contextmanager
def get_db_conn():
    """Yield a SQLite connection and always close it at the end of the block."""
    timeout_ms = max(1000, min(30000, int(os.environ.get("HUNTER_SQLITE_BUSY_TIMEOUT_MS", "5000"))))
    conn = sqlite3.connect(DB_FILE, timeout=timeout_ms / 1000.0)
    conn.execute(f"PRAGMA busy_timeout={timeout_ms};")
    conn.execute("PRAGMA synchronous=NORMAL;")
    try:
        yield conn
    except Exception:
        try:
            conn.rollback()
        finally:
            conn.close()
        raise
    else:
        try:
            conn.commit()
        finally:
            conn.close()


def resolve_rule_visual_image_path(image_path: str) -> Path | None:
    """Resolve a stored rule image path to the current rule_images directory."""
    raw = str(image_path or "").strip()
    if not raw:
        return None

    root = (DB_FILE.parent / "rule_images").resolve()
    raw_path = Path(raw).expanduser()
    candidates: list[Path] = []

    if raw_path.name:
        candidates.append(root / raw_path.name)

    parts = list(raw_path.parts)
    if "rule_images" in parts:
        tail = parts[parts.index("rule_images") + 1 :]
        if tail:
            candidates.append(root.joinpath(*tail))

    if not raw_path.is_absolute():
        candidates.append(root / raw_path)
    else:
        try:
            resolved = raw_path.resolve()
        except Exception:
            resolved = raw_path
        if resolved.is_file() and (resolved == root or root in resolved.parents):
            return resolved

    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except Exception:
            resolved = candidate
        key = str(resolved)
        if key in seen:
            continue
        seen.add(key)
        if resolved.is_file() and (resolved == root or root in resolved.parents):
            return resolved
    return None


def _add_column_if_missing(cursor, table: str, column: str, definition: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    existing = {str(row[1]) for row in cursor.fetchall()}
    if column not in existing:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _migrate_legacy_rule_visual_images(cursor) -> int:
    """Copy legacy single-image rule configs into the multi-image table once."""
    cursor.execute(
        """
        INSERT INTO rule_visual_ref_images
            (keyword, image_path, image_hash, content_hash, embedding_json, model_key, sort_order, created_at, updated_at)
        SELECT rv.keyword, rv.image_path, rv.image_hash, '', rv.embedding_json, rv.model_key,
               0, COALESCE(NULLIF(rv.updated_at, ''), datetime('now', '+8 hours')),
               COALESCE(NULLIF(rv.updated_at, ''), datetime('now', '+8 hours'))
        FROM rule_visual_refs rv
        WHERE TRIM(COALESCE(rv.image_path, '')) <> ''
          AND NOT EXISTS (
              SELECT 1 FROM rule_visual_ref_images img WHERE img.keyword = rv.keyword
          )
        """
    )
    return int(cursor.rowcount or 0)


def _backfill_rule_visual_content_hashes(cursor) -> int:
    cursor.execute(
        """
        SELECT id, image_path
        FROM rule_visual_ref_images
        WHERE TRIM(COALESCE(content_hash, '')) = ''
          AND TRIM(COALESCE(image_path, '')) <> ''
        """
    )
    rows = cursor.fetchall()
    updated = 0
    for image_id, image_path in rows:
        try:
            path = resolve_rule_visual_image_path(str(image_path or ""))
            if not path:
                continue
            content_digest = hashlib.sha256(path.read_bytes()).hexdigest()
            cursor.execute(
                "UPDATE rule_visual_ref_images SET content_hash=?, updated_at=? WHERE id=?",
                (content_digest, now_beijing_str(), int(image_id)),
            )
            updated += int(cursor.rowcount or 0)
        except Exception:
            continue
    return updated


def _migrate_visual_default_thresholds(cursor) -> int:
    total = 0
    for table in ("rule_visual_refs", "visual_models"):
        cursor.execute(
            f"""
            UPDATE {table}
            SET threshold=?
            WHERE threshold IS NULL
               OR ABS(CAST(threshold AS REAL) - 0.78) < 0.000001
            """,
            (RULE_VISUAL_DEFAULT_THRESHOLD,),
        )
        total += int(cursor.rowcount or 0)
    return total


def _shift_datetime_column_to_beijing(cursor, table: str, column: str) -> int:
    cursor.execute(
        f"""
        UPDATE {table}
        SET {column} = strftime('%Y-%m-%d %H:%M:%S', datetime({column}, '+8 hours'))
        WHERE {column} IS NOT NULL
          AND TRIM(COALESCE({column}, '')) <> ''
          AND datetime({column}) IS NOT NULL
        """
    )
    return int(cursor.rowcount or 0)


def migrate_existing_timestamps_to_beijing_once() -> int:
    """Convert legacy SQLite UTC timestamp columns to Beijing time once."""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM system_state WHERE key=?", (BEIJING_MIGRATION_STATE_KEY,))
        if cursor.fetchone():
            return 0
        _ensure_cookie_pool_columns(cursor)
        migrated = 0
        for table, column in (
            ("audit_logs", "timestamp"),
            ("scraped_items", "scrape_time"),
            ("search_history", "search_time"),
            ("app_connection_history", "first_connected_at"),
            ("app_connection_history", "last_connected_at"),
            ("keyword_stats", "last_scraped"),
            ("favorites", "add_time"),
            ("pending_notifications", "created_at"),
            ("pending_notifications", "delivered_at"),
            ("cookie_pool", "created_at"),
            ("cookie_pool", "last_fuse_time"),
            ("cookie_pool", "last_check_time"),
            ("cookie_pool", "lease_until"),
        ):
            migrated += _shift_datetime_column_to_beijing(cursor, table, column)
        cursor.execute(
            "REPLACE INTO system_state (key, value) VALUES (?, ?)",
            (BEIJING_MIGRATION_STATE_KEY, now_beijing_str()),
        )
        conn.commit()
        return migrated


def init_db():
    try:
        with get_db_conn() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS rules (
                    keyword TEXT PRIMARY KEY, min_price REAL, max_price REAL, exclude_words TEXT
                )
            """)

            # 旧版本 rules 表在这里补齐 match_mode 字段。
            try:
                cursor.execute(
                    "ALTER TABLE rules ADD COLUMN match_mode TEXT DEFAULT 'strict'"
                )
            except sqlite3.OperationalError:
                pass  # 字段已存在时 SQLite 会进入这里。

            cursor.execute(
                "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)"
            )
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS rule_visual_refs (
                    keyword TEXT PRIMARY KEY,
                    enabled INTEGER DEFAULT 1,
                    image_path TEXT DEFAULT '',
                    image_hash TEXT DEFAULT '',
                    embedding_json TEXT DEFAULT '',
                    model_key TEXT DEFAULT '',
                    threshold REAL DEFAULT 0.79,
                    updated_at DATETIME DEFAULT (datetime('now', '+8 hours'))
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS rule_visual_ref_images (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    keyword TEXT NOT NULL,
                    image_path TEXT NOT NULL,
                    image_hash TEXT DEFAULT '',
                    content_hash TEXT DEFAULT '',
                    embedding_json TEXT DEFAULT '',
                    model_key TEXT DEFAULT '',
                    sort_order INTEGER DEFAULT 0,
                    created_at DATETIME DEFAULT (datetime('now', '+8 hours')),
                    updated_at DATETIME DEFAULT (datetime('now', '+8 hours'))
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS image_embedding_cache (
                    cache_key TEXT PRIMARY KEY,
                    image_url TEXT NOT NULL,
                    model_key TEXT NOT NULL,
                    embedding_json TEXT DEFAULT '',
                    image_hash TEXT DEFAULT '',
                    created_at DATETIME DEFAULT (datetime('now', '+8 hours')),
                    last_used_at DATETIME DEFAULT (datetime('now', '+8 hours'))
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS visual_models (
                    model_key TEXT PRIMARY KEY,
                    enabled INTEGER DEFAULT 0,
                    backend TEXT DEFAULT 'onnx',
                    model_path TEXT DEFAULT '',
                    input_size INTEGER DEFAULT 224,
                    threshold REAL DEFAULT 0.79,
                    device TEXT DEFAULT 'cpu',
                    timeout_ms INTEGER DEFAULT 1200,
                    max_threads INTEGER DEFAULT 1,
                    last_check_at DATETIME DEFAULT '',
                    last_check_ok INTEGER DEFAULT 0,
                    last_check_reason TEXT DEFAULT '',
                    installed_source TEXT DEFAULT '',
                    managed_by_auto_setup INTEGER DEFAULT 0,
                    updated_at DATETIME DEFAULT (datetime('now', '+8 hours'))
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS visual_match_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at DATETIME DEFAULT (datetime('now', '+8 hours')),
                    keyword TEXT DEFAULT '',
                    item_id TEXT DEFAULT '',
                    title TEXT DEFAULT '',
                    price REAL DEFAULT 0,
                    image_url TEXT DEFAULT '',
                    rule_has_image INTEGER DEFAULT 0,
                    visual_enabled INTEGER DEFAULT 0,
                    required INTEGER DEFAULT 0,
                    matched INTEGER DEFAULT 1,
                    fail_open INTEGER DEFAULT 0,
                    model_ready INTEGER DEFAULT 0,
                    model_key TEXT DEFAULT '',
                    reason TEXT DEFAULT '',
                    score REAL,
                    threshold REAL,
                    image_count INTEGER DEFAULT 0,
                    compared_count INTEGER DEFAULT 0,
                    best_ref_image_id INTEGER DEFAULT 0,
                    duration_ms INTEGER DEFAULT 0,
                    cache_hit INTEGER DEFAULT 0,
                    detail TEXT DEFAULT ''
                )
            """)
            for table, columns in {
                "rule_visual_refs": [
                    ("enabled", "INTEGER DEFAULT 1"),
                    ("image_path", "TEXT DEFAULT ''"),
                    ("image_hash", "TEXT DEFAULT ''"),
                    ("embedding_json", "TEXT DEFAULT ''"),
                    ("model_key", "TEXT DEFAULT ''"),
                    ("threshold", "REAL DEFAULT 0.79"),
                    ("updated_at", "DATETIME DEFAULT ''"),
                ],
                "rule_visual_ref_images": [
                    ("keyword", "TEXT DEFAULT ''"),
                    ("image_path", "TEXT DEFAULT ''"),
                    ("image_hash", "TEXT DEFAULT ''"),
                    ("content_hash", "TEXT DEFAULT ''"),
                    ("embedding_json", "TEXT DEFAULT ''"),
                    ("model_key", "TEXT DEFAULT ''"),
                    ("sort_order", "INTEGER DEFAULT 0"),
                    ("created_at", "DATETIME DEFAULT ''"),
                    ("updated_at", "DATETIME DEFAULT ''"),
                ],
                "image_embedding_cache": [
                    ("image_url", "TEXT DEFAULT ''"),
                    ("model_key", "TEXT DEFAULT ''"),
                    ("embedding_json", "TEXT DEFAULT ''"),
                    ("image_hash", "TEXT DEFAULT ''"),
                    ("created_at", "DATETIME DEFAULT ''"),
                    ("last_used_at", "DATETIME DEFAULT ''"),
                ],
                "visual_models": [
                    ("enabled", "INTEGER DEFAULT 0"),
                    ("backend", "TEXT DEFAULT 'onnx'"),
                    ("model_path", "TEXT DEFAULT ''"),
                    ("input_size", "INTEGER DEFAULT 224"),
                    ("threshold", "REAL DEFAULT 0.79"),
                    ("device", "TEXT DEFAULT 'cpu'"),
                    ("timeout_ms", "INTEGER DEFAULT 1200"),
                    ("max_threads", "INTEGER DEFAULT 1"),
                    ("last_check_at", "DATETIME DEFAULT ''"),
                    ("last_check_ok", "INTEGER DEFAULT 0"),
                    ("last_check_reason", "TEXT DEFAULT ''"),
                    ("installed_source", "TEXT DEFAULT ''"),
                    ("managed_by_auto_setup", "INTEGER DEFAULT 0"),
                    ("updated_at", "DATETIME DEFAULT ''"),
                ],
                "visual_match_logs": [
                    ("created_at", "DATETIME DEFAULT ''"),
                    ("keyword", "TEXT DEFAULT ''"),
                    ("item_id", "TEXT DEFAULT ''"),
                    ("title", "TEXT DEFAULT ''"),
                    ("price", "REAL DEFAULT 0"),
                    ("image_url", "TEXT DEFAULT ''"),
                    ("rule_has_image", "INTEGER DEFAULT 0"),
                    ("visual_enabled", "INTEGER DEFAULT 0"),
                    ("required", "INTEGER DEFAULT 0"),
                    ("matched", "INTEGER DEFAULT 1"),
                    ("fail_open", "INTEGER DEFAULT 0"),
                    ("model_ready", "INTEGER DEFAULT 0"),
                    ("model_key", "TEXT DEFAULT ''"),
                    ("reason", "TEXT DEFAULT ''"),
                    ("score", "REAL"),
                    ("threshold", "REAL"),
                    ("image_count", "INTEGER DEFAULT 0"),
                    ("compared_count", "INTEGER DEFAULT 0"),
                    ("best_ref_image_id", "INTEGER DEFAULT 0"),
                    ("duration_ms", "INTEGER DEFAULT 0"),
                    ("cache_hit", "INTEGER DEFAULT 0"),
                    ("detail", "TEXT DEFAULT ''"),
                ],
            }.items():
                for column, definition in columns:
                    _add_column_if_missing(cursor, table, column, definition)
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_rule_visual_ref_images_keyword_order ON rule_visual_ref_images(keyword, sort_order, id)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_rule_visual_ref_images_keyword_hash ON rule_visual_ref_images(keyword, image_hash)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_rule_visual_ref_images_keyword_content_hash ON rule_visual_ref_images(keyword, content_hash)"
            )
            migrated_visual_images = _migrate_legacy_rule_visual_images(cursor)
            if migrated_visual_images:
                logging.info("Migrated %s legacy rule visual image(s).", migrated_visual_images)
            backfilled_visual_hashes = _backfill_rule_visual_content_hashes(cursor)
            if backfilled_visual_hashes:
                logging.info("Backfilled %s rule visual content hash value(s).", backfilled_visual_hashes)
            migrated_visual_thresholds = _migrate_visual_default_thresholds(cursor)
            if migrated_visual_thresholds:
                logging.info("Migrated %s visual threshold value(s) to %.2f.", migrated_visual_thresholds, RULE_VISUAL_DEFAULT_THRESHOLD)
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_visual_match_logs_keyword_time ON visual_match_logs(keyword, created_at)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_visual_match_logs_item_time ON visual_match_logs(item_id, created_at)"
            )
            cursor.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("poll_min", "10"),
            )
            cursor.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("poll_max", "20"),
            )
            cursor.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("rest_time", "30"),
            )

            # 运行审计和商品记忆表。
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp DATETIME DEFAULT (datetime('now', '+8 hours')),
                    level TEXT,
                    message TEXT
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS scraped_items (
                    item_id TEXT PRIMARY KEY,
                    title TEXT,
                    price REAL,
                    scrape_time DATETIME DEFAULT (datetime('now', '+8 hours'))
                )
            """)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_scraped_items_time ON scraped_items(scrape_time)")

            # 系统运行状态表。
            cursor.execute(
                "CREATE TABLE IF NOT EXISTS system_state (key TEXT PRIMARY KEY, value TEXT)"
            )

            # 搜索历史记录表。
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS search_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    keyword TEXT NOT NULL,
                    search_time DATETIME DEFAULT (datetime('now', '+8 hours')),
                    result_count INTEGER DEFAULT 0,
                    is_auto INTEGER DEFAULT 0
                )
            """)
            # 搜索历史查询索引。
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_search_history_keyword ON search_history(keyword)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_search_history_time ON search_history(search_time)"
            )

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS app_connection_history (
                    address TEXT PRIMARY KEY,
                    normalized_url TEXT DEFAULT '',
                    connect_count INTEGER DEFAULT 1,
                    first_connected_at DATETIME DEFAULT (datetime('now', '+8 hours')),
                    last_connected_at DATETIME DEFAULT (datetime('now', '+8 hours'))
                )
            """)
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_app_connection_history_last ON app_connection_history(last_connected_at)"
            )

            # 按关键词聚合的商品统计表。
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS keyword_stats (
                    keyword TEXT PRIMARY KEY,
                    total_scraped INTEGER DEFAULT 0,
                    total_matches INTEGER DEFAULT 0,
                    last_scraped DATETIME,
                    avg_price REAL,
                    min_price REAL,
                    max_price REAL
                )
            """)

            # 收藏商品表。
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS favorites (
                    item_id TEXT PRIMARY KEY,
                    title TEXT,
                    price REAL,
                    image_url TEXT,
                    add_time DATETIME DEFAULT (datetime('now', '+8 hours')),
                    note TEXT DEFAULT ''
                )
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS pending_notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id TEXT UNIQUE,
                    payload_json TEXT NOT NULL,
                    created_at DATETIME DEFAULT (datetime('now', '+8 hours')),
                    delivered_at DATETIME
                )
            """)

            conn.commit()
            init_cookie_pool_db()
            migrated = migrate_existing_timestamps_to_beijing_once()
            if migrated:
                logging.info("Converted %s legacy timestamp value(s) to Beijing time.", migrated)
            import_profile_accounts_from_disk()
            logging.info("数据库 (WAL模式) 初始化与审计系统热升级完成")
    except Exception as e:
        logging.error(f"数据库初始化失败: {e}")
        raise


# ================= 规则基础业务 =================
def _visual_image_from_row(row) -> dict:
    resolved_path = resolve_rule_visual_image_path(row[2] or "")
    return {
        "id": int(row[0] or 0),
        "keyword": row[1] or "",
        "image_path": str(resolved_path) if resolved_path else "",
        "image_hash": row[3] or "",
        "content_hash": row[4] or "",
        "embedding_json": row[5] or "",
        "model_key": row[6] or "",
        "sort_order": int(row[7] or 0),
        "created_at": row[8] or "",
        "updated_at": row[9] or "",
    }


def _fetch_rule_visual_images(cursor, keywords: list[str] | tuple[str, ...]) -> dict[str, list[dict]]:
    clean_keywords = [str(keyword or "").strip() for keyword in keywords if str(keyword or "").strip()]
    if not clean_keywords:
        return {}
    placeholders = ",".join("?" for _ in clean_keywords)
    cursor.execute(
        f"""
        SELECT id, keyword, image_path, image_hash, content_hash, embedding_json,
               model_key, sort_order, created_at, updated_at
        FROM rule_visual_ref_images
        WHERE keyword IN ({placeholders})
        ORDER BY keyword ASC, sort_order ASC, id ASC
        """,
        clean_keywords,
    )
    images_by_keyword: dict[str, list[dict]] = {}
    for row in cursor.fetchall():
        image = _visual_image_from_row(row)
        if not image["image_path"]:
            continue
        images_by_keyword.setdefault(image["keyword"], []).append(image)
    return images_by_keyword


def _sync_rule_visual_legacy_ref(cursor, keyword: str) -> None:
    clean = str(keyword or "").strip()
    if not clean:
        return
    cursor.execute(
        """
        SELECT id, keyword, image_path, image_hash, content_hash, embedding_json,
               model_key, sort_order, created_at, updated_at
        FROM rule_visual_ref_images
        WHERE keyword=?
        ORDER BY sort_order ASC, id ASC
        LIMIT 1
        """,
        (clean,),
    )
    first = cursor.fetchone()
    if first:
        image = _visual_image_from_row(first)
        cursor.execute(
            """
            INSERT INTO rule_visual_refs
                (keyword, enabled, image_path, image_hash, embedding_json, model_key, threshold, updated_at)
            VALUES (?, 1, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(keyword) DO UPDATE SET
                image_path=excluded.image_path,
                image_hash=excluded.image_hash,
                embedding_json=excluded.embedding_json,
                model_key=excluded.model_key,
                updated_at=excluded.updated_at
            """,
            (
                clean,
                image["image_path"],
                image["image_hash"],
                image["embedding_json"],
                image["model_key"],
                RULE_VISUAL_DEFAULT_THRESHOLD,
                image["updated_at"] or now_beijing_str(),
            ),
        )
    else:
        cursor.execute(
            """
            UPDATE rule_visual_refs
            SET image_path='', image_hash='', embedding_json='', model_key='', updated_at=?
            WHERE keyword=?
            """,
            (now_beijing_str(), clean),
        )


def get_all_rules():
    last_error = None
    for attempt in range(3):
        try:
            with get_db_conn() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT keyword, min_price, max_price, exclude_words, match_mode FROM rules"
                )
                rule_rows = cursor.fetchall()
                results = []
                visual_rows = {
                    row[0]: row
                    for row in cursor.execute(
                        """
                        SELECT keyword, enabled, image_path, image_hash, embedding_json, model_key, threshold, updated_at
                        FROM rule_visual_refs
                        """
                    ).fetchall()
                }
                images_by_keyword = _fetch_rule_visual_images(cursor, [row[0] for row in rule_rows])
                for r in rule_rows:
                    # 历史脏数据可能不是 JSON，这里按空列表兜底。
                    try:
                        ex_words = json.loads(r[3]) if r[3] else []
                    except Exception:
                        ex_words = []

                    visual = visual_rows.get(r[0])
                    visual_images = images_by_keyword.get(r[0], [])
                    first_image = visual_images[0] if visual_images else None
                    legacy_image_path = ""
                    if visual and visual[2]:
                        legacy_path = resolve_rule_visual_image_path(visual[2])
                        legacy_image_path = str(legacy_path) if legacy_path else ""
                    results.append({
                        "keyword": r[0],
                        "min_price": r[1],
                        "max_price": r[2],
                        "exclude_words": ex_words,
                        "match_mode": r[4] or "strict",
                        "visual": {
                            "enabled": bool(visual[1]) if visual else bool(visual_images),
                            "has_image": bool(visual_images or legacy_image_path),
                            "image_count": len(visual_images),
                            "max_images": RULE_VISUAL_MAX_IMAGES,
                            "images": visual_images,
                            "image_path": (first_image or {}).get("image_path") or legacy_image_path,
                            "image_hash": (first_image or {}).get("image_hash") or (visual[3] if visual else ""),
                            "embedding_json": (first_image or {}).get("embedding_json") or (visual[4] if visual else ""),
                            "model_key": (first_image or {}).get("model_key") or (visual[5] if visual else ""),
                            "threshold": float(visual[6] or RULE_VISUAL_DEFAULT_THRESHOLD) if visual else RULE_VISUAL_DEFAULT_THRESHOLD,
                            "updated_at": visual[7] if visual else "",
                        },
                    })
                return results
        except sqlite3.OperationalError as e:
            last_error = e
            if "locked" not in str(e).lower() or attempt >= 2:
                raise
            time.sleep(0.2 * (attempt + 1))
    raise last_error


def add_or_update_rule(keyword, min_price, max_price, exclude_words, match_mode):
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO rules (keyword, min_price, max_price, exclude_words, match_mode) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(keyword) DO UPDATE SET 
                min_price=excluded.min_price, max_price=excluded.max_price, 
                exclude_words=excluded.exclude_words, match_mode=excluded.match_mode
        """,
            (keyword, min_price, max_price, json.dumps(exclude_words), match_mode),
        )
        conn.commit()


def delete_rule(keyword):
    existing_visual = get_rule_visual_ref(keyword)
    clean = str(keyword or "").strip()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM rules WHERE keyword = ?", (clean,))
        cursor.execute("DELETE FROM rule_visual_refs WHERE keyword = ?", (clean,))
        cursor.execute("DELETE FROM rule_visual_ref_images WHERE keyword = ?", (clean,))
        cursor.execute("DELETE FROM visual_match_logs WHERE keyword = ?", (clean,))
        conn.commit()
    return existing_visual


def get_rule_visual_ref(keyword: str) -> dict | None:
    clean = str(keyword or "").strip()
    if not clean:
        return None
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT keyword, enabled, image_path, image_hash, embedding_json,
                   model_key, threshold, updated_at
            FROM rule_visual_refs
            WHERE keyword = ?
            """,
            (clean,),
        )
        row = cursor.fetchone()
        images = _fetch_rule_visual_images(cursor, [clean]).get(clean, [])
    if not row:
        if images:
            first = images[0]
            return {
                "keyword": clean,
                "enabled": True,
                "has_image": True,
                "image_count": len(images),
                "max_images": RULE_VISUAL_MAX_IMAGES,
                "images": images,
                "image_path": first.get("image_path", ""),
                "image_hash": first.get("image_hash", ""),
                "embedding_json": first.get("embedding_json", ""),
                "model_key": first.get("model_key", ""),
                "threshold": RULE_VISUAL_DEFAULT_THRESHOLD,
                "updated_at": first.get("updated_at", ""),
            }
        return None
    first = images[0] if images else None
    legacy_path = resolve_rule_visual_image_path(row[2] or "")
    return {
        "keyword": row[0],
        "enabled": bool(row[1]),
        "has_image": bool(images or legacy_path),
        "image_count": len(images),
        "max_images": RULE_VISUAL_MAX_IMAGES,
        "images": images,
        "image_path": (first or {}).get("image_path") or (str(legacy_path) if legacy_path else ""),
        "image_hash": (first or {}).get("image_hash") or row[3] or "",
        "embedding_json": (first or {}).get("embedding_json") or row[4] or "",
        "model_key": (first or {}).get("model_key") or row[5] or "",
        "threshold": float(row[6] or RULE_VISUAL_DEFAULT_THRESHOLD),
        "updated_at": row[7] or "",
    }


def upsert_rule_visual_ref(
    keyword: str,
    *,
    enabled: bool = True,
    image_path: str = "",
    image_hash: str = "",
    embedding_json: str = "",
    model_key: str = "",
    threshold: float = RULE_VISUAL_DEFAULT_THRESHOLD,
) -> None:
    clean = str(keyword or "").strip()
    if not clean:
        raise ValueError("keyword is required")
    threshold_value = max(0.0, min(1.0, float(threshold or RULE_VISUAL_DEFAULT_THRESHOLD)))
    with get_db_conn() as conn:
        conn.cursor().execute(
            """
            INSERT INTO rule_visual_refs
                (keyword, enabled, image_path, image_hash, embedding_json, model_key, threshold, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(keyword) DO UPDATE SET
                enabled=excluded.enabled,
                image_path=excluded.image_path,
                image_hash=excluded.image_hash,
                embedding_json=excluded.embedding_json,
                model_key=excluded.model_key,
                threshold=excluded.threshold,
                updated_at=excluded.updated_at
            """,
            (
                clean,
                1 if enabled else 0,
                image_path or "",
                image_hash or "",
                embedding_json or "",
                model_key or "",
                threshold_value,
                now_beijing_str(),
            ),
        )
        conn.commit()


def update_rule_visual_embedding(keyword: str, embedding_json: str, model_key: str) -> None:
    clean = str(keyword or "").strip()
    if not clean:
        return
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE rule_visual_refs
            SET embedding_json=?, model_key=?, updated_at=?
            WHERE keyword=?
            """,
            (embedding_json or "", model_key or "", now_beijing_str(), clean),
        )
        cursor.execute(
            """
            UPDATE rule_visual_ref_images
            SET embedding_json=?, model_key=?, updated_at=?
            WHERE id = (
                SELECT id FROM rule_visual_ref_images
                WHERE keyword=?
                ORDER BY sort_order ASC, id ASC
                LIMIT 1
            )
            """,
            (embedding_json or "", model_key or "", now_beijing_str(), clean),
        )
        conn.commit()


def get_rule_visual_images(keyword: str) -> list[dict]:
    clean = str(keyword or "").strip()
    if not clean:
        return []
    with get_db_conn() as conn:
        cursor = conn.cursor()
        return _fetch_rule_visual_images(cursor, [clean]).get(clean, [])


def get_rule_visual_image(keyword: str, image_id: int) -> dict | None:
    clean = str(keyword or "").strip()
    try:
        clean_id = int(image_id)
    except (TypeError, ValueError):
        return None
    if not clean or clean_id <= 0:
        return None
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, keyword, image_path, image_hash, content_hash, embedding_json,
                   model_key, sort_order, created_at, updated_at
            FROM rule_visual_ref_images
            WHERE keyword=? AND id=?
            """,
            (clean, clean_id),
        )
        row = cursor.fetchone()
    return _visual_image_from_row(row) if row else None


def add_rule_visual_image(
    keyword: str,
    *,
    image_path: str,
    image_hash: str = "",
    content_hash: str = "",
    embedding_json: str = "",
    model_key: str = "",
    sort_order: int | None = None,
    allow_overwrite: bool = False,
) -> dict:
    clean = str(keyword or "").strip()
    if not clean:
        raise ValueError("keyword is required")
    with get_db_conn() as conn:
        cursor = conn.cursor()
        if content_hash:
            cursor.execute(
                """
                SELECT id, keyword, image_path, image_hash, content_hash, embedding_json,
                       model_key, sort_order, created_at, updated_at
                FROM rule_visual_ref_images
                WHERE keyword=? AND content_hash=?
                ORDER BY sort_order ASC, id ASC
                LIMIT 1
                """,
                (clean, content_hash),
            )
            duplicate = cursor.fetchone()
            if duplicate:
                image = _visual_image_from_row(duplicate)
                image["duplicate"] = True
                return image
        cursor.execute("SELECT COUNT(*) FROM rule_visual_ref_images WHERE keyword=?", (clean,))
        current_count = int(cursor.fetchone()[0] or 0)
        if current_count >= RULE_VISUAL_MAX_IMAGES and not allow_overwrite:
            raise ValueError(f"每个规则最多上传 {RULE_VISUAL_MAX_IMAGES} 张图片")
        if sort_order is None:
            cursor.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM rule_visual_ref_images WHERE keyword=?", (clean,))
            sort_value = int(cursor.fetchone()[0] or 0)
        else:
            sort_value = max(0, int(sort_order))
        now = now_beijing_str()
        cursor.execute(
            """
            INSERT INTO rule_visual_ref_images
                (keyword, image_path, image_hash, content_hash, embedding_json, model_key, sort_order, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean,
                image_path or "",
                image_hash or "",
                content_hash or "",
                embedding_json or "",
                model_key or "",
                sort_value,
                now,
                now,
            ),
        )
        image_id = int(cursor.lastrowid or 0)
        _sync_rule_visual_legacy_ref(cursor, clean)
        conn.commit()
    image = get_rule_visual_image(clean, image_id) or {}
    image["duplicate"] = False
    return image


def update_rule_visual_image_embedding(image_id: int, embedding_json: str, model_key: str) -> None:
    try:
        clean_id = int(image_id)
    except (TypeError, ValueError):
        return
    if clean_id <= 0:
        return
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE rule_visual_ref_images
            SET embedding_json=?, model_key=?, updated_at=?
            WHERE id=?
            """,
            (embedding_json or "", model_key or "", now_beijing_str(), clean_id),
        )
        cursor.execute("SELECT keyword FROM rule_visual_ref_images WHERE id=?", (clean_id,))
        row = cursor.fetchone()
        if row:
            _sync_rule_visual_legacy_ref(cursor, row[0])
        conn.commit()


def clear_rule_visual_image_embeddings() -> int:
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE rule_visual_ref_images SET embedding_json='', model_key='', updated_at=?", (now_beijing_str(),))
        updated_images = int(cursor.rowcount or 0)
        cursor.execute("UPDATE rule_visual_refs SET embedding_json='', model_key='', updated_at=?", (now_beijing_str(),))
        conn.commit()
        return updated_images


def delete_rule_visual_image(keyword: str, image_id: int) -> dict | None:
    existing = get_rule_visual_image(keyword, image_id)
    if not existing:
        return None
    clean = str(keyword or "").strip()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM rule_visual_ref_images WHERE keyword=? AND id=?", (clean, int(image_id)))
        _sync_rule_visual_legacy_ref(cursor, clean)
        conn.commit()
    return existing


def delete_rule_visual_images(keyword: str) -> list[dict]:
    clean = str(keyword or "").strip()
    if not clean:
        return []
    existing = get_rule_visual_images(clean)
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM rule_visual_ref_images WHERE keyword=?", (clean,))
        _sync_rule_visual_legacy_ref(cursor, clean)
        conn.commit()
    return existing


def reorder_rule_visual_images(keyword: str, image_ids: list[int]) -> list[dict]:
    clean = str(keyword or "").strip()
    if not clean:
        return []
    ordered_ids: list[int] = []
    for raw in image_ids:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value > 0 and value not in ordered_ids:
            ordered_ids.append(value)
    if not ordered_ids:
        return get_rule_visual_images(clean)
    with get_db_conn() as conn:
        cursor = conn.cursor()
        for index, image_id in enumerate(ordered_ids):
            cursor.execute(
                "UPDATE rule_visual_ref_images SET sort_order=?, updated_at=? WHERE keyword=? AND id=?",
                (index, now_beijing_str(), clean, image_id),
            )
        _sync_rule_visual_legacy_ref(cursor, clean)
        conn.commit()
    return get_rule_visual_images(clean)


def delete_rule_visual_ref(keyword: str) -> dict | None:
    existing = get_rule_visual_ref(keyword)
    clean = str(keyword or "").strip()
    if not clean:
        return existing
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM rule_visual_refs WHERE keyword=?", (clean,))
        cursor.execute("DELETE FROM rule_visual_ref_images WHERE keyword=?", (clean,))
        conn.commit()
    return existing


def delete_visual_match_logs_for_keyword(keyword: str) -> int:
    clean = str(keyword or "").strip()
    if not clean:
        return 0
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM visual_match_logs WHERE keyword=?", (clean,))
        deleted = int(cursor.rowcount or 0)
        conn.commit()
    return deleted


def add_visual_match_log(
    *,
    keyword: str,
    item_id: str,
    title: str,
    price: float,
    image_url: str,
    rule_has_image: bool,
    visual_enabled: bool,
    required: bool,
    matched: bool,
    fail_open: bool,
    model_ready: bool,
    model_key: str = "",
    reason: str = "",
    score: float | None = None,
    threshold: float | None = None,
    image_count: int = 0,
    compared_count: int = 0,
    best_ref_image_id: int = 0,
    duration_ms: int = 0,
    cache_hit: bool = False,
    detail: str = "",
) -> None:
    try:
        with get_db_conn() as conn:
            conn.cursor().execute(
                """
                INSERT INTO visual_match_logs
                    (created_at, keyword, item_id, title, price, image_url,
                     rule_has_image, visual_enabled, required, matched, fail_open,
                     model_ready, model_key, reason, score, threshold,
                     image_count, compared_count, best_ref_image_id,
                     duration_ms, cache_hit, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_beijing_str(),
                    str(keyword or "").strip(),
                    str(item_id or "").strip(),
                    str(title or "")[:300],
                    float(price or 0),
                    str(image_url or "")[:1000],
                    1 if rule_has_image else 0,
                    1 if visual_enabled else 0,
                    1 if required else 0,
                    1 if matched else 0,
                    1 if fail_open else 0,
                    1 if model_ready else 0,
                    str(model_key or "")[:120],
                    str(reason or "")[:300],
                    None if score is None else float(score),
                    None if threshold is None else float(threshold),
                    max(0, int(image_count or 0)),
                    max(0, int(compared_count or 0)),
                    max(0, int(best_ref_image_id or 0)),
                    max(0, int(duration_ms or 0)),
                    1 if cache_hit else 0,
                    str(detail or "")[:1000],
                ),
            )
            conn.commit()
    except Exception:
        logging.exception("写入视觉识别日志失败")


def get_visual_match_logs(
    *,
    keyword: str = "",
    item_id: str = "",
    limit: int = 100,
) -> list[dict]:
    capped_limit = max(1, min(500, int(limit or 100)))
    where = []
    params: list[str | int] = []
    clean_keyword = str(keyword or "").strip()
    clean_item_id = str(item_id or "").strip()
    if clean_keyword:
        where.append("keyword = ?")
        params.append(clean_keyword)
    if clean_item_id:
        where.append("item_id = ?")
        params.append(clean_item_id)
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            f"""
            SELECT id, created_at, keyword, item_id, title, price, image_url,
                   rule_has_image, visual_enabled, required, matched, fail_open,
                   model_ready, model_key, reason, score, threshold,
                   image_count, compared_count, best_ref_image_id,
                   duration_ms, cache_hit, detail
            FROM visual_match_logs
            {where_sql}
            ORDER BY id DESC
            LIMIT ?
            """,
            (*params, capped_limit),
        )
        rows = cursor.fetchall()
    return [
        {
            "id": row[0],
            "created_at": row[1] or "",
            "keyword": row[2] or "",
            "item_id": row[3] or "",
            "title": row[4] or "",
            "price": float(row[5] or 0),
            "image_url": row[6] or "",
            "rule_has_image": bool(row[7]),
            "visual_enabled": bool(row[8]),
            "required": bool(row[9]),
            "matched": bool(row[10]),
            "fail_open": bool(row[11]),
            "model_ready": bool(row[12]),
            "model_key": row[13] or "",
            "reason": row[14] or "",
            "score": None if row[15] is None else float(row[15]),
            "threshold": None if row[16] is None else float(row[16]),
            "image_count": int(row[17] or 0),
            "compared_count": int(row[18] or 0),
            "best_ref_image_id": int(row[19] or 0),
            "duration_ms": int(row[20] or 0),
            "cache_hit": bool(row[21]),
            "detail": row[22] or "",
        }
        for row in rows
    ]


def prune_visual_match_logs(keep_days: int = 14, keep_latest: int = 5000) -> int:
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            DELETE FROM visual_match_logs
            WHERE id NOT IN (
                SELECT id FROM visual_match_logs ORDER BY id DESC LIMIT ?
            )
            AND datetime(created_at) < datetime(?, '-' || ? || ' days')
            """,
            (max(100, int(keep_latest or 5000)), now_beijing_str(), max(1, int(keep_days or 14))),
        )
        deleted = int(cursor.rowcount or 0)
        conn.commit()
        return deleted


def prune_image_embedding_cache(keep_days: int = 7, keep_latest: int = 10000) -> int:
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            DELETE FROM image_embedding_cache
            WHERE cache_key NOT IN (
                SELECT cache_key FROM image_embedding_cache ORDER BY last_used_at DESC LIMIT ?
            )
            AND datetime(last_used_at) < datetime(?, '-' || ? || ' days')
            """,
            (max(100, int(keep_latest or 10000)), now_beijing_str(), max(1, int(keep_days or 7))),
        )
        deleted = int(cursor.rowcount or 0)
        conn.commit()
        return deleted


def clear_image_embedding_cache() -> int:
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM image_embedding_cache")
        deleted = int(cursor.rowcount or 0)
        conn.commit()
        return deleted


def get_visual_storage_stats() -> dict:
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM image_embedding_cache")
        embedding_count = int(cursor.fetchone()[0] or 0)
        cursor.execute("SELECT COUNT(*) FROM visual_match_logs")
        log_count = int(cursor.fetchone()[0] or 0)
        cursor.execute("SELECT COUNT(*) FROM rule_visual_ref_images WHERE image_path<>''")
        rule_image_count = int(cursor.fetchone()[0] or 0)
    return {
        "image_embedding_cache_rows": embedding_count,
        "visual_match_log_rows": log_count,
        "rule_image_rows": rule_image_count,
    }


def get_visual_model_configs() -> list[dict]:
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT model_key, enabled, backend, model_path, input_size, threshold,
                   device, timeout_ms, max_threads, last_check_at, last_check_ok,
                   last_check_reason, installed_source, managed_by_auto_setup, updated_at
            FROM visual_models
            ORDER BY enabled DESC, updated_at DESC, model_key ASC
            """
        )
        rows = cursor.fetchall()
    return [
        {
            "model_key": row[0] or "",
            "enabled": bool(row[1]),
            "backend": row[2] or "onnx",
            "model_path": row[3] or "",
            "input_size": int(row[4] or 224),
            "threshold": float(row[5] or RULE_VISUAL_DEFAULT_THRESHOLD),
            "device": row[6] or "cpu",
            "timeout_ms": int(row[7] or 1200),
            "max_threads": int(row[8] or 1),
            "last_check_at": row[9] or "",
            "last_check_ok": bool(row[10]),
            "last_check_reason": row[11] or "",
            "installed_source": row[12] or "",
            "managed_by_auto_setup": bool(row[13]),
            "updated_at": row[14] or "",
        }
        for row in rows
    ]


def get_active_visual_model_config() -> dict | None:
    configs = [cfg for cfg in get_visual_model_configs() if cfg.get("enabled")]
    return configs[0] if configs else None


def upsert_visual_model_config(
    *,
    model_key: str,
    enabled: bool,
    backend: str = "onnx",
    model_path: str = "",
    input_size: int = 224,
    threshold: float = RULE_VISUAL_DEFAULT_THRESHOLD,
    device: str = "cpu",
    timeout_ms: int = 1200,
    max_threads: int = 1,
    installed_source: str = "",
    managed_by_auto_setup: bool = False,
) -> dict:
    clean_key = str(model_key or "").strip()
    if not clean_key:
        raise ValueError("model_key is required")
    backend_value = (backend or "onnx").strip().lower()
    if backend_value not in {"onnx"}:
        raise ValueError("unsupported visual backend")
    input_size_value = max(64, min(512, int(input_size or 224)))
    threshold_value = max(0.0, min(1.0, float(threshold or RULE_VISUAL_DEFAULT_THRESHOLD)))
    timeout_value = max(100, min(10000, int(timeout_ms or 1200)))
    threads_value = max(1, min(4, int(max_threads or 1)))
    with get_db_conn() as conn:
        cursor = conn.cursor()
        if enabled:
            cursor.execute("UPDATE visual_models SET enabled=0 WHERE model_key<>?", (clean_key,))
        cursor.execute(
            """
            INSERT INTO visual_models
                (model_key, enabled, backend, model_path, input_size, threshold, device,
                 timeout_ms, max_threads, installed_source, managed_by_auto_setup, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(model_key) DO UPDATE SET
                enabled=excluded.enabled,
                backend=excluded.backend,
                model_path=excluded.model_path,
                input_size=excluded.input_size,
                threshold=excluded.threshold,
                device=excluded.device,
                timeout_ms=excluded.timeout_ms,
                max_threads=excluded.max_threads,
                installed_source=CASE
                    WHEN excluded.installed_source<>'' THEN excluded.installed_source
                    ELSE visual_models.installed_source
                END,
                managed_by_auto_setup=excluded.managed_by_auto_setup,
                updated_at=excluded.updated_at
            """,
            (
                clean_key,
                1 if enabled else 0,
                backend_value,
                model_path or "",
                input_size_value,
                threshold_value,
                device or "cpu",
                timeout_value,
                threads_value,
                str(installed_source or "")[:120],
                1 if managed_by_auto_setup else 0,
                now_beijing_str(),
            ),
        )
        conn.commit()
    return get_visual_model_config(clean_key) or {}


def get_visual_model_config(model_key: str) -> dict | None:
    clean_key = str(model_key or "").strip()
    if not clean_key:
        return None
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT model_key, enabled, backend, model_path, input_size, threshold,
                   device, timeout_ms, max_threads, last_check_at, last_check_ok,
                   last_check_reason, installed_source, managed_by_auto_setup, updated_at
            FROM visual_models
            WHERE model_key=?
            """,
            (clean_key,),
        )
        row = cursor.fetchone()
    if not row:
        return None
    return {
        "model_key": row[0] or "",
        "enabled": bool(row[1]),
        "backend": row[2] or "onnx",
        "model_path": row[3] or "",
        "input_size": int(row[4] or 224),
        "threshold": float(row[5] or RULE_VISUAL_DEFAULT_THRESHOLD),
        "device": row[6] or "cpu",
        "timeout_ms": int(row[7] or 1200),
        "max_threads": int(row[8] or 1),
        "last_check_at": row[9] or "",
        "last_check_ok": bool(row[10]),
        "last_check_reason": row[11] or "",
        "installed_source": row[12] or "",
        "managed_by_auto_setup": bool(row[13]),
        "updated_at": row[14] or "",
    }


def delete_visual_model_config(model_key: str) -> int:
    clean_key = str(model_key or "").strip()
    if not clean_key:
        return 0
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM visual_models WHERE model_key=?", (clean_key,))
        deleted = int(cursor.rowcount or 0)
        conn.commit()
    return deleted


def update_visual_model_check_result(model_key: str, *, ok: bool, reason: str = "") -> None:
    clean_key = str(model_key or "").strip()
    if not clean_key:
        return
    with get_db_conn() as conn:
        conn.cursor().execute(
            """
            UPDATE visual_models
            SET last_check_at=?, last_check_ok=?, last_check_reason=?
            WHERE model_key=?
            """,
            (now_beijing_str(), 1 if ok else 0, str(reason or "")[:500], clean_key),
        )
        conn.commit()


def get_image_embedding_cache(cache_key: str) -> dict | None:
    clean_key = str(cache_key or "").strip()
    if not clean_key:
        return None
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT cache_key, image_url, model_key, embedding_json, image_hash, created_at, last_used_at
            FROM image_embedding_cache
            WHERE cache_key=?
            """,
            (clean_key,),
        )
        row = cursor.fetchone()
        if row:
            cursor.execute(
                "UPDATE image_embedding_cache SET last_used_at=? WHERE cache_key=?",
                (now_beijing_str(), clean_key),
            )
            conn.commit()
    if not row:
        return None
    return {
        "cache_key": row[0],
        "image_url": row[1] or "",
        "model_key": row[2] or "",
        "embedding_json": row[3] or "",
        "image_hash": row[4] or "",
        "created_at": row[5] or "",
        "last_used_at": row[6] or "",
    }


def save_image_embedding_cache(
    *,
    cache_key: str,
    image_url: str,
    model_key: str,
    embedding_json: str,
    image_hash: str = "",
) -> None:
    clean_key = str(cache_key or "").strip()
    if not clean_key:
        return
    now_str = now_beijing_str()
    with get_db_conn() as conn:
        conn.cursor().execute(
            """
            INSERT INTO image_embedding_cache
                (cache_key, image_url, model_key, embedding_json, image_hash, created_at, last_used_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                image_url=excluded.image_url,
                model_key=excluded.model_key,
                embedding_json=excluded.embedding_json,
                image_hash=excluded.image_hash,
                last_used_at=excluded.last_used_at
            """,
            (clean_key, image_url or "", model_key or "", embedding_json or "", image_hash or "", now_str, now_str),
        )
        conn.commit()


def get_settings():
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT key, value FROM settings")
        return {row[0]: int(row[1]) for row in cursor.fetchall()}


def update_settings(poll_min, poll_max, rest_time):
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "REPLACE INTO settings (key, value) VALUES (?, ?)",
            ("poll_min", str(poll_min)),
        )
        cursor.execute(
            "REPLACE INTO settings (key, value) VALUES (?, ?)",
            ("poll_max", str(poll_max)),
        )
        cursor.execute(
            "REPLACE INTO settings (key, value) VALUES (?, ?)",
            ("rest_time", str(rest_time)),
        )
        conn.commit()


def normalize_settings() -> bool:
    """修正轮询配置中的历史脏值。"""
    settings = get_settings()
    poll_min = max(1, int(settings.get("poll_min", 10) or 10))
    poll_max = max(1, int(settings.get("poll_max", 20) or 20))
    rest_time = max(0, int(settings.get("rest_time", 30) or 30))
    if poll_min > poll_max:
        poll_min, poll_max = poll_max, poll_min
    changed = (
        poll_min != int(settings.get("poll_min", 10) or 10)
        or poll_max != int(settings.get("poll_max", 20) or 20)
        or rest_time != int(settings.get("rest_time", 30) or 30)
    )
    if changed:
        update_settings(poll_min, poll_max, rest_time)
    return changed


# ================= 审计与熔断控制 =================


def add_audit_log(level, message):
    try:
        with get_db_conn() as conn:
            conn.cursor().execute(
                "INSERT INTO audit_logs (timestamp, level, message) VALUES (?, ?, ?)",
                (now_beijing_str(), level, message),
            )
            conn.commit()
    except Exception:
        logging.exception(
            "写入审计日志失败 level=%s message=%s",
            str(level or "")[:40],
            str(message or "")[:240],
        )


def is_item_seen(item_id):
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM scraped_items WHERE item_id = ?", (item_id,))
        return cursor.fetchone() is not None


def mark_item_seen_if_new(item_id, title, price):
    """原子化写入商品记忆。

    使用 INSERT OR IGNORE + PRIMARY KEY 做最终去重；遇到 SQLite 短暂 locked 时重试，
    并发上传时的瞬时锁不会让同一商品绕过去重链路。
    """
    last_error = None
    for attempt in range(3):
        try:
            with get_db_conn() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "INSERT OR IGNORE INTO scraped_items (item_id, title, price, scrape_time) VALUES (?, ?, ?, ?)",
                    (str(item_id).strip(), title, price, now_beijing_str()),
                )
                conn.commit()
                return cursor.rowcount > 0
        except sqlite3.OperationalError as e:
            last_error = e
            if "locked" not in str(e).lower() or attempt >= 2:
                raise
            time.sleep(0.2 * (attempt + 1))
    raise last_error


def _update_keyword_stats_cursor(cursor, keyword, is_match, price, now_str: str | None = None):
    """Update keyword aggregates using the caller's transaction."""
    now_value = now_str or now_beijing_str()
    cursor.execute(
        "SELECT total_scraped, total_matches, avg_price, min_price, max_price FROM keyword_stats WHERE keyword = ?",
        (keyword,),
    )
    row = cursor.fetchone()
    if row:
        total_scraped = int(row[0] or 0) + 1
        total_matches = int(row[1] or 0) + (1 if is_match else 0)
        old_avg = float(row[2] or 0)
        min_price = min(float(row[3]), price) if row[3] is not None else price
        max_price = max(float(row[4]), price) if row[4] is not None else price
        prev_total = int(row[0] or 0)
        new_avg = ((old_avg * prev_total) + price) / total_scraped if total_scraped else 0
        cursor.execute(
            """
            UPDATE keyword_stats SET
                total_scraped=?, total_matches=?, last_scraped=?,
                avg_price=?, min_price=?, max_price=?
            WHERE keyword=?
            """,
            (total_scraped, total_matches, now_value, round(new_avg, 2), min_price, max_price, keyword),
        )
        return
    cursor.execute(
        """
        INSERT INTO keyword_stats
            (keyword, total_scraped, total_matches, last_scraped, avg_price, min_price, max_price)
        VALUES (?, 1, ?, ?, ?, ?, ?)
        """,
        (keyword, 1 if is_match else 0, now_value, round(price, 2), price, price),
    )


def commit_item_processing(
    *,
    rule_seen_key: str,
    title: str,
    price: float,
    keyword: str,
    is_match: bool,
    notification_key: str,
    notification_payload: dict | None = None,
) -> dict:
    """Atomically commit item dedupe, keyword stats, and pending notification.

    The scraped marker is deliberately committed last in the old flow. This function
    makes it part of the same transaction as all durable work, so a later DB failure
    cannot permanently suppress a retry.
    """
    last_error = None
    for attempt in range(3):
        try:
            with get_db_conn() as conn:
                cursor = conn.cursor()
                cursor.execute("BEGIN IMMEDIATE")
                cursor.execute(
                    "INSERT OR IGNORE INTO scraped_items (item_id, title, price, scrape_time) VALUES (?, ?, ?, ?)",
                    (str(rule_seen_key).strip(), title, price, now_beijing_str()),
                )
                if cursor.rowcount <= 0:
                    conn.commit()
                    return {"status": "duplicate_seen", "notification_id": 0}

                existing_notification = False
                if is_match:
                    cursor.execute(
                        "SELECT id FROM pending_notifications WHERE item_id=? LIMIT 1",
                        (str(notification_key).strip(),),
                    )
                    existing_notification = cursor.fetchone() is not None

                if existing_notification:
                    conn.commit()
                    return {"status": "duplicate_pushed", "notification_id": 0}

                _update_keyword_stats_cursor(cursor, keyword, is_match, price)
                notification_id = 0
                if is_match:
                    cursor.execute(
                        """
                        INSERT INTO pending_notifications (item_id, payload_json, created_at, delivered_at)
                        VALUES (?, ?, ?, NULL)
                        """,
                        (
                            str(notification_key).strip(),
                            json.dumps(notification_payload or {}, ensure_ascii=False),
                            now_beijing_str(),
                        ),
                    )
                    notification_id = int(cursor.lastrowid or 0)
                conn.commit()
                return {"status": "committed", "notification_id": notification_id}
        except sqlite3.OperationalError as exc:
            last_error = exc
            if "locked" not in str(exc).lower() or attempt >= 2:
                raise
            time.sleep(0.2 * (attempt + 1))
    raise last_error


def build_keyword_item_seen_key(keyword: str, item_id: str) -> str:
    """生成按关键词隔离的商品记忆键，原始商品 ID 仍保留给其他链路使用。"""
    return f"{str(keyword or '').strip()}::{str(item_id or '').strip()}"


def add_seen_item(item_id, title, price):
    with get_db_conn() as conn:
        conn.cursor().execute(
            "INSERT OR IGNORE INTO scraped_items (item_id, title, price, scrape_time) VALUES (?, ?, ?, ?)",
            (item_id, title, price, now_beijing_str()),
        )
        conn.commit()


def clear_seen_items():
    with get_db_conn() as conn:
        conn.cursor().execute("DELETE FROM scraped_items")
        conn.commit()


def clear_pending_notifications() -> int:
    """清空推送补发队列。

    用户点击"清理缓存"时，期望旧商品可以重新进入完整推送链路；只清 scraped_items
    会被 pending_notifications 的 UNIQUE 约束继续拦截。
    """
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM pending_notifications")
        cleared = cursor.rowcount
        conn.commit()
        return int(cleared or 0)


def set_state(key, value):
    with get_db_conn() as conn:
        conn.cursor().execute(
            "REPLACE INTO system_state (key, value) VALUES (?, ?)", (key, str(value))
        )
        conn.commit()


def get_state(key):
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM system_state WHERE key = ?", (key,))
        row = cursor.fetchone()
        return row[0] if row else None


RUNTIME_PROFILE_OWNER_STATE_KEY = "runtime_profile_owner_v1"


def set_runtime_profile_owner(account_no: int, profile_dir: str = "", reason: str = "") -> dict | None:
    """Persist the single Profile that owns the monitor runtime."""
    try:
        account_value = int(account_no or 0)
    except (TypeError, ValueError):
        account_value = 0
    if account_value <= 0:
        clear_runtime_profile_owner()
        return None
    owner = {
        "account_no": account_value,
        "profile_dir": str(profile_dir or "").strip(),
        "reason": str(reason or "").strip(),
        "updated_at": now_beijing_str(),
    }
    set_state(RUNTIME_PROFILE_OWNER_STATE_KEY, json.dumps(owner, ensure_ascii=False))
    return owner


def get_runtime_profile_owner() -> dict | None:
    raw = get_state(RUNTIME_PROFILE_OWNER_STATE_KEY)
    if not raw:
        return None
    try:
        owner = json.loads(raw)
        account_no = int(owner.get("account_no") or 0)
    except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
        return None
    if account_no <= 0:
        return None
    return {
        "account_no": account_no,
        "profile_dir": str(owner.get("profile_dir") or "").strip(),
        "reason": str(owner.get("reason") or "").strip(),
        "updated_at": str(owner.get("updated_at") or ""),
    }


def clear_runtime_profile_owner(expected_account_no: int | None = None) -> bool:
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT value FROM system_state WHERE key=?",
            (RUNTIME_PROFILE_OWNER_STATE_KEY,),
        )
        row = cursor.fetchone()
        if not row:
            return False
        if expected_account_no:
            try:
                current_no = int((json.loads(row[0]) or {}).get("account_no") or 0)
            except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
                current_no = 0
            if current_no != int(expected_account_no):
                return False
        cursor.execute("DELETE FROM system_state WHERE key=?", (RUNTIME_PROFILE_OWNER_STATE_KEY,))
        conn.commit()
        return cursor.rowcount > 0


def claim_runtime_profile_owner(account_no: int, profile_dir: str = "", reason: str = "") -> dict | None:
    """Claim an empty runtime owner slot without overwriting another Profile."""
    account_value = int(account_no or 0)
    if account_value <= 0:
        return None
    owner = {
        "account_no": account_value,
        "profile_dir": str(profile_dir or "").strip(),
        "reason": str(reason or "").strip(),
        "updated_at": now_beijing_str(),
    }
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        cursor.execute(
            "SELECT value FROM system_state WHERE key=?",
            (RUNTIME_PROFILE_OWNER_STATE_KEY,),
        )
        row = cursor.fetchone()
        if row:
            try:
                current = json.loads(row[0]) or {}
                current_no = int(current.get("account_no") or 0)
            except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
                current = {}
                current_no = 0
            if current_no and current_no != account_value:
                return None
            if current_no == account_value:
                return {
                    "account_no": current_no,
                    "profile_dir": str(current.get("profile_dir") or "").strip(),
                    "reason": str(current.get("reason") or "").strip(),
                    "updated_at": str(current.get("updated_at") or ""),
                }
        cursor.execute(
            "REPLACE INTO system_state (key, value) VALUES (?, ?)",
            (RUNTIME_PROFILE_OWNER_STATE_KEY, json.dumps(owner, ensure_ascii=False)),
        )
        conn.commit()
        return owner


# ================= 搜索历史 =================


def add_search_history(keyword, result_count=0, is_auto=0):
    """记录搜索历史"""
    try:
        with get_db_conn() as conn:
            conn.cursor().execute(
                "INSERT INTO search_history (keyword, search_time, result_count, is_auto) VALUES (?, ?, ?, ?)",
                (keyword, now_beijing_str(), result_count, is_auto),
            )
            conn.commit()
    except Exception as e:
        logging.error(f"记录搜索历史失败: {e}")


def get_search_history(limit=50, keyword_filter=None):
    """获取搜索历史"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        if keyword_filter:
            cursor.execute(
                "SELECT id, keyword, search_time, result_count, is_auto FROM search_history WHERE keyword LIKE ? ORDER BY search_time DESC LIMIT ?",
                (f"%{keyword_filter}%", limit),
            )
        else:
            cursor.execute(
                "SELECT id, keyword, search_time, result_count, is_auto FROM search_history ORDER BY search_time DESC LIMIT ?",
                (limit,),
            )
        return [
            {
                "id": r[0],
                "keyword": r[1],
                "search_time": r[2],
                "result_count": r[3],
                "is_auto": r[4],
            }
            for r in cursor.fetchall()
        ]


def clear_search_history():
    """清空搜索历史"""
    with get_db_conn() as conn:
        conn.cursor().execute("DELETE FROM search_history")
        conn.commit()


def get_popular_keywords(limit=10):
    """获取热门搜索关键词"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT keyword, COUNT(*) as search_count, MAX(search_time) as last_search
            FROM search_history 
            GROUP BY keyword 
            ORDER BY search_count DESC 
            LIMIT ?
        """,
            (limit,),
        )
        return [
            {"keyword": r[0], "count": r[1], "last_search": r[2]}
            for r in cursor.fetchall()
        ]


def save_app_connection_address(address: str, normalized_url: str = "") -> bool:
    clean_address = (address or "").strip()
    if not clean_address:
        return False
    clean_address = clean_address[:255]
    clean_url = (normalized_url or "").strip()[:255]
    now_str = now_beijing_str()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT address FROM app_connection_history WHERE address = ?",
            (clean_address,),
        )
        exists = cursor.fetchone() is not None
        if exists:
            cursor.execute(
                """
                UPDATE app_connection_history
                SET normalized_url = ?,
                    connect_count = connect_count + 1,
                    last_connected_at = ?
                WHERE address = ?
                """,
                (clean_url, now_str, clean_address),
            )
        else:
            cursor.execute(
                """
                INSERT INTO app_connection_history
                    (address, normalized_url, first_connected_at, last_connected_at)
                VALUES (?, ?, ?, ?)
                """,
                (clean_address, clean_url, now_str, now_str),
            )
        conn.commit()
    return True


def get_app_connection_history(prefix: str = "", limit: int = 10) -> list[dict]:
    clean_prefix = (prefix or "").strip().lower()
    safe_limit = max(1, min(int(limit or 10), 30))
    with get_db_conn() as conn:
        cursor = conn.cursor()
        if clean_prefix:
            like_value = f"%{clean_prefix}%"
            cursor.execute(
                """
                SELECT address, normalized_url, connect_count, last_connected_at
                FROM app_connection_history
                WHERE lower(address) LIKE ?
                   OR lower(normalized_url) LIKE ?
                ORDER BY last_connected_at DESC
                LIMIT ?
                """,
                (like_value, like_value, safe_limit),
            )
        else:
            cursor.execute(
                """
                SELECT address, normalized_url, connect_count, last_connected_at
                FROM app_connection_history
                ORDER BY last_connected_at DESC
                LIMIT ?
                """,
                (safe_limit,),
            )
        return [
            {
                "address": r[0],
                "normalized_url": r[1],
                "connect_count": r[2],
                "last_connected_at": r[3],
            }
            for r in cursor.fetchall()
        ]


# ================= 关键词统计 =================


def update_keyword_stats(keyword, is_match, price):
    """更新关键词统计数据"""
    try:
        with get_db_conn() as conn:
            cursor = conn.cursor()
            now_str = now_beijing_str()
            # 读取已有聚合值。
            cursor.execute(
                "SELECT total_scraped, total_matches, avg_price, min_price, max_price FROM keyword_stats WHERE keyword = ?",
                (keyword,),
            )
            row = cursor.fetchone()

            if row:
                total_scraped = row[0] + 1
                total_matches = row[1] + (1 if is_match else 0)
                old_avg = row[2] or 0
                min_price = min(row[3], price) if row[3] else price
                max_price = max(row[4], price) if row[4] else price
                prev_total = row[0] or 0
                new_avg = (
                    ((old_avg * prev_total) + price) / total_scraped
                    if total_scraped > 0
                    else 0
                )

                cursor.execute(
                    """
                    UPDATE keyword_stats SET 
                        total_scraped = ?, total_matches = ?,
                        last_scraped = ?,
                        avg_price = ?, min_price = ?, max_price = ?
                    WHERE keyword = ?
                """,
                    (
                        total_scraped,
                        total_matches,
                        now_str,
                        round(new_avg, 2),
                        min_price,
                        max_price,
                        keyword,
                    ),
                )
            else:
                cursor.execute(
                    """
                    INSERT INTO keyword_stats
                        (keyword, total_scraped, total_matches, last_scraped, avg_price, min_price, max_price)
                    VALUES (?, 1, ?, ?, ?, ?, ?)
                """,
                    (keyword, 1 if is_match else 0, now_str, round(price, 2), price, price),
                )
            conn.commit()
    except Exception as e:
        logging.error(f"更新关键词统计失败: {e}")


def get_keyword_stats(keyword=None):
    """获取关键词统计数据"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        if keyword:
            cursor.execute("SELECT * FROM keyword_stats WHERE keyword = ?", (keyword,))
            row = cursor.fetchone()
            if row:
                return {
                    "keyword": row[0],
                    "total_scraped": row[1],
                    "total_matches": row[2],
                    "last_scraped": row[3],
                    "avg_price": row[4],
                    "min_price": row[5],
                    "max_price": row[6],
                }
            return None
        else:
            cursor.execute(
                "SELECT * FROM keyword_stats ORDER BY total_matches DESC LIMIT 20"
            )
            return [
                {
                    "keyword": r[0],
                    "total_scraped": r[1],
                    "total_matches": r[2],
                    "last_scraped": r[3],
                    "avg_price": r[4],
                    "min_price": r[5],
                    "max_price": r[6],
                }
                for r in cursor.fetchall()
            ]


# ================= 收藏商品 =================


def add_favorite(item_id, title, price, image_url, note=""):
    """添加收藏"""
    with get_db_conn() as conn:
        conn.cursor().execute(
            "INSERT OR REPLACE INTO favorites (item_id, title, price, image_url, add_time, note) VALUES (?, ?, ?, ?, ?, ?)",
            (item_id, title, price, image_url, now_beijing_str(), note),
        )
        conn.commit()


def remove_favorite(item_id):
    """移除收藏"""
    with get_db_conn() as conn:
        conn.cursor().execute("DELETE FROM favorites WHERE item_id = ?", (item_id,))
        conn.commit()


def get_all_favorites():
    """获取所有收藏"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT item_id, title, price, image_url, add_time, note FROM favorites ORDER BY add_time DESC"
        )
        return [
            {
                "item_id": r[0],
                "title": r[1],
                "price": r[2],
                "image_url": r[3],
                "add_time": r[4],
                "note": r[5],
            }
            for r in cursor.fetchall()
        ]


def update_favorite_note(item_id, note):
    """更新收藏备注"""
    with get_db_conn() as conn:
        conn.cursor().execute(
            "UPDATE favorites SET note = ? WHERE item_id = ?", (note, item_id)
        )
        conn.commit()


def queue_notification(item_id, payload) -> int:
    """记录待补发的商品推送。

    只有真正插入新记录时才返回通知 id。item_id 上的 UNIQUE 约束是跨进程
    去重裁决点：多 worker 同时处理同一商品时，只有插入成功的进程允许广播。
    """
    item_key = str(item_id).strip()
    if not item_key:
        return 0
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT OR IGNORE INTO pending_notifications (item_id, payload_json, created_at, delivered_at)
            VALUES (?, ?, ?, NULL)
            """,
            (item_key, json.dumps(payload, ensure_ascii=False), now_beijing_str()),
        )
        if cursor.rowcount <= 0:
            conn.commit()
            return 0
        cursor.execute(
            "SELECT id FROM pending_notifications WHERE item_id = ?",
            (item_key,),
        )
        row = cursor.fetchone()
        conn.commit()
        return int(row[0]) if row else 0


def has_notification(item_id) -> bool:
    """判断商品是否已经进入过推送链路。"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM pending_notifications WHERE item_id = ? LIMIT 1",
            (str(item_id).strip(),),
        )
        return cursor.fetchone() is not None


def get_pending_notifications(limit=100):
    """获取尚未送达的商品推送"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT id, payload_json
            FROM pending_notifications
            WHERE delivered_at IS NULL
            ORDER BY created_at ASC, id ASC
            LIMIT ?
            """,
            (limit,),
        )
        rows = cursor.fetchall()
        results = []
        for row in rows:
            payload = json.loads(row[1])
            payload["notification_id"] = row[0]
            results.append({"id": row[0], "payload": payload})
        return results


def mark_notifications_delivered(notification_ids):
    """标记待补发推送已送达"""
    if not notification_ids:
        return
    placeholders = ",".join("?" for _ in notification_ids)
    with get_db_conn() as conn:
        conn.cursor().execute(
            f"""
            UPDATE pending_notifications
            SET delivered_at = ?
            WHERE id IN ({placeholders})
            """,
            (now_beijing_str(), *tuple(notification_ids)),
        )
        conn.commit()


def mark_notification_delivered_by_item_id(item_id):
    """按商品标记待补发推送已送达"""
    item_key = str(item_id).strip()
    with get_db_conn() as conn:
        conn.cursor().execute(
            """
            UPDATE pending_notifications
            SET delivered_at = ?
            WHERE item_id = ? OR item_id LIKE ?
            """,
            (now_beijing_str(), item_key, f"%::{item_key}"),
        )
        conn.commit()


def get_pending_notification_count():
    """获取待补发推送数量"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT COUNT(*) FROM pending_notifications WHERE delivered_at IS NULL"
        )
        return cursor.fetchone()[0] or 0


def prune_delivered_notifications(keep_days: int = 7, keep_latest: int = 1000) -> int:
    """清理已送达推送，保留近期记录便于排查。"""
    keep_days = max(1, int(keep_days or 7))
    keep_latest = max(100, int(keep_latest or 1000))
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            DELETE FROM pending_notifications
            WHERE delivered_at IS NOT NULL
              AND id NOT IN (
                  SELECT id
                  FROM pending_notifications
                  WHERE delivered_at IS NOT NULL
                  ORDER BY delivered_at DESC, id DESC
                  LIMIT ?
              )
              AND delivered_at < datetime('now', '+8 hours', ?)
            """,
            (keep_latest, f"-{keep_days} days"),
        )
        deleted = cursor.rowcount
        conn.commit()
        return int(deleted or 0)


def prune_audit_logs(keep_days: int = 30, keep_latest: int = 5000) -> int:
    """清理过期审计日志，保留最近 N 条 + N 天双保险。

    审计表只增不删长期会拖慢 SQLite。看门狗周期调用即可控制规模。
    """
    keep_days = max(1, int(keep_days or 30))
    keep_latest = max(500, int(keep_latest or 5000))
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            DELETE FROM audit_logs
            WHERE id NOT IN (
                SELECT id FROM audit_logs ORDER BY id DESC LIMIT ?
            )
              AND timestamp < datetime('now', '+8 hours', ?)
            """,
            (keep_latest, f"-{keep_days} days"),
        )
        deleted = cursor.rowcount
        conn.commit()
        return int(deleted or 0)


def prune_runtime_history(
    scraped_keep_days: int = 90,
    scraped_keep_latest: int = 250000,
    search_keep_days: int = 30,
    search_keep_latest: int = 50000,
) -> dict:
    """Bound the two high-volume runtime tables while retaining recent history."""
    scraped_days = max(7, int(scraped_keep_days or 90))
    scraped_latest = max(1000, int(scraped_keep_latest or 250000))
    search_days = max(7, int(search_keep_days or 30))
    search_latest = max(1000, int(search_keep_latest or 50000))
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        cursor.execute(
            """
            DELETE FROM scraped_items
            WHERE scrape_time < datetime('now', '+8 hours', ?)
              AND item_id NOT IN (
                  SELECT item_id FROM scraped_items
                  ORDER BY scrape_time DESC, rowid DESC LIMIT ?
              )
            """,
            (f"-{scraped_days} days", scraped_latest),
        )
        scraped_deleted = int(cursor.rowcount or 0)
        cursor.execute(
            """
            DELETE FROM search_history
            WHERE search_time < datetime('now', '+8 hours', ?)
              AND id NOT IN (
                  SELECT id FROM search_history
                  ORDER BY search_time DESC, id DESC LIMIT ?
              )
            """,
            (f"-{search_days} days", search_latest),
        )
        search_deleted = int(cursor.rowcount or 0)
        conn.commit()
    return {"scraped_items": scraped_deleted, "search_history": search_deleted}


def get_lease_protected_profile_dirs() -> set[str]:
    """返回当前不应被兜底 kill 的 profile_dir 集合。

    包括：
      - 仍在 lease_until 有效期内（含正在启动等待回传的）
      - 最近 60 秒内 last_used_time 被刷过的
      - 最近 30 秒内有过 READY heartbeat 的
      - Round 12 F3：最近 120 秒内有任何 last_check_time 写入（不限 READY/RISK）。
        这是给 R3 启动新流程加的兜底：about:blank 命令行启动后，扩展端要花一点时间
        拉取 launch_intent 并跳转到真实 URL，期间 content.js 还没机会发心跳；
        如果恰逢 watchdog 巡检读 protected 集合，可能把这个还在初始化的进程错杀。
        宽限到 120 秒可以完整覆盖网络抖动 + 扩展 service_worker 冷启动延迟。
    """
    protected: set[str] = set()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            """
            SELECT profile_dir
            FROM cookie_pool
            WHERE TRIM(COALESCE(profile_dir, '')) <> ''
              AND (
                    (lease_until IS NOT NULL AND lease_until > datetime('now', '+8 hours'))
                 -- last_used_time is stored as Beijing time; compare with explicit UTC+8.
                 OR (last_used_time IS NOT NULL AND last_used_time >= datetime('now', '+8 hours', '-60 seconds'))
                 OR (
                        last_check_time IS NOT NULL
                    AND last_check_time >= datetime('now', '+8 hours', '-30 seconds')
                    AND COALESCE(last_check_result, '') LIKE 'READY|%'
                    )
                 OR (last_check_time IS NOT NULL AND last_check_time >= datetime('now', '+8 hours', '-120 seconds'))
              )
            """
        )
        for row in cursor.fetchall():
            value = (row[0] or "").strip()
            if value:
                protected.add(value)
    return protected


# ================= 数据汇总 =================


def get_overall_stats():
    """获取整体统计数据"""
    with get_db_conn() as conn:
        cursor = conn.cursor()

        # 累计搜索次数。
        cursor.execute("SELECT COUNT(*) FROM search_history")
        total_searches = cursor.fetchone()[0] or 0

        # 累计抓取商品数。
        cursor.execute("SELECT COUNT(*) FROM scraped_items")
        total_items = cursor.fetchone()[0] or 0

        # 今日抓取商品数。
        cursor.execute(
            "SELECT COUNT(*) FROM scraped_items WHERE date(scrape_time) = date('now', '+8 hours')"
        )
        today_items = cursor.fetchone()[0] or 0

        # 收藏商品数。
        cursor.execute("SELECT COUNT(*) FROM favorites")
        total_favorites = cursor.fetchone()[0] or 0

        # 关键词聚合统计。
        cursor.execute("SELECT SUM(total_matches), AVG(avg_price) FROM keyword_stats")
        stats_row = cursor.fetchone()
        total_matches = stats_row[0] or 0
        overall_avg_price = stats_row[1] or 0

        return {
            "total_searches": total_searches,
            "total_items": total_items,
            "today_items": today_items,
            "total_favorites": total_favorites,
            "total_matches": total_matches,
            "overall_avg_price": round(overall_avg_price, 2),
        }


# ================= Cookie/Profile 池管理 =================

COOKIE_COLUMNS = [
    "id", "account_no", "cookie_text", "phone_tail", "note", "status", "last_used_time",
    "last_fuse_time", "fuse_recovery_time", "created_at", "profile_dir",
    "current_url", "last_check_result", "last_check_time", "lease_until",
    "run_duration_seconds", "run_started_at", "check_state", "check_state_since",
]


VALID_ACCOUNT_STATUSES = {'正常', '风控冷却中', '已失效'}
RESTORED_PROFILE_RESULT = "RESTORED|profile_dir_scan"
MANUAL_UNFREEZE_RESULT = "RESTORED|manual_unfreeze|manual|"
COOLDOWN_EXPIRED_RESULT = "RESTORED|cooldown_expired|auto|"
PROFILE_DIR_PATTERN = re.compile(r"^acc_(\d+)$", re.IGNORECASE)
PROFILE_LAUNCHABLE_SQL = """
(
    COALESCE(last_check_result, '') LIKE 'READY|%'
    OR COALESCE(last_check_result, '') LIKE 'RESTORED|manual_unfreeze|%'
    OR COALESCE(last_check_result, '') LIKE 'RESTORED|cooldown_expired|%'
)
"""


def is_profile_launchable_result(result: str) -> bool:
    text = str(result or "")
    return (
        text.startswith("READY|")
        or text.startswith("RESTORED|manual_unfreeze|")
        or text.startswith("RESTORED|cooldown_expired|")
    )


def effective_account_status(account: dict) -> str:
    status = str((account or {}).get("status") or "")
    if status != "正常":
        return status or "已失效"
    profile_dir = str((account or {}).get("profile_dir") or "").strip()
    result = str((account or {}).get("last_check_result") or "")
    if result.startswith("WAITING_LOGIN|"):
        state_since = _parse_run_started_at(str((account or {}).get("check_state_since") or ""))
        if state_since and (now_beijing() - state_since).total_seconds() < PROFILE_LOGIN_GRACE_SECONDS:
            return "正常"
    if profile_dir and not is_profile_launchable_result(result):
        return "已失效"
    return "正常"


def _repair_duplicate_account_numbers(cursor):
    cursor.execute(
        """
        SELECT id, account_no
        FROM cookie_pool
        ORDER BY COALESCE(account_no, id), id
        """
    )
    used: set[int] = set()
    updates: list[tuple[int, int]] = []
    next_no = 1
    for row_id, account_no in cursor.fetchall():
        raw_no = int(account_no or 0)
        if raw_no > 0 and raw_no not in used:
            used.add(raw_no)
            continue
        while next_no in used:
            next_no += 1
        used.add(next_no)
        updates.append((next_no, int(row_id)))
    if updates:
        cursor.executemany(
            "UPDATE cookie_pool SET account_no=? WHERE id=?",
            updates,
        )


def _ensure_cookie_pool_columns(cursor):
    schema_key = str(Path(DB_FILE).resolve())
    if schema_key in _COOKIE_POOL_SCHEMA_READY:
        return
    with _COOKIE_POOL_SCHEMA_LOCK:
        if schema_key in _COOKIE_POOL_SCHEMA_READY:
            return
        _ensure_cookie_pool_columns_uncached(cursor)
        _COOKIE_POOL_SCHEMA_READY.add(schema_key)


def _ensure_cookie_pool_columns_uncached(cursor):
    cursor.execute("PRAGMA table_info(cookie_pool)")
    existing = {row[1] for row in cursor.fetchall()}
    migrations = [
        ("account_no", "ALTER TABLE cookie_pool ADD COLUMN account_no INTEGER"),
        ("profile_dir", "ALTER TABLE cookie_pool ADD COLUMN profile_dir TEXT DEFAULT ''"),
        ("current_url", "ALTER TABLE cookie_pool ADD COLUMN current_url TEXT DEFAULT ''"),
        ("last_check_result", "ALTER TABLE cookie_pool ADD COLUMN last_check_result TEXT DEFAULT ''"),
        ("last_check_time", "ALTER TABLE cookie_pool ADD COLUMN last_check_time DATETIME"),
        ("lease_until", "ALTER TABLE cookie_pool ADD COLUMN lease_until DATETIME"),
        ("run_duration_seconds", "ALTER TABLE cookie_pool ADD COLUMN run_duration_seconds INTEGER DEFAULT 0"),
        ("run_started_at", "ALTER TABLE cookie_pool ADD COLUMN run_started_at DATETIME"),
        ("created_at", "ALTER TABLE cookie_pool ADD COLUMN created_at DATETIME"),
        ("check_state", "ALTER TABLE cookie_pool ADD COLUMN check_state TEXT DEFAULT ''"),
        ("check_state_since", "ALTER TABLE cookie_pool ADD COLUMN check_state_since DATETIME"),
    ]
    for col, sql in migrations:
        if col not in existing:
            cursor.execute(sql)
    cursor.execute("UPDATE cookie_pool SET account_no = id WHERE account_no IS NULL OR account_no <= 0")
    _repair_duplicate_account_numbers(cursor)
    cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cookie_pool_account_no_unique ON cookie_pool(account_no)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_cookie_pool_profile_ready ON cookie_pool(status, profile_dir, last_check_result)")


def repair_cookie_pool() -> int:
    """修复账号池中的编号、状态和运行租约异常。"""
    repaired = 0
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        _ensure_cookie_pool_columns(cursor)
        cursor.execute("UPDATE cookie_pool SET status='正常' WHERE status NOT IN ('正常','风控冷却中','已失效')")
        repaired += cursor.rowcount
        cursor.execute("UPDATE cookie_pool SET run_duration_seconds=0 WHERE run_duration_seconds IS NULL OR run_duration_seconds < 0")
        repaired += cursor.rowcount
        cursor.execute(
            """
            UPDATE cookie_pool
            SET lease_until=NULL
            WHERE lease_until IS NOT NULL
              AND datetime(lease_until) <= datetime('now', '+8 hours', '-5 minutes')
            """
        )
        repaired += cursor.rowcount
        cursor.execute(
            """
            UPDATE cookie_pool
            SET run_started_at=NULL
            WHERE run_started_at IS NOT NULL
              AND TRIM(COALESCE(run_started_at, '')) <> ''
              -- run_started_at is stored as a Beijing-time string.
              -- SQLite datetime('now') is UTC; use explicit UTC+8 for Beijing time.
              -- 正确比较，否则启动时会把"刚写入的本地时间"误判成"未来 8h"全部清成 NULL，
              -- 直接导致按时间切换账号失效。详见 Round 11 诊断。
              AND datetime(run_started_at) > datetime('now', '+8 hours', '+5 minutes')
            """
        )
        repaired += cursor.rowcount
        conn.commit()
    return int(repaired or 0)


def _row_to_cookie(row) -> dict | None:
    if not row:
        return None
    data = dict(zip(COOKIE_COLUMNS, row))
    for key in COOKIE_COLUMNS:
        data.setdefault(key, "")
    if not data.get("account_no"):
        data["account_no"] = data.get("id")
    data["effective_status"] = effective_account_status(data)
    return data


def _select_cookie_sql(where_clause: str = "", order_clause: str = "") -> str:
    base = """
        SELECT id, account_no, cookie_text, phone_tail, note, status, last_used_time,
               last_fuse_time, fuse_recovery_time, created_at, profile_dir,
               current_url, last_check_result, last_check_time, lease_until,
               run_duration_seconds, run_started_at, check_state, check_state_since
        FROM cookie_pool
    """
    if where_clause:
        base += " WHERE " + where_clause
    if order_clause:
        base += " " + order_clause
    return base


def init_cookie_pool_db():
    """初始化 cookie/profile 池相关表（由 init_db 调用一次即可）"""
    try:
        with get_db_conn() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS cookie_pool (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    cookie_text TEXT NOT NULL DEFAULT '',
                    phone_tail TEXT DEFAULT '',
                    note TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT '正常'
                        CHECK(status IN ('正常','风控冷却中','已失效')),
                    last_used_time DATETIME,
                    last_fuse_time DATETIME,
                    fuse_recovery_time DATETIME,
                    created_at DATETIME DEFAULT (datetime('now', '+8 hours'))
                )
            """)
            _ensure_cookie_pool_columns(cursor)
            conn.commit()
            logging.info("Cookie/Profile 池表初始化或已存在")
    except Exception as e:
        logging.error(f"Cookie/Profile 池表初始化失败: {e}")
        raise


def get_next_account_no() -> int:
    """返回最小可用用户账号编号。数据库主键 id 不复用，account_no 可复用。"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute("SELECT account_no FROM cookie_pool WHERE account_no IS NOT NULL ORDER BY account_no")
        used = {int(row[0]) for row in cursor.fetchall() if row[0]}
    account_no = 1
    while account_no in used:
        account_no += 1
    return account_no


def reserve_next_profile_account(phone_tail: str = "", note: str = "") -> dict:
    """原子创建下一个 Profile 账号并返回真实编号。"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        _ensure_cookie_pool_columns(cursor)
        cursor.execute("SELECT account_no FROM cookie_pool WHERE account_no IS NOT NULL ORDER BY account_no")
        used = {int(row[0]) for row in cursor.fetchall() if row[0]}
        account_no = 1
        while account_no in used:
            account_no += 1
        profile_dir = f"acc_{account_no:03d}"
        cursor.execute(
            """
            INSERT INTO cookie_pool
                (account_no, cookie_text, phone_tail, note, profile_dir, last_check_result, created_at)
            VALUES (?, '', ?, ?, ?, 'PENDING|waiting_login', ?)
            """,
            (account_no, phone_tail or "", note or "", profile_dir, now_beijing_str()),
        )
        account_id = cursor.lastrowid
        conn.commit()
    return {"id": int(account_id), "account_no": int(account_no), "profile_dir": profile_dir}


def add_cookie(
    cookie_text: str = "",
    phone_tail: str = "",
    note: str = "",
    profile_dir: str = "",
    account_no: int | None = None,
    strict_account_no: bool = False,
) -> int:
    """添加一条账号记录，支持旧 cookie 模式和新 Profile 模式。"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        _ensure_cookie_pool_columns(cursor)
        requested_no = int(account_no or 0)
        if requested_no > 0:
            cursor.execute("SELECT 1 FROM cookie_pool WHERE account_no=? LIMIT 1", (requested_no,))
            if cursor.fetchone():
                if strict_account_no:
                    raise ValueError(f"账号编号已存在: {requested_no}")
                requested_no = 0
        if requested_no <= 0:
            cursor.execute("SELECT account_no FROM cookie_pool WHERE account_no IS NOT NULL ORDER BY account_no")
            used = {int(row[0]) for row in cursor.fetchall() if row[0]}
            account_no = 1
            while account_no in used:
                account_no += 1
        else:
            account_no = requested_no
        cursor.execute(
            """
            INSERT INTO cookie_pool (account_no, cookie_text, phone_tail, note, profile_dir, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (int(account_no), cookie_text or "", phone_tail or "", note or "", profile_dir or "", now_beijing_str())
        )
        conn.commit()
        return cursor.lastrowid


def add_cookies_batch(items: list[tuple[str, str, str, str]]) -> int:
    """Insert a validated batch atomically and allocate account numbers in order."""
    if not items:
        return 0
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        _ensure_cookie_pool_columns(cursor)
        cursor.execute("SELECT account_no FROM cookie_pool WHERE account_no IS NOT NULL ORDER BY account_no")
        used = {int(row[0]) for row in cursor.fetchall() if row[0]}
        next_no = 1
        rows = []
        for cookie_text, phone_tail, note, profile_dir in items:
            while next_no in used:
                next_no += 1
            used.add(next_no)
            rows.append(
                (
                    next_no,
                    str(cookie_text or ""),
                    str(phone_tail or ""),
                    str(note or ""),
                    str(profile_dir or ""),
                    now_beijing_str(),
                )
            )
        cursor.executemany(
            """
            INSERT INTO cookie_pool (account_no, cookie_text, phone_tail, note, profile_dir, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()
        return len(rows)


def add_profile_account(profile_dir: str, phone_tail: str = "", note: str = "", account_no: int | None = None) -> int:
    """添加 Profile 账号。登录态保存在浏览器 Profile 中，cookie_text 可以为空。

    新建账号默认是“待验证 Profile”。它会出现在账号列表中，但不会进入
    监控启动器或自动轮换逻辑；浏览器扩展登录后回传 READY 状态，
    get_next_normal_profile() 才会把它视为可用账号。尚未登录、登录失败
    或重复打开的 Profile 不会参与轮换。
    """
    clean_profile = (profile_dir or "").strip()
    if not clean_profile:
        raise ValueError("profile_dir 不能为空")

    account_id = add_cookie("", phone_tail, note, clean_profile, account_no=account_no, strict_account_no=account_no is not None)
    update_profile_checkin(account_id, "", "PENDING|waiting_login")
    return account_id


def _looks_like_browser_profile(path: Path) -> bool:
    return path.is_dir() and ((path / "Default").exists() or (path / "Local State").exists())


def _disk_profile_candidates() -> list[tuple[int, str]]:
    root = profiles_dir()
    if not root.exists():
        return []

    candidates: list[tuple[int, str]] = []
    for path in root.iterdir():
        if not _looks_like_browser_profile(path):
            continue
        match = PROFILE_DIR_PATTERN.match(path.name)
        if not match:
            continue
        account_no = int(match.group(1))
        if account_no <= 0:
            continue
        candidates.append((account_no, path.name))
    return sorted(candidates, key=lambda item: item[0])


def import_profile_accounts_from_disk() -> int:
    """把 profiles/acc_001 这类已恢复的 Profile 自动登记到账号池。"""
    candidates = _disk_profile_candidates()
    if not candidates:
        return 0

    imported = 0
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        _ensure_cookie_pool_columns(cursor)
        for account_no, profile_dir_name in candidates:
            cursor.execute(_select_cookie_sql("profile_dir = ? LIMIT 1"), (profile_dir_name,))
            existing_profile = _row_to_cookie(cursor.fetchone())
            if existing_profile:
                if int(existing_profile.get("account_no") or 0) != int(account_no):
                    cursor.execute(
                        """
                        UPDATE cookie_pool
                        SET account_no = ?
                        WHERE id = ?
                          AND NOT EXISTS (SELECT 1 FROM cookie_pool WHERE account_no = ? AND id <> ?)
                        """,
                        (account_no, int(existing_profile["id"]), account_no, int(existing_profile["id"])),
                    )
                continue

            cursor.execute(_select_cookie_sql("account_no = ? LIMIT 1"), (account_no,))
            existing_no = _row_to_cookie(cursor.fetchone())
            if existing_no:
                if not str(existing_no.get("profile_dir") or "").strip():
                    cursor.execute(
                        """
                        UPDATE cookie_pool
                        SET profile_dir = ?,
                            last_check_result = CASE
                                WHEN COALESCE(last_check_result, '') LIKE 'READY|%' THEN last_check_result
                                ELSE ?
                            END
                        WHERE id = ?
                        """,
                        (profile_dir_name, RESTORED_PROFILE_RESULT, int(existing_no["id"])),
                    )
                    imported += 1
                continue

            cursor.execute(
                """
                INSERT INTO cookie_pool
                    (account_no, cookie_text, phone_tail, note, profile_dir, last_check_result, created_at)
                VALUES (?, '', '', ?, ?, ?, ?)
                """,
                (
                    account_no,
                    "auto-imported from profiles folder",
                    profile_dir_name,
                    RESTORED_PROFILE_RESULT,
                    now_beijing_str(),
                ),
            )
            imported += 1
        conn.commit()

    if imported:
        logging.info("Auto-imported %s browser Profile account(s) from profiles directory.", imported)
    return imported


def update_cookie_profile(cookie_id: int, profile_dir: str):
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute("UPDATE cookie_pool SET profile_dir=? WHERE id=?", (profile_dir or "", cookie_id))
        conn.commit()


def get_cookie_by_id(cookie_id: int) -> dict | None:
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(_select_cookie_sql("id = ?"), (cookie_id,))
        return _row_to_cookie(cursor.fetchone())


def get_cookie_by_account_no(account_no: int) -> dict | None:
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(_select_cookie_sql("account_no = ?"), (account_no,))
        return _row_to_cookie(cursor.fetchone())


def get_profile_account_by_no(account_no: int) -> dict | None:
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            _select_cookie_sql("account_no = ? AND TRIM(COALESCE(profile_dir, '')) <> ''"),
            (account_no,)
        )
        return _row_to_cookie(cursor.fetchone())


def get_cookie_by_public_no_or_id(value: int) -> dict | None:
    """配置中心/Profile URL 使用 account_no；旧管理接口仍可用 id。"""
    return get_cookie_by_account_no(value) or get_cookie_by_id(value)


def get_all_cookies() -> list[dict]:
    """获取所有账号（包括 Cookie 兼容账号和 Profile 账号）"""
    import_profile_accounts_from_disk()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(_select_cookie_sql(order_clause="ORDER BY account_no, id"))
        return [_row_to_cookie(row) for row in cursor.fetchall()]


def get_random_normal_cookie() -> dict | None:
    """随机取一条可用 Cookie 账号；Profile 账号不走 cookie 注入兜底。"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            _select_cookie_sql(
                "status='正常' AND TRIM(COALESCE(cookie_text, '')) <> ''",
                "ORDER BY RANDOM() LIMIT 1"
            )
        )
        return _row_to_cookie(cursor.fetchone())


def get_next_normal_profile(after_account_no: int | None = None) -> dict | None:
    """按账号编号取下一个可用 Profile，到末尾后从头开始。"""
    import_profile_accounts_from_disk()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        params: list[int] = []
        current_no = int(after_account_no or 0)
        sql_where = f"""
            status='正常'
            AND TRIM(COALESCE(profile_dir, '')) <> ''
            AND {PROFILE_LAUNCHABLE_SQL}
            AND (lease_until IS NULL OR lease_until <= datetime('now', '+8 hours'))
        """
        if current_no:
            cursor.execute(
                _select_cookie_sql(
                    sql_where + " AND account_no > ?",
                    "ORDER BY account_no ASC, id ASC LIMIT 1",
                ),
                (current_no,),
            )
            row = cursor.fetchone()
            if row:
                return _row_to_cookie(row)
            sql_where += " AND account_no <> ?"
            params.append(current_no)
        cursor.execute(_select_cookie_sql(sql_where, "ORDER BY account_no ASC, id ASC LIMIT 1"), tuple(params))
        return _row_to_cookie(cursor.fetchone())


def lease_next_profile_account(
    after_account_no: int | None = None,
    lease_minutes: int = 30,
) -> dict | None:
    """Select and lease the next READY Profile in one SQLite transaction."""
    import_profile_accounts_from_disk()
    current_no = int(after_account_no or 0)
    base_where = f"""
        status='正常'
        AND TRIM(COALESCE(profile_dir, '')) <> ''
        AND {PROFILE_LAUNCHABLE_SQL}
        AND (lease_until IS NULL OR lease_until <= datetime('now', '+8 hours'))
    """
    with get_db_conn() as conn:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        _ensure_cookie_pool_columns(cursor)
        row = None
        if current_no:
            cursor.execute(
                _select_cookie_sql(
                    base_where + " AND account_no > ?",
                    "ORDER BY account_no ASC, id ASC LIMIT 1",
                ),
                (current_no,),
            )
            row = cursor.fetchone()
        if row is None:
            params: tuple[int, ...] = (current_no,) if current_no else ()
            where = base_where + (" AND account_no <> ?" if current_no else "")
            cursor.execute(
                _select_cookie_sql(where, "ORDER BY account_no ASC, id ASC LIMIT 1"),
                params,
            )
            row = cursor.fetchone()
        profile = _row_to_cookie(row)
        if not profile:
            return None
        cursor.execute(
            f"""
            UPDATE cookie_pool
            SET lease_until = datetime('now', '+8 hours', ?)
            WHERE account_no = ?
              AND status='正常'
              AND {PROFILE_LAUNCHABLE_SQL}
              AND (lease_until IS NULL OR lease_until <= datetime('now', '+8 hours'))
            """,
            (f"+{max(1, int(lease_minutes))} minutes", int(profile["account_no"])),
        )
        if cursor.rowcount <= 0:
            return None
        conn.commit()
        return profile


def count_ready_profiles() -> int:
    """统计可用于监控启动的 READY Profile 账号数量。"""
    import_profile_accounts_from_disk()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            f"""
            SELECT COUNT(*)
            FROM cookie_pool
            WHERE status='正常'
              AND TRIM(COALESCE(profile_dir, '')) <> ''
              AND {PROFILE_LAUNCHABLE_SQL}
              AND (lease_until IS NULL OR lease_until <= datetime('now', '+8 hours'))
            """
        )
        return int(cursor.fetchone()[0] or 0)


def has_ready_profile() -> bool:
    return count_ready_profiles() > 0


def get_active_profile_runtime(max_age_seconds: int = 20, account_no: int | None = None) -> dict | None:
    """返回最近有心跳回传的监控 Profile。"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        where_clause = """
                status='正常'
                AND TRIM(COALESCE(profile_dir, '')) <> ''
                AND COALESCE(last_check_result, '') LIKE 'READY|%'
                AND last_check_time IS NOT NULL
                AND last_check_time >= datetime('now', '+8 hours', ?)
        """
        params: list[object] = [f"-{int(max_age_seconds)} seconds"]
        if account_no:
            where_clause += " AND account_no = ?"
            params.append(int(account_no))
        cursor.execute(
            _select_cookie_sql(
                where_clause,
                "ORDER BY last_check_time DESC LIMIT 1",
            ),
            tuple(params),
        )
        return _row_to_cookie(cursor.fetchone())


def get_recent_profile_activity(max_age_seconds: int = 120, account_no: int | None = None) -> dict | None:
    """返回最近仍有脚本回传的 Profile，不要求 READY。

    这个函数只用于 watchdog 判断"浏览器是不是还活着"。账号是否可被新启动流程选择
    仍由 get_next_normal_profile / get_active_profile_runtime 的 READY 条件控制。
    """
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        where_clause = """
                status='正常'
                AND TRIM(COALESCE(profile_dir, '')) <> ''
                AND last_check_time IS NOT NULL
                AND last_check_time >= datetime('now', '+8 hours', ?)
        """
        params: list[object] = [f"-{int(max_age_seconds)} seconds"]
        if account_no:
            where_clause += " AND account_no = ?"
            params.append(int(account_no))
        cursor.execute(
            _select_cookie_sql(
                where_clause,
                """
                ORDER BY
                  CASE WHEN COALESCE(last_check_result, '') LIKE 'READY|%' THEN 0 ELSE 1 END,
                  last_check_time DESC
                LIMIT 1
                """,
            ),
            tuple(params),
        )
        return _row_to_cookie(cursor.fetchone())


def get_latest_profile_checkin(max_age_seconds: int = 120, account_no: int | None = None) -> dict | None:
    """返回最近一次发回心跳的 Profile，仅用于状态展示。

    与 get_recent_profile_activity 不同，这里不优先 READY，也不要求 status='正常'。
    手机端展示"当前运行账号"时必须忠实反映最近一次 check-in，而不是账号选择策略。
    """
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        where_clause = """
                TRIM(COALESCE(profile_dir, '')) <> ''
                AND last_check_time IS NOT NULL
                AND last_check_time >= datetime('now', '+8 hours', ?)
        """
        params: list[object] = [f"-{int(max_age_seconds)} seconds"]
        if account_no:
            where_clause += " AND account_no = ?"
            params.append(int(account_no))
        cursor.execute(
            _select_cookie_sql(
                where_clause,
                "ORDER BY last_check_time DESC LIMIT 1",
            ),
            tuple(params),
        )
        return _row_to_cookie(cursor.fetchone())


def get_recent_active_profile_for_restart(max_age_seconds: int = 600, account_no: int | None = None) -> dict | None:
    """Watchdog F2 兜底：返回"最近还在跑、但现在心跳已经断掉"的 Profile。

    用途：浏览器进程被 zombie-kill 后，watchdog 重新拉起浏览器时，应该
    优先继续用刚才那个账号（用户给它设的 1h/2h 运行时长才有意义），
    而不是 get_next_normal_profile() 重新从首个账号挑选。

    与 get_active_profile_runtime 的区别：
      - 这里的 last_check_time 窗口更宽（默认 10 分钟），允许刚断心跳的目标命中。
      - 仍要求 status=正常 + READY|前缀，避免选到已经失效/未登录的账号。
      - 仍要求 lease 不在有效期内（在期内意味着新流程已经接管，无需我们再选）。
    """
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        where_clause = f"""
                status='正常'
                AND TRIM(COALESCE(profile_dir, '')) <> ''
                AND {PROFILE_LAUNCHABLE_SQL}
                AND (lease_until IS NULL OR lease_until <= datetime('now', '+8 hours'))
                AND last_check_time IS NOT NULL
                AND last_check_time >= datetime('now', '+8 hours', ?)
        """
        params: list[object] = [f"-{int(max_age_seconds)} seconds"]
        if account_no:
            where_clause += " AND account_no = ?"
            params.append(int(account_no))
        cursor.execute(
            _select_cookie_sql(
                where_clause,
                "ORDER BY last_check_time DESC LIMIT 1",
            ),
            tuple(params),
        )
        return _row_to_cookie(cursor.fetchone())


def get_recent_profile_lease(max_age_seconds: int = 90) -> dict | None:
    """返回刚启动但还没来得及回传 READY 的 Profile。"""
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            _select_cookie_sql(
                """
                status='正常'
                AND TRIM(COALESCE(profile_dir, '')) <> ''
                AND lease_until IS NOT NULL
                AND lease_until > datetime('now', '+8 hours')
                AND last_used_time IS NOT NULL
                -- last_used_time is stored as Beijing time; compare with explicit UTC+8.
                AND last_used_time >= datetime('now', '+8 hours', ?)
                """,
                "ORDER BY last_used_time DESC LIMIT 1",
            ),
            (f"-{int(max_age_seconds)} seconds",),
        )
        return _row_to_cookie(cursor.fetchone())


def get_active_profile_lease() -> dict | None:
    """返回仍在有效租约内的 Profile。

    watchdog 自愈用它区分"真的没有浏览器"和"浏览器心跳短暂断了但运行租约仍有效"。
    """
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            _select_cookie_sql(
                """
                status='正常'
                AND TRIM(COALESCE(profile_dir, '')) <> ''
                AND lease_until IS NOT NULL
                AND lease_until > datetime('now', '+8 hours')
                """,
                """
                ORDER BY
                  CASE WHEN COALESCE(last_check_result, '') LIKE 'READY|%' THEN 0 ELSE 1 END,
                  lease_until DESC,
                  last_check_time DESC
                LIMIT 1
                """,
            )
        )
        return _row_to_cookie(cursor.fetchone())


def clear_recent_profile_leases(max_age_seconds: int = 90) -> int:
    """清理启动后超时未回传的 Profile 租约。

    只清理"没有近期 checkin"的租约。WAITING_LOGIN/loading 仍说明浏览器脚本在回传，
    不能仅因为不是 READY 就释放 lease，否则 watchdog 会绕过用户设置的运行时长重新拉号。
    """
    seconds = max(30, int(max_age_seconds or 90))
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            """
            UPDATE cookie_pool
            SET lease_until=NULL
            WHERE lease_until IS NOT NULL
              AND last_used_time IS NOT NULL
              -- last_used_time is stored as Beijing time; compare with explicit UTC+8.
              AND last_used_time < datetime('now', '+8 hours', ?)
              AND (last_check_time IS NULL OR last_check_time < datetime('now', '+8 hours', ?))
              AND COALESCE(last_check_result, '') NOT LIKE 'READY|%'
            """,
            (f"-{seconds} seconds", f"-{seconds} seconds"),
        )
        cleared = cursor.rowcount
        conn.commit()
        return int(cleared or 0)


def clear_all_profile_leases_on_startup() -> int:
    """startup 阶段无条件清掉所有残留 lease_until。

    后端进程刚启动时绝对不可能有任何活跃浏览器实例 —— Popen 启动的浏览器
    会被 watchdog 在下一轮当成僵尸进程清掉（_terminate_zombie_browsers），
    所以这里清 lease 是安全的、且符合"双击 exe 自动启动浏览器"的原始流程。

    不清的话，90 秒内重启 exe 会被 get_recent_profile_lease 误判成
    "已有 Profile 正在启动"，从而跳过 start_monitor_profile_once。
    """
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            "UPDATE cookie_pool SET lease_until=NULL WHERE lease_until IS NOT NULL"
        )
        cleared = cursor.rowcount
        conn.commit()
        return int(cleared or 0)


def clear_stuck_starting_leases(max_age_seconds: int = 90) -> int:
    """清理启动后长期没有任何有效回传的租约。"""
    seconds = max(30, int(max_age_seconds or 90))
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            """
            UPDATE cookie_pool
            SET lease_until=NULL
            WHERE lease_until IS NOT NULL
              AND last_used_time IS NOT NULL
              -- last_used_time is stored as Beijing time; compare with explicit UTC+8.
              AND last_used_time < datetime('now', '+8 hours', ?)
              AND COALESCE(last_check_result, '') NOT LIKE 'READY|%'
              AND (last_check_time IS NULL OR last_check_time < datetime('now', '+8 hours', ?))
            """,
            (f"-{seconds} seconds", f"-{seconds} seconds"),
        )
        cleared = cursor.rowcount
        conn.commit()
        return int(cleared or 0)


def lease_profile_account(account_no: int, lease_minutes: int = 30) -> bool:
    """短暂占用 READY Profile，并发换号不会选中同一个账号。"""
    import_profile_accounts_from_disk()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            f"""
            UPDATE cookie_pool
            SET lease_until = datetime('now', '+8 hours', ?)
            WHERE account_no = ?
              AND status='正常'
              AND TRIM(COALESCE(profile_dir, '')) <> ''
              AND {PROFILE_LAUNCHABLE_SQL}
              AND (lease_until IS NULL OR lease_until <= datetime('now', '+8 hours'))
            """,
            (f"+{int(lease_minutes)} minutes", int(account_no)),
        )
        conn.commit()
        return cursor.rowcount > 0


def clear_profile_lease_by_account_no(account_no: int):
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute("UPDATE cookie_pool SET lease_until=NULL WHERE account_no=?", (int(account_no),))
        conn.commit()


def clear_stale_profile_leases(max_age_minutes: int = 45) -> int:
    """清除超时未续约的 Profile 租约。"""
    minutes = max(5, int(max_age_minutes or 45))
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            """
            UPDATE cookie_pool
            SET lease_until=NULL
            WHERE lease_until IS NOT NULL
              AND datetime(lease_until) < datetime('now', '+8 hours', ?)
            """,
            (f"-{minutes} minutes",),
        )
        cleared = cursor.rowcount
        conn.commit()
        return int(cleared or 0)


def get_account_no_by_profile_dir(profile_dir: str) -> int | None:
    """根据 profile_dir 反查 account_no。startup 跨进程接管时识别残留浏览器用。

    profile_dir 来自 profile_launcher.list_running_profile_dirs()，已经过滤为
    项目 profiles/ 目录下的子目录名（如 'acc_001'）。
    """
    clean = (profile_dir or "").strip()
    if not clean:
        return None
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            "SELECT account_no FROM cookie_pool WHERE profile_dir = ? LIMIT 1",
            (clean,),
        )
        row = cursor.fetchone()
        if not row:
            return None
        try:
            return int(row[0]) if row[0] is not None else None
        except (TypeError, ValueError):
            return None


def force_lease_profile_account(account_no: int, lease_minutes: int = 30) -> bool:
    """startup 跨进程接管专用：忽略 READY 状态约束，强制写 lease。

    与 lease_profile_account 不同点：
      - 不要求 last_check_result LIKE 'READY|%'（残留浏览器还没回传心跳，DB 里
        last_check_result 可能仍是上次崩溃前的 RISK / WAITING_LOGIN / ''，但进程
        实际上还在跑，必须先把 lease 加上保护浏览器、防 watchdog/zombie 误杀）。
      - 不要求 status='正常'（同理）。
      - 仅要求 profile_dir 非空（保证目标行确实是 Profile 账号）。
    返回 True 表示成功写入 lease。
    """
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            """
            UPDATE cookie_pool
            SET lease_until = datetime('now', '+8 hours', ?)
            WHERE account_no = ?
              AND TRIM(COALESCE(profile_dir, '')) <> ''
            """,
            (f"+{int(lease_minutes)} minutes", int(account_no)),
        )
        conn.commit()
        return cursor.rowcount > 0


def extend_profile_lease_by_account_no(account_no: int, lease_minutes: int = 10):
    """刷新正在运行的 Profile 心跳租约。

    去掉 status='正常' 限制：调用方（main.api_account_checkin 中的 READY 分支）
    已经在调用前确保 status 写为"正常"；但极端场景（status 写入失败、并发改写、
    刚解冷却的瞬间）下保留该限制会让 lease 续约静默失败。
    现在依赖 last_check_result LIKE 'READY|%' + 非空 profile_dir 已经足够约束。
    """
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            """
            UPDATE cookie_pool
            SET lease_until = datetime('now', '+8 hours', ?)
            WHERE account_no = ?
              AND TRIM(COALESCE(profile_dir, '')) <> ''
              AND COALESCE(last_check_result, '') LIKE 'READY|%'
            """,
            (f"+{int(lease_minutes)} minutes", int(account_no)),
        )
        conn.commit()


def update_cookie_status(cookie_id: int, status: str, fuse_recovery_time: str | None = None,
                         reset_check_result: bool = False):
    """按内部 id 更新账号状态，可选设置风控恢复时间。

    reset_check_result=True 时（解冻流程专用）：把 last_check_result 改写为占位字符串
    'RESTORED|manual_unfreeze|manual|'，让前端的 RISK/ERROR 红卡立即变成"已恢复 Profile -
    已手动解冻"的中性提示，避免出现 status=正常 但回传栏卡死红色的不同步现象。
    下一次真实心跳进来会自然覆盖这个占位。
    """
    if status not in VALID_ACCOUNT_STATUSES:
        raise ValueError(f"无效账号状态: {status}")
    with get_db_conn() as conn:
        cursor = conn.cursor()
        if status == '风控冷却中' and fuse_recovery_time:
            cursor.execute(
                "UPDATE cookie_pool SET status=?, last_fuse_time=?, "
                "fuse_recovery_time=? WHERE id=?",
                (status, now_beijing_str(), fuse_recovery_time, cookie_id)
            )
        elif status == '正常':
            if reset_check_result:
                cursor.execute(
                    "UPDATE cookie_pool SET status=?, fuse_recovery_time=NULL, lease_until=NULL, "
                    "last_check_result=?, last_check_time=? WHERE id=?",
                    (status, MANUAL_UNFREEZE_RESULT, now_beijing_str(), cookie_id)
                )
            else:
                cursor.execute(
                    "UPDATE cookie_pool SET status=?, fuse_recovery_time=NULL, lease_until=NULL WHERE id=?",
                    (status, cookie_id)
                )
        else:
            cursor.execute("UPDATE cookie_pool SET status=?, lease_until=NULL WHERE id=?", (status, cookie_id))
        conn.commit()


def update_cookie_status_by_account_no(account_no: int, status: str, fuse_recovery_time: str | None = None):
    account = get_cookie_by_account_no(account_no)
    if not account:
        return
    update_cookie_status(int(account["id"]), status, fuse_recovery_time)


def update_cookie_used_time(cookie_id: int, *, reset_runtime: bool = True):
    """记录最后使用时间（内部 id）。"""
    now_str = now_beijing_str()
    with get_db_conn() as conn:
        if reset_runtime:
            conn.cursor().execute(
                "UPDATE cookie_pool SET last_used_time=?, run_started_at=? WHERE id=?",
                (now_str, now_str, cookie_id)
            )
        else:
            conn.cursor().execute(
                "UPDATE cookie_pool SET last_used_time=? WHERE id=?",
                (now_str, cookie_id)
            )
        conn.commit()


def update_cookie_used_time_by_account_no(account_no: int, *, reset_runtime: bool = True):
    account = get_cookie_by_account_no(account_no)
    if account:
        update_cookie_used_time(int(account["id"]), reset_runtime=reset_runtime)


def _parse_run_started_at(raw):
    """容忍多种历史格式解析 run_started_at；解析失败返回 None。

    历史脏值常见有：
      - 标准格式 "2026-05-19 12:34:56"
      - ISO 带 T 分隔 "2026-05-19T12:34:56"
      - 带毫秒 "2026-05-19 12:34:56.789"
      - 前后空白
    """
    text = str(raw or "").strip()
    if not text:
        return None
    # 标准化 T 分隔为空格
    if "T" in text and " " not in text:
        text = text.replace("T", " ", 1)
    # 截掉毫秒
    if "." in text:
        text = text.split(".", 1)[0]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse_beijing_datetime(raw):
    return _parse_run_started_at(raw)


def release_expired_runtime_leases(now: datetime | None = None, exclude_account_no: int | None = None) -> int:
    """释放已达到固定运行时长的 Profile 租约。"""
    now_dt = now or now_beijing()
    released = 0
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            """
            SELECT id, account_no, run_duration_seconds, run_started_at
            FROM cookie_pool
            WHERE run_duration_seconds > 0
              AND run_started_at IS NOT NULL
              AND TRIM(COALESCE(run_started_at, '')) <> ''
              AND lease_until IS NOT NULL
            """
        )
        expired_ids = []
        broken_ids = []
        for row_id, account_no, duration, started_at_raw in cursor.fetchall():
            if exclude_account_no and int(account_no or 0) == int(exclude_account_no):
                continue
            started_at = _parse_run_started_at(started_at_raw)
            if started_at is None:
                # 历史脏值（带毫秒、T 分隔、空白）解析不出来，记入待清理列表，
                # 避免这条记录永远占着 lease。
                broken_ids.append(int(row_id))
                continue
            if int((now_dt - started_at).total_seconds()) >= int(duration or 0):
                expired_ids.append(int(row_id))
        if expired_ids:
            placeholders = ",".join("?" for _ in expired_ids)
            cursor.execute(
                f"UPDATE cookie_pool SET lease_until=NULL WHERE id IN ({placeholders})",
                tuple(expired_ids),
            )
            released = cursor.rowcount
        if broken_ids:
            placeholders = ",".join("?" for _ in broken_ids)
            cursor.execute(
                f"UPDATE cookie_pool SET lease_until=NULL, run_started_at=NULL WHERE id IN ({placeholders})",
                tuple(broken_ids),
            )
            logging.warning(
                "release_expired_runtime_leases: cleared %d cookie row(s) with unparsable run_started_at",
                len(broken_ids),
            )
        conn.commit()
    return released


def set_account_run_duration(account_no: int, seconds: int) -> bool:
    """设置单个账号固定运行时间。0 表示不限制。

    seconds>0 时从保存这一刻重新起算；seconds=0 表示不限制，同时清空计时起点。
    """
    seconds = max(0, int(seconds or 0))
    now_str = now_beijing_str()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        if seconds > 0:
            cursor.execute(
                """
                UPDATE cookie_pool
                SET run_duration_seconds=?,
                    run_started_at=?
                WHERE account_no=?
                """,
                (seconds, now_str, int(account_no)),
            )
        else:
            cursor.execute(
                "UPDATE cookie_pool SET run_duration_seconds=?, run_started_at=NULL WHERE account_no=?",
                (seconds, int(account_no)),
            )
        conn.commit()
        return cursor.rowcount > 0


def ensure_run_started_at(account_no: int) -> bool:
    """如果该账号 run_duration_seconds>0 但 run_started_at 为空，写入 NOW。

    返回 True 表示本次确实补写了。用于 /api/account_runtime/check 的自愈兜底，
    以及 startup 跨进程接管旧浏览器时同步计时基线。
    """
    now_str = now_beijing_str()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            """
            UPDATE cookie_pool
            SET run_started_at=?
            WHERE account_no=?
              AND COALESCE(run_duration_seconds, 0) > 0
              AND TRIM(COALESCE(run_started_at, '')) = ''
            """,
            (now_str, int(account_no)),
        )
        conn.commit()
        return cursor.rowcount > 0


def get_account_runtime(account_no: int) -> dict | None:
    account = get_cookie_by_account_no(account_no)
    if not account:
        return None
    duration = int(account.get("run_duration_seconds") or 0)
    started_at = str(account.get("run_started_at") or "")
    return {
        "account_no": int(account.get("account_no") or account_no),
        "db_id": int(account.get("id")),
        "run_duration_seconds": duration,
        "run_started_at": started_at,
    }


def update_profile_checkin(cookie_id: int, current_url: str = "", result: str = ""):
    """按内部 id 记录 Profile 回传，并维护连续状态的起始时间。"""
    state_kind = str(result or "").split("|", 1)[0].strip() or "UNKNOWN"
    now_str = now_beijing_str()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        _ensure_cookie_pool_columns(cursor)
        cursor.execute(
            "SELECT check_state, check_state_since FROM cookie_pool WHERE id=?",
            (cookie_id,),
        )
        previous = cursor.fetchone() or ("", "")
        previous_kind = str(previous[0] or "")
        state_since = str(previous[1] or "") if previous_kind == state_kind else ""
        if not state_since:
            state_since = now_str
        cursor.execute(
            """
            UPDATE cookie_pool
            SET current_url=?, last_check_result=?, last_check_time=?,
                check_state=?, check_state_since=?
            WHERE id=?
            """,
            (current_url or "", result or "", now_str, state_kind, state_since, cookie_id)
        )
        conn.commit()
    try:
        state_since_dt = _parse_run_started_at(state_since)
        age_seconds = max(0, int((now_beijing() - state_since_dt).total_seconds())) if state_since_dt else 0
    except Exception:
        age_seconds = 0
    return {
        "state_kind": state_kind,
        "state_since": state_since,
        "state_age_seconds": age_seconds,
    }


def update_profile_checkin_by_account_no(account_no: int, current_url: str = "", result: str = ""):
    account = get_cookie_by_account_no(account_no)
    if account:
        update_profile_checkin(int(account["id"]), current_url, result)


def delete_cookie(cookie_id: int):
    with get_db_conn() as conn:
        conn.cursor().execute("DELETE FROM cookie_pool WHERE id=?", (cookie_id,))
        conn.commit()


def delete_cookie_by_account_no(account_no: int):
    account = get_cookie_by_account_no(account_no)
    if account:
        delete_cookie(int(account["id"]))


def get_cookie_pool_stats() -> dict:
    """返回账号池数量统计。

    App 顶部的“可用”必须表示真正可参与轮换的 Profile，而不是原始 status=正常。
    """
    import_profile_accounts_from_disk()
    with get_db_conn() as conn:
        cursor = conn.cursor()
        stats = {"正常": 0, "风控冷却中": 0, "已失效": 0}
        cursor.execute(_select_cookie_sql())
        for row in cursor.fetchall():
            account = _row_to_cookie(row) or {}
            effective = effective_account_status(account)
            if effective not in stats:
                effective = "已失效"
            stats[effective] += 1
        return stats


def recover_expired_cookies(now_str: str):
    """将所有已到期的风控冷却账号恢复为正常（由外部定时任务调用）"""
    with get_db_conn() as conn:
        conn.cursor().execute(
            """
            UPDATE cookie_pool
            SET status='正常',
                fuse_recovery_time=NULL,
                lease_until=NULL,
                last_check_result=CASE
                    WHEN TRIM(COALESCE(profile_dir, '')) <> '' THEN ?
                    ELSE last_check_result
                END
            WHERE status='风控冷却中' AND fuse_recovery_time <= ?
            """,
            (COOLDOWN_EXPIRED_RESULT, now_str)
        )
        conn.commit()


init_db()
