//! The shared verified-payload store, `SITE/records.verified.sqlite3`.
//!
//! Metadata (`verified`) and compressed payloads (`verified_payload`) are separate
//! tables keyed by digest, so a refresh updates a small row without rewriting the
//! payload BLOB. The WAL mode and row semantics are the ones `records.VerifiedStore`
//! keeps (`records.py:230-302`): a row is usable only while the four identity columns
//! are integers, `verified_at` is a number, the payload is a BLOB and the row is
//! younger than `VERIFIED_MAX_AGE`. A missing, unreadable or corrupt store disables the
//! cache; it never substitutes a stale payload and never fails the pass.

use rusqlite::ffi;
use rusqlite::types::ValueRef;
use rusqlite::Connection;
use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};
use std::os::raw::{c_char, c_int};
use std::time::Duration;

pub struct InsertRow {
    pub digest: String,
    pub identity: (i64, i64, i64, i64),
    pub verified_at: f64,
    /// The compressed payload BLOB for a new `verified` row; `None` for a
    /// refresh, whose UPDATE leaves `verified_payload` untouched.
    pub payload: Option<Vec<u8>>,
    /// The envelope's `kind`, carried so a repeat reference never re-reads the file.
    pub kind: String,
}

pub struct Hit {
    /// `(st_ino, st_size, st_ctime_ns, st_mtime_ns)` from the stored row.
    pub identity: (i64, i64, i64, i64),
    pub verified_at: f64,
    /// The stored blob, read only in `--payloads` mode.
    pub payload: Option<Vec<u8>>,
    /// The envelope's `kind` as stored, or `None` when the store was opened
    /// without kind decoding (the role view discards it). A row written before
    /// the column existed has no kind and is a miss, not a `None` hit.
    pub kind: Option<String>,
}

pub struct Store {
    /// The connection, kept for writes. Reads come from `rows`; `None` disables
    /// the cache for the pass, exactly as a missing or corrupt store does.
    connection: Option<Connection>,
    /// The store's index columns once a pass has looked up enough distinct
    /// digests to make one table scan cheaper than point lookups (plan 10.228).
    /// 198k random digest lookups cost ~4x this one scan (plan 10.135), and the
    /// index-only map is 18.3 MiB on a 173,945-row store, inside the role view's
    /// 204,800 KB bound (CONTRACT.md). The payload BLOB is never loaded here:
    /// reading it would add ~130 MiB and 0.4 CPU-s, and only a payload reader
    /// needs it, so `lookup` reads that one row on demand. A row is a candidate
    /// only while its four identity columns are integers, `verified_at` is a
    /// number and the kind is TEXT; `verified_at`'s age and the file identity
    /// are still checked per reference, and a row rewritten by a flush later in
    /// the pass is refreshed by `insert`.
    rows: Option<HashMap<[u8; 32], Raw, KeyHasher>>,
    /// Point-lookup results cached by digest until the pass switches to `rows`:
    /// `None` is a cached miss. Each miss must be cached too, or a pass with one
    /// new record would query the store once per reference to the same digest.
    points: HashMap<[u8; 32], Option<Raw>, KeyHasher>,
    /// Whether decoded kind strings are materialised for callers. The role view
    /// discards the kind on every decision, so its pass opens the store without
    /// it: row classification validates the column's type and UTF-8 without
    /// allocating a `Box<str>` per store row or a `String` per hit.
    want_kind: bool,
}

/// Point lookups a pass may run before one full index scan is cheaper. Measured
/// on a live store copy with 194,371 rows (2026-12-18): one scan costs
/// 0.113-0.116 CPU-s, one point lookup costs ~5.4 us extra over a map hit, so
/// point lookups win until ~21,000 distinct digests. Switching at 2,048 bounds
/// the worst case (a long pass already paid 2,048 point lookups and then scans)
/// to ~12 ms while a one-digest pass drops from ~114 ms to ~1.3 ms; see
/// CONTRACT.md "How a pass reads the store".
const POINT_LOOKUP_LIMIT: usize = 2_048;

/// One row's index columns before the type rules are applied: a 32-byte digest
/// (hex, as stored), four identity integers, `verified_at` and the kind. The
/// payload is not here: it is read per digest, only by a payload reader. The
/// struct is 64 bytes so 173k rows cost tens of MiB, not hundreds.
struct Raw {
    identity: (i64, i64, i64, i64),
    verified_at: f64,
    kind: Kind,
}

/// The `kind` column under the type rule: missing/invalid (a miss), valid text
/// decoded for a caller that asked, or valid text whose value was not
/// materialised because the pass discards it.
enum Kind {
    Missing,
    Stored(Box<str>),
    Present,
}

/// The maps key on `[u8; 32]`, a digest already derived from SHA-256: the key
/// is uniformly distributed, so the table needs only a cheap mixer, not
/// SipHash's keyed cryptographic hash (which cost 163M Ir, 3.3% of the steady
/// role read, on the 176k-row scan plus its lookups; plan 10.246). One multiply
/// per 8-byte word spreads the bytes over all 64 hash bits, and hashbrown uses
/// the high 7 bits for its control byte, so the top bits must depend on every
/// word (they do: the final rotate puts the last product's low bits up high).
type KeyHasher = BuildHasherDefault<DigestHasher>;

#[derive(Default)]
struct DigestHasher(u64);

impl Hasher for DigestHasher {
    fn write(&mut self, bytes: &[u8]) {
        // A digest key is 32 bytes; a longer write is still handled correctly,
        // just without the fixed-stride tail, so no input is ever ignored.
        let mut state = self.0;
        let mut rest = bytes;
        while rest.len() >= 8 {
            let word = u64::from_le_bytes(rest[..8].try_into().expect("eight bytes"));
            state = (state.rotate_left(5) ^ word).wrapping_mul(0x517c_c1b7_2722_0a95);
            rest = &rest[8..];
        }
        for &byte in rest {
            state = (state.rotate_left(5) ^ byte as u64).wrapping_mul(0x517c_c1b7_2722_0a95);
        }
        // Length in the state too: a short write must not collide with a
        // zero-padded longer one.
        self.0 = state ^ (bytes.len() as u64);
    }

