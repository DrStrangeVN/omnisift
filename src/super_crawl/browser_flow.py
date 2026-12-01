"""Stateful TikTok page collection, buffered continuation and CAPTCHA recovery."""

from __future__ import annotations

import contextlib
import json
import time
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from super_crawl.adapters.base import AdapterContext
from super_crawl.captcha.browser import DETECT_JS, BrowserExecutor
from super_crawl.captcha.capture import NetworkCapture
from super_crawl.captcha.manager import recover
from super_crawl.captcha.store import TOKEN, CheckpointStore
from super_crawl.models import ErrorCode, IntelItem, Platform, ProviderError, ScrapeResult


def _extract_video_id(url: str) -> str:
    """Extract canonical numeric TikTok video ID from a URL ignoring query/fragment."""
    return urlsplit(url).path.rstrip("/").split("/")[-1]


class FlowError(Exception):
    def __init__(self, code: ErrorCode, reason: str):
        self.code, self.reason = code, reason


def push(state: dict, item: IntelItem, *, reply: bool = False) -> bool:
    if not item.id:
        raise FlowError(ErrorCode.PARSE_ERROR, "record_id_missing")
    if item.id in state["seen"]:
        return False
    state["seen"].append(item.id)
    state["buffer"].append(item.model_dump(mode="json"))
    state["replies" if reply else "roots"] += 1
    return True


def ingest_comments(state: dict, body: dict, *, parent: dict | None = None) -> None:
    from super_crawl.adapters.tiktok_api import normalize_tiktok_comment
    from super_crawl.adapters.tiktok_browser import detect_error_envelope

    if failure := detect_error_envelope(body):
        raise FlowError(failure[0], "upstream_comment_error")
    if not isinstance(body.get("comments"), list):
        raise FlowError(ErrorCode.PARSE_ERROR, "comments_schema_invalid")
    video_url = state["target"]
    video_id = _extract_video_id(video_url)
    for raw in body["comments"]:
        if not isinstance(raw, dict):
            raise FlowError(ErrorCode.PARSE_ERROR, "comment_schema_invalid")
        record = dict(raw)
        if parent:
            record["reply_id"] = parent["id"]
        item = normalize_tiktok_comment(
            record, video_id, strategy="browser_network", video_url=video_url
        )
        added = push(state, item, reply=parent is not None)
        if parent is not None and added:
            parent["collected"] = int(parent.get("collected", 0)) + 1
        if parent is None and state["include_replies"]:
            state.setdefault("root_matches", {})[item.id] = {
                "text": item.text,
                "handle": item.author.handle if item.author else None,
            }
            previews = raw.get("reply_comment") or []
            if not isinstance(previews, list):
                raise FlowError(ErrorCode.PARSE_ERROR, "reply_preview_schema_invalid")
            expected_replies = item.metrics.replies if item.metrics else None
            if (expected_replies or 0) == 0 and not previews:
                continue
            thread = next((t for t in state["threads"] if t["id"] == item.id), None)
            if thread is None:
                thread: dict[str, Any] = {
                    "id": item.id,
                    "text": item.text,
                    "handle": item.author.handle if item.author else None,
                    "cursor": None,
                    "done": False,
                    "opened": False,
                    "expected": expected_replies,
                    "collected": 0,
                }
                state["threads"].append(thread)
            for preview in previews:
                record = dict(preview)
                record["reply_id"] = item.id
                reply = normalize_tiktok_comment(
                    record, video_id, strategy="browser_network", video_url=video_url
                )
                if push(state, reply, reply=True):
                    thread["collected"] = int(thread.get("collected", 0)) + 1
            if (
                not thread["done"]
                and thread["expected"] is not None
                and int(thread.get("collected", 0)) >= thread["expected"]
            ):
                thread["done"] = True
    more = bool(body.get("has_more"))
    next_cur = body.get("cursor")
    if more and (
        next_cur is None
        or str(next_cur) == str(parent["cursor"] if parent else state["root_cursor"])
    ):
        raise FlowError(ErrorCode.UPSTREAM_UNAVAILABLE, "cursor_no_progress")
    if parent:
        parent["cursor"], parent["done"] = str(next_cur), not more
    else:
        state["root_cursor"], state["root_done"] = str(next_cur), not more


