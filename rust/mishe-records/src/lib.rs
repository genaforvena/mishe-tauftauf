//! Library surface of `mishe-records` so other crates (mishe-role-view) can run
//! the verification pass in-process. The binary in `main.rs` is a thin CLI over
//! these types; the contract remains `CONTRACT.md` next to this file.

pub mod envelope;
pub mod fdops;
pub mod pytxt;
pub mod sha256;
pub mod store;

use std::collections::HashMap;
use std::os::unix::io::RawFd;

/// `records.VERIFIED_MAX_AGE`.
pub const VERIFIED_MAX_AGE: f64 = 6.0 * 3600.0;
/// `records.VERIFIED_FLUSH_ROWS`.
pub const VERIFIED_FLUSH_ROWS: usize = 500;
/// `feed.VERIFIED_BATCH_ENTRIES`.
pub const VERIFIED_BATCH_ENTRIES: usize = 500;

/// A store row stays a hit until a digest-derived point in
/// [`VERIFIED_MAX_AGE` / 2, `VERIFIED_MAX_AGE`] after `verified_at`.
///
/// Six hours remains the hard bound: no row is ever served older than that.
/// The lower half is spread by the digest's first byte so a store written in
/// one pass does not come due as one 6 h cohort: measured on a full
/// 313,443-entry tape, an all-hit pass took 6.2 s against 78.2 s when all
/// 174,227 rows were due (about 0.41 ms per refreshed row). A deterministic
/// cutoff per digest spreads that work across the expiry window, so one scan
/// pays a bounded share instead of the whole store. Nothing else about the
/// hit rule changes; an unreadable digest falls back to the lower bound.
pub fn hit_max_age(digest: &str) -> f64 {
    let byte = digest
        .get(0..2)
        .and_then(|pair| u8::from_str_radix(pair, 16).ok())
        .unwrap_or(0);
    VERIFIED_MAX_AGE * (0.5 + 0.5 * f64::from(byte) / 255.0)
}

/// A fault the caller must see. `Verify` is a verification result (the Python
/// `ValueError` text); `Unknown` is not a result.
#[derive(Debug)]
pub enum Fault {
    Verify(String),
    Unknown(String),
}

impl Fault {
    pub fn io(message: &str, error: std::io::Error) -> Fault {
        Fault::Unknown(format!("{message}: {error}"))
    }
}

/// A framed entry as the pass consumes it: sequence and body. The verification
/// rules key on these two fields exactly as the binary's stdin form does.
#[derive(Debug, Clone)]
pub struct Entry {
    pub sequence: u64,
    pub body: String,
}


/// A payload verified in this pass, waiting to be stored and served to a repeat
/// reference: `records.cached_payload`'s `pending[digest]`.
pub struct Held {
    pub identity: (i64, i64, i64, i64),
    pub verified_at: f64,
    /// Canonical payload bytes, only when the caller needs them: a `--payloads`
    /// reader, or a digest with no `verified` row yet (its INSERT needs a
    /// payload BLOB). A refresh of an existing row is an UPDATE that leaves
    /// `verified_payload` untouched, so it carries `None`.
    pub payload: Option<Vec<u8>>,
    pub kind: String,
}

/// One verification pass: the same state the binary's `Pass` holds. `entry`
/// classifies one entry and returns its decision; `flush` stores what was
/// verified after re-checking the live records path.
pub struct Pass {
    records_path: String,
    store_path: String,
    payloads: bool,
    /// Whether `entry` returns the cited kind. The role view discards it, so its
    /// pass skips materialising the stored kind on cache hits and repeat
    /// references; the store row still carries the kind for `flush`.
    want_kind: bool,
    dirfd: Option<RawFd>,
    dir_error: Option<String>,
    store: Option<store::Store>,
    pending: HashMap<String, Held>,
    since_flush: usize,
    last_payload: Vec<u8>,
    /// `<digest>.json` plus its NUL, rebuilt in place per entry: one reused
    /// buffer instead of a `format!` `String` and a `CString` allocation.
    name: Vec<u8>,
}