    fn finish(&self) -> u64 {
        // The final mix: without it the low bits of the last multiply are weak.
        let state = self.0;
        (state ^ (state >> 32)).wrapping_mul(0xd6e8_feb8_6659_fd93).rotate_left(27)
    }
}

impl Store {
    pub fn open(path: &str, want_kind: bool) -> Store {
        let connection = Connection::open(path).ok().and_then(|c| {
            c.busy_timeout(Duration::from_secs(10)).ok()?;
            c.execute_batch(
                "PRAGMA journal_mode=WAL;\n\
                 CREATE TABLE IF NOT EXISTS verified (digest TEXT PRIMARY KEY, ino INTEGER, \
                 size INTEGER, ctime_ns INTEGER, mtime_ns INTEGER, verified_at REAL, kind TEXT);",
            )
            .ok()?;
            // A store written before the kind column existed keeps serving its rows; they
            // read as kind NULL, which `lookup` treats as a miss.
            if c.prepare("SELECT kind FROM verified LIMIT 0").is_err() {
                c.execute("ALTER TABLE verified ADD COLUMN kind TEXT", []).ok()?;
            }
            // Move a legacy single-table store to the split layout without copying
            // the payload BLOBs: the old table becomes `verified_payload`, a fresh
            // small `verified` metadata table is filled from it, and the redundant
            // covering index is dropped. A refresh then updates only the small
            // metadata row instead of rewriting the payload inline in the row.
            if c.prepare("SELECT payload FROM verified LIMIT 0").is_ok() {
                c.execute_batch(
                    "BEGIN IMMEDIATE;\n\
                     ALTER TABLE verified RENAME TO verified_payload;\n\
                     DROP INDEX IF EXISTS verified_cover;\n\
                     CREATE TABLE verified (digest TEXT PRIMARY KEY, ino INTEGER, \
                     size INTEGER, ctime_ns INTEGER, mtime_ns INTEGER, verified_at REAL, kind TEXT);\n\
                     INSERT INTO verified (digest, ino, size, ctime_ns, mtime_ns, verified_at, kind) \
                     SELECT digest, ino, size, ctime_ns, mtime_ns, verified_at, kind \
                     FROM verified_payload;\n\
                     COMMIT;",
                )
                .ok()?;
            }
            c.execute_batch(
                "CREATE TABLE IF NOT EXISTS verified_payload \
                 (digest TEXT PRIMARY KEY, payload BLOB NOT NULL);",
            )
            .ok()?;
            Some(c)
        });
        Store { connection, rows: None, points: HashMap::default(), want_kind }
    }

    /// One table scan fills `rows`; each later lookup is then a map hit. Used
    /// only once a pass has looked up more than `POINT_LOOKUP_LIMIT` distinct
    /// digests: below that, point lookups on the primary key cost less than
    /// scanning the whole metadata table.
    fn load(&mut self) -> Option<&HashMap<[u8; 32], Raw, KeyHasher>> {
        if self.rows.is_some() {
            return self.rows.as_ref();
        }
        // The scan runs in its own scope so a failure can disable the store
        // afterwards: a partial map is never served.
        let want_kind = self.want_kind;
        let scanned = {
            let Some(connection) = self.connection.as_ref() else {
                return None;
            };
            scan(connection, want_kind)
        };
        match scanned {
            Some(rows) => {
                self.points.clear();
                self.rows = Some(rows);
                self.rows.as_ref()
            }
            None => {
                // A scan that fails is a broken store: disable the cache for the
                // pass, exactly as a missing or corrupt store does.
                self.connection = None;
                self.points.clear();
                None
            }
        }
    }

    /// One point lookup on the metadata table's primary key. `Err` is a broken
    /// store: the caller disables the cache for the pass. A malformed matching
    /// row is `Ok(None)`, a miss for this digest only.
    fn point(&self, digest: &str) -> Result<Option<Raw>, ()> {
        let connection = self.connection.as_ref().ok_or(())?;
        let mut statement = connection
            .prepare_cached(
                "SELECT digest, ino, size, ctime_ns, mtime_ns, verified_at, kind \
                 FROM verified WHERE digest=?1",
            )
            .map_err(|_| ())?;
        let mut query = statement.query([digest]).map_err(|_| ())?;
        let want_kind = self.want_kind;
        match query.next().map_err(|_| ())? {
            Some(row) => Ok(classify(row, want_kind).map_err(|_| ())?.map(|(_, raw)| raw)),
            None => Ok(None),
        }
    }

    /// Whether a valid metadata row exists for this digest, regardless of its
    /// age or identity: the caller uses this to decide whether a full
    /// verification will INSERT a new row (needs a payload) or UPDATE an
    /// existing one (keeps the stored payload BLOB untouched).
    pub fn has_row(&mut self, digest: &str) -> bool {
        let Ok(key) = key(digest.as_bytes()) else {
            return false;
        };
        self.row(digest, &key).is_some()
    }

    /// The row for one digest: cached point result first, then one point query,
    /// then (past the measured break-even) one full index scan.
    fn row(&mut self, digest: &str, key: &[u8; 32]) -> Option<&Raw> {
        if self.connection.is_none() {
            return None;
        }
        if self.rows.is_none() {
            if !self.points.contains_key(key) {
                if self.points.len() >= POINT_LOOKUP_LIMIT {
                    return self.load()?.get(key);
                }
                match self.point(digest) {
                    Ok(raw) => {
                        self.points.insert(*key, raw);
                    }
                    Err(()) => {
                        self.connection = None;
                        self.points.clear();
                        return None;
                    }
                }
            }
            return self.points.get(key).and_then(|raw| raw.as_ref());
        }
        self.rows.as_ref()?.get(key)
    }

