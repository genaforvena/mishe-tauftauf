"""Only shell text emitted by committed-release promotion."""
import json
import shlex
from pathlib import Path


def owned_runtime_units(home, unit_dir):
    """Generated units for this site and the legacy Telegram relay they replace.

    The site's bound prefix (``plant_lock.prefix_for``) names its units; the
    legacy hand-written relay pair is ``mishe``-named on every plant, so it is
    always considered. A site with no binding yet falls back to ``mishe`` (the
    main plant). The generated-marker test accepts any plant's marker shape
    (``# <prefix>-generated:``): ownership here is decided by the site env /
    watched paths below, not by who rendered the file, so a sibling plant's
    tgft units naming the tgft site are owned by tgft alone.
    """
    from .plant_lock import prefix_for
    home = Path(home).resolve()
    prefix = prefix_for(home, Path(unit_dir)) or "mishe"
    site_env = f"Environment=MISHE_SEED_HOME={home}"
    relay_service = "mishe-human-inbound-relay.service"
    relay_timer = "mishe-human-inbound-relay.timer"
    texts = {}
    candidates = list(Path(unit_dir).glob(f"{prefix}-*.*"))
    if prefix != "mishe":
        candidates += [Path(unit_dir) / relay_service, Path(unit_dir) / relay_timer]
    for path in candidates:
        if path.suffix not in (".service", ".timer", ".path") or path.is_symlink() or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        # Save the handwritten pair before activation overwrites it. The timer is owned
        # only if it targets this site's relay service, as with generated timers below.
        # Any plant's generated marker counts: ownership is decided by site below, and
        # a tgft promotion must snapshot tgft-marker units as its own pre-image.
        first = text.splitlines()[0] if text.splitlines() else ""
        generated = first.startswith("# ") and "-generated: " in first
        if (generated
                or (path.name == relay_service and site_env in text.splitlines())
                or (path.name == relay_timer and f"Unit={relay_service}" in text.splitlines())):
            texts[path] = text
    owned = {p for p, text in texts.items() if
             f"{site_env}\n" in text or
             any(line.startswith(("PathChanged=", "PathModified=")) and
                 Path(line.split("=", 1)[1]).is_relative_to(home) for line in text.splitlines())}
    owned.update(p for p in texts if p.suffix == ".timer" and p.with_suffix(".service") in owned)
    return sorted(owned)


