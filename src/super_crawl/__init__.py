"""super-crawl — zero-login-first multi-platform social & web intelligence engine."""

import warnings

warnings.filterwarnings("ignore", message="SOCKS support in urllib3")

from super_crawl.config import OmniConfig, SuperCrawlConfig, load_config  # noqa: E402
from super_crawl.models import (  # noqa: E402
    AuthorInfo,
    BatchResult,
    ErrorCode,
    ExtractResult,
    IntelItem,
    MediaItem,
    MetricsInfo,
    OsintHit,
    OsintReport,
    OutputFormat,
    Platform,
    ProfileInfo,
    ResearchReport,
    ScrapeResult,
    SiteMapResult,
)
from super_crawl.router import OmniClient, SuperCrawlClient, detect_platform  # noqa: E402

__all__ = [
    "AuthorInfo",
    "BatchResult",
    "ErrorCode",
    "ExtractResult",
    "IntelItem",
    "MediaItem",
    "MetricsInfo",
    "OmniClient",
    "OmniConfig",
    "OsintHit",
    "OsintReport",
    "OutputFormat",
    "Platform",
    "ProfileInfo",
    "ResearchReport",
    "ScrapeResult",
    "SiteMapResult",
    "SuperCrawlClient",
    "SuperCrawlConfig",
    "detect_platform",
    "load_config",
]