    pub fn lookup(&mut self, digest: &str, want_payload: bool) -> Option<Hit> {
        let key = key(digest.as_bytes()).ok()?;
        let row = self.row(digest, &key)?;
        let identity = row.identity;
        let verified_at = row.verified_at;
        let kind = match &row.kind {
            Kind::Missing => return None,
            Kind::Stored(text) => Some(text.to_string()),
            Kind::Present => None,
        };
        let payload = if want_payload {
            // Only a payload reader pays for the blob: one indexed row read, and
            // a non-BLOB payload is a miss exactly as the full-row query's
            // `typeof(payload)='blob'` check was.
            let connection = self.connection.as_ref()?;
            let mut statement = connection
                .prepare_cached("SELECT payload FROM verified_payload WHERE digest=?1")
                .ok()?;
            match statement.query_row([digest], |row| row.get_ref(0).map(|value| match value {
                ValueRef::Blob(bytes) => Some(bytes.to_vec()),
                _ => None,
            })) {
                Ok(Some(blob)) => Some(blob),
                _ => return None,
            }
        } else {
            Some(Vec::new())
        };
        Some(Hit { identity, verified_at, payload, kind })
    }

    /// `records.VerifiedStore.store`: one transaction per batch. A digest already
    /// in the metadata table is refreshed in place; its payload row is untouched
    /// because the digest content-addresses the recorded bytes. A new digest
    /// inserts both rows in the same transaction.
    pub fn insert(&mut self, rows: &[InsertRow]) {
        if rows.is_empty() {
            return;
        }
        let Some(connection) = self.connection.as_mut() else {
            return;
        };
        let mut applied = vec![true; rows.len()];
        let written = (|| -> rusqlite::Result<()> {
            let transaction = connection.transaction()?;
            {
                let mut update = transaction.prepare_cached(
                    "UPDATE verified SET ino=?2, size=?3, ctime_ns=?4, mtime_ns=?5, \
                     verified_at=?6, kind=?7 WHERE digest=?1",
                )?;
                let mut insert_meta = transaction.prepare_cached(
                    "INSERT INTO verified \
                     (digest, ino, size, ctime_ns, mtime_ns, verified_at, kind) \
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
                )?;
                let mut insert_payload = transaction.prepare_cached(
                    "INSERT OR REPLACE INTO verified_payload (digest, payload) \
                     VALUES (?1, ?2)",
                )?;
                for (index, row) in rows.iter().enumerate() {
                    let updated = update.execute(rusqlite::params![
                        row.digest,
                        row.identity.0,
                        row.identity.1,
                        row.identity.2,
                        row.identity.3,
                        row.verified_at,
                        row.kind,
                    ])?;
                    if updated == 0 {
                        // No row to update: the digest is new. A row whose
                        // payload was skipped because its metadata row was
                        // present here was removed concurrently; leaving the
                        // store as it was makes the next pass reverify it.
                        let Some(payload) = &row.payload else {
                            applied[index] = false;
                            continue;
                        };
                        insert_meta.execute(rusqlite::params![
                            row.digest,
                            row.identity.0,
                            row.identity.1,
                            row.identity.2,
                            row.identity.3,
                            row.verified_at,
                            row.kind,
                        ])?;
                        insert_payload.execute(rusqlite::params![row.digest, payload])?;
                    }
                }
            }
            transaction.commit()
        })();
        if written.is_err() {
            self.connection = None;
            self.rows = None;
            self.points.clear();
            return;
        }
        // The cache is the read path: a committed row must be visible to a later
        // reference in this pass, or the pass re-verifies what it just stored.
        if let Some(index) = self.rows.as_mut() {
            for (position, row) in rows.iter().enumerate() {
                if !applied[position] {
                    continue;
                }
                let Ok(digest) = key(row.digest.as_bytes()) else {
                    continue;
                };
                index.insert(
                    digest,
                    Raw {
                        identity: row.identity,
                        verified_at: row.verified_at,
                        kind: if self.want_kind {
                            Kind::Stored(Box::from(row.kind.as_str()))
                        } else {
                            Kind::Present
                        },
                    },
                );
            }
        } else {
            for (position, row) in rows.iter().enumerate() {
                if !applied[position] {
                    continue;
                }
                let Ok(digest) = key(row.digest.as_bytes()) else {
                    continue;
                };
                // Only refresh digests this pass already looked up; an unseen
                // digest is answered by the next point query from the store.
                if let Some(slot) = self.points.get_mut(&digest) {
                    *slot = Some(Raw {
                        identity: row.identity,
                        verified_at: row.verified_at,
                        kind: if self.want_kind {
                            Kind::Stored(Box::from(row.kind.as_str()))
                        } else {
                            Kind::Present
                        },
                    });
                }
            }
        }
    }
}

/// One row's digest key and index columns under the store's type rule: the
/// digest is a 64-character hex TEXT, the four identity columns are SQLite
/// INTEGERs, `verified_at` is a number and `kind` is TEXT (anything else means
/// no kind, a miss). `None` is a row that fails the rule, a miss for that
/// digest; a SQLite read error stays `Err` and disables the cache.
fn classify(row: &rusqlite::Row<'_>, want_kind: bool) -> rusqlite::Result<Option<([u8; 32], Raw)>> {
    let digest = match row.get_ref(0)? {
        ValueRef::Text(bytes) => bytes,
        _ => return Ok(None),
    };
    let Ok(key) = key(digest) else {
        return Ok(None);
    };
    let (Some(ino), Some(size), Some(ctime_ns), Some(mtime_ns)) = (
        int_col(row.get_ref(1)?),
        int_col(row.get_ref(2)?),
        int_col(row.get_ref(3)?),
        int_col(row.get_ref(4)?),
    ) else {
        return Ok(None);
    };
    let Some(verified_at) = number_col(row.get_ref(5)?) else {
        return Ok(None);
    };
    let kind = match row.get_ref(6)? {
        ValueRef::Text(bytes) => match std::str::from_utf8(bytes) {
            Ok(text) if want_kind => Kind::Stored(Box::from(text)),
            Ok(_) => Kind::Present,
            Err(_) => Kind::Missing,
        },
        _ => Kind::Missing,
    };
    Ok(Some((
        key,
        Raw { identity: (ino, size, ctime_ns, mtime_ns), verified_at, kind },
    )))
}

