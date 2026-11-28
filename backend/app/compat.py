"""Read-only aliases for installations created before the TriageLens rename."""

from collections.abc import Mapping

LEGACY_BRAND = "TalkBridge"
LEGACY_NAMESPACE = "talkbridge"
# Keep the physical database until its operator explicitly migrates DATABASE_URL.
LOCAL_DATABASE_URL = f"postgresql://postgres:postgres@localhost:5432/{LEGACY_NAMESPACE}"


def dashboard_header(headers: Mapping[str, str], suffix: str) -> str:
    return headers.get(f"X-TriageLens-{suffix}") or headers.get(f"X-{LEGACY_BRAND}-{suffix}", "")