/// The decision for one entry: `S` (skipped, no reference), `V` (verified from
/// cache/pending), `N` (verified by a full read), carrying the cited kind for
/// `V`/`N`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Decision {
    Skip,
    Verified,
    New,
}

impl Pass {
    /// Open a pass over `home`'s records. `payloads` mirrors the binary's
    /// `--payloads`: whether verified payloads are retained for serving.
    pub fn open(home: &str, payloads: bool, want_kind: bool) -> Pass {
        Pass {
            records_path: under_home(home, "records"),
            store_path: under_home(home, "records.verified.sqlite3"),
            payloads,
            want_kind,
            dirfd: None,
            dir_error: None,
            store: None,
            pending: HashMap::new(),
            since_flush: 0,
            last_payload: Vec::new(),
            name: Vec::new(),
        }
    }

    /// Classify one entry: verify its record reference and return the decision
    /// plus the cited kind. This is the binary's `Pass::entry` without the
    /// stdout writes and without the bookkeeping: the caller writes the
    /// decision line first and then calls [`Pass::advance`], exactly as the
    /// binary does, so a flush fault surfaces after the last decision.
    ///
    /// The body is borrowed, never moved or copied: the binary keeps one body
    /// buffer for the whole stream, and the role view hands over the body of
    /// the entry it just framed, so neither pays a per-entry `String`.
    pub fn entry(&mut self, body: &str) -> Result<(Decision, Option<String>), Fault> {
        // A line can match only after `lstrip` when the body holds the literal
        // prefix somewhere, so one substring scan skips the per-line boundary
        // scan for bodies with no reference at all (measured: 40% of the scan
        // on a 61k-entry sample, ~24% of the verify pass's user CPU).
        if !body.contains("[record]") {
            return Ok((Decision::Skip, None));
        }
        let mut lines = pytxt::Lines::new(body);
        let first = lines.next();
        let second = lines.next();
        // Every line that `lstrip`s to a `[record]` prefix, in order; the pass
        // needs only their count and the first one, and stops at the second.
        let mut refs = 0usize;
        let mut first_ref = None;
        for line in first.into_iter().chain(second).chain(lines) {
            if pytxt::lstrip(line).starts_with("[record]") {
                refs += 1;
                if first_ref.is_none() {
                    first_ref = Some(line);
                } else {
                    break;
                }
            }
        }
        if refs == 0 {
            return Ok((Decision::Skip, None));
        }
        self.context()?;
        if let Some(second) = second {
            if pytxt::lstrip(second).starts_with('{') {
                return Err(Fault::Verify("mixed legacy JSON and immutable record reference".to_string()));
            }
        }
        if refs != 1 {
            return Err(Fault::Verify("missing or invalid immutable record reference".to_string()));
        }
        let Some((digest, expected)) = pytxt::parse_reference(first_ref.expect("one reference line")) else {
            return Err(Fault::Verify("missing or invalid immutable record reference".to_string()));
        };
        if digest != expected {
            return Err(Fault::Verify("record digest mismatch or missing site context".to_string()));
        }

        let now = now_secs();
        // `<digest>.json\0` in the pass's own buffer: the digest is 64 hex
        // bytes, so the allocation is paid once per pass, not per entry.
        self.name.clear();
        self.name.reserve(64 + 6);
        self.name.extend_from_slice(digest.as_bytes());
        self.name.extend_from_slice(b".json\0");
        let dirfd = self.dirfd.expect("context() proved a descriptor is held");
        let identity = match fdops::fstatat_nofollow(dirfd, cstr(&self.name)) {
            Ok(stat) if stat.is_reg() => Some(stat.identity()),
            _ => None,
        };
        if let Some(held) = self.pending.get(digest) {
            if identity == Some(held.identity) {
                if self.payloads {
                    self.last_payload = held.payload.clone().unwrap_or_default();
                }
                let kind = if self.want_kind { Some(held.kind.clone()) } else { None };
                return Ok((Decision::Verified, kind));
            }
        }
        let hit = self.store.as_mut().and_then(|store| store.lookup(digest, self.payloads));
        if let Some(hit) = hit {
            let age = now - hit.verified_at;
            if age >= 0.0 && age < hit_max_age(digest) && identity == Some(hit.identity) {
                if !self.payloads {
                    self.last_payload.clear();
                    return Ok((Decision::Verified, hit.kind));
                }
                // A payload reader decodes the blob and reverifies on damage; a blob
                // that is not an object is a miss, exactly as `lookup` returns None.
                if let Some(blob) = &hit.payload {
                    if let Some(payload) = decode_payload(blob) {
                        self.last_payload = payload;
                        return Ok((Decision::Verified, hit.kind));
                    }
                }
            }
        }

        // The miss path: capture the identity before the read, so a record rewritten
        // mid-read is never recorded with a newer identity.
        let (kind, payload) = envelope::verify(dirfd, digest, expected)?;
        // Payload bytes are paid only where they are used: a `--payloads` reader,
        // or a digest the store has no `verified` row for (the INSERT writes the
        // payload BLOB). A refresh of an existing row runs UPDATE, which leaves
        // `verified_payload` untouched, so serialising and compressing the
        // payload here was ~70% of a due row's full-verification cost
        // (0.10 of 0.14 ms per row on the live store, 2026-12-24).
        let payload = if self.payloads
            || !self.store.as_mut().map(|store| store.has_row(digest)).unwrap_or(false)
        {
            let bytes = serde_json::to_vec(&payload)
                .map_err(|error| Fault::Unknown(format!("mishe-records payload serialisation failed: {error}")))?;
            if self.payloads {
                self.last_payload = bytes.clone();
            }
            Some(bytes)
        } else {
            None
        };
        let decision_kind = if self.want_kind { Some(kind.clone()) } else { None };
        if let Some(before) = identity {
            self.pending.insert(
                digest.to_string(),
                Held { identity: before, verified_at: now, payload, kind },
            );
        }
        Ok((Decision::New, decision_kind))
    }