/// One table scan read directly from `sqlite3_stmt`: every column's storage
/// class is read once and only its matching typed getter is called, the same
/// order of calls `rusqlite`'s `Row::get_ref` makes on the point path. `None`
/// is a prepare or step error (the caller disables the cache); a row that
/// fails the type rule is skipped.
fn scan(connection: &Connection, want_kind: bool) -> Option<HashMap<[u8; 32], Raw, KeyHasher>> {
    struct Statement(*mut ffi::sqlite3_stmt);
    impl Drop for Statement {
        fn drop(&mut self) {
            unsafe { ffi::sqlite3_finalize(self.0) };
        }
    }
    let sql = b"SELECT digest, ino, size, ctime_ns, mtime_ns, verified_at, kind \
                FROM verified\0";
    let mut raw: *mut ffi::sqlite3_stmt = std::ptr::null_mut();
    let rc = unsafe {
        ffi::sqlite3_prepare_v2(
            connection.handle(),
            sql.as_ptr().cast::<c_char>(),
            -1,
            &mut raw,
            std::ptr::null_mut(),
        )
    };
    if rc != ffi::SQLITE_OK || raw.is_null() {
        if !raw.is_null() {
            unsafe { ffi::sqlite3_finalize(raw) };
        }
        return None;
    }
    let statement = Statement(raw);
    let mut rows: HashMap<[u8; 32], Raw, KeyHasher> = HashMap::default();
    loop {
        let rc = unsafe { ffi::sqlite3_step(statement.0) };
        if rc == ffi::SQLITE_DONE {
            return Some(rows);
        }
        if rc != ffi::SQLITE_ROW {
            return None;
        }
        // A row that fails the type rule is a miss for its digest, not a
        // store-wide fault (CONTRACT.md): skip it and keep serving the other
        // rows, exactly as point lookups do.
        if let Some((digest, value)) = unsafe { classify_raw(statement.0, want_kind) } {
            rows.insert(digest, value);
        }
    }
}

/// `classify` over a raw statement row. Each column's `sqlite3_value` is
/// fetched once: `sqlite3_column_*` re-enters columnMem (locking the
/// connection mutex and checking bounds) on every call, while the value
/// accessors read the same slot directly and stay valid until the next step.
/// The accessor order matches `classify`: read the storage class, then only
/// the getter for a matching class, so no column is converted by a read it
/// does not pass.
unsafe fn classify_raw(statement: *mut ffi::sqlite3_stmt, want_kind: bool) -> Option<([u8; 32], Raw)> {
    let value = |index: c_int| unsafe { ffi::sqlite3_column_value(statement, index) };
    let value_type = |value: *mut ffi::sqlite3_value| unsafe { ffi::sqlite3_value_type(value) };
    let digest_value = value(0);
    if digest_value.is_null() || value_type(digest_value) != ffi::SQLITE_TEXT {
        return None;
    }
    let digest_ptr = unsafe { ffi::sqlite3_value_text(digest_value) };
    let digest_len = unsafe { ffi::sqlite3_value_bytes(digest_value) };
    if digest_ptr.is_null() || digest_len < 0 {
        return None;
    }
    let digest = unsafe { std::slice::from_raw_parts(digest_ptr, digest_len as usize) };
    let key = key(digest).ok()?;
    let mut identity = [0i64; 4];
    for (offset, slot) in identity.iter_mut().enumerate() {
        let column = value(1 + offset as c_int);
        if column.is_null() || value_type(column) != ffi::SQLITE_INTEGER {
            return None;
        }
        *slot = unsafe { ffi::sqlite3_value_int64(column) };
    }
    let verified = value(5);
    if verified.is_null() {
        return None;
    }
    let verified_at = match value_type(verified) {
        ffi::SQLITE_INTEGER => (unsafe { ffi::sqlite3_value_int64(verified) }) as f64,
        ffi::SQLITE_FLOAT => unsafe { ffi::sqlite3_value_double(verified) },
        _ => return None,
    };
    let kind_value = value(6);
    let kind = if !kind_value.is_null() && value_type(kind_value) == ffi::SQLITE_TEXT {
        let ptr = unsafe { ffi::sqlite3_value_text(kind_value) };
        let len = unsafe { ffi::sqlite3_value_bytes(kind_value) };
        if ptr.is_null() || len < 0 {
            Kind::Missing
        } else {
            let bytes = unsafe { std::slice::from_raw_parts(ptr, len as usize) };
            match std::str::from_utf8(bytes) {
                Ok(text) if want_kind => Kind::Stored(Box::from(text)),
                Ok(_) => Kind::Present,
                Err(_) => Kind::Missing,
            }
        }
    } else {
        Kind::Missing
    };
    Some((
        key,
        Raw {
            identity: (identity[0], identity[1], identity[2], identity[3]),
            verified_at,
            kind,
        },
    ))
}

/// A column that must be a SQLite INTEGER, as `type(value) is int` requires.
fn int_col(value: ValueRef<'_>) -> Option<i64> {
    match value {
        ValueRef::Integer(number) => Some(number),
        _ => None,
    }
}

/// A column that must be an SQLite number, as `type(row[4]) in (int, float)` requires.
fn number_col(value: ValueRef<'_>) -> Option<f64> {
    match value {
        ValueRef::Integer(number) => Some(number as f64),
        ValueRef::Real(number) => Some(number),
        _ => None,
    }
}

/// The 32-byte key of a digest as stored: the raw bytes of a 64-character hex
/// string. Anything else is not a digest the store can match, exactly as a
/// non-TEXT key never matched the `digest=?1` query.
fn key(text: &[u8]) -> Result<[u8; 32], ()> {
    if text.len() != 64 {
        return Err(());
    }
    #[cfg(target_arch = "x86_64")]
    {
        if std::is_x86_feature_detected!("avx2") {
            return unsafe { key_avx2(text) };
        }
    }
    key_scalar(text)
}

