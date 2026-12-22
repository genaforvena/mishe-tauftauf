# mishe-release-records contract (version 0.1, responsibility: release-ledger review fields)

Boundary file for reading the review-state fields of `work/releases/*.json` release
ledger records (C-ABI-free POSIX command, one invocation per ledger scan).

## Invocation

`mishe-release-records DIR` — scan DIR for regular files whose name ends in `.json`,
sorted by file name (byte order; UTF-8 preserves code-point order). Writes UTF-8 JSONL
to stdout, one object per file:

- `{"file":"<name>","fields":{...}}` — the file is a JSON object. `fields` contains
  only the wanted top-level keys that are present, with their values decoded:
  `review_pending`, `phase`, `review_retry_state`, `review_error`, `observed`,
  `source`. Duplicate keys keep the last value (same as Python `json.loads`).
- `{"file":"<name>","error":"unreadable"}` — the file could not be read.
- `{"file":"<name>","error":"invalid"}` — the bytes are not a JSON document (RFC 8259).
- `{"file":"<name>","error":"not-object"}` — the bytes are valid JSON but not an object.

Every other top-level value is validated structurally and discarded without being
decoded into strings or containers; this is the whole cost saving (745 MB of
`check`/`config_before`/`config_after` blobs in 1,482 live records on 2026-12-21).

Exit 0 when DIR was scanned (per-file errors are data lines); exit 2 when DIR exists
but cannot be listed or stdout fails; exit 1 on usage error. A missing or
non-directory DIR produces no output and exits 0 (the caller treats it as an empty
ledger).

## Semantic bounds (deliberate, stricter than Python `json.loads`)

- Strict RFC 8259: `NaN`, `Infinity`, `-Infinity` are `invalid` (Python's default
  accepts them). No live record carries them.
- Trailing non-whitespace after the document is `invalid` (same as Python).
- Nesting deeper than serde_json's 128-level recursion limit is `invalid`; Python
  accepts deeper nesting. No live record approaches this.
- Numbers in wanted fields are emitted as JSON; Python decodes them from the line.
  Integers beyond i64/u64 or floats outside f64 range fail as `invalid`.

A record with any of these faults still fails visibly in the caller as an unreadable
ledger; none can silently become an absent hold.

## Golden differential

The Python reference is `json.loads(path.read_text())` + selecting the six keys. On
the live `work/releases` ledger (1,482 records, 745 MB) the two agree on all 1,482
field maps (0 mismatches, 2026-12-21). Fixtures in `tests/test_rust_release_records.py`
cover present/absent keys, duplicate keys, non-objects, invalid JSON, unreadable
files, nested blobs and valid UTF-8 names.

## Measured

Live 1,482 records, page cache warm, single process: Python
`disk_budget._pending_review_release_names` 1.55 s wall (0.39 s read + 1.07 s
`json.decoder.raw_decode`), `mishe-release-records` 0.23 s wall (0.13 s user,
0.10 s sys). Paired A/B and the live digest are in plan section 10.282.
