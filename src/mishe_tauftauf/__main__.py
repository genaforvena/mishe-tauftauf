from .early_floor import point_temp_at_spare_drive, raise_own_floor

# Before importing .cli: the protected drop-in's 1G throttles the import itself, and the
# wake-memory-floor detector samples that startup window (2026-11-30 00:53Z RED).
raise_own_floor()
# Before the engine starts: its staged copies and temporary trees go to the spare drive,
# not the root drive every unit's fsync shares (2026-12-14 04:11Z, a 286 MB copy stalled
# root fsync 17.8 s). A unit's own explicit TMPDIR is kept.
point_temp_at_spare_drive()

from .cli import main  # noqa: E402 - the floor must be raised first

if __name__ == "__main__":
    raise SystemExit(main())