/// 32 hexadecimal characters decoded in a register: validate `[0-9A-Fa-f]`,
/// turn each into its nibble, then `maddubs` pairs `(hi, lo)` into
/// `hi * 16 + lo` and pack 16-bit lanes back to bytes. Same accept/reject set
/// and output as the scalar PAIR table below.
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn key_avx2(text: &[u8]) -> Result<[u8; 32], ()> {
    use std::arch::x86_64::*;
    let mut out = [0u8; 32];
    let ptr = text.as_ptr();
    let coeff = _mm256_set1_epi16(0x0110);
    for block in 0..2usize {
        let v = _mm256_loadu_si256(ptr.add(block * 32) as *const __m256i);
        let digit = _mm256_and_si256(
            _mm256_cmpgt_epi8(v, _mm256_set1_epi8(0x2f)),
            _mm256_cmpgt_epi8(_mm256_set1_epi8(0x3a), v),
        );
        let lower = _mm256_and_si256(
            _mm256_cmpgt_epi8(v, _mm256_set1_epi8(0x60)),
            _mm256_cmpgt_epi8(_mm256_set1_epi8(0x67), v),
        );
        let upper = _mm256_and_si256(
            _mm256_cmpgt_epi8(v, _mm256_set1_epi8(0x40)),
            _mm256_cmpgt_epi8(_mm256_set1_epi8(0x47), v),
        );
        let valid = _mm256_or_si256(digit, _mm256_or_si256(lower, upper));
        if _mm256_movemask_epi8(valid) != -1 {
            return Err(());
        }
        let digit_nib = _mm256_sub_epi8(v, _mm256_set1_epi8(0x30));
        let alpha = _mm256_cmpgt_epi8(v, _mm256_set1_epi8(0x39));
        let lower_v = _mm256_or_si256(v, _mm256_set1_epi8(0x20));
        let alpha_nib = _mm256_sub_epi8(lower_v, _mm256_set1_epi8(0x57));
        let nib = _mm256_blendv_epi8(digit_nib, alpha_nib, alpha);
        let pairs = _mm256_maddubs_epi16(nib, coeff);
        let lo = _mm256_castsi256_si128(pairs);
        let hi = _mm256_extracti128_si256(pairs, 1);
        let packed = _mm_packus_epi16(lo, hi);
        _mm_storeu_si128(out.as_mut_ptr().add(block * 16) as *mut __m128i, packed);
    }
    Ok(out)
}

fn key_scalar(text: &[u8]) -> Result<[u8; 32], ()> {
    let text: &[u8; 64] = text.try_into().map_err(|_| ())?;
    let mut out = [0u8; 32];
    // One load per character pair: PAIR gives the byte, or 0x100 for a pair
    // holding any non-hex character, so one accumulator rejects the digest.
    let mut bad = 0u16;
    for (i, slot) in out.iter_mut().enumerate() {
        let value = PAIR[(text[2 * i] as usize) << 8 | text[2 * i + 1] as usize];
        bad |= value;
        *slot = value as u8;
    }
    if bad & 0x100 != 0 {
        return Err(());
    }
    Ok(out)
}

/// `HEX[high] << 4 | HEX[low]` for every byte pair; 0x100 where either byte is
/// not a hex digit. 128 KiB, built once at compile time.
const PAIR: [u16; 65536] = {
    let mut table = [0u16; 65536];
    let mut pair = 0usize;
    while pair < 65536 {
        let high = HEX[pair >> 8];
        let low = HEX[pair & 0xff];
        table[pair] = if (high | low) & 0xf0 != 0 {
            0x100
        } else {
            ((high << 4) | low) as u16
        };
        pair += 1;
    }
    table
};

