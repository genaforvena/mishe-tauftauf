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
  `FeedEntry` objects `_role_view` returns. On the frozen tape its 2,166
  records are byte-identical to Python's `_role_view` output (2026-12-09).

Memory: the reader streams the tape one entry at a time and folds it, keeping
only the bounded projection. The digest is a second pass that re-reads the tape
and retains only the view entries. On the frozen tape: maxrss 4,948 KB, 0.43
CPU-s (the plan bound is 204,800 KB).

## Golden contract

On the frozen tape of 2026-12-09 (`/tmp/snap-home/chat.log`, 310,777 entries,
role `rust-plan`) the Python reference prints `view=2166 ... view_digest=2a884084be2b0aa5`.
This binary prints the same line. A digest change is a semantic change and must
be explained by a Python change or fixed here.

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
- Not wired to any live caller. Running the Rust fold in the live read needs a
  committed snapshot, the moving-pin path and a fresh review of the live path.