def newest_sample_at(path, tail_lines=20):
    """Newest `at` epoch among the last few JSONL samples, or None when there is no readable sample."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()[-tail_lines:]
    except (OSError, UnicodeDecodeError):
        return None
    stamps = []
    for line in lines:
        try:
            stamps.append(float(json.loads(line)["at"]))
        except (ValueError, KeyError, TypeError):
            continue
    return max(stamps) if stamps else None


def failing_line(output, limit=240):
    """The last diagnostic line of a promotion check's captured output, or "" when there is none.

    A captured check's stdout/stderr is external text, decoded here so the runtime acts on the
    chosen line. ``checks/pin-delivery.py`` selects the same line for genome's ``pin-delivery``
    signal, so the published outcome detail names the same reason for the same failure.
    """
    if not isinstance(output, str):
        return ""
    lines = [line for line in output.splitlines() if line.strip()]
    if not lines:
        return ""
    diagnostic = [line for line in lines if line.startswith("FAILED") or "error" in line.lower()]
    chosen = diagnostic[-1] if diagnostic else lines[-1]
    return chosen[:limit]


def unit_fields(show_text):
    """Parse `systemctl --user show -p ...` key=value output into a dict."""
    return dict(row.split("=", 1) for row in show_text.splitlines() if "=" in row)


def unit_blocks(show_text):
    """One fields dict per unit from a multi-unit `systemctl show` (blocks split on a blank line).

    `systemctl show -p X -p Y a b` prints each unit's properties back to back with a blank
    line between units, so a reader that needs one unit's row must split the text first.
    """
    return [unit_fields(block) for block in show_text.split("\n\n") if block.strip()]


def is_transient_fragment(fragment):
    """systemd keeps transient units under the user runtime directory."""
    return fragment.startswith("/run/user/")


def trigger_unit(path):
    return path.suffix in (".timer", ".path")


def wrapper_text(source, python, home=None):
    """The POSIX operator wrapper. With ``home`` it also exports MISHE_SEED_HOME.

    Without the export a bare ``mishe`` run from any directory that lacks the
    site variables resolves a cwd-relative ``.mishe-tauftauf`` and writes nothing
    (2026-11-13: a sync from the wrong cwd silently wrote 0 units). The export is
    the absolute site, so the wrapper names its own home wherever it runs.
    """
    lines = ["#!/bin/sh", "export PYTHONPATH=" + shlex.quote(str(source/"src"))]
    if home is not None:
        lines.append("export MISHE_SEED_HOME=" + shlex.quote(str(Path(home).resolve())))
    lines.append("exec " + shlex.quote(python) + ' -m mishe_tauftauf "$@"')
    return "\n".join(lines) + "\n"


def wrapper_shape_ok(lines):
    """True when ``lines`` is a wrapper written by ``wrapper_text``: a PYTHONPATH line,
    optionally followed by MISHE_SEED_HOME export lines, then the exec line."""
    return (len(lines) in (3, 4) and lines[0] == "#!/bin/sh"
            and lines[1].startswith("export PYTHONPATH=")
            and all(line.startswith("export MISHE_SEED_HOME=") for line in lines[2:-1])
            and lines[-1].startswith("exec ")
            and lines[-1].endswith(' -m mishe_tauftauf "$@"'))


def unit_properties(text):
    """``systemctl show`` output (external text, decoded at this boundary) as {property: value}."""
    return dict(line.split("=", 1) for line in str(text).splitlines() if "=" in line)


def unit_file_pins(text):
    """PYTHONPATH assignments an installed unit file declares (``Environment=PYTHONPATH=...`` lines)."""
    return [line[len("Environment="):] for line in str(text).splitlines() if line.startswith("Environment=PYTHONPATH=")]


def loaded_pins(environment_text):
    """PYTHONPATH assignments in a loaded ``Environment`` property, as ``PYTHONPATH=value`` words."""
    return [word for word in str(environment_text).split() if word.startswith("PYTHONPATH=")]


def stable_site_pin(pin):
    """The site home whose live ``runtime/current`` symlink a PYTHONPATH word names, else None.

    A release directory (``releases/<sha>/src``) is not a stable pin; neither is a path whose
    ``runtime/current`` is missing or not a symlink.
    """
    value = str(pin)
    if value.startswith("PYTHONPATH="):
        value = value[len("PYTHONPATH="):]
    path = Path(value)
    if path.name != "src" or path.parent.name != "current" or path.parent.parent.name != "runtime":
        return None
    current = path.parent
    if not current.is_symlink():
        return None
    return current.parent.parent


def cross_pin_environment(environment_text, home):
    """True when an Environment serves ``home`` from another plant's stable pin it owns as its repo.

    A sibling plant's hand-installed delivery-cadence promoter runs the main plant's pin
    (``--home <sibling> --repo <main>``, ``MISHE_REPO=<main checkout>``) so a sibling whose own
    pin trails still starts promotions with the current cadence code (2026-12-25: all five
    sibling promoters). Such a unit is not a consumer of ``home``'s pin: its stable pointer is
    the site home beside the ``MISHE_REPO`` checkout it names. Anything else — a release path,
    or another plant's pin while naming a different repo — stays a normal pinned unit.
    """
    words = str(environment_text).split()
    pins = [word for word in words if word.startswith("PYTHONPATH=")]
    repos = [word[len("MISHE_REPO="):] for word in words if word.startswith("MISHE_REPO=")]
    if not pins or not repos:
        return False
    home = Path(home).resolve()
    repo_paths = {Path(repo).resolve() for repo in repos}
    for pin in pins:
        other = stable_site_pin(pin)
        if other is None or other.resolve() == home or other.parent.resolve() not in repo_paths:
            return False
    return True


def crate_binaries(manifest_text):
    """Binary names a Cargo.toml (external text, decoded at this boundary) builds: its [[bin]] names, else the package name."""
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10: tomllib arrived in 3.11
        import tomli as tomllib
    manifest = tomllib.loads(manifest_text)
    named = [entry["name"] for entry in manifest.get("bin", []) if isinstance(entry, dict) and entry.get("name")]
    return named or [manifest["package"]["name"]]


def with_workspace_table(manifest_text):
    """A Cargo.toml (external text, decoded at this boundary) that declares its own workspace root.

    Keeps the manifest unchanged when it already has a ``[workspace]`` table, otherwise
    returns the same bytes with an empty ``[workspace]`` table appended.  A standalone
    crate copied out of an ancestor cargo workspace needs this table so cargo stops
    walking up past the copy.
    """
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10: tomllib arrived in 3.11
        import tomli as tomllib
    manifest = tomllib.loads(manifest_text)
    if "workspace" in manifest:
        return manifest_text
    return manifest_text.rstrip("\n") + "\n\n[workspace]\n"


def binary_env_name(binary):
    """The variable a binary is exported as: no ``mishe-`` prefix, upper case, dashes to underscores, ``_BIN`` suffix."""
    stem = binary[len("mishe-"):] if binary.startswith("mishe-") else binary
    return "MISHE_" + stem.replace("-", "_").upper() + "_BIN"