def ingest_search(state: dict, body: dict) -> None:
    from super_crawl.adapters.tiktok_browser import (
        _is_captcha_signal,
        detect_error_envelope,
        parse_bridge_search_network_body,
    )

    sc = body.get("status_code", body.get("statusCode", 0))
    msg = str(body.get("status_msg") or body.get("statusMsg") or body.get("message") or "").strip()
    low_msg = msg.lower()
    failure = detect_error_envelope(body)
    if failure and (
        failure[0]
        in (
            ErrorCode.AUTH_WALL,
            ErrorCode.CAPTCHA_REQUIRED,
            ErrorCode.SESSION_EXPIRED,
            ErrorCode.RATE_LIMITED,
        )
        or any(
            k in low_msg
            for k in ("auth", "login", "captcha", "verify", "challenge", "blocked", "rate")
        )
    ):
        err_code = (
            ErrorCode.CAPTCHA_REQUIRED
            if (_is_captcha_signal(low_msg) or failure[0] == ErrorCode.CAPTCHA_REQUIRED)
            else failure[0]
        )
        reason = (
            f"upstream_search_status_code={sc}"
            if sc not in (0, 200, None)
            else "upstream_search_error"
        )
        raise FlowError(err_code, reason)

    raw_list = body.get("data", body.get("item_list", body.get("items")))
    items: list[IntelItem] = []
    next_cur: str | None = None
    code = ErrorCode.NONE
    if isinstance(raw_list, list):
        items, next_cur, code, _ = parse_bridge_search_network_body(body, limit=10000)

    if items:
        state["empty_pages"] = 0
        for item in items:
            push(state, item)
        if sc not in (0, 200, None):
            diag_code = failure[0].value if failure else ErrorCode.UPSTREAM_UNAVAILABLE.value
            diag_msg = f"upstream_search_status_code={sc}" + (f":{msg[:120]}" if msg else "")
            diags = state.setdefault("diagnostics", [])
            if not any(d.get("message") == diag_msg for d in diags if isinstance(d, dict)):
                diags.append({"provider": "chrome_bridge", "code": diag_code, "message": diag_msg})
            state["degraded"] = True
        if next_cur is not None and next_cur == state["root_cursor"]:
            raise FlowError(ErrorCode.UPSTREAM_UNAVAILABLE, "cursor_no_progress")
        state["root_cursor"], state["root_done"] = next_cur, next_cur is None
        return

    if failure:
        reason = (
            f"upstream_search_status_code={sc}"
            if sc not in (0, 200, None)
            else "upstream_search_error"
        )
        raise FlowError(failure[0], reason)
    if not isinstance(raw_list, list):
        raise FlowError(ErrorCode.PARSE_ERROR, "search_schema_invalid")
    if code not in (ErrorCode.NONE, ErrorCode.NO_RESULTS):
        raise FlowError(code, f"search_upstream_error:status_code={sc}")

    has_more = bool(body.get("has_more"))
    raw_cur = body.get("cursor")
    adv_cur = str(raw_cur) if (has_more and raw_cur not in (None, "")) else None
    if has_more:
        if adv_cur is None or adv_cur == str(state["root_cursor"]):
            raise FlowError(ErrorCode.UPSTREAM_UNAVAILABLE, "cursor_no_progress")
        state["empty_pages"] = int(state.get("empty_pages", 0)) + 1
        if state["empty_pages"] >= 5:
            raise FlowError(ErrorCode.UPSTREAM_UNAVAILABLE, "empty_pages_limit")
        state["root_cursor"], state["root_done"] = adv_cur, False
    else:
        state["root_cursor"], state["root_done"] = None, True


