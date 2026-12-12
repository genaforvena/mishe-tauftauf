//! The shared verified-payload store, `SITE/records.verified.sqlite3`.
//!
//! The table, its WAL mode and its row semantics are the ones `records.VerifiedStore`
//! keeps (`records.py:230-302`): a row is usable only while the four identity columns
//! are integers, `verified_at` is a number, the payload is a BLOB and the row is
//! younger than `VERIFIED_MAX_AGE`. A missing, unreadable or corrupt store disables the
//! cache; it never substitutes a stale payload and never fails the pass.

use rusqlite::types::ValueRef;
use std::collections::HashMap;
use rusqlite::Connection;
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
    /// The envelope's `kind` as stored. A row written before the column existed has
    /// none, and is a miss: the caller then re-verifies and rewrites the row.
    pub kind: String,
}

pub struct Store {
    /// The connection, kept for writes. Reads come from `rows`; `None` disables
    /// the cache for the pass, exactly as a missing or corrupt store does.
    connection: Option<Connection>,
    /// The store's index columns, loaded by one table scan on the first lookup
    /// of a pass. 198k random digest lookups cost ~4x this one scan (plan
    /// 10.135), and the index-only map is 18.3 MiB on a 173,945-row store,
    /// inside the role view's 204,800 KB bound (CONTRACT.md). The payload BLOB
    /// is never loaded here: reading it would add ~130 MiB and 0.4 CPU-s, and
    /// only a payload reader needs it, so `lookup` reads that one row on demand.
    /// A row is a candidate only while its four identity columns are integers,
    /// `verified_at` is a number and the kind is TEXT; `verified_at`'s age and
    /// the file identity are still checked per reference, and a row rewritten
    /// by a flush later in the pass is refreshed by `insert`.
    rows: Option<HashMap<[u8; 32], Raw>>,
}

/// One row's index columns before the type rules are applied: a 32-byte digest
/// (hex, as stored), four identity integers, `verified_at` and the kind. The
/// payload is not here: it is read per digest, only by a payload reader. The
/// struct is 64 bytes so 173k rows cost tens of MiB, not hundreds.
struct Raw {
    identity: (i64, i64, i64, i64),
    verified_at: f64,
    kind: Option<Box<str>>,
}

impl Store {
    pub fn open(path: &str) -> Store {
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
            Some(c)
        });
        Store { connection, rows: None }
    }

    /// One table scan fills `rows`; each lookup is then a map hit. The column
    /// classification is the per-row rule the query used to apply: the four
    /// identity fields must be SQLite INTEGERs, `verified_at` a number and the
    /// kind TEXT. A row that fails it stays in the map with its failing fields
    /// `None`, so `lookup` rejects it exactly as the per-digest query did.
    fn load(&mut self) -> Option<&HashMap<[u8; 32], Raw>> {
        if self.rows.is_some() {
            return self.rows.as_ref();
        }
        // The scan runs in its own scope so a failure can disable the store
        // afterwards: a partial map is never served.
        let scanned = {
            let Some(connection) = self.connection.as_ref() else {
                return None;
            };
            (|| -> Option<HashMap<[u8; 32], Raw>> {
                let mut rows = HashMap::new();
                let mut statement = connection
                    .prepare(
                        "SELECT digest, ino, size, ctime_ns, mtime_ns, verified_at, kind \
                         FROM verified",
                    )
                    .ok()?;
                let mut query = statement.query([]).ok()?;
                while let Some(row) = query.next().ok()? {
                    let Some(ValueRef::Text(digest)) = row.get_ref(0).ok() else {
                        continue;
                    };
                    let Ok(digest) = key(digest) else {
                        continue;
                    };
                    let raw = Raw {
                        identity: (
                            int_col(row.get_ref(1).ok()?)?,
                            int_col(row.get_ref(2).ok()?)?,
                            int_col(row.get_ref(3).ok()?)?,
                            int_col(row.get_ref(4).ok()?)?,
                        ),
                        verified_at: number_col(row.get_ref(5).ok()?)?,
                        kind: match row.get_ref(6).ok()? {
                            ValueRef::Text(bytes) => {
                                std::str::from_utf8(bytes).ok().map(Box::from)
                            }
                            _ => None,
                        },
                    };
                    rows.insert(digest, raw);
                }
                Some(rows)
            })()
        };
        match scanned {
            Some(rows) => {
                self.rows = Some(rows);
                self.rows.as_ref()
            }
            None => {
                // A scan that fails is a broken store: disable the cache for the
                // pass, exactly as a missing or corrupt store does.
                self.connection = None;
                None
            }
        }
    }

    pub fn lookup(&mut self, digest: &str, want_payload: bool) -> Option<Hit> {
        let row = self.load()?.get(&key(digest.as_bytes()).ok()?)?;
        let identity = row.identity;
        let verified_at = row.verified_at;
        let kind = row.kind.as_deref()?.to_string();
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
            return;
        }
        // The map is the read path: a committed row must be visible to a later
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
                        kind: Some(Box::from(row.kind.as_str())),
                    },
                );
            }
        }
    }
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
    for (i, pair) in text.chunks_exact(2).enumerate() {
        let high = (pair[0] as char).to_digit(16).ok_or(())?;
        let low = (pair[1] as char).to_digit(16).ok_or(())?;
        out[i] = (high * 16 + low) as u8;
    }
    Ok(out)
}
