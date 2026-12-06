"""Minimal environment helper — reads from process environment only."""

import os


def get_env_value(key: str, default: str | None = None) -> str | None:
    """Return stripped value for *key* from ``os.environ``, or *default* if unset/empty."""
    val = os.environ.get(key)
    if val is None:
        return default
    stripped = val.strip()
    return stripped if stripped else default
