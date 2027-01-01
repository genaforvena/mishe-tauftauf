"""Text boundary for ``site_binaries``: manifest scanning, install-record
decoding and captured command output.  ``site_binaries`` receives decoded
values and never interprets text itself (``tools/check_parsing.py``)."""
from __future__ import annotations

import json
import re

_PATH_DEPENDENCY = re.compile(r'path\s*=\s*"(\.\./[^"]+)"')


def path_dependencies(manifest_text: str) -> list[str]:
    """Relative ``path = "../..."`` dependency targets named by a Cargo manifest."""
    return _PATH_DEPENDENCY.findall(manifest_text)


def is_rust_tree(resolved: str) -> bool:
    """Whether a normalised repo-relative path lies under ``rust/``."""
    return resolved.startswith("rust/")


def install_record(text: str):
    """Decode an install record; raises ValueError on malformed JSON."""
    return json.loads(text)


def output_head(text: str, limit: int = 200) -> str:
    """Trimmed head of captured git output, for an error message."""
    return text.strip()[:limit]
