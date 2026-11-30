from .early_floor import raise_own_floor

# Before importing .cli: the protected drop-in's 1G throttles the import itself, and the
# wake-memory-floor detector samples that startup window (2026-11-30 00:53Z RED).
raise_own_floor()

from .cli import main  # noqa: E402 - the floor must be raised first

if __name__ == "__main__":
    raise SystemExit(main())
