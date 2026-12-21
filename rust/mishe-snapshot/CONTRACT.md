# mishe-snapshot contract (version 0.2, responsibility: classifying snapshot read)

`mishe-snapshot` owns one responsibility: reading a bounded tape range once —
framing, computing each entry's eligibility facts and verifying record
references — and streaming the entries with their facts and cited kinds.

## Invocation

```text
mishe-snapshot read PATH --home SITE [--start N] [--offset N] [--size N] [--records-fd N]
```

- `PATH`: a tape file, or `/proc/self/fd/N` when the caller holds an open handle.
- `--start N`: sequence number the first entry must carry (default `1`).
- `--offset N`: byte offset to seek to before reading.
- `--size N`: absolute end offset in bytes.
- `--home SITE`: site home; records live in `SITE/records` and the verified
  store in `SITE/records.verified.sqlite3`, as in `mishe-records`.
- `--records-fd N`: a pre-opened records directory descriptor.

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

## Exit status

- `0`: the whole range framed and verified.
- `2`: framing fault; the `FeedError` text is on stderr.
- `3`: verification result; the `ValueError` text is on stderr.
- `4`: records fault that is not a verification result; text on stderr.
- `1`: usage or I/O error.

Unknown flags or missing values are a usage error (exit 1). Callers must treat
any other status as UNKNOWN.
