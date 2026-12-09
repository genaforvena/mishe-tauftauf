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

- Case-insensitive matching is ASCII. Python's IGNORECASE also folds a few
  non-ASCII letters (for example the Kelvin sign and long s); no tape row
  exercises them, and a row that does will be a golden failure.
- Not wired to any live caller. Running the Rust fold in the live read needs a
  committed snapshot, the moving-pin path and a fresh review of the live path.