class BrowserFlow:
    def __init__(self, ctx: AdapterContext, state: dict, store: CheckpointStore):
        self.ctx, self.state, self.store = ctx, state, store
        self.remaining_seconds = ctx.config.tiktok_operation_timeout_seconds
        self.executor = None
        self.capture = None

    async def attach_capture(self):
        try:
            self.executor = await BrowserExecutor(
                self.ctx.config.captcha_cdp_url, self.state["target_id"]
            ).__aenter__()
        except ValueError as exc:
            raise FlowError(ErrorCode.UNSUPPORTED, str(exc)) from None
        self.capture = NetworkCapture(self.executor.page)
        await self.capture.start()

    async def disconnect(self):
        if self.capture:
            await self.capture.close()
        if self.executor:
            await self.executor.__aexit__()

    async def command(self, *args: str, timeout_sec: float = 10) -> dict:
        from super_crawl.adapters.tiktok_browser import run_opencli_browser_json

        result, code, _ = await run_opencli_browser_json(
            self.ctx, [*args, "--session", self.state["session"]], timeout_sec=timeout_sec
        )
        if code != ErrorCode.NONE or result is None:
            raise FlowError(code, f"browser_{args[0]}_failed")
        return result

    async def evaluate(self, expression: str) -> dict:
        result = await self.command("eval", expression)
        data = result.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                raise FlowError(ErrorCode.PARSE_ERROR, "browser_eval_schema_invalid") from None
        if not isinstance(data, dict):
            raise FlowError(ErrorCode.PARSE_ERROR, "browser_eval_schema_invalid")
        return data

    async def check(self) -> None:
        data = await self.evaluate(f"JSON.stringify(({DETECT_JS})())")
        url = urlsplit(data.get("url", ""))
        if url.hostname not in ("www.tiktok.com", "tiktok.com"):
            raise FlowError(ErrorCode.UNSUPPORTED, "checkpoint_target_changed")
        if data.get("login"):
            raise FlowError(ErrorCode.AUTH_WALL, "login_required")
        if self.state["operation"] == "comments":
            if url.path.rstrip("/") != urlsplit(self.state["target"]).path.rstrip("/"):
                raise FlowError(ErrorCode.UNSUPPORTED, "checkpoint_target_changed")
        elif (
            url.path.rstrip("/") not in ("/search", "/search/top", "/search/video")
            or parse_qs(url.query).get("q", [""])[0] != self.state["target"]
        ):
            raise FlowError(ErrorCode.UNSUPPORTED, "checkpoint_target_changed")
        if data.get("captcha"):
            # Recovery gets its own deadline. Collector polling time excludes recovery.
            before = time.monotonic()
            outcome = await recover(self.ctx.config, self.state, self.store)
            self.remaining_seconds += time.monotonic() - before
            if outcome != "cleared":
                raise FlowError(ErrorCode.CAPTCHA_REQUIRED, outcome)

    async def start(self) -> None:
        s = self.state
        if s["started"]:
            await self.attach_capture()
            await self.check()
        else:
            url = (
                f"https://www.tiktok.com/search?{urlencode({'q': s['target']})}"
                if s["operation"] == "search"
                else s["target"]
            )
            # Arm capture before navigation: TikTok can prefetch comments during
            # initial render, before the comment panel is clicked.
            result = await self.command(
                "open",
                "https://www.tiktok.com/robots.txt",
                "--window",
                "background",
                timeout_sec=25,
            )
            s["target_id"] = (result.get("data") or {}).get("page")
            await self.attach_capture()
            await self.evaluate(
                "location.assign(" + json.dumps(url) + "); JSON.stringify({navigating:true})"
            )
            s["started"] = True
            self.store.save(s)
            await self.command("wait", "time", "2", timeout_sec=5)
            await self.check()
        if s["operation"] == "comments" and not s.get("panel_opened"):
            await self.command("click", '[data-e2e="comment-icon"]', "--nth", "0")
            s["panel_opened"] = True
            await self.check()

    async def scroll(self, parent: dict | None) -> None:
        if self.state["operation"] == "search":
            expression = """(() => {
                const last=[...document.querySelectorAll('a[href*="/video/"]')].at(-1);
                if(last)last.scrollIntoView({block:'end'});
                let p=last?.parentElement;
                while(p && !(p.scrollHeight>p.clientHeight+10 && /auto|scroll/.test(getComputedStyle(p).overflowY)))p=p.parentElement;
                if(p)p.scrollTop=p.scrollHeight;else window.scrollTo(0,document.documentElement.scrollHeight);
                return JSON.stringify({scrolled:true});
            })()"""
        else:
            selector = "comment-level-2" if parent else "comment-level-1"
            expression = r"""(() => {
                const rows=[...document.querySelectorAll('[data-e2e="SELECTOR"]')];
                const last=rows.at(-1); if(!last)return JSON.stringify({scrolled:false});
                last.scrollIntoView({block:'end'});
                let p=last.parentElement;
                while(p && !(p.scrollHeight>p.clientHeight+10 && /auto|scroll/.test(getComputedStyle(p).overflowY)))p=p.parentElement;
                if(p)p.scrollTop=p.scrollHeight;
                return JSON.stringify({scrolled:!!p});
            })()""".replace("SELECTOR", selector)
        await self.evaluate(expression)

    async def open_thread(self, parent: dict) -> None:
        roots = dict(self.state.get("root_matches", {}))
        # Older checkpoints predate root matching metadata. Their saved pages
        # still provide collision guards for roots that are no longer mounted.
        records = list(self.state.get("buffer", []))
        for response in self.state.get("responses", {}).values():
            records.extend(response.get("result", {}).get("items", []))
        for item in records:
            if item.get("kind") == "comment" and not item.get("extra", {}).get("parent_comment_id"):
                roots.setdefault(
                    item.get("id"),
                    {
                        "text": item.get("text"),
                        "handle": (item.get("author") or {}).get("handle"),
                    },
                )
        for thread in self.state.get("threads", []):
            roots.setdefault(thread["id"], {"text": thread["text"], "handle": thread["handle"]})
        roots.setdefault(parent["id"], {"text": parent["text"], "handle": parent["handle"]})
        data = json.dumps({**parent, "roots": roots}, ensure_ascii=True)
        expression = r"""(() => {
          const wanted=DATA;
          const plain=text=>String(text||'').normalize('NFKC').replace(/\s+/gu,' ').trim();
          const display=text=>plain(plain(text)
            .replace(/\[(?:red heart|smile|happy|angry|cry|embarrassed|surprised|wronged|shout|flushed|yummy|complacent|drool|scream|weep|speechless|funnyface|laughwithtears|wicked|facewithrollingeyes|sulk|thinking|lovely|greedy|wow|joyful|hehe|slap|tears|stun|cute|blink|disdain|astonish|rage|cool|excited|proud|smileface|evil|angel|laugh|pride|nap|loveface|awkward|shock|thumbs up|folded hands|tears of joy|face with tears of joy|rolling on the floor laughing|clapping hands|loudly crying face|smiling face with heart-eyes)\]/giu,'')
            .replace(/[\p{Extended_Pictographic}\p{Emoji_Modifier}\uFE0E\uFE0F\u200D]/gu,''));
          const hrefPath=a=>{for(const args of [[a.href],[a.getAttribute('href')||'',location.href]]){try{return new URL(...args).pathname.replace(/\/$/,'').toLowerCase();}catch{}}return '';};
          const wantedHandle=String(wanted.handle||'').toLowerCase();
          const hideRe=/^\s*(?:hide|ẩn|ocultar|masquer|ausblenden|nascondi|esconder|скрыть|非表示|숨기기|隐藏|隱藏|ซ่อน|sembunyikan)(?=$|\s|\p{P})/iu;
          const rows=[...document.querySelectorAll('[data-e2e="comment-level-1"]')];
          const entries=[];
          for(const row of rows){
            let p=row.parentElement;
            for(let n=0;p&&n<8;n++,p=p.parentElement){
              const roots=p.querySelectorAll('[data-e2e="comment-level-1"]');
              if(roots.length>1)break;
              const buttons=[...p.querySelectorAll('[data-key-interaction="comment_view_replies"]')]
                .filter(b=>!hideRe.test(b.innerText||b.textContent||''));
              const button=buttons.length===1?buttons[0]:null;
              if(button && wantedHandle && [...p.querySelectorAll('a[href]')].some(a=>hrefPath(a)==='/@'+wantedHandle)){
                entries.push({button,text:row.innerText});break;
              }
            }
          }
          let candidates=entries.filter(e=>plain(e.text)===plain(wanted.text));
          let sameRoot=r=>plain(r.text)===plain(wanted.text);
          if(!candidates.length && plain(wanted.text)){
            candidates=entries.filter(e=>display(e.text)===display(wanted.text));
            sameRoot=r=>display(r.text)===display(wanted.text);
          }
          const collisions=Object.values(wanted.roots).filter(r=>String(r.handle||'').toLowerCase()===wantedHandle && sameRoot(r));
          if(candidates.length>1 || (candidates.length && collisions.length>1))
            return JSON.stringify({clicked:false,reason:'reply_thread_ambiguous'});
          if(!candidates.length)return JSON.stringify({clicked:false,reason:entries.length?'reply_thread_text_mismatch':'reply_thread_not_found'});
          candidates[0].button.scrollIntoView({block:'center'}); candidates[0].button.click();
          return JSON.stringify({clicked:true});
        })()""".replace("DATA", data)
        result = await self.evaluate(expression)
        if not result.get("clicked"):
            raise FlowError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                str(result.get("reason") or "reply_thread_not_found"),
            )
        parent["opened"] = True

    async def next_body(self, parent: dict | None) -> dict:
        s = self.state
        path = "/api/comment/list/reply/" if parent else "/api/comment/list/"
        expected = parent["cursor"] if parent else s["root_cursor"]
        if parent and not parent["opened"]:
            await self.open_thread(parent)
            await self.command("wait", "time", "2", timeout_sec=5)
        elif expected not in (None, "0"):
            if parent:
                await self.open_thread(parent)
            else:
                await self.scroll(parent)
            await self.command("wait", "time", "2", timeout_sec=5)
        started = time.monotonic()
        assert self.capture is not None
        for _ in range(8):
            await self.check()
            if time.monotonic() - started > self.remaining_seconds:
                break
            for entry in self.capture.entries:
                u = urlsplit(entry.get("url", ""))
                q = parse_qs(u.query)
                if s["operation"] == "search":
                    if u.path not in ("/api/search/general/full/", "/api/search/item/full/"):
                        continue
                    position = q.get("offset", q.get("cursor", ["0"]))[0]
                else:
                    if u.path != path:
                        continue
                    video = q.get("aweme_id", q.get("item_id", [""]))[0]
                    if video != _extract_video_id(s["target"]):
                        continue
                    if parent and q.get("comment_id", [""])[0] != parent["id"]:
                        continue
                    position = q.get("cursor", ["0"])[0]
                # The first reply request may skip inline previews (cursor=1,
                # not 0). Learn that first position from the page's own request.
                if expected is not None and str(position) != str(expected):
                    continue
                fingerprint = f"{entry.get('key')}:{entry.get('timestamp')}:{position}"
                if fingerprint in s["processed"] or entry.get("status") != 200:
                    continue
                body = entry.get("body")
                if isinstance(body, str):
                    try:
                        body = json.loads(body)
                    except ValueError:
                        raise FlowError(ErrorCode.PARSE_ERROR, "upstream_invalid_json") from None
                if isinstance(body, dict):
                    s["processed"].append(fingerprint)
                    return body
            await self.command("wait", "time", "1", timeout_sec=4)
        raise FlowError(ErrorCode.UPSTREAM_UNAVAILABLE, "page_no_progress")


