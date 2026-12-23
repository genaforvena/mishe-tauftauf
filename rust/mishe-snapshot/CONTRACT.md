# mishe-snapshot contract (version 0.2, responsibility: classifying snapshot read)

`mishe-snapshot` owns one responsibility: reading a bounded tape range once —
framing, computing each entry's eligibility facts and verifying record
references — and streaming the entries with their facts and cited kinds.

## Invocation

```text
mishe-snapshot read PATH --home SITE [--start N] [--offset N] [--size N] [--records-fd N] [--project] [--fold]
```

- `PATH`: a tape file, or `/proc/self/fd/N` when the caller holds an open handle.
- `--start N`: sequence number the first entry must carry (default `1`).
- `--offset N`: byte offset to seek to before reading.
- `--size N`: absolute end offset in bytes.
- `--home SITE`: site home; records live in `SITE/records` and the verified
  store in `SITE/records.verified.sqlite3`, as in `mishe-records`.
- `--records-fd N`: a pre-opened records directory descriptor.
- `--project`: emit the scan's projection (below) instead of the entry stream.
- `--fold`: with the projection, also fold it and write the aggregates on
  stderr (below); implies `--project`.

## Output (stdout)

For each entry in tape order:

```text
E <sequence> <timestamp> <source> <body-bytes> <reserved> <references> <sole-final> <single-line> <digest> <kind> <offset>\n
<body bytes, exactly body-bytes long>\n
```

- The framing is `mishe-tape frames` (`rust/mishe-tape/CONTRACT.md`).
- Facts are `mishe-tape --facts` (`reserved`, `reference-lines`,
  `sole-final`, `single-line`, `digest`), flags as `0`/`1`, absent digest `-`.
- `kind` is the verified record kind from the `mishe-records` library, or `-`
  when the entry cites no record or verification served no kind.
- `offset` is the absolute byte offset of the entry's header line in the tape
  (the same value `mishe-tape frames --offsets` prints). Version 0.2 adds this
  trailing field; a 0.1 reader's header has no offset and a v0.2 consumer must
  fall back to `mishe-tape frames --offsets`.
- Record verification runs in-process over every entry whose facts report at
  least one reference line, with the same `Pass::entry`/`advance`/`flush`
  semantics the `verify` binary uses.

Every entry before a fault is written before the fault is reported.

## Projection (`--project`)

One line per entry, for the folds `discovery._scan_tape_readings` runs:

```text
P <seq> <offset> <timestamp> <source> <body-bytes> <reserved> <refs> <sole-final> <single-line> <digest> <kind> <named,...|-> <wake-role:wake-obs|-> <dm-target|-> <ref-digest|-> <outcome-role|->
```

- The fields through `kind` are the entry-stream facts above, so a consumer
  reads them without re-deriving anything; `timestamp` stays verbatim.
- `named`: every `[record] records/<slice>` the body names, as
  `store_census._add_named` slices and tests it (64 characters, repeats kept,
  short tails kept). The consumer folds them into a set.
- `wake-role:wake-obs`: for a `seed` entry whose body's first line fullmatches
  `seed wake <role> observation=<n>[ event=<n>][ task=<t>]`, the role and
  observation (`chat_protocol._WAKE_RE`).
- `dm-target`: the `[dm] to=<target>` match at the body start.
- `ref-digest`: the first `[record] records/<d>.json sha256=<d>` match's digest.
- `outcome-role`: the role in a `Wall outcome <kind> by <role>` body start.
- The body follows the line only when the facts do not settle the
  classification (a reserved header, or a reference-bearing entry whose kind is
  unresolved or a wall outcome): those are the entries the classifier still
  reads line by line.

Differential evidence: the live tape's three readings are identical from the
projection and from Python's own folds (named set, wake history, disposition
DMs/outcome entries within one window, record times); `project`'s unit tests
cross-check every matcher against the Python regexes.

## Fold (`--fold`, with `--project`)

`--fold` emits the same `P` lines (and bodies) on stdout as `--project`, and
after a clean pass writes the scan's fold aggregates on **stderr**, one block:

```text
N <named,...|->                       the named-record set, first-seen order
R <digest> <timestamp>                one line per first-cited record digest in the window
W <role> <observation> <timestamp>    wake history for a tracked role
D <sequence> <timestamp> <source> <target>   a DM at or after the window start
O <timestamp> <role> <body-bytes>     then the body bytes and \n
X omitted-outcome-body|-             a wall-outcome body the projection omitted
S <seen> <tape-start|->               entries folded and the first timestamp
```

- The window is the six hours before the run; `D` and `O` keep only entries
  inside it, compared as padded timestamps (`project::stamp`), which sort like
  the decoded datetimes Python compares. A consumer that already fixed the
  window passes `--window-start ISO` (with `--roles`) so both sides fold one
  window instead of re-deriving it after the spawn; the two flags go together.
- `W` tracks the roles seated in `SITE/charters` (`roles.declared`), exactly
  the recurrence reading's set, or the comma-separated `--roles` list when the
  consumer passes one.
- `R` keeps the first citation of every record digest for deduplication but
  emits only those at or after the window start: a record first cited before
  it cannot disposition a DM in the window (`_coord_dm_disposition_age` skips
  it), so the reading is identical and the stream is not tens of MB of
  lines Python would parse only to drop (10.293). A consumer that needs the
  whole-tape first-citation map must still fold the `P` lines itself.
- `X omitted-outcome-body` means the projection kept no body for a windowed
  wall outcome: the consumer records the same fault rather than a shorter
  reading.
- Aggregates are written only when the pass exited 0; on any fault the exit
  status is the fault's and stderr carries only the fault text.
- The `N` line grows with the tape's named records (tens of MB on the live
  tape), so the block far exceeds a pipe buffer. A consumer that streams `P`
  lines on stdout MUST drain stderr concurrently (or spool it to a file); it
  must never wait for stdout EOF before reading stderr, or the child blocks in
  `write(stderr)` against the parent's `read(stdout)`.

## Exit status

- `0`: the whole range framed and verified.
- `2`: framing fault; the `FeedError` text is on stderr.
- `3`: verification result; the `ValueError` text is on stderr.
- `4`: records fault that is not a verification result; text on stderr.
- `1`: usage or I/O error.

Unknown flags or missing values are a usage error (exit 1). Callers must treat
any other status as UNKNOWN.