    fn context(&mut self) -> Result<(), Fault> {
        if self.store.is_none() {
            self.store = Some(store::Store::open(&self.store_path, self.want_kind));
            if self.dirfd.is_none() && self.dir_error.is_none() {
                match fdops::open_dir(&self.records_path) {
                    Ok(fd) => self.dirfd = Some(fd),
                    Err(error) => self.dir_error = Some(error.to_string()),
                }
            }
        }
        match &self.dir_error {
            Some(text) => Err(Fault::Verify(format!("record unavailable: {text}"))),
            None => Ok(()),
        }
    }

    /// The pass's own bookkeeping: flush when `VERIFIED_FLUSH_ROWS` rows are
    /// pending, and check the directory every `VERIFIED_BATCH_ENTRIES` entries.
    /// Called by the caller after it wrote one decision.
    pub fn advance(&mut self) -> Result<(), Fault> {
        if self.pending.len() >= VERIFIED_FLUSH_ROWS {
            self.flush()?;
        }
        self.since_flush += 1;
        if self.since_flush >= VERIFIED_BATCH_ENTRIES {
            self.flush()?;
        }
        Ok(())
    }

    /// Store what the pass verified, after the live records path still names the
    /// directory the pass read. `records.check_pass_directory`.
    pub fn flush(&mut self) -> Result<(), Fault> {
        self.since_flush = 0;
        if self.store.is_none() {
            return Ok(());
        }
        if let Some(dirfd) = self.dirfd {
            check_pass_directory(dirfd, &self.records_path)?;
        }
        if self.pending.is_empty() {
            return Ok(());
        }
        let rows: Vec<store::InsertRow> = self
            .pending
            .drain()
            .map(|(digest, held)| store::InsertRow {
                digest,
                identity: held.identity,
                verified_at: held.verified_at,
                payload: held.payload.as_deref().map(zlib_compress),
                kind: held.kind,
            })
            .collect();
        if let Some(store) = self.store.as_mut() {
            store.insert(&rows);
        }
        Ok(())
    }

