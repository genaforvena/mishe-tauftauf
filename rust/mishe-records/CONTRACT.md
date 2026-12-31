# mishe-records contract (version 0.8, responsibility: record verification and the verified store)

Template: `rust/mishe-tape/CONTRACT.md`. The contract lives next to the code and
is the thing a differential test checks. A caller depends on this file, not on
the Rust source.

Version 0.2 (2026-11-10, first implementation): the `F` decision became `S` plus
an explicit fault, because reading `records.cached_payload` closely showed that
every structural case the old `F` covered *raises* (`records.payload` reaches
`records.envelope`, which raises the same `ValueError` the pass propagates); only
"the entry carries no `[record]` line at all" is a case the Python pass ignores.
The `V` row now also covers a digest already verified in the same pass, which is
what `cached_payload`'s `pending` map serves without re-reading the record.

Version 0.3 (2026-11-11, cutover): the feed reader runs this program instead of a
Python verifier, through `feed._VerificationPass`/`feed._RecordsChild`. The caller
streams entries while a thread drains the decisions, and it sends only the entries
that carry a `[record]` line (the entries Python's pass ignored), so:
- the caller's sink and the Python store both go away; this program owns
  verification and `SITE/records.verified.sqlite3` outright;
- the swap-check bound counts *record-bearing* entries, because those are the
  entries this program sees. A replaced records directory is still noticed at a
  flush (≤ `VERIFIED_FLUSH_ROWS` rows, and at least every `VERIFIED_BATCH_ENTRIES`
  inputs) and the pass fails closed;
- an entry with a `[record]` line but no site home is a `RecordsUnknown` at the
  caller, never a guessed site (unreachable in a live read).

Version 0.4 (2026-11-11, Shape B piece 2): `V`/`N` carry the cited record's
`kind` as a second field, and the store gains a `kind` column so a repeat
reference answers it without re-reading the record. The field is additive: a
caller that ignores it keeps working, and `S` still carries only its sequence.
An older store row has no kind and is treated as a miss — it is re-verified once
and rewritten — so no kind is ever guessed. **Order matters at activation**: the
caller's parser must accept the extra field before this program emits it.

Version 0.5 (2026-12-11): a pass reads the store as one index scan into a map
keyed by the digest's 32 raw bytes instead of one SQL query per reference
(measured: 198,283 lookups 1.0-1.2 CPU-s versus 0.77-0.83 for the scan plus
0.07-0.08 for the hits). The schema, the output format, the exit meanings and
the fault texts are unchanged; the payload BLOB is read per digest only by a
payload reader. See "How a pass reads the store".

Version 0.6 (2026-12-18): a small pass looks each digest up point-wise on the
covering index (`WHERE digest=?1`, cached per digest including misses) instead
of scanning every row; past 2,048 distinct digests it falls back to the one
scan from 0.5. Measured on a 194,371-row live-store copy: a one-digest pass
costs 0.0011-0.0014 CPU-s against 0.113-0.116 for the scan alone, a point
lookup costs ~5.4 us more than a map hit (break-even ~21,000 distinct
digests), and the 2,048 switch bounds the worst case at ~12 ms. The schema,
the output format, the exit meanings and the fault texts are unchanged. A row
that fails the type rule is a miss for its digest in both paths and does not
disable the cache for other rows. See "How a pass reads the store".

Version 0.7 (2026-12-20): the store splits metadata from payloads so a 6 h
re-verification refresh updates only a small row. `verified` holds the digest and
the index columns (`digest, ino, size, ctime_ns, mtime_ns, verified_at, kind`);
`verified_payload` holds `(digest, payload)`. A digest already in `verified` is
refreshed with an `UPDATE` and its payload row is left alone (the digest
content-addresses the recorded bytes); a new digest inserts both rows in the same
transaction. A legacy single-table store is migrated on open inside one
transaction by renaming it to `verified_payload`, dropping the redundant
`verified_cover` index, creating the new `verified` table and copying only the
metadata columns (no payload BLOB copy, no payload write). Measured on a
4,000-row live-store sample (8.62 MB payload): refreshing every row wrote
0.515 MB WAL against 16.01 MB with the old non-payload `UPDATE` and 19.15 MB
with `INSERT OR REPLACE` (31x less). The output format, decisions, kind rules
and fault texts are unchanged. See "The store it writes".

Version 0.8 (2026-12-20): a hit's cutoff is `hit_max_age(digest)`, a
digest-derived value in `[VERIFIED_MAX_AGE/2, VERIFIED_MAX_AGE]` (3 h to 6 h):
`VERIFIED_MAX_AGE * (0.5 + 0.5 * first_byte/255)`. Six hours remains the hard
bound and an unreadable digest falls back to 3 h. Before this, hits did not
refresh `verified_at`, so every record verified in one pass came due together
6 h later and one scan re-verified the whole store: measured on a 313,443-entry
tape, all-hit took 6.2 s while all 174,227 due rows took 78.2 s (~0.41 ms per
refreshed row); the live 15:21Z scan re-verified 57,529 rows in a 45.9 s
snapshot. Spreading the cutoff by digest makes any scan pay at most roughly one
slice of the store (a 3 h window / 10-min scans ≈ 1/18 at steady state) at the
cost of ~33% more verifications overall (average lifetime 4.5 h instead of
6 h). Decisions, kinds, payloads and fault texts are unchanged; only when a
store row is still a hit moves. See "The store it writes".

## Scope

`mishe-records` owns two things and nothing else:

- verifying the record envelope an entry references (the `records.envelope`
  rules: exactly one agreeing `[record]` reference, sha256 of the file bytes
  equals the digest, the envelope is `{"version":1, "kind":<non-empty str>,
  "payload":<object>}`);
- the per-site verified-payload store (`records.verified.sqlite3`) that records
  a payload once it has passed verification.

It does not frame the tape (`mishe-tape`), fold roles, lock, write the tape,
keep the identity index (`feed.py:527-576`) or the record-kind index
(`records.KindIndex`), or publish records (`records.prepare`). Framing stays in
`mishe-tape`; the caller composes the two through a pipe.

## Invocation

```text
mishe-records verify --home SITE [--payloads] [--records-fd N]
```

- stdin: a framed entry stream in `mishe-tape frames` output form
  (`E <sequence> <timestamp> <source> <body-bytes>\n<body>\n`), in tape order.
  Unknown lines are a protocol fault: exit 1, no guess. Every entry the caller
  wants a decision for must appear in the stream.
- `--home SITE`: the site root; the store is `SITE/records.verified.sqlite3`
  and the records directory is `SITE/records`.
- `--records-fd N`: a descriptor the caller already holds on `SITE/records`,
  used for every identity `lstat` and `openat` and left open. Without it the
  program opens the directory itself once.
- `--payloads`: emit payload bodies (see Output). Without it the caller only
  needs "verified or not" (the role read, `view_entries`, `access`).
- Nothing else is read; the tape file is never opened; nothing is written
  outside the store.

## Output (stdout)

One line per input entry, in input order:

| Line | Meaning | Caller reading |
|---|---|---|
| `V <sequence> <kind>\n` | A store row, or a payload this pass verified earlier, matched the file's current identity (and, for a store row, was younger than `VERIFIED_MAX_AGE`); verified without re-reading the record | verified |
| `N <sequence> <kind>\n` | Nothing usable was held: the envelope was verified now and the store is updated (a new digest's payload is stored; a refresh leaves the stored payload alone) | verified |
| `S <sequence>\n` | The entry carries no `[record]` line; `feed._VerificationPass.verify` ignores it and so does the caller | not verified, no fault |

`<kind>` is the value of the verified envelope's `kind` field, written verbatim
after the sequence and separated from it by one space; it is the same string the
record carries. `S` carries no kind (no record was read). A kind is expected to
be a single whitespace-free token, which every kind this plant writes is.

With `--payloads`, `V` and `N` are followed immediately by the payload body:

```text
P <sequence> <payload-bytes>\n
<the envelope's "payload" object, JSON, exactly `payload-bytes` long>\n
```

The bytes are the canonical JSON of the payload (`sort_keys=True`,
`separators=(",", ":")`), so the caller's `json.loads` sees the same dict it
would have computed; `V` and `N` emit the same bytes for the same payload. `S`
never carries a body.

## Exit status

| Status | Meaning | Caller reading |
|---|---|---|
| 0 | Whole stream processed | Complete |
| 2 | The entry's `[record]` reference is not one well-formed agreeing reference, or verification failed (missing, unreadable, checksum mismatch, invalid envelope); the fault text is on stderr, identical to the Python `ValueError` text, and the results before it are on stdout | The Python pass raises the same `ValueError`; fail the pass, store nothing from the replaced or unreadable directory |
| 1 | Usage, protocol, open, read, write or sqlite error | Not a verification result; UNKNOWN |
| any other | Not part of the contract | UNKNOWN, never GREEN |

The structural faults and their texts (`feed.py`/`records.py`):

| Entry | Text |
|---|---|
| a legacy `{` control line *and* a `[record]` line | `mixed legacy JSON and immutable record reference` |
| several `[record]` lines, or a line that does not fullmatch the reference pattern, or none (reached only with a reference line present) | `missing or invalid immutable record reference` |
| the two digests in the reference disagree | `record digest mismatch or missing site context` |

## The store it writes

- `SITE/records.verified.sqlite3`, `PRAGMA journal_mode=WAL`,
  `CREATE TABLE verified (digest TEXT PRIMARY KEY, ino INTEGER, size INTEGER,
  ctime_ns INTEGER, mtime_ns INTEGER, verified_at REAL, kind TEXT)` and
  `CREATE TABLE verified_payload (digest TEXT PRIMARY KEY, payload BLOB NOT NULL)`.
  Metadata and compressed payloads are separate tables keyed by digest so
  refreshing `verified_at`/identity/kind does not rewrite the payload BLOB, which
  is inline in the same row record in a single table and would otherwise be
  rewritten with every UPDATE. A legacy single-table store (the old `verified`
  with a `payload` column) is migrated on open in one transaction: rename it to
  `verified_payload`, drop `verified_cover`, create the new `verified` table and
  copy only the metadata columns; no payload BLOBs are copied. New rows insert
  metadata and payload in one transaction, and an existing digest's payload row
  is not touched because the digest content-addresses the recorded bytes. A
  refresh of an existing metadata row therefore needs no payload bytes: the pass
  serialises and compresses a payload only for a `--payloads` reader or a digest
  with no `verified` row (an INSERT), so a refresh skips that work (measured
  2026-12-24: 24.2 -> 11.7 CPU-s on 174,490 due rows). If a payload-less refresh
  finds no metadata row at flush (the row was removed concurrently), it is
  skipped rather than inserted without a payload; the next pass verifies it
  again.
- `kind` is the verified envelope's kind, written with the row so a repeat
  reference answers without re-reading the record. An existing store gains the
  column with `ALTER TABLE ... ADD COLUMN kind TEXT`; a row written before it
  existed has `kind` NULL and **is a miss**, so the record is verified again and
  the row rewritten. A store written earlier keeps working and heals itself; no
  kind is ever guessed from a missing one.
- `payload` is the payload's canonical JSON, zlib-compressed at level 6, exactly
  the bytes `records.py` writes. Byte-identity with C zlib's output is *not*
  required and not claimed: the reader only decompresses, so interop is checked
  as "Python's `json.loads` sees the same dict" in both directions.
- A row is a hit only while all four identity fields are SQLite integers,
  `verified_at` is a SQLite number, `payload` is a BLOB, the four equal the
  record file's current `(st_ino, st_size, st_ctime_ns, st_mtime_ns)` taken by
  `lstat`/`fstatat` with no symlink follow through the records-directory fd, and
  `0 <= now - verified_at < hit_max_age(digest)` where `hit_max_age(digest)` is
  `VERIFIED_MAX_AGE * (0.5 + 0.5 * byte/255)` (6 h is the hard bound; the lower
  half spreads expiry across `[3 h, 6 h]` by the digest's first byte so one
  store-wide pass cannot come due as a single cohort). Anything else is a miss,
  never served.
- The lookup applies those rules *before* decompressing, and a verify-only pass
  never decompresses at all: a typed but corrupt blob is still a `V` there,
  exactly as `VerifiedStore.lookup(..., verify_only=True)` returns `True`.
- Writes are batched: new rows are inserted in one transaction per batch
  (`VERIFIED_FLUSH_ROWS = 500` rows) and one at the pass end. Before each
  flush, the descriptor for `SITE/records` must still be the directory the pass
  read (`records.check_pass_directory`); if it is not, exit 2 and store nothing.
  A kill between flushes leaves the store consistent and loses only unflushed
  rows, which the next pass verifies again.
- A digest referenced again inside one pass is checked against the file's
  current identity before its payload is served, so a record rewritten mid-pass
  is verified again, not served (`records.cached_payload`, the S0b rule).
- A missing, unreadable or corrupt store disables the cache for the pass; it
  never substitutes a stale payload. The directory swap check still runs.

### How a pass reads the store

- A pass starts with point lookups on `verified`'s primary key: one
  `SELECT digest, ino, size, ctime_ns, mtime_ns, verified_at, kind FROM verified
  WHERE digest=?1` per distinct digest, cached in a map keyed by the digest's 32
  raw bytes (a miss is cached too). The metadata table holds no payload, so no
  separate covering index is needed or maintained.
- After 2,048 distinct digests the pass falls back to one table scan of the
  same columns into the digest-keyed map; each later lookup is a map hit. The
  threshold is not the break-even: measured on a 194,371-row copy of the live
  store (2026-12-18), the scan costs 0.113-0.116 CPU-s, a point lookup costs
  ~5.4 us more than a map hit, and the break-even is ~21,000 distinct digests.
  Switching at 2,048 bounds the wasted point-lookup work of a long pass to
  ~11-12 ms (measured total regret ~20-25 ms including scan) while a
  one-digest pass drops from ~114 ms to ~1.4 ms. Measured (same copy, distinct
  digest entries, threshold 2,048): 1 lookup 0.0014-0.0015; 2,000 lookups
  0.0188-0.0193; 8,000 lookups 0.160-0.160 vs old scan 0.134-0.145; 20,000
  lookups 0.184-0.189 vs old 0.169-0.183. Under the earlier 16,384 threshold
  the 20,000-entry pass paid 0.255 (scan plus 16,384 point lookups), which is
  why the switch is at 2,048.
- The earlier scan-only measurement (2026-12-11, 173,945 rows, before the
  covering index): 198,283 random lookups 1.0-1.2 CPU-s versus one scan
  0.77-0.83 CPU-s, then map hits 0.07-0.08.
- A row that fails the type rule (digest not a 64-hex TEXT, an identity
  column not an INTEGER, `verified_at` not a number) is a miss for its digest
  only; it never disables the store for other rows. `kind` NULL is a miss as
  above. A SQLite read or scan error disables the cache for the pass.
- The map holds no payload. A `--payloads` reader reads that one row's blob from
  `verified_payload` on demand, so a typed but corrupt blob is a miss there and
  a `V` in a verify-only pass, exactly as above.
- Bound: the full map is 18.3 MiB of row data on a 173,945-row store and
  measured 44 MB RSS for a full role read (versus 9 MB before), inside
  `mishe-role-view`'s 204,800 KB bound; the point cache is at most 2,048
  entries (tens of KiB). A store that grows 10x grows the map 10x; the role
  view's bound is the limit that must be re-checked then.
- A row a flush writes later in the pass is refreshed in the map after the
  transaction commits (and in the point cache if that digest was looked up),
  so a repeat reference is still served, never re-read.
- A scan or point query that fails disables the cache for the pass (never a
  partial map), as a missing or corrupt store does.

## Known differences from the Python path

Both are unreachable through `records.prepare` (`allow_nan=False`, and its
records are valid JSON), and both keep the exit status:

- A record whose bytes hash to its digest but are not valid JSON: exit 2, with
  `record is not JSON: <detail>` instead of CPython's `JSONDecodeError` text.
- A record whose payload holds `NaN`/`Infinity` (Python's `json.loads` accepts
  them by default; the Rust parser refuses) or an integer above `u64::MAX`
  (the Rust parser reads it as a float). Everything up to `2^64-1` round-trips
  exactly.

## Measured target (2026-11-10, live 544 MB store)

The store lookup this program owns costs **2.53 CPU-s per cold read** in Python
today (196,301 lookups; measured 2.214 CPU-s over the store's 171,976 digests,
`artifacts/rust-plan-20261107/s0b-lookup-target.py`), of which 0.48 is the
identity `lstat`, 1.73 the one-`SELECT`-per-digest sqlite read, and 0.28 the
Python `lookup()` wrapper. Slice B's acceptance is that the whole cold
`wall show --owner genome` verification drops by at least the 2.0 CPU-s this
boundary can remove, with byte-identical output. The predecessor retired in the
same release: `records.VerifiedStore`, `lookup`, `store`, `cached_payload`,
`verified_store` and the verification half of `feed._VerificationPass`
(`feed.py:465-551`).

## Versioning and provisioning

- The version is the crate version in `Cargo.toml`. A change to the store
  schema, the output format, exit meanings or fault texts bumps the minor
  version and updates this file in the same commit.
- The store format is shared, so a format change needs both sides in one
  release. The Python reader accepts what this program writes and the other way
  round; that interop is a test, not an assumption.
- The crate has a fetched dependency graph (`rusqlite` + bundled
  `libsqlite3-sys`, plus `libc`, `serde_json`, `flate2` and `sha2`;
  plans 10.13, 10.356) and is
  **not** buildable offline from a bare checkout. The live install is therefore
  a prebuilt artifact at `$SITE/bin/mishe-records` recorded by sha256, source
  commit and contract revision in `$SITE/bin/mishe-records.install.json`; a
  mismatch is `RecordsUnknown`, never a Python fallback. Swapping is one atomic
  rename with the previous binary kept until observed.

## Differential test

`tests/test_mishe_records_verify.py` runs the binary when it resolves
(`MISHE_RECORDS_BIN`, then the site install, sha256-checked against its install
record) and skips with the reason otherwise. Checked against the live Python
path on fixture sites (2026-11-10, 11 cases green):

- identical decision lines (`V`/`N`/`S`) and byte-identical payloads for the
  same entries, cold and warm, including a digest repeated inside one pass;
- a store written by the binary is served by `records.VerifiedStore` and by a
  full `feed._VerificationPass`, with the same payloads;
- identical fault text and exit status for every structural fault, with the
  earlier decisions still on stdout: a missing record, a `[record]` line that
  does not fullmatch the pattern, a line the pass selects by `lstrip` but the
  pattern rejects as written, two reference lines, two disagreeing digests, and
  a legacy `{` line beside a reference (`mixed legacy JSON and immutable record
  reference`; the other four as their own texts above);
- a record rewritten after it was stored is verified again, not served;
- the `V`/`N` decision line names the verified record's kind, and a store row
  written without a kind (the 0.3 shape) is a miss that is rewritten with its
  kind — `tests/test_mishe_records_verify.py`;
- the records directory replaced during a pass: exit 2 with
  `records directory replaced during verification pass`, noticed at the flush
  and after the decisions that preceded it, with nothing stored from the
  replaced directory;
- killed between two flushes: the store keeps exactly the flushed rows and stays
  `PRAGMA integrity_check`-clean, and the next pass serves them (`V`) and
  verifies the unflushed record again (`N`).

