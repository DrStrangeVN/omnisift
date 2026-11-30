"""omnisift — zero-login-first multi-platform social & web intelligence engine."""

import warnings

warnings.filterwarnings("ignore", message="SOCKS support in urllib3")

from omnisift.config import OmniConfig, load_config  # noqa: E402
from omnisift.models import (  # noqa: E402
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
from omnisift.router import OmniClient, detect_platform  # noqa: E402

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
    "detect_platform",
    "load_config",
]
