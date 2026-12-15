"""Application version metadata derived from build/runtime environment."""

from __future__ import annotations

import os


def get_version() -> str:
    """Return the application version from APP_VERSION env var or fallback."""
    return os.environ.get("APP_VERSION", "").strip() or "0.1.0"


def get_git_sha() -> str:
    """Return the git commit SHA from GIT_SHA env var or fallback."""
    return os.environ.get("GIT_SHA", "").strip() or "dev"


APP_VERSION: str = get_version()
GIT_SHA: str = get_git_sha()
