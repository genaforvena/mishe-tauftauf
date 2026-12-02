"""Decode the text the patch CLI and the process reader receive.

The patch gate takes its check, activate, observe and revert commands as JSON
on the command line. Decoding that text is an adapter job, kept here so the
gate itself reads argument lists, not JSON text.

The process reader's ``ps -o etimes=,args=`` rows and the argv shapes that mean
"this wake is waiting on CI or an external state" are read here too, so
discovery reads parsed fields rather than matching text itself.
"""

import json
import re

WAIT_ARGV_PATTERNS = (
    re.compile(r"(?:^|\s|/)gh\s+run\s+watch\b"),
    re.compile(r"(?:^|\s|/)gh\s+pr\s+checks\b.*--watch\b"),
    re.compile(r"(?:^|[\s/])sleep\s+\d+(?:\.\d+)?(?:\s|$)"),
)
"""argv shapes that mean a wake is waiting on CI or an external state."""


def decode_argv(text: str | None):
    """The argument list in ``text``, or None when no argument was given."""
    return json.loads(text) if text else None


def is_wait_argv(args: str) -> bool:
    """True when process argv text is a CI or external-state wait shape."""
    return any(pattern.search(args) for pattern in WAIT_ARGV_PATTERNS)


def parse_ps_row(text: str) -> tuple[int, str] | None:
    """(elapsed seconds, argv text) from one ``ps -o etimes=,args=`` row."""
    line = text.strip()
    if not line:
        return None
    etimes_text, _, args = line.partition(" ")
    if not etimes_text.isdigit():
        return None
    return int(etimes_text), args.strip()


def command_for_tree(args: list[str], repository, tree) -> list[str]:
    """Rebase repository-local paths in argv onto an isolated checkout tree.

    Shell or interpreter code following ``-c``/``-m`` is opaque. Environment
    assignments and ordinary path arguments remain structured argv fields.
    """
    from pathlib import Path
    import os

    root = Path(repository).resolve()
    checkout = Path(tree).resolve()

    def remap(value: str) -> str:
        path = Path(value)
        if path.is_absolute():
            try:
                relative = path.resolve(strict=False).relative_to(root)
            except ValueError:
                return value
            return str(checkout / relative)
        return value

    mapped = []
    in_code = False
    module_next = False
    for index, value in enumerate(args):
        if in_code:
            mapped.append(value)
            continue
        if module_next:
            mapped.append(value)
            module_next = False
            continue
        if index == 0 and value == "env":
            mapped.append(value)
            continue
        key, marker, raw = value.partition("=")
        if marker and key.replace("_", "").isalnum():
            mapped.append(key + marker + os.pathsep.join(remap(part) for part in raw.split(os.pathsep)))
        else:
            mapped.append(remap(value))
        if value == "-c":
            in_code = True
        elif value == "-m":
            module_next = True
    return mapped
