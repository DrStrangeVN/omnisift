"""Private browser checkpoints and conservative cross-process solver reservations."""

from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import re
import sqlite3
import time
import uuid
from collections.abc import Generator
from datetime import UTC, datetime

from super_crawl.config import OmniConfig

TOKEN = re.compile(r"^os1_([a-f0-9]{32})_(\d+)$")


class CheckpointStore:
    def __init__(self, config: OmniConfig):
        self.config = config
        directory = config.home_dir / "browser-state"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = directory / "state.sqlite3"
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        self.path.chmod(0o600)
        with self.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS flows (id TEXT PRIMARY KEY, state TEXT NOT NULL)"
            )
            db.execute("CREATE TABLE IF NOT EXISTS charges (job TEXT, day TEXT, units INTEGER)")

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    @contextlib.contextmanager
    def lock(self) -> Generator[None]:
        path = self.path.with_suffix(".lock")
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def prune_expired(self) -> int:
        """Delete closed expired checkpoints and stale flows expired by >24h."""
        now = time.time()
        removed = 0
        with self.connect() as db:
            rows = db.execute("SELECT id, state FROM flows").fetchall()
            for row_id, raw_state in rows:
                try:
                    st = json.loads(raw_state)
                except Exception:
                    continue
                exp = float(st.get("expires") or 0)
                if exp < now and (st.get("closed") or (now - exp) > 86_400):
                    db.execute("DELETE FROM flows WHERE id=?", (row_id,))
                    removed += 1
        return removed

    def create(self, operation: str, target: str, include_replies: bool) -> tuple[str, dict]:
        self.prune_expired()
        ident = uuid.uuid4().hex
        state = {
            "id": ident,
            "operation": operation,
            "target": target,
            "include_replies": include_replies,
            "session": f"omnisift-{ident[:12]}",
            "expires": time.time() + self.config.browser_checkpoint_ttl_seconds,
            "revision": 0,
            "responses": {},
            "buffer": [],
            "seen": [],
            "processed": [],
            "started": False,
            "target_id": None,
            "root_cursor": "0",
            "root_done": False,
            "threads": [],
            "roots": 0,
            "replies": 0,
            "captcha_attempts": 0,
            "captcha_verified": 0,
            "captcha_encounters": 0,
            "retry_after": None,
            "last_error": None,
            "worker_retries": 0,
        }
        self.save(state)
        return self.token(state), state

    @staticmethod
    def token(state: dict) -> str:
        return f"os1_{state['id']}_{state['revision']}"

    def load(self, token: str, operation: str, target: str, replies: bool) -> dict:
        match = TOKEN.fullmatch(token)
        if not match:
            raise ValueError("unsupported_cursor: use the opaque next_cursor returned by OmniSift")
        with self.connect() as db:
            row = db.execute("SELECT state FROM flows WHERE id=?", (match[1],)).fetchone()
        if not row:
            raise ValueError("checkpoint_not_found")
        state = json.loads(row[0])
        if (state["operation"], state["target"], state["include_replies"]) != (
            operation,
            target,
            replies,
        ):
            raise ValueError("checkpoint_scope_mismatch")
        if state["expires"] < time.time():
            raise ValueError("checkpoint_expired")
        if int(match[2]) > state["revision"]:
            raise ValueError("checkpoint_revision_invalid")
        return state

    def save(self, state: dict) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO flows VALUES (?,?)", (state["id"], json.dumps(state))
            )

    def reserve(self, job: str, cost: float) -> bool:
        units = math.ceil(cost * 1_000_000)
        day = datetime.now(UTC).date().isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            job_sum = db.execute(
                "SELECT COALESCE(SUM(units),0) FROM charges WHERE job=?", (job,)
            ).fetchone()[0]
            day_sum = db.execute(
                "SELECT COALESCE(SUM(units),0) FROM charges WHERE day=?", (day,)
            ).fetchone()[0]
            if job_sum + units > round(
                self.config.captcha_job_budget_usd * 1_000_000
            ) or day_sum + units > round(self.config.captcha_daily_budget_usd * 1_000_000):
                return False
            db.execute("INSERT INTO charges VALUES (?,?,?)", (job, day, units))
        return True

    def pending(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT state FROM flows").fetchall()
        return [json.loads(r[0]) for r in rows if json.loads(r[0]).get("retry_after")]

    def expired(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT state FROM flows").fetchall()
        return [
            s
            for r in rows
            if (s := json.loads(r[0]))["expires"] < time.time() and not s.get("closed")
        ]


def captcha_status(config: OmniConfig) -> dict:
    import importlib.util

    return {
        "mode": config.captcha_mode,
        "primary": config.captcha_primary,
        "fallback": config.captcha_fallback,
        "paid_providers_enabled": config.captcha_allow_paid,
        "local_solver_installed": importlib.util.find_spec("ddddocr") is not None,
        "sadcaptcha_key_configured": bool(config.sadcaptcha_api_key),
        "twocaptcha_key_configured": bool(config.twocaptcha_api_key),
        "browser_executor_installed": importlib.util.find_spec("playwright") is not None,
        "max_attempts": config.captcha_max_attempts,
        "job_budget_usd": config.captcha_job_budget_usd,
        "daily_budget_usd": config.captcha_daily_budget_usd,
        "cost_accounting": "conservative reservations; configure upper bound per attempt",
    }