    /// Install a pre-opened records directory descriptor (the binary's
    /// `--records-fd`): the pass then verifies against that directory without
    /// re-opening the path.
    pub fn set_records_fd(&mut self, fd: RawFd) {
        self.dirfd = Some(fd);
    }

    /// The canonical payload bytes of the most recent `New` decision, when
    /// `payloads` is set: the bytes the binary would write as the `P` body after
    /// the `N` line. Empty when the caller did not ask for payloads or the last
    /// decision was served from cache.
    pub fn last_payload(&self) -> &[u8] {
        &self.last_payload
    }
}


/// `records.check_pass_directory`: fail closed when the live path no longer names
/// the directory the pass read.
pub fn check_pass_directory(dirfd: RawFd, records_path: &str) -> Result<(), Fault> {
    let live = fdops::lstat_path(records_path)
        .map_err(|_| Fault::Verify("records directory unavailable during verification pass".to_string()))?;
    let held = fdops::fstat(dirfd)
        .map_err(|_| Fault::Verify("records directory replaced during verification pass".to_string()))?;
    if !live.is_dir() || (live.dev, live.ino) != (held.dev, held.ino) {
        return Err(Fault::Verify("records directory replaced during verification pass".to_string()));
    }
    Ok(())
}

/// `Path(home) / name`, with the trailing-slash normalization `pathlib` applies.
pub fn under_home(home: &str, name: &str) -> String {
    let base = home.trim_end_matches('/');
    match base {
        "" => format!("/{name}"),
        "." => name.to_string(),
        base => format!("{base}/{name}"),
    }
}

/// A NUL-terminated buffer as a `CStr`: the pass's name buffer always ends in
/// the NUL it appended, so the first terminator is the end.
fn cstr(bytes: &[u8]) -> &std::ffi::CStr {
    std::ffi::CStr::from_bytes_until_nul(bytes).expect("name buffer ends in NUL")
}

/// `time.time()`.
pub fn now_secs() -> f64 {
    match std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH) {
        Ok(elapsed) => elapsed.as_secs_f64(),
        Err(error) => -error.duration().as_secs_f64(),
    }
}

/// `zlib.compress(data, 6)`.
pub fn zlib_compress(data: &[u8]) -> Vec<u8> {
    use std::io::Write;
    let mut encoder = flate2::write::ZlibEncoder::new(Vec::new(), flate2::Compression::new(6));
    if encoder.write_all(data).is_err() {
        return Vec::new();
    }
    encoder.finish().unwrap_or_default()
}

/// Decode a stored blob into the canonical payload bytes, or `None` when the row is
/// unusable: the caller then runs the full verification, as Python does.
pub fn decode_payload(blob: &[u8]) -> Option<Vec<u8>> {
    use std::io::Read;
    let mut decoder = flate2::read::ZlibDecoder::new(blob);
    let mut raw = Vec::new();
    decoder.read_to_end(&mut raw).ok()?;
    let value: serde_json::Value = serde_json::from_slice(&raw).ok()?;
    if !value.is_object() {
        return None;
    }
    serde_json::to_vec(&value).ok()
}

#[cfg(test)]
mod tests {
    use super::check_pass_directory;
    use crate::fdops;
    use std::ffi::CString;
    use std::os::unix::io::{IntoRawFd, RawFd};
    use std::path::{Path, PathBuf};

