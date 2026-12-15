"""ZimaOS Telegram Watchdog backend package."""

from app.version import APP_VERSION, GIT_SHA, get_git_sha, get_version

__all__ = ["APP_VERSION", "GIT_SHA", "get_version", "get_git_sha"]
