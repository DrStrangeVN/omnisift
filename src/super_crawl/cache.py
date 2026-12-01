"""SQLite TTL cache, FTS5 full-text intelligence archive, and provider circuit-breaker."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse

from super_crawl.models import ErrorCode, IntelItem

_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "_t",
    "_r",
    "is_from_webapp",
    "sender_device",
    "web_id",
    "referer_url",
    "refer",
    "oc",
}


def canonicalize_archive_url(url: str) -> str:
    """Strip common tracking query parameters and fragment while keeping meaningful resource IDs."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return url.strip()
    kept = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
    ]
    new_query = urlencode(kept, doseq=True)
    return parsed._replace(query=new_query, fragment="").geturl()


def make_archive_key(item: IntelItem) -> str:
    """Compute stable non-colliding archive primary key across comments, videos, and URLs."""
    arch_url = canonicalize_archive_url(item.url)
    if item.kind == "comment":
        parent_vid = str(item.extra.get("parent_video_id") or "").strip()
        if item.id:
            return (
                f"{item.platform.value}:comment:{parent_vid}:{item.id}"
                if parent_vid
                else f"{item.platform.value}:comment:{item.id}"
            )
        if "#" in item.url:
            frag = item.url.split("#", 1)[1].strip()
            if frag:
                return f"{item.platform.value}:comment:{arch_url}#{frag}"
        author_part = item.author.handle if item.author and item.author.handle else ""
        digest = hashlib.sha256(f"{arch_url}|{author_part}|{item.text}".encode()).hexdigest()[:24]
        return f"{item.platform.value}:comment:{digest}"

    if item.id:
        return f"{item.platform.value}:{item.kind}:{item.id}"
    return arch_url


_TOKEN_RE = re.compile(r"[A-Za-z0-9_\u00C0-\u024F\u1E00-\u1EFF]+")

DEFAULT_COOLDOWNS: dict[ErrorCode, int] = {
    ErrorCode.RATE_LIMITED: 180,
    ErrorCode.UPSTREAM_UNAVAILABLE: 120,
    ErrorCode.SESSION_EXPIRED: 600,
}


