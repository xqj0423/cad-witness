"""Redact local filesystem paths from externally visible verification text."""

from __future__ import annotations

import re

_ROOT = r"(?:[a-z]:[\\/]|\\\\[^\\/\s]+[\\/]|/(?:Users|home|tmp|var|etc|opt|mnt)/)"
_ABSOLUTE_PATH = re.compile(
    rf'''(?ix)(?<![\w/:])(?:"{_ROOT}[^"\r\n]+"|'{_ROOT}[^'\r\n]+'|{_ROOT}[^\s'"]+)'''
)


def redact_local_text(text: str | None) -> str | None:
    return _ABSOLUTE_PATH.sub("[redacted path]", text) if text else text