async def collect(
    ctx: AdapterContext,
    operation: str,
    target: str,
    *,
    limit: int = 20,
    cursor: str | None = None,
    include_replies: bool = False,
    max_pages: int = 3,
) -> ScrapeResult:
    store = CheckpointStore(ctx.config)
    try:
        with store.lock():
            if cursor:
                state = store.load(cursor, operation, target, include_replies)
                match = TOKEN.fullmatch(cursor)
                assert match is not None
                revision = int(match[2])
                if revision < state["revision"]:
                    cached = state["responses"].get(str(revision))
                    if not cached or cached["limit"] != limit:
                        raise ValueError("checkpoint_replay_limit_mismatch")
                    return ScrapeResult.model_validate(cached["result"])
            else:
                _, state = store.create(operation, target, include_replies)
                revision = 0
            flow = BrowserFlow(ctx, state, store)
            error = None
            call_started = time.monotonic()
            pending_before = sum(not t["done"] for t in state["threads"])
            needs_upstream = len(state["buffer"]) < limit and not (
                state["root_done"] and pending_before == 0
            )
            pages_fetched = 0
            failed_threads: set[str] = set()
            try:
                if needs_upstream:
                    await flow.start()
                    for _ in range(max_pages):
                        if time.monotonic() - call_started > flow.remaining_seconds:
                            raise FlowError(ErrorCode.UPSTREAM_UNAVAILABLE, "reading_deadline")
                        if len(state["buffer"]) >= limit:
                            break
                        parent = None
                        if state["root_done"]:
                            parent = next(
                                (
                                    t
                                    for t in state["threads"]
                                    if not t["done"] and t["id"] not in failed_threads
                                ),
                                None,
                            )
                            if not parent:
                                break
                        try:
                            body = await flow.next_body(parent)
                        except FlowError as exc:
                            if parent is None or not exc.reason.startswith("reply_thread_"):
                                raise
                            parent["last_error"] = exc.reason
                            failed_threads.add(parent["id"])
                            error = error or exc
                            store.save(state)
                            continue
                        if parent:
                            parent.pop("last_error", None)
                        pages_fetched += 1
                        if operation == "search":
                            ingest_search(state, body)
                        else:
                            ingest_comments(state, body, parent=parent)
                        store.save(state)
            except FlowError as exc:
                error = exc
            except Exception as exc:
                error = FlowError(
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    f"browser_session_unavailable:{type(exc).__name__}",
                )
            finally:
                await flow.disconnect()
            pending = sum(not t["done"] for t in state["threads"])
            items = [IntelItem.model_validate(i) for i in state["buffer"][:limit]]
            state["buffer"] = state["buffer"][limit:]
            complete = state["root_done"] and pending == 0 and not state["buffer"]
            hit_page_limit = (
                needs_upstream
                and pages_fetched >= max_pages
                and not (state["root_done"] and pending == 0)
                and len(items) < limit
            )
            state["last_error"] = error.reason if error else None
            state["retry_after"] = (
                time.time() + 900 if error and error.code == ErrorCode.CAPTCHA_REQUIRED else None
            )
            state["revision"] += 1
            if complete:
                state["closed"] = True
            resume = None if complete else store.token(state)
            code = error.code if error else ErrorCode.NONE if items else ErrorCode.NO_RESULTS
            stop_reason = (
                error.reason
                if error
                else "complete"
                if complete
                else "page_limit"
                if hit_page_limit
                else "limit_reached"
            )
            diags = [d for d in state.get("diagnostics", []) if isinstance(d, dict)]
            diag_errors = [
                ProviderError(
                    provider=str(d.get("provider") or "chrome_bridge"),
                    code=ErrorCode(str(d.get("code") or ErrorCode.UPSTREAM_UNAVAILABLE.value)),
                    message=str(d.get("message") or ""),
                )
                for d in diags
            ]
            combined_errors = [
                *diag_errors,
                *(
                    [ProviderError(provider="chrome_bridge", code=error.code, message=error.reason)]
                    if error
                    else []
                ),
            ]
            is_degraded = (error is not None) or bool(state.get("degraded"))
            progress_payload: dict[str, Any] = {
                "scope": "roots_and_replies"
                if include_replies
                else "roots"
                if operation == "comments"
                else "search",
                "roots_collected": state["roots"],
                "replies_collected": state["replies"],
                "roots_complete": state["root_done"],
                "threads_pending": pending,
                "buffered": len(state["buffer"]),
                "stop_reason": stop_reason,
                "captcha_attempts": state["captcha_attempts"],
                "captcha_paid_submissions": state.get("captcha_paid_submissions", 0),
                "captcha_verified": state["captcha_verified"],
                "data_resumed_after_captcha": state["captcha_verified"] > 0
                and len(state["seen"]) > state.get("captcha_verified_at_seen", len(state["seen"])),
                "retry_after": state["retry_after"],
            }
            if include_replies:
                progress_payload["replies_advertised"] = sum(
                    int(t["expected"])
                    for t in state["threads"]
                    if isinstance(t.get("expected"), int) and t["expected"] > 0
                )
                discrepancies = [
                    {
                        "parent_comment_id": t["id"],
                        "advertised": int(t["expected"]),
                        "collected": int(t["collected"]),
                    }
                    for t in state["threads"]
                    if t.get("done")
                    and isinstance(t.get("expected"), int)
                    and "collected" in t
                    and int(t["collected"]) < int(t["expected"])
                ]
                if discrepancies:
                    progress_payload["reply_count_discrepancies"] = discrepancies
            if diags:
                progress_payload["upstream_diagnostics"] = [
                    str(d.get("message") or "") for d in diags if d.get("message")
                ]
            thread_errors = [
                {"parent_comment_id": t["id"], "reason": t["last_error"]}
                for t in state["threads"]
                if not t["done"] and t.get("last_error")
            ]
            if thread_errors:
                progress_payload["thread_errors"] = thread_errors
            result = ScrapeResult(
                ok=bool(items),
                platform=Platform.TIKTOK,
                query_or_url=target,
                items=items,
                error_code=ErrorCode.NONE if items else code,
                error_message=error.reason if error else None,
                incomplete=not complete,
                degraded=is_degraded,
                coverage="direct" if operation == "comments" else "global",
                strategy_used="browser_network",
                next_cursor=resume,
                provider_errors=combined_errors,
                progress=progress_payload,
            )
            state["responses"][str(revision)] = {
                "limit": limit,
                "result": result.model_dump(mode="json"),
            }
            store.save(state)
            if complete and state.get("started"):
                with contextlib.suppress(FlowError):
                    await flow.command("close", timeout_sec=5)
            return result
    except (ValueError, BlockingIOError) as exc:
        return ScrapeResult(
            ok=False,
            platform=Platform.TIKTOK,
            query_or_url=target,
            error_code=ErrorCode.UNSUPPORTED,
            incomplete=True,
            error_message=str(exc) if isinstance(exc, ValueError) else "browser_flow_busy",
        )
