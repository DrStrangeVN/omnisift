"""Output formatters (JSON, Markdown, JSONL, CSV) and file export helpers."""

from __future__ import annotations

import csv
import io
from pathlib import Path

from super_crawl.models import IntelItem, OutputFormat


def render_items(items: list[IntelItem], fmt: OutputFormat) -> str:
    """Render a list of IntelItems into JSONL or CSV."""
    if fmt == OutputFormat.JSONL:
        return "\n".join(item.model_dump_json() for item in items)

    if fmt == OutputFormat.CSV:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "platform",
                "kind",
                "id",
                "url",
                "title",
                "author_name",
                "author_handle",
                "published_at",
                "likes",
                "reposts",
                "replies",
                "comments",
                "shares",
                "views",
                "strategy_used",
                "text",
            ]
        )
        for item in items:
            writer.writerow(
                [
                    item.platform.value,
                    item.kind,
                    item.id or "",
                    item.url,
                    item.title or "",
                    item.author.name if item.author else "",
                    item.author.handle if item.author else "",
                    item.published_at or "",
                    item.metrics.likes if item.metrics and item.metrics.likes is not None else "",
                    item.metrics.reposts
                    if item.metrics and item.metrics.reposts is not None
                    else "",
                    item.metrics.replies
                    if item.metrics and item.metrics.replies is not None
                    else "",
                    item.metrics.comments
                    if item.metrics and item.metrics.comments is not None
                    else "",
                    item.metrics.shares if item.metrics and item.metrics.shares is not None else "",
                    item.metrics.views if item.metrics and item.metrics.views is not None else "",
                    item.strategy_used,
                    item.text.replace("\n", " "),
                ]
            )
        return buf.getvalue().rstrip("\r\n")

    raise ValueError(f"Unsupported item list format: {fmt}")


def write_output(content: str, out_path: Path | None) -> None:
    """Write rendered output to disk when --out is provided."""
    if out_path is None:
        return
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content + "\n", encoding="utf-8")
