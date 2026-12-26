# mishe-role-view contract (version 0.1)

Responsibility: one role's view of the tape, as a pure function of the framed
entries. It is the Rust counterpart of `feed._role_fold` and `feed._role_view`
for one role, with the `addressed` rule of `wall_text.addressed` and
`_dm_recipient_of`.

## Input and output

- Argument 1: a tape file (`chat.log` framing: one entry per record, the
  grammar `mishe-tape` implements). Argument 2: the role (default `rust-plan`).
- Output on stdout: one line `fold entries=N view=N control=N inbox=N recent=N
  sources=N yield=BOOL view_digest=HEX16`. `view_digest` is FNV-1a 64 over the
  view entries (sequence, timestamp, source, body; each field followed by NUL).
- `--view` appends, after that line, one record per view entry in view order:
  `V <sequence> <timestamp> <source> <body-bytes>`, then the body bytes and a
  newline. It is the live-caller shape: the caller rebuilds the same
  `FeedEntry` objects `_role_view` returns.
- `--home SITE` verifies records: every entry is run through `mishe-records`'
  verification pass in this same process (the library, not a child), before it
  is folded, so an entry the fold prunes is still verified. The fold line gains
  ` verified=N` (entries that cited a record) and ` decisions=V/N/S`, the
  verified, newly verified and skipped counts (the same split the records
  child's `V`/`N`/`S` lines carry). A verification fault ends the
  read with exit 2 and the fault text on stderr; no partial view is printed.
- `--offset N --size M --start S`: fold the captured byte range, starting at
  sequence S, as the caller locked it.
- `--timings` prints one `timings verify_ns=... fold_ns=... flush_ns=...
  digest_ns=... peak_kb=...` line to stderr (nanoseconds of elapsed time
  around verification, fold, final flush and the digest, plus this
  process's own VmHWM high-water mark in KB, 0 when unreadable). It is off
  by default; stdout and the fold line are byte-identical with it off or
  on. The peak is the child's own number: a parent's wait4 `ru_maxrss` is
  `max(parent, child)` and cannot attribute it (plan 10.179).

Memory: the reader streams the tape once, one entry at a time, and folds it,
keeping the bounded projection plus the entries the view selects (a few
thousand); everything else is dropped as it is folded. Lines come from one
reused 64 KiB buffer scanned by an inline AVX2/SSE2 newline scan (scalar for
lines shorter than 32 bytes); a partial line is kept when the
buffer refills, but a line that fills all 64 KiB without a newline is rejected
as unterminated. The logical line-start offset (not the buffered file position)
is what the `--offset/--size` bound checks. The digest hashes the retained
entries in view order, so there is no second read of the tape. On the frozen
tape: maxrss 4,948 KB, 0.43 CPU-s without verification (the plan bound is
204,800 KB).

Measured 2026-12-09 on `/tmp/rp-ab-3265644/chat.log` (310,978 entries, role
`genome`, records store beside it): with `--home` the binary is 2.17 user +
1.33 sys = 3.50 CPU-s, maxrss 46,504 KB, 3.96 s wall, and verifies 198,167
record-bearing entries. The Python full verified read of the same tape is
7.76 user + 2.23 sys = 9.99 CPU-s, maxrss 90,884 KB, 14.56 s wall. The view is
identical: 30,352 entries, digest `d375cacba6f5fe48`, every field equal.

Measured 2026-12-11 on the immutable copy of the live tape (279,010,005 bytes,
sha256 `fb577ebb...`, role `rust-plan`, live site home): with `--home` the
installed binary is 2.43-2.56 CPU-s, maxrss 9.4 MB; with the store read as one
index scan (see `mishe-records`' contract) 1.67-1.78 CPU-s, maxrss 44 MB. Both
print the identical view: digest `836a047bd0caa273`, verified 198,283.

## Golden contract

On the frozen tape of 2026-12-09 (`/tmp/snap-home/chat.log`, 310,777 entries,
role `rust-plan`) the Python reference prints `view=2166 ... view_digest=2a884084be2b0aa5`.
This binary prints the same line. A digest change is a semantic change and must
be explained by a Python change or fixed here.

`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
holds this definition independently: on a small tape carrying every view list
(seed control, latest per source, bounded recent and inbox, natural-prose and
`[dm]` addressing) it recomputes FNV-1a 64 from the entries the binary streams
back with `--view`, using only this document's definition, and requires it to
equal the printed `view_digest`. It needs an installed binary and skips,
never passes, without one. The frozen-tape line above pins the values; this
test pins the definition, so a digest change names itself even on a tape whose
expected value was never recorded.

## Addressing

- A line that fullmatches `[dm] to=X` is canonical: X is a valid slug, not the
  sender, and the entry is addressed when X is the role.
- Any other first line goes to the natural-prose pattern
  `(?:(SOURCE|ME)\s+)?to[=\s]\s*([a-z][a-z0-9-]*)(?![\w/-])` (case-insensitive,
  anchored at the start). It addresses the role only when the named role is the
  role and is not the sender. The unit test `natural_prose_matches_python` holds
  rows computed by `wall_text.dm_recipient`, not by hand.

## Known limits

- The address forms reproduce Python's semantics for the edges that were
  observed: `first_line` cuts at every `str.splitlines` break, case folding adds
  the four code points `re` folds beyond ASCII (`\u017f`, `\u212a`, `\u131`,
  `\u130`), and the `\w` lookahead uses a generated table of Python's own `\w`
  ranges (744 ranges above ASCII; Rust's `is_alphanumeric` differs on 11,171
  code points, mostly combining marks). The golden test
  `unicode_addressing_matches_python` holds rows computed by
  `wall_text.addressed`.
- The live Python role reader calls `feed._role_view_stream`, which launches
  the site-local `bin/mishe-role-view` against the tape inode captured under
  the reader's lock (`src/mishe_tauftauf/feed.py:_spawn_role_view`). The reader
  checks the binary against `bin/mishe-role-view.install.json` before use and
  fails closed on a missing or mismatched install. Take the provenance from
  the live install record, not this page: on 2026-12-19 it recorded SHA-256
  `fe0fcc66…` from source commit `7747ab207`, built 06:56Z. This establishes
  caller wiring and install integrity,
  not a current performance sample.
