"""SQLite TTL cache + persistent FTS5 full-text intelligence archive."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from omnisift.models import IntelItem

_TOKEN_RE = re.compile(r"[A-Za-z0-9_\u00C0-\u024F\u1E00-\u1EFF]+")


class CacheStore:
    """Lightweight SQLite TTL cache and FTS5 searchable historical archive."""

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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS intel_archive (
                    url TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    kind TEXT NOT NULL,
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
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS intel_archive_fts USING fts5(
                    url UNINDEXED,
                    platform,
                    title,
                    text,
                    author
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
                        url, platform, kind, title, text, author, published_at, strategy_used, item_json, indexed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(url) DO UPDATE SET
                        platform = excluded.platform,
                        kind = excluded.kind,
                        title = excluded.title,
                        text = excluded.text,
                        author = excluded.author,
                        published_at = excluded.published_at,
                        strategy_used = excluded.strategy_used,
                        item_json = excluded.item_json,
                        indexed_at = excluded.indexed_at
                    """,
                    (
                        item.url,
                        item.platform.value,
                        item.kind,
                        title_str,
                        text_str,
                        author_str,
                        item.published_at or "",
                        item.strategy_used,
                        item_json,
                        now,
                    ),
                )
                conn.execute("DELETE FROM intel_archive_fts WHERE url = ?", (item.url,))
                conn.execute(
                    """
                    INSERT INTO intel_archive_fts (url, platform, title, text, author)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (item.url, item.platform.value, title_str, text_str, author_str),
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
                            JOIN intel_archive a ON a.url = f.url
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
                            JOIN intel_archive a ON a.url = f.url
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
