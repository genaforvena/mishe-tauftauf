//! The shared verified-payload store, `SITE/records.verified.sqlite3`.
//!
//! The table, its WAL mode and its row semantics are the ones `records.VerifiedStore`
//! keeps (`records.py:230-302`): a row is usable only while the four identity columns
//! are integers, `verified_at` is a number, the payload is a BLOB and the row is
//! younger than `VERIFIED_MAX_AGE`. A missing, unreadable or corrupt store disables the
//! cache; it never substitutes a stale payload and never fails the pass.

use rusqlite::types::ValueRef;
use rusqlite::Connection;
use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};
use std::time::Duration;

pub struct InsertRow {
    pub digest: String,
    pub identity: (i64, i64, i64, i64),
    pub verified_at: f64,
    pub payload: Vec<u8>,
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
    /// Whether `verified_cover` exists, so the point query can name it with
    /// `INDEXED BY`: without it SQLite reads the table row (and its payload
    /// pages) for every lookup. Creation failure keeps the point query on the
    /// primary key instead of disabling the store.
    cover: bool,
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
                 size INTEGER, ctime_ns INTEGER, mtime_ns INTEGER, verified_at REAL, \
                 payload BLOB NOT NULL, kind TEXT);",
            )
            .ok()?;
            // A store written before the kind column existed keeps serving its rows; they
            // read as kind NULL, which `lookup` treats as a miss.
            if c.prepare("SELECT kind FROM verified LIMIT 0").is_err() {
                c.execute("ALTER TABLE verified ADD COLUMN kind TEXT", []).ok()?;
            }
            // Covering index for the `load` scan (plan 10.149): the scan selects
            // only these columns, so the planner can answer it from the index
            // instead of walking payload pages. Creation failure (locked,
            // read-only, disk) must not disable the store: the plain scan
            // stays correct, just slower.
            c.execute(
                "CREATE INDEX IF NOT EXISTS verified_cover ON verified \
                 (digest, ino, size, ctime_ns, mtime_ns, verified_at, kind)",
                [],
            )
            .ok();
            let cover = c
                .query_row(
                    "SELECT 1 FROM sqlite_master WHERE type='index' AND name='verified_cover'",
                    [],
                    |_| Ok(()),
                )
                .is_ok();
            Some((c, cover))
        });
        let (connection, cover) = match connection {
            Some((c, cover)) => (Some(c), cover),
            None => (None, false),
        };
        Store { connection, rows: None, points: HashMap::default(), cover, want_kind }
    }

    /// One table scan fills `rows`; each later lookup is then a map hit. Used
    /// only once a pass has looked up more than `POINT_LOOKUP_LIMIT` distinct
    /// digests: below that, point lookups on the covering index cost less than
    /// scanning the whole store.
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
            (|| -> Option<HashMap<[u8; 32], Raw, KeyHasher>> {
                let mut rows = HashMap::default();
                let mut statement = connection
                    .prepare(
                        "SELECT digest, ino, size, ctime_ns, mtime_ns, verified_at, kind \
                         FROM verified",
                    )
                    .ok()?;
                let mut query = statement.query([]).ok()?;
                while let Some(row) = query.next().ok()? {
                    // A row that fails the type rule is a miss for its digest,
                    // not a store-wide fault (CONTRACT.md): skip it and keep
                    // serving the other rows, exactly as point lookups do.
                    if let Some((digest, raw)) = classify(row, want_kind).ok()? {
                        rows.insert(digest, raw);
                    }
                }
                Some(rows)
            })()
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

    /// One point lookup on the covering index (or the primary key when the
    /// covering index could not be created). `Err` is a broken store: the
    /// caller disables the cache for the pass. A malformed matching row is
    /// `Ok(None)`, a miss for this digest only.
    fn point(&self, digest: &str) -> Result<Option<Raw>, ()> {
        let connection = self.connection.as_ref().ok_or(())?;
        let sql = if self.cover {
            "SELECT digest, ino, size, ctime_ns, mtime_ns, verified_at, kind \
             FROM verified INDEXED BY verified_cover WHERE digest=?1"
        } else {
            "SELECT digest, ino, size, ctime_ns, mtime_ns, verified_at, kind \
             FROM verified WHERE digest=?1"
        };
        let mut statement = connection.prepare_cached(sql).map_err(|_| ())?;
        let mut query = statement.query([digest]).map_err(|_| ())?;
        let want_kind = self.want_kind;
        match query.next().map_err(|_| ())? {
            Some(row) => Ok(classify(row, want_kind).map_err(|_| ())?.map(|(_, raw)| raw)),
            None => Ok(None),
        }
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
                .prepare_cached("SELECT payload FROM verified WHERE digest=?1")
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

    /// `records.VerifiedStore.store`: one transaction per batch, `INSERT OR REPLACE`.
    pub fn insert(&mut self, rows: &[InsertRow]) {
        if rows.is_empty() {
            return;
        }
        let Some(connection) = self.connection.as_mut() else {
            return;
        };
        let written = (|| -> rusqlite::Result<()> {
            let transaction = connection.transaction()?;
            {
                let mut statement = transaction.prepare_cached(
                    "INSERT OR REPLACE INTO verified \
                     (digest, ino, size, ctime_ns, mtime_ns, verified_at, payload, kind) \
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)",
                )?;
                for row in rows {
                    statement.execute(rusqlite::params![
                        row.digest,
                        row.identity.0,
                        row.identity.1,
                        row.identity.2,
                        row.identity.3,
                        row.verified_at,
                        row.payload,
                        row.kind,
                    ])?;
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
            for row in rows {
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
            for row in rows {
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
    let mut out = [0u8; 32];
    for (slot, pair) in out.iter_mut().zip(text.chunks_exact(2)) {
        let high = HEX[pair[0] as usize];
        let low = HEX[pair[1] as usize];
        // 0xff marks a non-hex byte, whose high nibble is non-zero; every
        // valid digit is 0..=15, so one test rejects either half.
        if (high | low) & 0xf0 != 0 {
            return Err(());
        }
        *slot = high << 4 | low;
    }
    Ok(out)
}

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
            payload: vec![1],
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
            payload: vec![1],
            kind: "probe".to_string(),
        }]);
        let hit = kindless.lookup(&digest, false).expect("kindless point hit");
        assert_eq!((hit.identity, hit.verified_at, hit.kind), ((1, 2, 3, 4), 100.0, None));
        // A row with no kind is still a miss, exactly as the typed store treats it.
        let absent_kind = "cd".repeat(32);
        let connection = Connection::open(&path_str).unwrap();
        connection
            .execute(
                "INSERT INTO verified (digest, ino, size, ctime_ns, mtime_ns, verified_at, payload, kind) \
                 VALUES (?1, 1, 2, 3, 4, 100.0, x'01', NULL)",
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