    /// The expiry cutoff is bounded by 6 h, deterministic per digest, and
    /// spread over the lower half so a store written in one pass expires over
    /// time instead of as a single cohort.
    #[test]
    fn hit_max_age_is_bounded_and_spread_by_digest() {
        use super::{hit_max_age, VERIFIED_MAX_AGE};
        let cutoff = |byte: u8| hit_max_age(&format!("{byte:02x}{}", "a".repeat(62)));
        assert_eq!(cutoff(0), VERIFIED_MAX_AGE * 0.5);
        assert_eq!(cutoff(255), VERIFIED_MAX_AGE);
        let all: Vec<f64> = (0u8..=255).map(cutoff).collect();
        assert!(all.windows(2).all(|pair| pair[1] > pair[0]));
        assert!(all
            .iter()
            .all(|age| *age >= VERIFIED_MAX_AGE * 0.5 && *age <= VERIFIED_MAX_AGE));
        assert_eq!(hit_max_age("zz"), VERIFIED_MAX_AGE * 0.5);
        assert_eq!(hit_max_age("A0"), cutoff(0xa0), "hex case is not significant");
    }

    /// A fresh directory under the test temp dir, unique per name.
    fn scratch(name: &str) -> PathBuf {
        let base = std::env::temp_dir().join(format!("mishe-records-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        std::fs::create_dir_all(&base).expect("scratch dir");
        base
    }

    fn open_dir(path: &Path) -> RawFd {
        std::fs::File::open(path).expect("open dir").into_raw_fd()
    }

    fn close(fd: RawFd) {
        unsafe { libc::close(fd) };
    }

    /// `check_pass_directory` accepts the directory it holds and rejects a
    /// descriptor that names nothing: a closed fd and a never-opened one both
    /// fail closed with the replacement text, never Ok.
    #[test]
    fn check_pass_directory_rejects_unusable_descriptors() {
        let dir = scratch("dirfd");
        let path = dir.to_str().expect("utf8 path").to_string();
        let fd = open_dir(&dir);
        assert!(check_pass_directory(fd, &path).is_ok());
        assert!(check_pass_directory(999, &path).is_err());
        close(fd);
        assert!(check_pass_directory(fd, &path).is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// The live path is `lstat`ed every flush: a missing path, or one replaced
    /// by another directory, is a fault even while the held descriptor is valid.
    #[test]
    fn check_pass_directory_rejects_missing_or_replaced_path() {
        let dir = scratch("replace");
        let path = dir.to_str().expect("utf8 path").to_string();
        let fd = open_dir(&dir);
        let moved = dir.with_extension("moved");
        let _ = std::fs::remove_dir_all(&moved);
        std::fs::rename(&dir, &moved).expect("move dir");
        assert!(check_pass_directory(fd, &path).is_err(), "missing path");
        std::fs::create_dir_all(&path).expect("replacement dir");
        assert!(check_pass_directory(fd, &path).is_err(), "replaced path");
        close(fd);
        let _ = std::fs::remove_dir_all(&moved);
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// Non-UTF-8 names are reachable through the raw syscalls even though the
    /// validator takes a `&str`: an embedded NUL cannot be a path, and the
    /// underlying helper rejects it instead of truncating it.
    #[test]
    fn fdops_rejects_a_path_with_an_interior_nul() {
        assert!(fdops::lstat_path("a\0b").is_err());
        assert!(CString::new("a\0b").is_err());
    }

    /// The lazy line scan must equal CPython's `str.splitlines()` exactly: these
    /// are actual `python3 -c` outputs for every boundary shape, including the
    /// multi-byte ones and the `\r\n` pairs.
    #[test]
    fn lines_matches_python_splitlines() {
        use crate::pytxt::Lines;
        let cases: &[(&str, &[&str])] = &[
            ("", &[]),
            ("a", &["a"]),
            ("a\n", &["a"]),
            ("a\r\nb", &["a", "b"]),
            ("a\rb", &["a", "b"]),
            ("a\r\r", &["a", ""]),
            ("\x0b\x0c\x1c\x1d\x1e\u{85}\u{2028}\u{2029}", &["", "", "", "", "", "", "", ""]),
            ("a\n\nb", &["a", "", "b"]),
            ("a\nb\n", &["a", "b"]),
            ("\r\n\r\n", &["", ""]),
            ("x\u{2028}y\u{2029}z", &["x", "y", "z"]),
            ("a\x0bb", &["a", "b"]),
            ("\u{85}", &[""]),
            ("a\u{85}", &["a"]),
            ("a\r\n\rb", &["a", "", "b"]),
            ("é\u{2028}ü", &["é", "ü"]),
        ];
        for (text, expected) in cases {
            let got: Vec<&str> = Lines::new(text).collect();
            assert_eq!(&got, expected, "{text:?}");
        }
    }

    /// Independent char-based `str.splitlines()` oracle: breaks at Python's ten
    /// line-boundary characters, folds `\r\n`, and drops a trailing separator.
    fn splitlines_oracle(s: &str) -> Vec<&str> {
        let mut out = Vec::new();
        let mut start = 0usize;
        let mut chars = s.char_indices().peekable();
        while let Some((i, c)) = chars.next() {
            let sep = matches!(
                c,
                '\n' | '\x0b' | '\x0c' | '\r' | '\x1c' | '\x1d' | '\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}'
            );
            if sep {
                out.push(&s[start..i]);
                start = i + c.len_utf8();
                if c == '\r' {
                    if let Some(&(_, '\n')) = chars.peek() {
                        chars.next();
                        start += 1;
                    }
                }
            }
        }
        if start < s.len() {
            out.push(&s[start..]);
        }
        out
    }

    /// The single-pass candidate scan must equal the char oracle at every
    /// length and offset around the 16/32-byte SIMD blocks, including a UTF-8
    /// lead byte that is not a boundary and every real separator.
    #[test]
    fn lines_match_the_char_oracle_across_simd_widths() {
        use crate::pytxt::Lines;
        let separators = [
            "\n", "\r", "\r\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\u{85}", "\u{2028}", "\u{2029}",
        ];
        let noise = ["\u{86}", "\u{2026}", "\u{202a}", "\u{2027}", "é", "ü", "\u{2000}", "x"];
        let mut cases: Vec<String> = Vec::new();
        for pad in 0..=70 {
            for sep in separators {
                for fill in ["x", "é"] {
                    cases.push(format!("{}{sep}a", fill.repeat(pad)));
                    cases.push(format!("a{sep}{}", fill.repeat(pad)));
                }
            }
            for n in noise {
                cases.push(format!("{}{n}a", "y".repeat(pad)));
            }
        }
        for a in separators {
            for b in separators {
                cases.push(format!("a{a}b{b}"));
                cases.push(format!("a{a}{}b{b}c", "z".repeat(17)));
            }
        }
        for text in &cases {
            let got: Vec<&str> = Lines::new(text).collect();
            assert_eq!(got, splitlines_oracle(text), "{text:?}");
        }
    }

    /// The body prefilter must agree with the line scan it skips: every line
    /// matching after `lstrip` contains the literal prefix, so a body without
    /// it has no reference, and a body with it still counts lines exactly.
    #[test]
    fn body_prefilter_agrees_with_the_line_scan() {
        use crate::pytxt::{lstrip, Lines};
        let count = |body: &str| {
            let mut lines = Lines::new(body);
            let first = lines.next();
            let second = lines.next();
            let mut refs = 0usize;
            for line in first.into_iter().chain(second).chain(lines) {
                if lstrip(line).starts_with("[record]") {
                    refs += 1;
                }
            }
            refs
        };
        let cases = [
            "plain note, no reference",
            "  [record] records/a.json sha256=a",
            "note\n[record] records/a.json sha256=a\n",
            "x[record] is not a prefix",
            "\u{2028}[record] after a Unicode boundary",
            "\r\n\t[record] after a CRLF",
            "[record] one\n[record] two",
            "",
        ];
        for body in cases {
            let has = body.contains("[record]");
            let refs = count(body);
            // The prefilter is necessary, not sufficient: a body holding the
            // prefix off a line start still scans to zero references, so the
            // fast path returning Skip when `!has` is exact exactly when no
            // reference can exist without the prefix. That direction is what
            // keeps the decision byte-identical.
            assert!(has || refs == 0, "{body:?}");
        }
    }
}