class CacheStore:
    """Lightweight SQLite TTL cache, FTS5 archive, and provider health tracker."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10.0)

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scrape_cache (
                    cache_key TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    query_or_url TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_scrape_cache_expires ON scrape_cache(expires_at)"
            )

            archive_cols = [
                row[1] for row in conn.execute("PRAGMA table_info(intel_archive)").fetchall()
            ]
            rebuilt_fts = False
            if not archive_cols:
                conn.execute(
                    """
                    CREATE TABLE intel_archive (
                        archive_key TEXT PRIMARY KEY,
                        url TEXT NOT NULL,
                        platform TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        item_id TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL,
                        text TEXT NOT NULL,
                        author TEXT NOT NULL,
                        published_at TEXT NOT NULL,
                        strategy_used TEXT NOT NULL,
                        item_json TEXT NOT NULL,
                        indexed_at REAL NOT NULL
                    )
                    """
                )
            elif "archive_key" not in archive_cols:
                existing_rows = conn.execute(
                    """
                    SELECT url, platform, kind, title, text, author, published_at, strategy_used, item_json, indexed_at
                    FROM intel_archive
                    """
                ).fetchall()
                conn.execute("DROP TABLE IF EXISTS intel_archive_v2")
                conn.execute(
                    """
                    CREATE TABLE intel_archive_v2 (
                        archive_key TEXT PRIMARY KEY,
                        url TEXT NOT NULL,
                        platform TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        item_id TEXT NOT NULL DEFAULT '',
                        title TEXT NOT NULL,
                        text TEXT NOT NULL,
                        author TEXT NOT NULL,
                        published_at TEXT NOT NULL,
                        strategy_used TEXT NOT NULL,
                        item_json TEXT NOT NULL,
                        indexed_at REAL NOT NULL
                    )
                    """
                )
                for row in existing_rows:
                    (
                        r_url,
                        r_plat,
                        r_kind,
                        r_title,
                        r_text,
                        r_author,
                        r_pub,
                        r_strat,
                        r_json,
                        r_ts,
                    ) = row
                    akey = r_url
                    iid = ""
                    try:
                        parsed_item = IntelItem.model_validate_json(r_json)
                        akey = make_archive_key(parsed_item)
                        iid = str(parsed_item.id or "")
                    except Exception:
                        pass
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO intel_archive_v2 (
                            archive_key, url, platform, kind, item_id, title, text, author,
                            published_at, strategy_used, item_json, indexed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            akey,
                            r_url,
                            r_plat,
                            r_kind,
                            iid,
                            r_title,
                            r_text,
                            r_author,
                            r_pub,
                            r_strat,
                            r_json,
                            r_ts,
                        ),
                    )
                conn.execute("DROP TABLE intel_archive")
                conn.execute("ALTER TABLE intel_archive_v2 RENAME TO intel_archive")
                rebuilt_fts = True

            conn.execute("CREATE INDEX IF NOT EXISTS idx_intel_archive_url ON intel_archive(url)")

            fts_cols = [
                row[1] for row in conn.execute("PRAGMA table_info(intel_archive_fts)").fetchall()
            ]
            if fts_cols and "archive_key" not in fts_cols:
                conn.execute("DROP TABLE intel_archive_fts")
                fts_cols = []
                rebuilt_fts = True
            if not fts_cols:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE intel_archive_fts USING fts5(
                        archive_key UNINDEXED,
                        url UNINDEXED,
                        platform,
                        title,
                        text,
                        author
                    )
                    """
                )
                rebuilt_fts = True

            if rebuilt_fts:
                conn.execute(
                    """
                    INSERT INTO intel_archive_fts (archive_key, url, platform, title, text, author)
                    SELECT archive_key, url, platform, title, text, author FROM intel_archive
                    """
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS provider_health (
                    provider TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    last_error_code TEXT NOT NULL,
                    last_error_msg TEXT NOT NULL,
                    cooldown_until REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )

    @staticmethod
    def make_key(namespace: str, value: str, params: dict[str, Any] | None = None) -> str:
        """Compute deterministic cache key."""
        normalized = json.dumps(
            {"ns": namespace, "v": value, "p": params or {}},
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    def get(self, key: str) -> dict[str, Any] | None:
        """Return cached JSON dict if present and not expired."""
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, expires_at FROM scrape_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            payload_json, expires_at = row
            if expires_at < now:
                conn.execute("DELETE FROM scrape_cache WHERE cache_key = ?", (key,))
                return None
            return json.loads(payload_json)

    def set(
        self,
        key: str,
        platform: str,
        query_or_url: str,
        payload: dict[str, Any],
        ttl_seconds: int,
    ) -> None:
        """Store JSON payload with TTL."""
        if ttl_seconds <= 0:
            return
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO scrape_cache (cache_key, platform, query_or_url, payload_json, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (
                    key,
                    platform,
                    query_or_url,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                    now + ttl_seconds,
                ),
            )

    def index_items(self, items: list[IntelItem]) -> int:
        """Upsert scraped IntelItems into the persistent FTS5 archive."""
        if not items:
            return 0
        now = time.time()
        indexed = 0
        with self._connect() as conn:
            for item in items:
                if not item.url:
                    continue
                arch_url = canonicalize_archive_url(item.url)
                archive_key = make_archive_key(item)
                author_str = ""
                if item.author:
                    author_str = " ".join(
                        p for p in (item.author.name, item.author.handle) if p
                    ).strip()
                title_str = (item.title or "").strip()
                text_str = (item.text or "").strip()
                item_json = item.model_dump_json()

                conn.execute(
                    """
                    INSERT INTO intel_archive (
                        archive_key, url, platform, kind, item_id, title, text, author,
                        published_at, strategy_used, item_json, indexed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(archive_key) DO UPDATE SET
                        url = excluded.url,
                        platform = excluded.platform,
                        kind = excluded.kind,
                        item_id = excluded.item_id,
                        title = excluded.title,
                        text = excluded.text,
                        author = excluded.author,
                        published_at = excluded.published_at,
                        strategy_used = excluded.strategy_used,
                        item_json = excluded.item_json,
                        indexed_at = excluded.indexed_at
                    """,
                    (
                        archive_key,
                        arch_url,
                        item.platform.value,
                        item.kind,
                        str(item.id or ""),
                        title_str,
                        text_str,
                        author_str,
                        item.published_at or "",
                        item.strategy_used,
                        item_json,
                        now,
                    ),
                )
                conn.execute("DELETE FROM intel_archive_fts WHERE archive_key = ?", (archive_key,))
                conn.execute(
                    """
                    INSERT INTO intel_archive_fts (archive_key, url, platform, title, text, author)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (archive_key, arch_url, item.platform.value, title_str, text_str, author_str),
                )
                indexed += 1
        return indexed

    @staticmethod
    def _build_fts_query(query: str) -> str:
        tokens = _TOKEN_RE.findall(query)
        if not tokens:
            return ""
        return " AND ".join(f'"{tok}"' for tok in tokens)

    def search_archive(
        self,
        query: str,
        *,
        limit: int = 20,
        platform: str | None = None,
    ) -> list[IntelItem]:
        """Full-text search the persistent local intel archive."""
        fts_query = self._build_fts_query(query)
        rows: list[tuple[str]] = []
        with self._connect() as conn:
            if fts_query:
                try:
                    if platform:
                        rows = conn.execute(
                            """
                            SELECT a.item_json
                            FROM intel_archive_fts f
                            JOIN intel_archive a ON a.archive_key = f.archive_key
                            WHERE intel_archive_fts MATCH ? AND a.platform = ?
                            ORDER BY bm25(intel_archive_fts), a.indexed_at DESC
                            LIMIT ?
                            """,
                            (fts_query, platform, limit),
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            """
                            SELECT a.item_json
                            FROM intel_archive_fts f
                            JOIN intel_archive a ON a.archive_key = f.archive_key
                            WHERE intel_archive_fts MATCH ?
                            ORDER BY bm25(intel_archive_fts), a.indexed_at DESC
                            LIMIT ?
                            """,
                            (fts_query, limit),
                        ).fetchall()
                except sqlite3.OperationalError:
                    rows = []

            if not rows:
                like = f"%{query.strip()}%"
                if platform:
                    rows = conn.execute(
                        """
                        SELECT item_json FROM intel_archive
                        WHERE platform = ? AND (title LIKE ? OR text LIKE ? OR author LIKE ?)
                        ORDER BY indexed_at DESC
                        LIMIT ?
                        """,
                        (platform, like, like, like, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT item_json FROM intel_archive
                        WHERE title LIKE ? OR text LIKE ? OR author LIKE ?
                        ORDER BY indexed_at DESC
                        LIMIT ?
                        """,
                        (like, like, like, limit),
                    ).fetchall()

        results: list[IntelItem] = []
        for (raw_json,) in rows:
            try:
                results.append(IntelItem.model_validate_json(raw_json))
            except Exception:
                continue
        return results

    # --- Circuit-breaker & provider health tracking ---

    def is_provider_available(self, provider: str) -> tuple[bool, int]:
        """Return (is_available, remaining_cooldown_seconds)."""
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT cooldown_until FROM provider_health WHERE provider = ?",
                (provider,),
            ).fetchone()
            if not row:
                return True, 0
            cooldown_until = float(row[0])
            if cooldown_until > now:
                return False, max(1, int(cooldown_until - now))
            return True, 0

    def record_provider_failure(
        self,
        provider: str,
        code: ErrorCode,
        message: str,
        retry_after_seconds: int | None = None,
    ) -> None:
        """Record failure and apply cooldown when rate-limited/unavailable/session-expired."""
        now = time.time()
        cooldown = (
            max(0, int(retry_after_seconds))
            if retry_after_seconds is not None
            else DEFAULT_COOLDOWNS.get(code, 0)
        )
        status = "cooldown" if cooldown > 0 else "degraded"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO provider_health (
                    provider, status, last_error_code, last_error_msg, cooldown_until, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    status = excluded.status,
                    last_error_code = excluded.last_error_code,
                    last_error_msg = excluded.last_error_msg,
                    cooldown_until = excluded.cooldown_until,
                    updated_at = excluded.updated_at
                """,
                (provider, status, code.value, message[:300], now + cooldown, now),
            )

    def record_provider_success(self, provider: str) -> None:
        """Mark provider healthy and clear any active cooldown."""
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO provider_health (
                    provider, status, last_error_code, last_error_msg, cooldown_until, updated_at
                ) VALUES (?, 'healthy', 'NONE', '', 0, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    status = 'healthy',
                    last_error_code = 'NONE',
                    last_error_msg = '',
                    cooldown_until = 0,
                    updated_at = excluded.updated_at
                """,
                (provider, now),
            )

    def get_provider_health(self) -> list[dict[str, Any]]:
        """Return all tracked provider health states."""
        now = time.time()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT provider, status, last_error_code, last_error_msg, cooldown_until, updated_at
                FROM provider_health
                ORDER BY provider ASC
                """
            ).fetchall()
        out: list[dict[str, Any]] = []
        for provider, status, code, msg, cooldown_until, updated_at in rows:
            rem = max(0, int(float(cooldown_until) - now))
            effective_status = (
                "cooldown" if rem > 0 else ("healthy" if status == "cooldown" else status)
            )
            out.append(
                {
                    "provider": provider,
                    "status": effective_status,
                    "last_error_code": code,
                    "last_error_msg": msg,
                    "cooldown_remaining_sec": rem,
                    "updated_at": updated_at,
                }
            )
        return out

    def reset_provider_health(self) -> int:
        """Clear all recorded provider cooldowns."""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM provider_health")
            return cur.rowcount

    def stats(self) -> dict[str, int]:
        """Return cache and archive row counts."""
        now = time.time()
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM scrape_cache").fetchone()[0]
            active = conn.execute(
                "SELECT COUNT(*) FROM scrape_cache WHERE expires_at >= ?",
                (now,),
            ).fetchone()[0]
            archived = conn.execute("SELECT COUNT(*) FROM intel_archive").fetchone()[0]
        return {
            "total_entries": int(total),
            "active_entries": int(active),
            "archive_items": int(archived),
        }

    def clear(self) -> int:
        """Clear TTL cache entries and return deleted count."""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM scrape_cache")
            return cur.rowcount

    def clear_archive(self) -> int:
        """Clear persistent FTS5 archive and return deleted count."""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM intel_archive")
            conn.execute("DELETE FROM intel_archive_fts")
            return cur.rowcount