/// One hex digit as 0-15, uppercase or lowercase, or 0xff for any other byte:
/// `char::to_digit(16)`'s rule without a per-byte match at each call site.
const HEX: [u8; 256] = {
    let mut table = [0xffu8; 256];
    let mut byte = 0usize;
    while byte < 256 {
        table[byte] = match byte as u8 {
            b'0'..=b'9' => byte as u8 - b'0',
            b'a'..=b'f' => byte as u8 - b'a' + 10,
            b'A'..=b'F' => byte as u8 - b'A' + 10,
            _ => 0xff,
        };
        byte += 1;
    }
    table
};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lookups_switch_from_point_to_scan_at_the_limit_and_still_agree() {
        let path = std::env::temp_dir()
            .join(format!("mishe-records-store-switch-{}.sqlite3", std::process::id()));
        let _ = std::fs::remove_file(&path);
        let path_str = path.to_str().unwrap().to_string();
        let mut store = Store::open(&path_str, true);
        let digest = "ab".repeat(32);
        store.insert(&[InsertRow {
            digest: digest.clone(),
            identity: (1, 2, 3, 4),
            verified_at: 100.0,
            payload: Some(vec![1]),
            kind: "probe".to_string(),
        }]);
        let hit = store.lookup(&digest, false).expect("point lookup hit");
        assert_eq!((hit.identity, hit.kind.as_deref()), ((1, 2, 3, 4), Some("probe")));
        // Fill the point cache to the switch, then a new digest forces one scan.
        for i in 0..POINT_LOOKUP_LIMIT {
            let mut key = [0u8; 32];
            key[..4].copy_from_slice(&(i as u32).to_be_bytes());
            store.points.entry(key).or_insert(None);
        }
        let absent = "cd".repeat(32);
        assert!(store.lookup(&absent, false).is_none());
        assert!(store.rows.is_some(), "the limit switches to the one table scan");
        let hit = store.lookup(&digest, false).expect("scan lookup hit");
        assert_eq!((hit.identity, hit.kind.as_deref()), ((1, 2, 3, 4), Some("probe")));
        let _ = std::fs::remove_file(&path);
    }

    /// A refresh row carried without a payload updates the metadata and leaves
    /// the existing payload BLOB untouched; a row without a payload and without
    /// an existing metadata row is skipped rather than inserted without a BLOB.
    #[test]
    fn refresh_without_payload_keeps_the_stored_blob_and_never_inserts_an_orphan() {
        let path = std::env::temp_dir()
            .join(format!("mishe-records-store-refresh-{}.sqlite3", std::process::id()));
        let _ = std::fs::remove_file(&path);
        let path_str = path.to_str().unwrap().to_string();
        let mut store = Store::open(&path_str, true);
        let digest = "ab".repeat(32);
        store.insert(&[InsertRow {
            digest: digest.clone(),
            identity: (1, 2, 3, 4),
            verified_at: 100.0,
            payload: Some(vec![1, 2, 3]),
            kind: "probe".to_string(),
        }]);
        assert!(store.has_row(&digest));
        assert_eq!(store.lookup(&digest, true).unwrap().payload, Some(vec![1, 2, 3]));
        store.insert(&[InsertRow {
            digest: digest.clone(),
            identity: (1, 2, 3, 5),
            verified_at: 200.0,
            payload: None,
            kind: "probe".to_string(),
        }]);
        let hit = store.lookup(&digest, true).expect("refreshed hit");
        assert_eq!((hit.identity, hit.verified_at), ((1, 2, 3, 5), 200.0));
        assert_eq!(hit.payload, Some(vec![1, 2, 3]), "stored blob untouched");
        let absent = "cd".repeat(32);
        assert!(!store.has_row(&absent));
        store.insert(&[InsertRow {
            digest: absent.clone(),
            identity: (5, 6, 7, 8),
            verified_at: 300.0,
            payload: None,
            kind: "probe".to_string(),
        }]);
        assert!(store.lookup(&absent, false).is_none(), "no orphan metadata row");
        assert!(!store.has_row(&absent));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn kindless_store_matches_kind_store_and_keeps_the_type_rule() {
        let path = std::env::temp_dir()
            .join(format!("mishe-records-store-kindless-{}.sqlite3", std::process::id()));
        let _ = std::fs::remove_file(&path);
        let path_str = path.to_str().unwrap().to_string();
        let mut kindless = Store::open(&path_str, false);
        let digest = "ab".repeat(32);
        kindless.insert(&[InsertRow {
            digest: digest.clone(),
            identity: (1, 2, 3, 4),
            verified_at: 100.0,
            payload: Some(vec![1]),
            kind: "probe".to_string(),
        }]);
        let hit = kindless.lookup(&digest, false).expect("kindless point hit");
        assert_eq!((hit.identity, hit.verified_at, hit.kind), ((1, 2, 3, 4), 100.0, None));
        // A row with no kind is still a miss, exactly as the typed store treats it.
        let absent_kind = "cd".repeat(32);
        let connection = Connection::open(&path_str).unwrap();
        connection
            .execute(
                "INSERT INTO verified (digest, ino, size, ctime_ns, mtime_ns, verified_at, kind) \
                 VALUES (?1, 1, 2, 3, 4, 100.0, NULL)",
                [&absent_kind],
            )
            .unwrap();
        assert!(kindless.lookup(&absent_kind, false).is_none());
        // The scan path obeys the same rule once the point cache switches over.
        for i in 0..POINT_LOOKUP_LIMIT {
            let mut key = [0u8; 32];
            key[..4].copy_from_slice(&(i as u32).to_be_bytes());
            kindless.points.entry(key).or_insert(None);
        }
        assert!(kindless.lookup(&absent_kind, false).is_none());
        let hit = kindless.lookup(&digest, false).expect("kindless scan hit");
        assert_eq!((hit.identity, hit.kind), ((1, 2, 3, 4), None));
        // A typed store over the same file still returns the stored kind.
        let mut typed = Store::open(&path_str, true);
        let hit = typed.lookup(&digest, false).expect("typed hit");
        assert_eq!(hit.kind.as_deref(), Some("probe"));
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn key_decodes_valid_hex_and_rejects_every_other_byte() {
        // The oracle is the per-byte match the table replaced.
        fn oracle(text: &[u8]) -> Result<[u8; 32], ()> {
            fn nibble(byte: u8) -> Result<u8, ()> {
                match byte {
                    b'0'..=b'9' => Ok(byte - b'0'),
                    b'a'..=b'f' => Ok(byte - b'a' + 10),
                    b'A'..=b'F' => Ok(byte - b'A' + 10),
                    _ => Err(()),
                }
            }
            if text.len() != 64 {
                return Err(());
            }
            let mut out = [0u8; 32];
            for (slot, pair) in out.iter_mut().zip(text.chunks_exact(2)) {
                *slot = nibble(pair[0])? << 4 | nibble(pair[1])?;
            }
            Ok(out)
        }
        let mixed = "0123456789abcdefABCDEF".repeat(3);
        let valid = &mixed.as_bytes()[..64];
        assert_eq!(key(valid), oracle(valid));
        assert!(key(valid).is_ok());
        for pos in 0..valid.len() {
            let mut changed = valid.to_vec();
            changed[pos] = b'g';
            assert_eq!(key(&changed), oracle(&changed), "position {pos}");
            assert!(key(&changed).is_err());
        }
        // Every byte value in one position must agree with the oracle.
        for value in 0..=255u8 {
            let mut changed = valid.to_vec();
            changed[17] = value;
            assert_eq!(key(&changed), oracle(&changed), "byte {value}");
        }
        for len in 0..valid.len() {
            assert_eq!(key(&valid[..len]), oracle(&valid[..len]));
            assert!(key(&valid[..len]).is_err());
        }
        assert_eq!(
            key(valid),
            Ok([
                0x01, 0x23, 0x45, 0x67, 0x89, 0xab, 0xcd, 0xef, 0xab, 0xcd, 0xef, 0x01,
                0x23, 0x45, 0x67, 0x89, 0xab, 0xcd, 0xef, 0xab, 0xcd, 0xef, 0x01, 0x23,
                0x45, 0x67, 0x89, 0xab, 0xcd, 0xef, 0xab, 0xcd,
            ])
        );
    }

    #[test]
    fn raw_scan_matches_safe_reader_on_the_type_rule() {
        let path = std::env::temp_dir().join(format!(
            "mishe-records-store-raw-{}.sqlite3",
            std::process::id()
        ));
        let _ = std::fs::remove_file(&path);
        let path_str = path.to_str().unwrap().to_string();
        drop(Store::open(&path_str, true));
        let connection = Connection::open(&path_str).unwrap();
        let insert = "INSERT INTO verified \
                      (digest, ino, size, ctime_ns, mtime_ns, verified_at, kind) \
                      VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)";
        let good1 = "ab".repeat(32);
        let good2 = "cd".repeat(32);
        let invalid_kind = "ef".repeat(32);
        let empty_kind = "12".repeat(32);
        let real_ino = "01".repeat(32);
        let text_ino = "02".repeat(32);
        let null_ino = "03".repeat(32);
        let text_time = "04".repeat(32);
        let short = "a".repeat(63);
        let nonhex = "g".repeat(64);
        let blob_kind = "05".repeat(32);
        // Fully valid: REAL verified_at, stored kind.
        connection
            .execute(
                insert,
                rusqlite::params![good1, 1i64, 2i64, 3i64, 4i64, 100.5f64, "probe"],
            )
            .unwrap();
        // Extreme integers and NULL kind (a miss, but a row the type rule reaches).
        connection
            .execute(
                insert,
                rusqlite::params![
                    good2,
                    -1i64,
                    i64::MAX,
                    i64::MIN,
                    0i64,
                    100i64,
                    Option::<&str>::None
                ],
            )
            .unwrap();
        // Invalid UTF-8 in a TEXT kind column: type-valid, a miss.
        connection
            .execute(
                "INSERT INTO verified \
                 (digest, ino, size, ctime_ns, mtime_ns, verified_at, kind) \
                 VALUES (?1, 10, 11, 12, 13, 1.5, CAST(x'80' AS TEXT))",
                [invalid_kind.as_str()],
            )
            .unwrap();
        // Valid UTF-8 empty kind.
        connection
            .execute(
                insert,
                rusqlite::params![empty_kind, 1i64, 2i64, 3i64, 4i64, 0.0f64, ""],
            )
            .unwrap();
        // A REAL in an INTEGER identity column is a miss.
        connection
            .execute(
                insert,
                rusqlite::params![real_ino, 1.5f64, 2i64, 3i64, 4i64, 0.0f64, "k"],
            )
            .unwrap();
        // A TEXT in an INTEGER identity column ("abc" stays TEXT under affinity).
        connection
            .execute(
                insert,
                rusqlite::params![text_ino, "abc", 2i64, 3i64, 4i64, 0.0f64, "k"],
            )
            .unwrap();
        // NULL identity.
        connection
            .execute(
                insert,
                rusqlite::params![null_ino, Option::<i64>::None, 2i64, 3i64, 4i64, 0.0f64, "k"],
            )
            .unwrap();
        // TEXT verified_at ("nope" stays TEXT under REAL affinity).
        connection
            .execute(
                insert,
                rusqlite::params![text_time, 1i64, 2i64, 3i64, 4i64, "nope", "k"],
            )
            .unwrap();
        // Wrong-length and non-hex digests.
        connection
            .execute(
                insert,
                rusqlite::params![short, 1i64, 2i64, 3i64, 4i64, 0.0f64, "k"],
            )
            .unwrap();
        connection
            .execute(
                insert,
                rusqlite::params![nonhex, 1i64, 2i64, 3i64, 4i64, 0.0f64, "k"],
            )
            .unwrap();
        // A BLOB kind is not TEXT, so it is a miss but still reaches the map.
        connection
            .execute(
                insert,
                rusqlite::params![blob_kind, 1i64, 2i64, 3i64, 4i64, 0.0f64, vec![0x80u8]],
            )
            .unwrap();
        // Rows with a non-TEXT digest: BLOB and NULL.
        connection
            .execute(
                "INSERT INTO verified \
                 (digest, ino, size, ctime_ns, mtime_ns, verified_at, kind) \
                 VALUES (x'00', 1, 2, 3, 4, 5.0, 'k')",
                [],
            )
            .unwrap();
        connection
            .execute(
                "INSERT INTO verified \
                 (digest, ino, size, ctime_ns, mtime_ns, verified_at, kind) \
                 VALUES (NULL, 1, 2, 3, 4, 5.0, 'k')",
                [],
            )
            .unwrap();
        drop(connection);

        let digests = [
            &good1,
            &good2,
            &invalid_kind,
            &empty_kind,
            &real_ino,
            &text_ino,
            &null_ino,
            &text_time,
            &short,
            &nonhex,
            &blob_kind,
        ];
        let outcome = |store: &mut Store, digest: &str| {
            store
                .lookup(digest, false)
                .map(|hit| (hit.identity, hit.verified_at.to_bits(), hit.kind))
        };
        for want_kind in [true, false] {
            // Point path: the safe `classify` over each digest.
            let mut point = Store::open(&path_str, want_kind);
            let before: Vec<_> =
                digests.iter().map(|d| outcome(&mut point, d.as_str())).collect();
            // Force the scan path, then read the same digests through it.
            for i in 0..POINT_LOOKUP_LIMIT {
                let mut dummy = [0u8; 32];
                dummy[..8].copy_from_slice(&(i as u64).to_be_bytes());
                point.points.entry(dummy).or_insert(None);
            }
            let absent = "ff".repeat(32);
            assert!(point.lookup(&absent, false).is_none());
            assert!(point.rows.is_some(), "the limit switches to the scan");
            let after: Vec<_> =
                digests.iter().map(|d| outcome(&mut point, d.as_str())).collect();
            assert_eq!(before, after, "point vs scan, want_kind={want_kind}");
            // The map holds every valid-digest row that passes the identity and
            // verified_at rules: five, including the kind misses.
            let rows = point.rows.as_ref().unwrap();
            assert_eq!(rows.len(), 5, "want_kind={want_kind}");
            let kind_of = |digest: &str| &rows[&key(digest.as_bytes()).unwrap()].kind;
            if want_kind {
                assert!(matches!(kind_of(&good1), Kind::Stored(text) if &**text == "probe"));
                assert!(matches!(kind_of(&empty_kind), Kind::Stored(text) if text.is_empty()));
            } else {
                assert!(matches!(kind_of(&good1), Kind::Present));
                assert!(matches!(kind_of(&empty_kind), Kind::Present));
            }
            assert!(matches!(kind_of(&good2), Kind::Missing));
            assert!(matches!(kind_of(&invalid_kind), Kind::Missing));
            assert!(matches!(kind_of(&blob_kind), Kind::Missing));
        }
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn legacy_store_migrates_and_refresh_leaves_the_payload_row_alone() {
        let path = std::env::temp_dir()
            .join(format!("mishe-records-store-migrate-{}.sqlite3", std::process::id()));
        let _ = std::fs::remove_file(&path);
        let path_str = path.to_str().unwrap().to_string();
        let digest = "ab".repeat(32);
        {
            let connection = Connection::open(&path_str).unwrap();
            connection
                .execute_batch(
                    "CREATE TABLE verified (digest TEXT PRIMARY KEY, ino INTEGER, \
                     size INTEGER, ctime_ns INTEGER, mtime_ns INTEGER, verified_at REAL, \
                     payload BLOB NOT NULL, kind TEXT); \
                     CREATE INDEX verified_cover ON verified \
                     (digest, ino, size, ctime_ns, mtime_ns, verified_at, kind);",
                )
                .unwrap();
            connection
                .execute(
                    "INSERT INTO verified \
                     (digest, ino, size, ctime_ns, mtime_ns, verified_at, payload, kind) \
                     VALUES (?1, 1, 2, 3, 4, 100.0, x'deadbeef', 'probe')",
                    [&digest],
                )
                .unwrap();
        }
        let mut store = Store::open(&path_str, true);
        let hit = store.lookup(&digest, true).expect("migrated hit");
        assert_eq!((hit.identity, hit.kind.as_deref()), ((1, 2, 3, 4), Some("probe")));
        assert_eq!(hit.payload.as_deref(), Some(&[0xde, 0xad, 0xbe, 0xefu8][..]));
        {
            let connection = Connection::open(&path_str).unwrap();
            let columns: Vec<String> = connection
                .prepare("PRAGMA table_info(verified)")
                .unwrap()
                .query_map([], |row| row.get::<_, String>(1))
                .unwrap()
                .map(|row| row.unwrap())
                .collect();
            assert!(!columns.iter().any(|name| name == "payload"));
            let cover: i64 = connection
                .query_row(
                    "SELECT count(*) FROM sqlite_master WHERE type='index' AND name='verified_cover'",
                    [],
                    |row| row.get(0),
                )
                .unwrap();
            assert_eq!(cover, 0);
            connection
                .execute_batch(
                    "CREATE TABLE payload_writes (n); \
                     CREATE TRIGGER count_payload AFTER INSERT ON verified_payload \
                     BEGIN INSERT INTO payload_writes VALUES (1); END;",
                )
                .unwrap();
        }
        // Refreshing an existing digest updates only the metadata row.
        store.insert(&[InsertRow {
            digest: digest.clone(),
            identity: (9, 8, 7, 6),
            verified_at: 200.0,
            payload: Some(vec![0xde, 0xad, 0xbe, 0xef]),
            kind: "probe".to_string(),
        }]);
        let hit = store.lookup(&digest, true).expect("refresh hit");
        assert_eq!((hit.identity, hit.verified_at), ((9, 8, 7, 6), 200.0));
        assert_eq!(hit.payload.as_deref(), Some(&[0xde, 0xad, 0xbe, 0xefu8][..]));
        {
            let connection = Connection::open(&path_str).unwrap();
            let writes: i64 = connection
                .query_row("SELECT count(*) FROM payload_writes", [], |row| row.get(0))
                .unwrap();
            assert_eq!(writes, 0, "refresh must not rewrite the payload row");
        }
        // A new digest inserts both its metadata and its payload.
        let new_digest = "cd".repeat(32);
        store.insert(&[InsertRow {
            digest: new_digest.clone(),
            identity: (10, 11, 12, 13),
            verified_at: 300.0,
            payload: Some(vec![1, 2, 3]),
            kind: "other".to_string(),
        }]);
        let hit = store.lookup(&new_digest, true).expect("new digest hit");
        assert_eq!(hit.payload.as_deref(), Some(&[1u8, 2, 3][..]));
        {
            let connection = Connection::open(&path_str).unwrap();
            let writes: i64 = connection
                .query_row("SELECT count(*) FROM payload_writes", [], |row| row.get(0))
                .unwrap();
            assert_eq!(writes, 1, "new digest writes one payload row");
        }
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn digest_hasher_spreads_every_word_and_length() {
        let hash = |bytes: &[u8]| {
            let mut hasher = DigestHasher::default();
            hasher.write(bytes);
            hasher.finish()
        };
        let base = [7u8; 32];
        // A change in any 8-byte word, including the last, moves the hash: the
        // rotate/multiply chain must not leave a word unread.
        for word in 0..4 {
            let mut changed = base;
            changed[word * 8 + 3] ^= 1;
            assert_ne!(hash(&base), hash(&changed), "word {word} ignored");
        }
        // Length is part of the hash: a prefix is not a zero-padded extension.
        assert_ne!(hash(&base[..24]), hash(&base));
        // The high bits (hashbrown's control byte) depend on the last word, not
        // only the low bits of the first.
        let top = |bytes: &[u8]| hash(bytes) >> 57;
        let mut last = base;
        last[31] ^= 0x80;
        assert_ne!(top(&base), top(&last));
    }
}
