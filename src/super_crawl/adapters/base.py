"""Shared adapter context and HTML/text helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

from super_crawl.config import OmniConfig
from super_crawl.http_client import StealthHttpClient


@dataclass(slots=True)
class AdapterContext:
    """Shared dependencies passed into every platform adapter."""

    config: OmniConfig
    http: StealthHttpClient


def strip_html(raw_html: str) -> str:
    """Convert small HTML fragments (like RSS descriptions) into clean plain text."""
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "lxml")
    return re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True)).strip()


def extract_meta_tags(html: str) -> dict[str, str]:
    """Extract OpenGraph, Twitter card, and standard meta tags from HTML."""
    soup = BeautifulSoup(html, "lxml")
    meta: dict[str, str] = {}
    if soup.title and soup.title.string:
        meta["title"] = soup.title.string.strip()
    for tag in soup.find_all("meta"):
        key = tag.get("property") or tag.get("name")
        val = tag.get("content")
        if isinstance(key, str) and isinstance(val, str) and val.strip():
            meta[key.lower()] = val.strip()
    return meta
