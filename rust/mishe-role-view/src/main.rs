//! Scratch prototype: single-pass reader + role fold for the live role read.
//!
//! Frames the tape directly (same grammar mishe-tape implements), folds each
//! entry as feed.py `_role_fold` does for one role, builds `_role_view`, and
//! prints the FNV-1a 64 view digest. The digest is the differential contract
//! against Python's `2a884084be2b0aa5` on the frozen tape.
//!
//! Scope: `addressed` reproduces the canonical `[dm] to=ROLE` form and the
//! natural prose form ("health to genome: ..."), as wall_text.dm_recipient does.
//! Case folding is ASCII only (see CONTRACT.md, Known limits).
use std::cmp::Ordering;
use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};
use std::io::{self, Write};
use std::os::unix::fs::FileExt;

// `refs` and `held` key on the entry's index in the tape: a dense small
// integer, not adversarial text. SipHash cost ~107M Ir (2.4%) over 634,517
// hashes in the paired callgrind of the live shape (plan 10.246's method), so
// these tables get a cheap mixer instead: one multiply per word, finished with
// an XOR-shift so hashbrown's high control bits depend on the low ones too.
#[derive(Default)]
struct IndexHasher(u64);

impl Hasher for IndexHasher {
    fn write(&mut self, bytes: &[u8]) {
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
        self.0 = state ^ (bytes.len() as u64);
    }

    fn write_usize(&mut self, n: usize) {
        self.0 = (self.0 ^ n as u64).wrapping_mul(0x517c_c1b7_2722_0a95);
    }

    fn finish(&self) -> u64 {
        let state = self.0;
        (state ^ (state >> 32)).wrapping_mul(0xd6e8_feb8_6659_fd93)
    }
}

type IndexMap<K, V> = HashMap<K, V, BuildHasherDefault<IndexHasher>>;

struct Entry {
    sequence: u64,
    timestamp: String,
    source: String,
    // The framed body's bytes live in the tape at [body_start, body_end): from
    // the first body line through its terminator. Most held inserts are
    // evicted by the fold before the end (only the final view is read), so the
    // body is reconstructed from this range after the fold for view entries
    // only, instead of copied for every held insert.
    body_start: u64,
    body_end: u64,
}

// One framed tape entry borrowed from the reusable header and body buffers.
// The fold only keeps about one entry in nine (the view), so owning a String
// per field for every entry allocated and recycled ~850k buffers per fold and
// re-grew the body from its 1 KB start. Only a kept entry is copied into an
// owned `Entry` for `row.held`.
struct Frame<'a> {
    sequence: u64,
    timestamp: &'a str,
    source: &'a str,
    body: &'a str,
    body_start: u64,
    body_end: u64,
    // Parsed once from the validated header stamp by `frame_one`; `fold_entry`
    // reads this instead of re-parsing the same timestamp string.
    stamp: Option<Stamp>,
}
// The tape header grammar mishe-tape's framer enforces: the timestamp shape
// `\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z` and the calendar/clock
// ranges `datetime.fromisoformat` rejects (Feb 30, hour 24, leap second).
fn days_in_month(year: u32, month: u32) -> u32 {
    match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        _ => {
            let leap = (year % 4 == 0 && year % 100 != 0) || year % 400 == 0;
            if leap { 29 } else { 28 }
        }
    }
}

// Fused header-stamp parse: `None` for a malformed shape (`malformed header`),
// `Some(Err(()))` for a well-formed shape outside the calendar/clock range
// (`invalid timestamp`), `Some(Ok(stamp))` for an accepted stamp with the same
// fields `parse_stamp` produces for the canonical shape. One pass over the
// fixed-offset fields reads both the verdict and the stamp.
fn parse_framed_stamp(ts: &str) -> Option<Result<Stamp, ()>> {
    let bytes = ts.as_bytes();
    // Canonical shape is fixed-width: `YYYY-MM-DDTHH:MM:SSZ` (20 bytes) or the
    // same with `.d{1,6}` before `Z` (22..=27 bytes). The fraction dot can
    // only sit at index 19, so no scan is needed to locate it.
    let (main, frac): (&[u8], &[u8]) = match bytes.len() {
        20 => (&bytes[..19], &[]),
        22..=27 => {
            if bytes[19] != b'.' || bytes[bytes.len() - 1] != b'Z' {
                return None;
            }
            (&bytes[..19], &bytes[20..bytes.len() - 1])
        }
        _ => return None,
    };
    if bytes[bytes.len() - 1] != b'Z' {
        return None;
    }
    if main[4] != b'-' || main[7] != b'-' || main[10] != b'T' || main[13] != b':' || main[16] != b':' {
        return None;
    }
    let d = |b: u8| -> Option<u32> {
        let v = b.wrapping_sub(b'0');
        if v <= 9 { Some(v as u32) } else { None }
    };
    let two = |hi: u8, lo: u8| -> Option<u32> { Some(d(hi)? * 10 + d(lo)?) };
    let year = d(main[0])? * 1000 + d(main[1])? * 100 + d(main[2])? * 10 + d(main[3])?;
    let (month, day) = (two(main[5], main[6])?, two(main[8], main[9])?);
    let (hour, minute, second) = (two(main[11], main[12])?, two(main[14], main[15])?, two(main[17], main[18])?);
    let in_range = (1..=12).contains(&month)
        && day >= 1
        && day <= days_in_month(year, month)
        && hour <= 23
        && minute <= 59
        && second <= 59;
    if !in_range {
        return Some(Err(()));
    }
    let mut micro = 0u32;
    for &b in frac {
        micro = micro * 10 + d(b)?;
    }
    for _ in frac.len()..6 {
        micro *= 10;
    }
    Some(Ok(Stamp { year: year as i32, month, day, hour, minute, second, micro }))
}

// One pass over the grammar: `None` for a malformed stamp, otherwise whether
// the calendar/clock fields are in range.
fn stamp_verdict(ts: &str) -> Option<bool> {
    parse_framed_stamp(ts).map(|stamp| stamp.is_ok())
}

fn fnv(mut h: u64, bytes: &[u8]) -> u64 {
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

fn entry_digest(h: u64, e: &Entry, body: &[u8]) -> u64 {
    let mut h = fnv(h, &e.sequence.to_le_bytes());
    for part in [e.timestamp.as_bytes(), e.source.as_bytes(), body] {
        h = fnv(h, part);
        h = fnv(h, &[0]);
    }
    h
}

// `str.splitlines` break characters after `\n` (wall_text.first_line takes
// `splitlines()[0]`, so a body whose first line holds one of these is cut there).
fn is_line_break(c: char) -> bool {
    matches!(c, '\n' | '\r' | '\u{0b}' | '\u{0c}' | '\u{1c}' | '\u{1d}' | '\u{1e}' | '\u{85}'
        | '\u{2028}' | '\u{2029}')
}

// The ASCII break set as a 256-entry table: one indexed test per byte, no
// char decode, for the all-ASCII bodies that dominate the tape. Non-ASCII
// falls back to `is_line_break` on the decoded char, so the break set is
// exactly the one the tests pin to Python.
const ASCII_BREAK: [bool; 256] = {
    let mut t = [false; 256];
    t[b'\n' as usize] = true;
    t[b'\r' as usize] = true;
    t[0x0b] = true;
    t[0x0c] = true;
    t[0x1c] = true;
    t[0x1d] = true;
    t[0x1e] = true;
    t
};

// SWAR word test for non-SSE2 targets: a byte is a candidate when it is
// < 0x20 (every ASCII break is) or has the high bit set (any non-ASCII
// scalar). Eight bytes per test; a flagged word is resolved byte by byte with
// the scalar loop below, so the break set is unchanged.
#[cfg(not(target_arch = "x86_64"))]
const SPACE: u64 = 0x2020_2020_2020_2020;
#[cfg(not(target_arch = "x86_64"))]
const HI: u64 = 0x8080_8080_8080_8080;

fn first_line(text: &str) -> &str {
    let bytes = text.as_bytes();
    let len = bytes.len();
    let mut i = 0usize;
    // On x86_64 one 16-byte SSE2 block replaces two SWAR words and finds the
    // first candidate byte directly (trailing zeros of the movemask) instead
    // of resolving the whole word byte by byte. The signed compare catches
    // 0x80..=0xff as negative too, exactly the two candidate classes.
    #[cfg(target_arch = "x86_64")]
    if len >= 16 {
        unsafe {
            use std::arch::x86_64::*;
            let space = _mm_set1_epi8(0x20);
            let mask_at = |at: usize| -> u32 {
                let v = _mm_loadu_si128(bytes.as_ptr().add(at) as *const __m128i);
                _mm_movemask_epi8(_mm_cmplt_epi8(v, space)) as u32
            };
            let limit = len - 16;
            loop {
                if i > limit {
                    break;
                }
                let mask = mask_at(i);
                if mask != 0 {
                    i += mask.trailing_zeros() as usize;
                    break;
                }
                i += 16;
                if i > limit {
                    // Overlapping final block: the bytes before `i` were all
                    // clean in the block loop, so their mask bits are zero.
                    let mask = mask_at(limit);
                    if mask != 0 {
                        i = limit + mask.trailing_zeros() as usize;
                    } else {
                        i = len;
                    }
                    break;
                }
            }
        }
    }
    #[cfg(not(target_arch = "x86_64"))]
    while i + 8 <= len {
        let w = u64::from_le_bytes(bytes[i..i + 8].try_into().expect("8 bytes"));
        // hasless(w, 0x20): a set bit marks a byte below 0x20 (every ASCII
        // break is). Borrows can bleed between bytes, so a flagged word only
        // means "resolve this word slowly"; the slow path decides.
        let low = w.wrapping_sub(SPACE) & !w & HI;
        if low == 0 && w & HI == 0 {
            i += 8;
            continue;
        }
        break;
    }
    while i < len {
        let b = bytes[i];
        if b < 0x80 {
            if ASCII_BREAK[b as usize] {
                return &text[..i];
            }
            i += 1;
        } else {
            // One non-ASCII scalar: decode at a char boundary and skip its bytes.
            let c = text[i..].chars().next().expect("valid UTF-8");
            if is_line_break(c) {
                return &text[..i];
            }
            i += c.len_utf8();
        }
    }
    text
}

// ISO timestamp -> a comparable key, ordering like the aware datetimes Python
// compares. All stamps on the tape are UTC with the same shape; the parsed key
// makes that an explicit assumption rather than a string-luck one.
#[derive(PartialEq, Eq, PartialOrd, Ord, Clone, Copy, Debug)]
struct Stamp {
    year: i32,
    month: u32,
    day: u32,
    hour: u32,
    minute: u32,
    second: u32,
    micro: u32,
}

fn parse_stamp(s: &str) -> Option<Stamp> {
    // The canonical tape stamp, `dddd-dd-ddTdd:dd:dd(.d{1,6})?Z`, is read at fixed
    // offsets instead of through `split`/`parse`: every field below is two ASCII
    // digits (the year four), checked once, so no slice can land off a char
    // boundary or past the end. Anything else falls back to the general path,
    // which keeps the exact `str::parse` semantics the tape's tests pin.
    if let Some(stamp) = parse_canonical_stamp(s) {
        return Some(stamp);
    }
    let s = s.strip_suffix('Z').unwrap_or(s);
    let s = s.strip_suffix("+00:00").unwrap_or(s);
    let (date, time) = s.split_once('T')?;
    let mut d = date.split('-');
    let year: i32 = d.next()?.parse().ok()?;
    let month: u32 = d.next()?.parse().ok()?;
    let day: u32 = d.next()?.parse().ok()?;
    if d.next().is_some() {
        return None;
    }
    let mut t = time.split(':');
    let hour: u32 = t.next()?.parse().ok()?;
    let minute: u32 = t.next()?.parse().ok()?;
    let sec = t.next()?;
    let (second, micro) = match sec.split_once('.') {
        Some((a, b)) => {
            let mut frac = b.to_string();
            while frac.len() < 6 {
                frac.push('0');
            }
            frac.truncate(6);
            (a.parse().ok()?, frac.parse().ok()?)
        }
        None => (sec.parse().ok()?, 0),
    };
    if t.next().is_some() {
        return None;
    }
    // datetime rejects these ranges; leap seconds are not representable.
    if !(1..=12).contains(&month) || !(1..=31).contains(&day) || hour > 23 || minute > 59 || second > 59 {
        return None;
    }
    Some(Stamp { year, month, day, hour, minute, second, micro })
}

/// `parse_stamp`'s fast path for the canonical tape stamp. Every byte at a
/// fixed position is checked, so the slices below never fall off a char
/// boundary or past the end; any other shape returns `None` and the general
/// path decides. The `.` fraction is 1 to 6 digits, zero-padded on the right,
/// exactly as the general path's pad-then-truncate does.
fn parse_canonical_stamp(s: &str) -> Option<Stamp> {
    let bytes = s.as_bytes();
    let dot = bytes.len().checked_sub(1)?;
    if bytes.get(dot) != Some(&b'Z') {
        return None;
    }
    let core = &bytes[..dot];
    let (main, frac) = match core.iter().position(|&b| b == b'.') {
        Some(at) => (&core[..at], &core[at + 1..]),
        None => (core, &[][..]),
    };
    if main.len() != 19 || frac.len() > 6 || !frac.iter().all(u8::is_ascii_digit) {
        return None;
    }
    if main[4] != b'-' || main[7] != b'-' || main[10] != b'T' || main[13] != b':' || main[16] != b':' {
        return None;
    }
    let two = |at: usize| -> Option<u32> {
        let (hi, lo) = (main[at], main[at + 1]);
        if !(hi.is_ascii_digit() && lo.is_ascii_digit()) {
            return None;
        }
        Some((hi - b'0') as u32 * 10 + (lo - b'0') as u32)
    };
    let year = two(0)? * 100 + two(2)?;
    let (month, day) = (two(5)?, two(8)?);
    let (hour, minute, second) = (two(11)?, two(14)?, two(17)?);
    if !(1..=12).contains(&month) || !(1..=31).contains(&day) || hour > 23 || minute > 59 || second > 59 {
        return None;
    }
    let mut micro = 0u32;
    for &b in frac {
        micro = micro * 10 + (b - b'0') as u32;
    }
    for _ in frac.len()..6 {
        micro *= 10;
    }
    Some(Stamp { year: year as i32, month, day, hour, minute, second, micro })
}

// Exact byte equivalent of `str::split(' ')`: ASCII 0x20 never occurs inside
// a multi-byte UTF-8 sequence, so segmenting bytes on it yields the same
// slices, including leading/trailing empties. Avoids `CharSearcher` overhead
// on the per-entry control paths (26.8M Ir in the 10.353 profile).
struct SplitSpace<'a> {
    s: &'a str,
    pos: usize,
    done: bool,
}

impl<'a> SplitSpace<'a> {
    fn new(s: &'a str) -> Self {
        SplitSpace { s, pos: 0, done: false }
    }
}

impl<'a> Iterator for SplitSpace<'a> {
    type Item = &'a str;
    fn next(&mut self) -> Option<&'a str> {
        if self.done {
            return None;
        }
        let bytes = self.s.as_bytes();
        match bytes[self.pos..].iter().position(|&b| b == b' ') {
            Some(i) => {
                let seg = &self.s[self.pos..self.pos + i];
                self.pos += i + 1;
                Some(seg)
            }
            None => {
                self.done = true;
                Some(&self.s[self.pos..])
            }
        }
    }
}

// OBS_RE.fullmatch("seed observation <role>( sha256=<64 hex>)?")
fn obs_match(line: &str) -> Option<&str> {
    let rest = line.strip_prefix("seed observation ")?;
    let (role, tail) = match find_space(rest.as_bytes()) {
        Some(i) => (&rest[..i], &rest[i + 1..]),
        None => (rest, ""),
    };
    if role.is_empty() || !role.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-') {
        return None;
    }
    if !tail.is_empty() {
        let sha = tail.strip_prefix("sha256=")?;
        if sha.len() != 64 || !sha.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) {
            return None;
        }
    }
    Some(role)
}

// Lifecycle decode of a seed body: (kind, role). Only the fields the fold uses
// (kind and role) are kept. `Err` is a ProtocolError (malformed reserved line).
fn decode_lifecycle(body: &str) -> Result<Option<(&'static str, String)>, ()> {
    // Python str.splitlines splits on more breaks than '\n'. This scan only
    // takes the first '\n' line of the body; the places where the full split
    // matters go through `first_line` (line 101), whose break set is pinned to
    // Python by `natural_prose_matches_python` and
    // `unicode_addressing_matches_python`.
    let header = match find_newline(body.as_bytes()) {
        Some(nl) => &body[..nl],
        None => body,
    };
    if let Some(rest) = header.strip_prefix("seed wake ") {
        // seed wake <role> observation=N( event=M)?( task=S)?
        let mut it = SplitSpace::new(rest);
        let role = it.next().unwrap_or("");
        let obs = it.next().unwrap_or("");
        let mut ok = valid_role(role) && obs.strip_prefix("observation=").map(is_pos_int).unwrap_or(false);
        if ok {
            for extra in it {
                if let Some(v) = extra.strip_prefix("event=") {
                    ok &= is_pos_int(v);
                } else if let Some(v) = extra.strip_prefix("task=") {
                    ok &= !v.is_empty() && !v.contains(char::is_whitespace);
                } else {
                    ok = false;
                }
            }
        }
        if ok {
            return Ok(Some(("wake", role.to_string())));
        }
    } else if let Some(rest) = header.strip_prefix("seed yield ") {
        // seed yield <role> wake=N( continue=1)?
        let mut it = SplitSpace::new(rest);
        let role = it.next().unwrap_or("");
        let wake = it.next().unwrap_or("");
        let mut ok = valid_role(role) && wake.strip_prefix("wake=").map(is_pos_int).unwrap_or(false);
        for extra in it {
            ok &= extra == "continue=1";
        }
        if ok {
            return Ok(Some(("yield", role.to_string())));
        }
    } else if let Some(rest) = header.strip_prefix("seed clear ") {
        // seed clear <role> after=N
        let mut it = SplitSpace::new(rest);
        let role = it.next().unwrap_or("");
        let after = it.next().unwrap_or("");
        let ok = valid_role(role) && after.strip_prefix("after=").map(is_pos_int).unwrap_or(false) && it.next().is_none();
        if ok {
            return Ok(Some(("clear", role.to_string())));
        }
    }
    // _RESERVED = "\s*seed (?:wake|yield|clear)(?:\s|\Z)"
    let trimmed = header.trim_start();
    if let Some(rest) = trimmed.strip_prefix("seed ") {
        for kw in ["wake", "yield", "clear"] {
            if rest == kw || rest.strip_prefix(kw).map_or(false, |t| t.starts_with(' ')) {
                return Err(());
            }
        }
    }
    Ok(None)
}

fn valid_role(r: &str) -> bool {
    !r.is_empty() && r.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

fn is_pos_int(v: &str) -> bool {
    !v.is_empty() && !v.starts_with('0') && v.bytes().all(|b| b.is_ascii_digit())
}

// _DM_CANONICAL.fullmatch(r"\[dm\] to=(\S+)") -> the group
fn dm_canonical(first: &str) -> Option<&str> {
    let rest = first.strip_prefix("[dm] to=")?;
    if rest.is_empty() || rest.chars().any(char::is_whitespace) {
        return None;
    }
    Some(rest)
}

fn valid_slug(s: &str) -> bool {
    let b = s.as_bytes();
    if b.is_empty() || b.len() > 64 {
        return false;
    }
    if !(b[0].is_ascii_lowercase() || b[0].is_ascii_digit()) {
        return false;
    }
    b[1..].iter().all(|&c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
}

// wall_text.addressed(entry, role): the permission form, then the canonical DM.
// `first` is `first_line(&e.body)`, computed once per entry by the fold.
fn addressed(e: &Frame<'_>, role: &str, first: &str) -> bool {
    if e.source == "operator/permissions" {
        if let Some(rest) = first.strip_prefix("[permission] id=") {
            if let Some((_, tail)) = rest.split_once(" decision=") {
                if let Some((decision, tail2)) = tail.split_once(" owner=") {
                    if decision == "granted" || decision == "revoked" {
                        let owner = tail2.split_whitespace().next().unwrap_or("");
                        if !owner.is_empty() {
                            return owner == role;
                        }
                    }
                }
            }
        }
    }
    // The role and `me` comparisons take a slice, never a formatted String:
    // `addressed` runs once per entry (~315k), so the two `format!`s here were
    // ~630k alloc/free pairs per fold (callgrind: main -> format_inner 1.59%).
    if e.source == role || e.source.strip_prefix("mind/") == Some(role) {
        return false;
    }
    let me = e.source.strip_prefix("mind/").unwrap_or(&e.source);
    // feed/wall_text `_dm_recipient_of`: a line that fullmatches `[dm] to=X` is canonical and never falls
    // through to prose; anything else goes to the natural-prose pattern.
    if let Some(recip) = dm_canonical(first) {
        if recip == me || recip.strip_prefix("mind/") == Some(me) {
            return false;
        }
        return valid_slug(recip) && recip == role;
    }
    natural_names(first, &e.source, me, role)
}

// Python `\s` on str: Unicode whitespace plus the information separators U+001C..U+001F.
fn is_py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

// Code points >= 0x80 that Python's `re` `\w` matches (`str.isalnum()` or `_`),
// generated by re.fullmatch(r'\w', chr(cp)) over every code point: 744 ranges.
// Rust's `is_alphanumeric` differs on 11,171 of them (it counts non-ASCII
// combining marks, which Python's \w excludes), so the lookahead uses this.
const PY_WORD_RANGES: &[(u32, u32)] = &[
    (0xaa, 0xaa), (0xb2, 0xb3), (0xb5, 0xb5), (0xb9, 0xba), (0xbc, 0xbe), (0xc0, 0xd6),
    (0xd8, 0xf6), (0xf8, 0x2c1), (0x2c6, 0x2d1), (0x2e0, 0x2e4), (0x2ec, 0x2ec), (0x2ee, 0x2ee),
    (0x370, 0x374), (0x376, 0x377), (0x37a, 0x37d), (0x37f, 0x37f), (0x386, 0x386), (0x388, 0x38a),
    (0x38c, 0x38c), (0x38e, 0x3a1), (0x3a3, 0x3f5), (0x3f7, 0x481), (0x48a, 0x52f), (0x531, 0x556),
    (0x559, 0x559), (0x560, 0x588), (0x5d0, 0x5ea), (0x5ef, 0x5f2), (0x620, 0x64a), (0x660, 0x669),
    (0x66e, 0x66f), (0x671, 0x6d3), (0x6d5, 0x6d5), (0x6e5, 0x6e6), (0x6ee, 0x6fc), (0x6ff, 0x6ff),
    (0x710, 0x710), (0x712, 0x72f), (0x74d, 0x7a5), (0x7b1, 0x7b1), (0x7c0, 0x7ea), (0x7f4, 0x7f5),
    (0x7fa, 0x7fa), (0x800, 0x815), (0x81a, 0x81a), (0x824, 0x824), (0x828, 0x828), (0x840, 0x858),
    (0x860, 0x86a), (0x870, 0x887), (0x889, 0x88e), (0x8a0, 0x8c9), (0x904, 0x939), (0x93d, 0x93d),
    (0x950, 0x950), (0x958, 0x961), (0x966, 0x96f), (0x971, 0x980), (0x985, 0x98c), (0x98f, 0x990),
    (0x993, 0x9a8), (0x9aa, 0x9b0), (0x9b2, 0x9b2), (0x9b6, 0x9b9), (0x9bd, 0x9bd), (0x9ce, 0x9ce),
    (0x9dc, 0x9dd), (0x9df, 0x9e1), (0x9e6, 0x9f1), (0x9f4, 0x9f9), (0x9fc, 0x9fc), (0xa05, 0xa0a),
    (0xa0f, 0xa10), (0xa13, 0xa28), (0xa2a, 0xa30), (0xa32, 0xa33), (0xa35, 0xa36), (0xa38, 0xa39),
    (0xa59, 0xa5c), (0xa5e, 0xa5e), (0xa66, 0xa6f), (0xa72, 0xa74), (0xa85, 0xa8d), (0xa8f, 0xa91),
    (0xa93, 0xaa8), (0xaaa, 0xab0), (0xab2, 0xab3), (0xab5, 0xab9), (0xabd, 0xabd), (0xad0, 0xad0),
    (0xae0, 0xae1), (0xae6, 0xaef), (0xaf9, 0xaf9), (0xb05, 0xb0c), (0xb0f, 0xb10), (0xb13, 0xb28),
    (0xb2a, 0xb30), (0xb32, 0xb33), (0xb35, 0xb39), (0xb3d, 0xb3d), (0xb5c, 0xb5d), (0xb5f, 0xb61),
    (0xb66, 0xb6f), (0xb71, 0xb77), (0xb83, 0xb83), (0xb85, 0xb8a), (0xb8e, 0xb90), (0xb92, 0xb95),
    (0xb99, 0xb9a), (0xb9c, 0xb9c), (0xb9e, 0xb9f), (0xba3, 0xba4), (0xba8, 0xbaa), (0xbae, 0xbb9),
    (0xbd0, 0xbd0), (0xbe6, 0xbf2), (0xc05, 0xc0c), (0xc0e, 0xc10), (0xc12, 0xc28), (0xc2a, 0xc39),
    (0xc3d, 0xc3d), (0xc58, 0xc5a), (0xc5d, 0xc5d), (0xc60, 0xc61), (0xc66, 0xc6f), (0xc78, 0xc7e),
    (0xc80, 0xc80), (0xc85, 0xc8c), (0xc8e, 0xc90), (0xc92, 0xca8), (0xcaa, 0xcb3), (0xcb5, 0xcb9),
    (0xcbd, 0xcbd), (0xcdd, 0xcde), (0xce0, 0xce1), (0xce6, 0xcef), (0xcf1, 0xcf2), (0xd04, 0xd0c),
    (0xd0e, 0xd10), (0xd12, 0xd3a), (0xd3d, 0xd3d), (0xd4e, 0xd4e), (0xd54, 0xd56), (0xd58, 0xd61),
    (0xd66, 0xd78), (0xd7a, 0xd7f), (0xd85, 0xd96), (0xd9a, 0xdb1), (0xdb3, 0xdbb), (0xdbd, 0xdbd),
    (0xdc0, 0xdc6), (0xde6, 0xdef), (0xe01, 0xe30), (0xe32, 0xe33), (0xe40, 0xe46), (0xe50, 0xe59),
    (0xe81, 0xe82), (0xe84, 0xe84), (0xe86, 0xe8a), (0xe8c, 0xea3), (0xea5, 0xea5), (0xea7, 0xeb0),
    (0xeb2, 0xeb3), (0xebd, 0xebd), (0xec0, 0xec4), (0xec6, 0xec6), (0xed0, 0xed9), (0xedc, 0xedf),
    (0xf00, 0xf00), (0xf20, 0xf33), (0xf40, 0xf47), (0xf49, 0xf6c), (0xf88, 0xf8c), (0x1000, 0x102a),
    (0x103f, 0x1049), (0x1050, 0x1055), (0x105a, 0x105d), (0x1061, 0x1061), (0x1065, 0x1066), (0x106e, 0x1070),
    (0x1075, 0x1081), (0x108e, 0x108e), (0x1090, 0x1099), (0x10a0, 0x10c5), (0x10c7, 0x10c7), (0x10cd, 0x10cd),
    (0x10d0, 0x10fa), (0x10fc, 0x1248), (0x124a, 0x124d), (0x1250, 0x1256), (0x1258, 0x1258), (0x125a, 0x125d),
    (0x1260, 0x1288), (0x128a, 0x128d), (0x1290, 0x12b0), (0x12b2, 0x12b5), (0x12b8, 0x12be), (0x12c0, 0x12c0),
    (0x12c2, 0x12c5), (0x12c8, 0x12d6), (0x12d8, 0x1310), (0x1312, 0x1315), (0x1318, 0x135a), (0x1369, 0x137c),
    (0x1380, 0x138f), (0x13a0, 0x13f5), (0x13f8, 0x13fd), (0x1401, 0x166c), (0x166f, 0x167f), (0x1681, 0x169a),
    (0x16a0, 0x16ea), (0x16ee, 0x16f8), (0x1700, 0x1711), (0x171f, 0x1731), (0x1740, 0x1751), (0x1760, 0x176c),
    (0x176e, 0x1770), (0x1780, 0x17b3), (0x17d7, 0x17d7), (0x17dc, 0x17dc), (0x17e0, 0x17e9), (0x17f0, 0x17f9),
    (0x1810, 0x1819), (0x1820, 0x1878), (0x1880, 0x1884), (0x1887, 0x18a8), (0x18aa, 0x18aa), (0x18b0, 0x18f5),
    (0x1900, 0x191e), (0x1946, 0x196d), (0x1970, 0x1974), (0x1980, 0x19ab), (0x19b0, 0x19c9), (0x19d0, 0x19da),
    (0x1a00, 0x1a16), (0x1a20, 0x1a54), (0x1a80, 0x1a89), (0x1a90, 0x1a99), (0x1aa7, 0x1aa7), (0x1b05, 0x1b33),
    (0x1b45, 0x1b4c), (0x1b50, 0x1b59), (0x1b83, 0x1ba0), (0x1bae, 0x1be5), (0x1c00, 0x1c23), (0x1c40, 0x1c49),
    (0x1c4d, 0x1c7d), (0x1c80, 0x1c88), (0x1c90, 0x1cba), (0x1cbd, 0x1cbf), (0x1ce9, 0x1cec), (0x1cee, 0x1cf3),
    (0x1cf5, 0x1cf6), (0x1cfa, 0x1cfa), (0x1d00, 0x1dbf), (0x1e00, 0x1f15), (0x1f18, 0x1f1d), (0x1f20, 0x1f45),
    (0x1f48, 0x1f4d), (0x1f50, 0x1f57), (0x1f59, 0x1f59), (0x1f5b, 0x1f5b), (0x1f5d, 0x1f5d), (0x1f5f, 0x1f7d),
    (0x1f80, 0x1fb4), (0x1fb6, 0x1fbc), (0x1fbe, 0x1fbe), (0x1fc2, 0x1fc4), (0x1fc6, 0x1fcc), (0x1fd0, 0x1fd3),
    (0x1fd6, 0x1fdb), (0x1fe0, 0x1fec), (0x1ff2, 0x1ff4), (0x1ff6, 0x1ffc), (0x2070, 0x2071), (0x2074, 0x2079),
    (0x207f, 0x2089), (0x2090, 0x209c), (0x2102, 0x2102), (0x2107, 0x2107), (0x210a, 0x2113), (0x2115, 0x2115),
    (0x2119, 0x211d), (0x2124, 0x2124), (0x2126, 0x2126), (0x2128, 0x2128), (0x212a, 0x212d), (0x212f, 0x2139),
    (0x213c, 0x213f), (0x2145, 0x2149), (0x214e, 0x214e), (0x2150, 0x2189), (0x2460, 0x249b), (0x24ea, 0x24ff),
    (0x2776, 0x2793), (0x2c00, 0x2ce4), (0x2ceb, 0x2cee), (0x2cf2, 0x2cf3), (0x2cfd, 0x2cfd), (0x2d00, 0x2d25),
    (0x2d27, 0x2d27), (0x2d2d, 0x2d2d), (0x2d30, 0x2d67), (0x2d6f, 0x2d6f), (0x2d80, 0x2d96), (0x2da0, 0x2da6),
    (0x2da8, 0x2dae), (0x2db0, 0x2db6), (0x2db8, 0x2dbe), (0x2dc0, 0x2dc6), (0x2dc8, 0x2dce), (0x2dd0, 0x2dd6),
    (0x2dd8, 0x2dde), (0x2e2f, 0x2e2f), (0x3005, 0x3007), (0x3021, 0x3029), (0x3031, 0x3035), (0x3038, 0x303c),
    (0x3041, 0x3096), (0x309d, 0x309f), (0x30a1, 0x30fa), (0x30fc, 0x30ff), (0x3105, 0x312f), (0x3131, 0x318e),
    (0x3192, 0x3195), (0x31a0, 0x31bf), (0x31f0, 0x31ff), (0x3220, 0x3229), (0x3248, 0x324f), (0x3251, 0x325f),
    (0x3280, 0x3289), (0x32b1, 0x32bf), (0x3400, 0x4dbf), (0x4e00, 0xa48c), (0xa4d0, 0xa4fd), (0xa500, 0xa60c),
    (0xa610, 0xa62b), (0xa640, 0xa66e), (0xa67f, 0xa69d), (0xa6a0, 0xa6ef), (0xa717, 0xa71f), (0xa722, 0xa788),
    (0xa78b, 0xa7ca), (0xa7d0, 0xa7d1), (0xa7d3, 0xa7d3), (0xa7d5, 0xa7d9), (0xa7f2, 0xa801), (0xa803, 0xa805),
    (0xa807, 0xa80a), (0xa80c, 0xa822), (0xa830, 0xa835), (0xa840, 0xa873), (0xa882, 0xa8b3), (0xa8d0, 0xa8d9),
    (0xa8f2, 0xa8f7), (0xa8fb, 0xa8fb), (0xa8fd, 0xa8fe), (0xa900, 0xa925), (0xa930, 0xa946), (0xa960, 0xa97c),
    (0xa984, 0xa9b2), (0xa9cf, 0xa9d9), (0xa9e0, 0xa9e4), (0xa9e6, 0xa9fe), (0xaa00, 0xaa28), (0xaa40, 0xaa42),
    (0xaa44, 0xaa4b), (0xaa50, 0xaa59), (0xaa60, 0xaa76), (0xaa7a, 0xaa7a), (0xaa7e, 0xaaaf), (0xaab1, 0xaab1),
    (0xaab5, 0xaab6), (0xaab9, 0xaabd), (0xaac0, 0xaac0), (0xaac2, 0xaac2), (0xaadb, 0xaadd), (0xaae0, 0xaaea),
    (0xaaf2, 0xaaf4), (0xab01, 0xab06), (0xab09, 0xab0e), (0xab11, 0xab16), (0xab20, 0xab26), (0xab28, 0xab2e),
    (0xab30, 0xab5a), (0xab5c, 0xab69), (0xab70, 0xabe2), (0xabf0, 0xabf9), (0xac00, 0xd7a3), (0xd7b0, 0xd7c6),
    (0xd7cb, 0xd7fb), (0xf900, 0xfa6d), (0xfa70, 0xfad9), (0xfb00, 0xfb06), (0xfb13, 0xfb17), (0xfb1d, 0xfb1d),
    (0xfb1f, 0xfb28), (0xfb2a, 0xfb36), (0xfb38, 0xfb3c), (0xfb3e, 0xfb3e), (0xfb40, 0xfb41), (0xfb43, 0xfb44),
    (0xfb46, 0xfbb1), (0xfbd3, 0xfd3d), (0xfd50, 0xfd8f), (0xfd92, 0xfdc7), (0xfdf0, 0xfdfb), (0xfe70, 0xfe74),
    (0xfe76, 0xfefc), (0xff10, 0xff19), (0xff21, 0xff3a), (0xff41, 0xff5a), (0xff66, 0xffbe), (0xffc2, 0xffc7),
    (0xffca, 0xffcf), (0xffd2, 0xffd7), (0xffda, 0xffdc), (0x10000, 0x1000b), (0x1000d, 0x10026), (0x10028, 0x1003a),
    (0x1003c, 0x1003d), (0x1003f, 0x1004d), (0x10050, 0x1005d), (0x10080, 0x100fa), (0x10107, 0x10133), (0x10140, 0x10178),
    (0x1018a, 0x1018b), (0x10280, 0x1029c), (0x102a0, 0x102d0), (0x102e1, 0x102fb), (0x10300, 0x10323), (0x1032d, 0x1034a),
    (0x10350, 0x10375), (0x10380, 0x1039d), (0x103a0, 0x103c3), (0x103c8, 0x103cf), (0x103d1, 0x103d5), (0x10400, 0x1049d),
    (0x104a0, 0x104a9), (0x104b0, 0x104d3), (0x104d8, 0x104fb), (0x10500, 0x10527), (0x10530, 0x10563), (0x10570, 0x1057a),
    (0x1057c, 0x1058a), (0x1058c, 0x10592), (0x10594, 0x10595), (0x10597, 0x105a1), (0x105a3, 0x105b1), (0x105b3, 0x105b9),
    (0x105bb, 0x105bc), (0x10600, 0x10736), (0x10740, 0x10755), (0x10760, 0x10767), (0x10780, 0x10785), (0x10787, 0x107b0),
    (0x107b2, 0x107ba), (0x10800, 0x10805), (0x10808, 0x10808), (0x1080a, 0x10835), (0x10837, 0x10838), (0x1083c, 0x1083c),
    (0x1083f, 0x10855), (0x10858, 0x10876), (0x10879, 0x1089e), (0x108a7, 0x108af), (0x108e0, 0x108f2), (0x108f4, 0x108f5),
    (0x108fb, 0x1091b), (0x10920, 0x10939), (0x10980, 0x109b7), (0x109bc, 0x109cf), (0x109d2, 0x10a00), (0x10a10, 0x10a13),
    (0x10a15, 0x10a17), (0x10a19, 0x10a35), (0x10a40, 0x10a48), (0x10a60, 0x10a7e), (0x10a80, 0x10a9f), (0x10ac0, 0x10ac7),
    (0x10ac9, 0x10ae4), (0x10aeb, 0x10aef), (0x10b00, 0x10b35), (0x10b40, 0x10b55), (0x10b58, 0x10b72), (0x10b78, 0x10b91),
    (0x10ba9, 0x10baf), (0x10c00, 0x10c48), (0x10c80, 0x10cb2), (0x10cc0, 0x10cf2), (0x10cfa, 0x10d23), (0x10d30, 0x10d39),
    (0x10e60, 0x10e7e), (0x10e80, 0x10ea9), (0x10eb0, 0x10eb1), (0x10f00, 0x10f27), (0x10f30, 0x10f45), (0x10f51, 0x10f54),
    (0x10f70, 0x10f81), (0x10fb0, 0x10fcb), (0x10fe0, 0x10ff6), (0x11003, 0x11037), (0x11052, 0x1106f), (0x11071, 0x11072),
    (0x11075, 0x11075), (0x11083, 0x110af), (0x110d0, 0x110e8), (0x110f0, 0x110f9), (0x11103, 0x11126), (0x11136, 0x1113f),
    (0x11144, 0x11144), (0x11147, 0x11147), (0x11150, 0x11172), (0x11176, 0x11176), (0x11183, 0x111b2), (0x111c1, 0x111c4),
    (0x111d0, 0x111da), (0x111dc, 0x111dc), (0x111e1, 0x111f4), (0x11200, 0x11211), (0x11213, 0x1122b), (0x1123f, 0x11240),
    (0x11280, 0x11286), (0x11288, 0x11288), (0x1128a, 0x1128d), (0x1128f, 0x1129d), (0x1129f, 0x112a8), (0x112b0, 0x112de),
    (0x112f0, 0x112f9), (0x11305, 0x1130c), (0x1130f, 0x11310), (0x11313, 0x11328), (0x1132a, 0x11330), (0x11332, 0x11333),
    (0x11335, 0x11339), (0x1133d, 0x1133d), (0x11350, 0x11350), (0x1135d, 0x11361), (0x11400, 0x11434), (0x11447, 0x1144a),
    (0x11450, 0x11459), (0x1145f, 0x11461), (0x11480, 0x114af), (0x114c4, 0x114c5), (0x114c7, 0x114c7), (0x114d0, 0x114d9),
    (0x11580, 0x115ae), (0x115d8, 0x115db), (0x11600, 0x1162f), (0x11644, 0x11644), (0x11650, 0x11659), (0x11680, 0x116aa),
    (0x116b8, 0x116b8), (0x116c0, 0x116c9), (0x11700, 0x1171a), (0x11730, 0x1173b), (0x11740, 0x11746), (0x11800, 0x1182b),
    (0x118a0, 0x118f2), (0x118ff, 0x11906), (0x11909, 0x11909), (0x1190c, 0x11913), (0x11915, 0x11916), (0x11918, 0x1192f),
    (0x1193f, 0x1193f), (0x11941, 0x11941), (0x11950, 0x11959), (0x119a0, 0x119a7), (0x119aa, 0x119d0), (0x119e1, 0x119e1),
    (0x119e3, 0x119e3), (0x11a00, 0x11a00), (0x11a0b, 0x11a32), (0x11a3a, 0x11a3a), (0x11a50, 0x11a50), (0x11a5c, 0x11a89),
    (0x11a9d, 0x11a9d), (0x11ab0, 0x11af8), (0x11c00, 0x11c08), (0x11c0a, 0x11c2e), (0x11c40, 0x11c40), (0x11c50, 0x11c6c),
    (0x11c72, 0x11c8f), (0x11d00, 0x11d06), (0x11d08, 0x11d09), (0x11d0b, 0x11d30), (0x11d46, 0x11d46), (0x11d50, 0x11d59),
    (0x11d60, 0x11d65), (0x11d67, 0x11d68), (0x11d6a, 0x11d89), (0x11d98, 0x11d98), (0x11da0, 0x11da9), (0x11ee0, 0x11ef2),
    (0x11f02, 0x11f02), (0x11f04, 0x11f10), (0x11f12, 0x11f33), (0x11f50, 0x11f59), (0x11fb0, 0x11fb0), (0x11fc0, 0x11fd4),
    (0x12000, 0x12399), (0x12400, 0x1246e), (0x12480, 0x12543), (0x12f90, 0x12ff0), (0x13000, 0x1342f), (0x13441, 0x13446),
    (0x14400, 0x14646), (0x16800, 0x16a38), (0x16a40, 0x16a5e), (0x16a60, 0x16a69), (0x16a70, 0x16abe), (0x16ac0, 0x16ac9),
    (0x16ad0, 0x16aed), (0x16b00, 0x16b2f), (0x16b40, 0x16b43), (0x16b50, 0x16b59), (0x16b5b, 0x16b61), (0x16b63, 0x16b77),
    (0x16b7d, 0x16b8f), (0x16e40, 0x16e96), (0x16f00, 0x16f4a), (0x16f50, 0x16f50), (0x16f93, 0x16f9f), (0x16fe0, 0x16fe1),
    (0x16fe3, 0x16fe3), (0x17000, 0x187f7), (0x18800, 0x18cd5), (0x18d00, 0x18d08), (0x1aff0, 0x1aff3), (0x1aff5, 0x1affb),
    (0x1affd, 0x1affe), (0x1b000, 0x1b122), (0x1b132, 0x1b132), (0x1b150, 0x1b152), (0x1b155, 0x1b155), (0x1b164, 0x1b167),
    (0x1b170, 0x1b2fb), (0x1bc00, 0x1bc6a), (0x1bc70, 0x1bc7c), (0x1bc80, 0x1bc88), (0x1bc90, 0x1bc99), (0x1d2c0, 0x1d2d3),
    (0x1d2e0, 0x1d2f3), (0x1d360, 0x1d378), (0x1d400, 0x1d454), (0x1d456, 0x1d49c), (0x1d49e, 0x1d49f), (0x1d4a2, 0x1d4a2),
    (0x1d4a5, 0x1d4a6), (0x1d4a9, 0x1d4ac), (0x1d4ae, 0x1d4b9), (0x1d4bb, 0x1d4bb), (0x1d4bd, 0x1d4c3), (0x1d4c5, 0x1d505),
    (0x1d507, 0x1d50a), (0x1d50d, 0x1d514), (0x1d516, 0x1d51c), (0x1d51e, 0x1d539), (0x1d53b, 0x1d53e), (0x1d540, 0x1d544),
    (0x1d546, 0x1d546), (0x1d54a, 0x1d550), (0x1d552, 0x1d6a5), (0x1d6a8, 0x1d6c0), (0x1d6c2, 0x1d6da), (0x1d6dc, 0x1d6fa),
    (0x1d6fc, 0x1d714), (0x1d716, 0x1d734), (0x1d736, 0x1d74e), (0x1d750, 0x1d76e), (0x1d770, 0x1d788), (0x1d78a, 0x1d7a8),
    (0x1d7aa, 0x1d7c2), (0x1d7c4, 0x1d7cb), (0x1d7ce, 0x1d7ff), (0x1df00, 0x1df1e), (0x1df25, 0x1df2a), (0x1e030, 0x1e06d),
    (0x1e100, 0x1e12c), (0x1e137, 0x1e13d), (0x1e140, 0x1e149), (0x1e14e, 0x1e14e), (0x1e290, 0x1e2ad), (0x1e2c0, 0x1e2eb),
    (0x1e2f0, 0x1e2f9), (0x1e4d0, 0x1e4eb), (0x1e4f0, 0x1e4f9), (0x1e7e0, 0x1e7e6), (0x1e7e8, 0x1e7eb), (0x1e7ed, 0x1e7ee),
    (0x1e7f0, 0x1e7fe), (0x1e800, 0x1e8c4), (0x1e8c7, 0x1e8cf), (0x1e900, 0x1e943), (0x1e94b, 0x1e94b), (0x1e950, 0x1e959),
    (0x1ec71, 0x1ecab), (0x1ecad, 0x1ecaf), (0x1ecb1, 0x1ecb4), (0x1ed01, 0x1ed2d), (0x1ed2f, 0x1ed3d), (0x1ee00, 0x1ee03),
    (0x1ee05, 0x1ee1f), (0x1ee21, 0x1ee22), (0x1ee24, 0x1ee24), (0x1ee27, 0x1ee27), (0x1ee29, 0x1ee32), (0x1ee34, 0x1ee37),
    (0x1ee39, 0x1ee39), (0x1ee3b, 0x1ee3b), (0x1ee42, 0x1ee42), (0x1ee47, 0x1ee47), (0x1ee49, 0x1ee49), (0x1ee4b, 0x1ee4b),
    (0x1ee4d, 0x1ee4f), (0x1ee51, 0x1ee52), (0x1ee54, 0x1ee54), (0x1ee57, 0x1ee57), (0x1ee59, 0x1ee59), (0x1ee5b, 0x1ee5b),
    (0x1ee5d, 0x1ee5d), (0x1ee5f, 0x1ee5f), (0x1ee61, 0x1ee62), (0x1ee64, 0x1ee64), (0x1ee67, 0x1ee6a), (0x1ee6c, 0x1ee72),
    (0x1ee74, 0x1ee77), (0x1ee79, 0x1ee7c), (0x1ee7e, 0x1ee7e), (0x1ee80, 0x1ee89), (0x1ee8b, 0x1ee9b), (0x1eea1, 0x1eea3),
    (0x1eea5, 0x1eea9), (0x1eeab, 0x1eebb), (0x1f100, 0x1f10c), (0x1fbf0, 0x1fbf9), (0x20000, 0x2a6df), (0x2a700, 0x2b739),
    (0x2b740, 0x2b81d), (0x2b820, 0x2cea1), (0x2ceb0, 0x2ebe0), (0x2f800, 0x2fa1d), (0x30000, 0x3134a), (0x31350, 0x323af),
];

fn is_py_word(c: char) -> bool {
    if c == '_' || c.is_ascii_alphanumeric() {
        return true;
    }
    let cp = c as u32;
    if cp < 0x80 {
        return false;
    }
    PY_WORD_RANGES
        .binary_search_by(|&(lo, hi)| {
            if hi < cp {
                std::cmp::Ordering::Less
            } else if lo > cp {
                std::cmp::Ordering::Greater
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

// `re.IGNORECASE` for a literal ASCII letter: Python folds to the same letter
// the four extra code points `re` adds (ſ s, K k, ı i, İ i), which ASCII-only
// folding misses. Most tapes never carry them; a tape that does must not
// silently diverge.
fn eq_ignore_case(c: char, want: char) -> bool {
    c.eq_ignore_ascii_case(&want)
        || matches!((want, c), ('s', '\u{17f}') | ('k', '\u{212a}') | ('i', '\u{131}') | ('i', '\u{130}'))
}

// Match the literal `lit` against `s` from `pos` with Python's ASCII-letter
// IGNORECASE (eq_ignore_case keeps the four non-ASCII `re` foldings). The
// byte loop is the all-ASCII path; a non-ASCII byte on either side falls back
// to scalar char matching from the same boundary.
fn match_ignore_case(s: &str, mut pos: usize, lit: &str) -> Option<usize> {
    let sb = s.as_bytes();
    let lb = lit.as_bytes();
    let mut j = 0usize;
    while j < lb.len() {
        let b = *sb.get(pos)?;
        if b < 0x80 && lb[j] < 0x80 {
            if !b.eq_ignore_ascii_case(&lb[j]) {
                return None;
            }
            pos += 1;
            j += 1;
        } else {
            let mut rest = &s[pos..];
            for want in lit[j..].chars() {
                let c = rest.chars().next()?;
                if !eq_ignore_case(c, want) {
                    return None;
                }
                rest = &rest[c.len_utf8()..];
            }
            return Some(s.len() - rest.len());
        }
    }
    Some(pos)
}

fn is_ascii_py_space(b: u8) -> bool {
    b == b' ' || (b >= 0x09 && b <= 0x0d) || (b >= 0x1c && b <= 0x1f)
}

fn skip_py_space(s: &str, mut pos: usize) -> usize {
    let sb = s.as_bytes();
    while pos < sb.len() {
        let b = sb[pos];
        if b < 0x80 {
            if is_ascii_py_space(b) {
                pos += 1;
            } else {
                break;
            }
        } else {
            let c = s[pos..].chars().next().expect("valid UTF-8");
            if is_py_space(c) {
                pos += c.len_utf8();
            } else {
                break;
            }
        }
    }
    pos
}

// One alternative of `(?:SOURCE\s+|ME\s+)?to[=\s]\s*([a-z][a-z0-9-]*)(?![\w/-])` anchored at the start
// (`_natural_dm_pattern`, re.IGNORECASE). `prefix` is None for the skipped optional group. Returns the
// lower-cased name group when this alternative matches.
fn natural_alt(s: &str, prefix: Option<&str>) -> Option<String> {
    let mut pos = 0usize;
    if let Some(p) = prefix {
        pos = match_ignore_case(s, pos, p)?;
        let trimmed = skip_py_space(s, pos);
        if trimmed == pos {
            return None;
        }
        pos = trimmed;
    }
    pos = match_ignore_case(s, pos, "to")?;
    let sb = s.as_bytes();
    let sep = *sb.get(pos)?;
    let sep_len = if sep == b'=' {
        1
    } else if sep < 0x80 {
        if !is_ascii_py_space(sep) {
            return None;
        }
        1
    } else {
        let c = s[pos..].chars().next()?;
        if !is_py_space(c) {
            return None;
        }
        c.len_utf8()
    };
    pos = skip_py_space(s, pos + sep_len);
    let first = *sb.get(pos)?;
    if !first.is_ascii_alphabetic() {
        return None;
    }
    let start = pos;
    while pos < sb.len() {
        let b = sb[pos];
        if b.is_ascii_alphanumeric() || b == b'-' {
            pos += 1;
        } else {
            break;
        }
    }
    if pos < sb.len() {
        let b = sb[pos];
        if b < 0x80 {
            if b.is_ascii_alphanumeric() || b == b'_' || b == b'/' || b == b'-' {
                return None;
            }
        } else {
            let c = s[pos..].chars().next().expect("valid UTF-8");
            if is_py_word(c) || c == '/' || c == '-' {
                return None;
            }
        }
    }
    Some(s[start..pos].to_ascii_lowercase())
}

// `_dm_recipient_of` for the prose path with roles = (role,): the named role counts only when it is ROLE
// and the sender is not ROLE. Alternatives are tried in the regex's order: source, own role, none.
// When `me == source` (every source without a `mind/` prefix) the second alternative is identical to
// the first, so it is skipped instead of re-scanning the first line.
fn natural_names(first: &str, source: &str, me: &str, role: &str) -> bool {
    if let Some(name) = natural_alt(first, Some(source)) {
        return name == role && role != me;
    }
    if me != source {
        if let Some(name) = natural_alt(first, Some(me)) {
            return name == role && role != me;
        }
    }
    if let Some(name) = natural_alt(first, None) {
        return name == role && role != me;
    }
    false
}

#[derive(Default)]
struct Row {
    control: Vec<usize>,
    inbox: Vec<usize>,
    recent: Vec<usize>,
    sources: HashMap<String, (Stamp, SeqKey, usize)>,
    yield_: Option<(Stamp, SeqKey, usize)>,
    // References the view holds to each index (an entry can sit in both the
    // inbox and the recent ring), and the entry itself once referenced. The
    // second pass over the tape is gone: what the view selects is retained
    // here as the fold goes, and released when its last reference leaves.
    refs: IndexMap<usize, usize>,
    held: IndexMap<usize, Entry>,
}

#[derive(Clone, Copy)]
enum List {
    Inbox,
    Recent,
}

impl Row {
    fn hold(&mut self, i: usize) {
        *self.refs.entry(i).or_insert(0) += 1;
    }

    fn release(&mut self, i: usize) {
        if let Some(n) = self.refs.get_mut(&i) {
            *n -= 1;
            if *n == 0 {
                self.refs.remove(&i);
                self.held.remove(&i);
            }
        }
    }

    fn push_control(&mut self, i: usize) {
        // The view selects the whole control list, and it is never pruned, so
        // each entry holds one reference for as long as the fold runs.
        self.control.push(i);
        self.hold(i);
    }

    fn list(&mut self, which: List) -> &mut Vec<usize> {
        match which {
            List::Inbox => &mut self.inbox,
            List::Recent => &mut self.recent,
        }
    }

    fn push_bounded(&mut self, which: List, item: usize, cap: usize) {
        let evicted = {
            let v = self.list(which);
            if v.len() == cap {
                Some(v.remove(0))
            } else {
                None
            }
        };
        if let Some(old) = evicted {
            self.release(old);
        }
        self.list(which).push(item);
        self.hold(item);
    }
}

// Python's candidate key is `f"chat.log {seq} {source}"`, compared
// lexicographically within a bucket where `source` is fixed. That reduces to
// the decimal digits of `seq` compared as bytes (prefix shorter < longer,
// matching the space that follows the digits in the formatted string). Hold
// the digits on the stack instead of allocating a String per entry.
#[derive(Clone, Copy, Debug)]
struct SeqKey {
    len: u8,
    digits: [u8; 20],
}

impl SeqKey {
    fn new(mut n: u64) -> Self {
        let mut buf = [0u8; 20];
        let mut i = 20;
        loop {
            i -= 1;
            buf[i] = b'0' + (n % 10) as u8;
            n /= 10;
            if n == 0 {
                break;
            }
        }
        let len = 20 - i;
        let mut digits = [0u8; 20];
        digits[..len].copy_from_slice(&buf[i..]);
        SeqKey { len: len as u8, digits }
    }

    fn as_bytes(&self) -> &[u8] {
        &self.digits[..self.len as usize]
    }
}

impl PartialEq for SeqKey {
    fn eq(&self, other: &Self) -> bool {
        self.as_bytes() == other.as_bytes()
    }
}
impl Eq for SeqKey {}
impl PartialOrd for SeqKey {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
impl Ord for SeqKey {
    fn cmp(&self, other: &Self) -> Ordering {
        self.as_bytes().cmp(other.as_bytes())
    }
}

fn newer(cand: &(Stamp, SeqKey, usize), prev: &(Stamp, SeqKey, usize)) -> bool {
    (&cand.0, &cand.1) > (&prev.0, &prev.1)
}


// Fold one entry into the row. `i` is the entry's index in the tape, which is
// what the view selects. A kept index is retained (`held`) so the digest and
// `--view` need no second read of the tape; an unkept entry is dropped here.
fn fold_entry(row: &mut Row, e: &Frame<'_>, i: usize, role: &str) {
    let first = first_line(&e.body);
    let mut kept = false;
    // A well-formed `seed observation <r>` first line is never a permission
    // or a DM/prose recipient line, so `addressed` is false for it; skip the
    // DM scan for the 60% of the live tape these entries take.
    let mut check_addressed = true;
    if e.source == "seed" {
        let receipt = first;
        match obs_match(receipt) {
            Some(r) => {
                if r == role {
                    row.push_control(i);
                    kept = true;
                }
                check_addressed = false;
            }
            None => {
                // Python: a malformed control (ValueError/IndexError) is
                // keep=True, control=None, and the addressed check still
                // runs afterwards. So no `continue` here.
                let control = match decode_lifecycle(&e.body) {
                    Err(()) => None,
                    Ok(c) => c,
                };
                let keep = match &control {
                    Some((_, r)) => r == role,
                    None => true,
                };
                if keep {
                    row.push_control(i);
                    kept = true;
                }
                if let Some((kind, _)) = control {
                    if kind == "yield" {
                        match e.stamp {
                            None => {
                                row.push_control(i);
                                kept = true;
                            }
                            Some(stamp) => {
                                let cand = (stamp, SeqKey::new(e.sequence), i);
                                if row.yield_.as_ref().map_or(true, |p| newer(&cand, p)) {
                                    if let Some((_, _, old)) = row.yield_.replace(cand) {
                                        row.release(old);
                                    }
                                    row.hold(i);
                                    kept = true;
                                }
                            }
                        }
                    }
                }
            }
        }
    } else {
        row.push_bounded(List::Recent, i, 12);
        kept = true;
        match e.stamp {
            None => {
                row.push_control(i);
                kept = true;
            }
            Some(stamp) => {
                let cand = (stamp, SeqKey::new(e.sequence), i);
                let mut old_to_release = None;
                let better = match row.sources.get_mut(e.source) {
                    Some(prev) => {
                        if newer(&cand, prev) {
                            old_to_release = Some(prev.2);
                            *prev = cand;
                            true
                        } else {
                            false
                        }
                    }
                    None => {
                        row.sources.insert(e.source.to_owned(), cand);
                        true
                    }
                };
                if better {
                    if let Some(old) = old_to_release {
                        row.release(old);
                    }
                    row.hold(i);
                    kept = true;
                }
            }
        }
    }
    if check_addressed && addressed(e, role, first) {
        row.push_bounded(List::Inbox, i, 12);
        kept = true;
    }
    if kept {
        row.held.insert(i, Entry {
            sequence: e.sequence,
            timestamp: e.timestamp.to_owned(),
            source: e.source.to_owned(),
            body_start: e.body_start,
            body_end: e.body_end,
        });
    }
}

fn role_view(row: &Row) -> Vec<usize> {
    // View order is tape order: `held` is a HashMap, so sort the indices.
    let mut view: Vec<usize> = row.held.keys().copied().collect();
    view.sort_unstable();
    view
}


fn bad(msg: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, msg.to_string())
}

// Hand-written newline scan for the framing hot path. The `memchr` crate's
// runtime dispatch (three call layers) cost ~80 Ir per 135-byte line in the
// 2026-12-26 profile (`cg.add.new`: 186M Ir in memchr over 2.28M lines).
// SSE2 is baseline on x86_64; AVX2 is selected by the cached std feature
// check; lines shorter than 32 bytes (body terminators) stay on the scalar
// loop without a call.
#[inline]
fn find_newline(haystack: &[u8]) -> Option<usize> {
    #[cfg(target_arch = "x86_64")]
    {
        if haystack.len() < 32 {
            return haystack.iter().position(|&b| b == b'\n');
        }
        if std::is_x86_feature_detected!("avx2") {
            return unsafe { find_newline_avx2(haystack) };
        }
        return find_newline_sse2(haystack);
    }
    #[cfg(not(target_arch = "x86_64"))]
    haystack.iter().position(|&b| b == b'\n')
}

#[cfg(target_arch = "x86_64")]
#[inline]
fn find_newline_sse2(haystack: &[u8]) -> Option<usize> {
    let len = haystack.len();
    if len < 16 {
        return haystack.iter().position(|&b| b == b'\n');
    }
    unsafe {
        use std::arch::x86_64::*;
        let ptr = haystack.as_ptr();
        let needle = _mm_set1_epi8(b'\n' as i8);
        let mut i = 0usize;
        while i + 16 <= len {
            let v = _mm_loadu_si128(ptr.add(i) as *const __m128i);
            let m = _mm_movemask_epi8(_mm_cmpeq_epi8(v, needle)) as u32;
            if m != 0 {
                return Some(i + m.trailing_zeros() as usize);
            }
            i += 16;
        }
        if i < len {
            // Overlapping final block; positions before `i` were already checked.
            let start = len - 16;
            let v = _mm_loadu_si128(ptr.add(start) as *const __m128i);
            let m = _mm_movemask_epi8(_mm_cmpeq_epi8(v, needle)) as u32;
            if m != 0 {
                let pos = start + m.trailing_zeros() as usize;
                if pos >= i {
                    return Some(pos);
                }
            }
        }
        None
    }
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn find_newline_avx2(haystack: &[u8]) -> Option<usize> {
    use std::arch::x86_64::*;
    let len = haystack.len();
    if len < 32 {
        return haystack.iter().position(|&b| b == b'\n');
    }
    let ptr = haystack.as_ptr();
    let needle = _mm256_set1_epi8(b'\n' as i8);
    let mut i = 0usize;
    while i + 32 <= len {
        let v = _mm256_loadu_si256(ptr.add(i) as *const __m256i);
        let m = _mm256_movemask_epi8(_mm256_cmpeq_epi8(v, needle)) as u32;
        if m != 0 {
            return Some(i + m.trailing_zeros() as usize);
        }
        i += 32;
    }
    if i < len {
        // Overlapping final block; positions before `i` were already checked.
        let start = len - 32;
        let v = _mm256_loadu_si256(ptr.add(start) as *const __m256i);
        let m = _mm256_movemask_epi8(_mm256_cmpeq_epi8(v, needle)) as u32;
        if m != 0 {
            let pos = start + m.trailing_zeros() as usize;
            if pos >= i {
                return Some(pos);
            }
        }
    }
    None
}

// The tape's lines come out of one bounded buffer: take the next
// `\n`-terminated line from the already-read bytes (`find_newline`) and refill only when
// none is left. A partial line at the buffer's end keeps its bytes while the
// buffer has room to refill behind them; a line that fills the buffer without
// a newline is rejected as unterminated. `abs` is the logical read position
// (the start of the next unread line), which is what the `--size` bound checks,
// independent of how far the buffer has read ahead.
struct FastLines<R> {
    inner: R,
    buf: Vec<u8>,
    pos: usize,
    filled: usize,
    abs: u64,
}

impl<R: std::io::Read> FastLines<R> {
    fn new(inner: R, capacity: usize) -> Self {
        FastLines { inner, buf: vec![0; capacity], pos: 0, filled: 0, abs: 0 }
    }

    fn seek_to(&mut self, offset: u64) -> io::Result<()>
    where
        R: std::io::Seek,
    {
        self.inner.seek(std::io::SeekFrom::Start(offset))?;
        self.pos = 0;
        self.filled = 0;
        self.abs = offset;
        Ok(())
    }

    fn position(&self) -> u64 {
        self.abs
    }

    fn next_line(&mut self) -> io::Result<Option<&[u8]>> {
        loop {
            if let Some(i) = find_newline(&self.buf[self.pos..self.filled]) {
                let start = self.pos;
                self.pos += i + 1;
                self.abs += (i + 1) as u64;
                return Ok(Some(&self.buf[start..self.pos]));
            }
            if self.pos > 0 {
                self.buf.copy_within(self.pos..self.filled, 0);
                self.filled -= self.pos;
                self.pos = 0;
            }
            let n = self.inner.read(&mut self.buf[self.filled..])?;
            if n == 0 {
                return if self.filled == 0 { Ok(None) } else { Err(bad("unterminated line")) };
            }
            self.filled += n;
        }
    }
}

// The tape is overwhelmingly ASCII (3.345% of its lines carry any non-ASCII
// byte, plan 10.248), so an ASCII test answers most validations without
// entering the decoder: it compares whole words, not a branchy byte loop.
// On x86_64 std's `is_ascii` scans 64-byte SSE2 blocks cheaply but then walks
// the remainder a byte at a time (~5 Ir/byte), which was 55% of `text`'s self
// Ir (plan 10.338); the last partial block is re-checked here as one
// overlapping 64-byte load instead.
#[inline]
fn is_ascii_bytes(bytes: &[u8]) -> bool {
    #[cfg(target_arch = "x86_64")]
    {
        let len = bytes.len();
        if len >= 64 {
            unsafe {
                use std::arch::x86_64::*;
                let mut ptr = bytes.as_ptr();
                let end = ptr.add(len & !63);
                while ptr != end {
                    let block = ascii_block(ptr);
                    if _mm_movemask_epi8(block) != 0 {
                        return false;
                    }
                    ptr = ptr.add(64);
                }
                if len & 63 != 0 {
                    let tail = bytes.as_ptr().add(len - 64);
                    if _mm_movemask_epi8(ascii_block(tail)) != 0 {
                        return false;
                    }
                }
            }
            return true;
        }
    }
    bytes.is_ascii()
}

#[cfg(target_arch = "x86_64")]
#[inline]
unsafe fn ascii_block(ptr: *const u8) -> std::arch::x86_64::__m128i {
    use std::arch::x86_64::*;
    let a = _mm_loadu_si128(ptr as *const __m128i);
    let b = _mm_loadu_si128(ptr.add(16) as *const __m128i);
    let c = _mm_loadu_si128(ptr.add(32) as *const __m128i);
    let d = _mm_loadu_si128(ptr.add(48) as *const __m128i);
    _mm_or_si128(_mm_or_si128(a, b), _mm_or_si128(c, d))
}

/// One tape slice as `&str`: the cheap ASCII test first, the full decoder only
/// for the 3.3% of lines that can need it.
fn text(bytes: &[u8]) -> io::Result<&str> {
    if is_ascii_bytes(bytes) {
        // Safe by the check just made: every byte is ASCII, which is UTF-8.
        return Ok(unsafe { std::str::from_utf8_unchecked(bytes) });
    }
    simdutf8::compat::from_utf8(bytes).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))
}

// The header carries three space-separated fields: seq (20 ASCII digits),
// timestamp, source, then ` ::`. The generic `windows(2).position` and
// `iter().position` scans cost ~130M Ir over 318k headers (plan profile
// 2026-12-27); scan for the space bytes with the same AVX2/SSE2 shape as
// `find_newline`, then check the following byte.
#[inline]
fn find_space(haystack: &[u8]) -> Option<usize> {
    #[cfg(target_arch = "x86_64")]
    {
        if haystack.len() < 32 {
            return haystack.iter().position(|&b| b == b' ');
        }
        if std::is_x86_feature_detected!("avx2") {
            return unsafe { find_space_avx2(haystack) };
        }
        return find_space_sse2(haystack);
    }
    #[cfg(not(target_arch = "x86_64"))]
    haystack.iter().position(|&b| b == b' ')
}

#[cfg(target_arch = "x86_64")]
#[inline]
fn find_space_sse2(haystack: &[u8]) -> Option<usize> {
    let len = haystack.len();
    if len < 16 {
        return haystack.iter().position(|&b| b == b' ');
    }
    unsafe {
        use std::arch::x86_64::*;
        let ptr = haystack.as_ptr();
        let needle = _mm_set1_epi8(b' ' as i8);
        let mut i = 0usize;
        while i + 16 <= len {
            let v = _mm_loadu_si128(ptr.add(i) as *const __m128i);
            let m = _mm_movemask_epi8(_mm_cmpeq_epi8(v, needle)) as u32;
            if m != 0 {
                return Some(i + m.trailing_zeros() as usize);
            }
            i += 16;
        }
        if i < len {
            let start = len - 16;
            let v = _mm_loadu_si128(ptr.add(start) as *const __m128i);
            let m = _mm_movemask_epi8(_mm_cmpeq_epi8(v, needle)) as u32;
            if m != 0 {
                let pos = start + m.trailing_zeros() as usize;
                if pos >= i {
                    return Some(pos);
                }
            }
        }
        None
    }
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn find_space_avx2(haystack: &[u8]) -> Option<usize> {
    use std::arch::x86_64::*;
    let len = haystack.len();
    if len < 32 {
        return haystack.iter().position(|&b| b == b' ');
    }
    let ptr = haystack.as_ptr();
    let needle = _mm256_set1_epi8(b' ' as i8);
    let mut i = 0usize;
    while i + 32 <= len {
        let v = _mm256_loadu_si256(ptr.add(i) as *const __m256i);
        let m = _mm256_movemask_epi8(_mm256_cmpeq_epi8(v, needle)) as u32;
        if m != 0 {
            return Some(i + m.trailing_zeros() as usize);
        }
        i += 32;
    }
    if i < len {
        let start = len - 32;
        let v = _mm256_loadu_si256(ptr.add(start) as *const __m256i);
        let m = _mm256_movemask_epi8(_mm256_cmpeq_epi8(v, needle)) as u32;
        if m != 0 {
            let pos = start + m.trailing_zeros() as usize;
            if pos >= i {
                return Some(pos);
            }
        }
    }
    None
}

// First ` ::` in the header remainder, matching `windows(2).position(|w| w == b" ::"`:
// scan space candidates and test the byte after each.
#[inline]
fn source_mark(rest: &[u8]) -> Option<usize> {
    let mut from = 0usize;
    loop {
        let rel = find_space(rest.get(from..)?)?;
        let pos = from + rel;
        if pos + 2 < rest.len() && rest[pos + 1] == b':' && rest[pos + 2] == b':' {
            return Some(pos);
        }
        from = pos + 1;
    }
}

// Fast path for the fixed 20-digit zero-padded sequence field. Any non-digit
// or overflow falls back to the original `text()?.parse()` path so malformed
// header errors stay byte-identical. The first 19 digits cannot overflow
// u64 (max 9999999999999999999 < u64::MAX).
#[inline]
fn parse_seq20(bytes: &[u8]) -> Option<u64> {
    if bytes.len() != 20 {
        return None;
    }
    let mut v: u64 = 0;
    let mut i = 0;
    while i < 19 {
        let d = bytes[i].wrapping_sub(b'0');
        if d > 9 {
            return None;
        }
        v = v * 10 + d as u64;
        i += 1;
    }
    let d = bytes[19].wrapping_sub(b'0');
    if d > 9 {
        return None;
    }
    v.checked_mul(10).and_then(|n| n.checked_add(d as u64))
}

// Frame one entry from `r` into the reusable `line` header buffer and `body`
// buffer. Returns None at end of input. One entry is held at a time, so peak
// memory is one entry plus the fold's projection, not the tape; only a kept
// entry is copied into an owned `Entry` by the fold.
fn frame_one<'a, R: std::io::Read>(
    r: &'a mut FastLines<R>,
    line: &'a mut Vec<u8>,
    body: &'a mut String,
) -> io::Result<Option<Frame<'a>>> {
    let Some(first) = r.next_line()? else {
        return Ok(None);
    };
    line.clear();
    line.extend_from_slice(first);
    let header = line.strip_suffix(b"\n").ok_or_else(|| bad("unterminated header"))?;
    if !header.starts_with(b"v1 ") {
        return Err(bad("bad header magic"));
    }
    let rest = &header[3..];
    if rest.len() < 20 {
        return Err(bad("truncated header"));
    }
    let seq_bytes = &rest[..20];
    let seq: u64 = match parse_seq20(seq_bytes) {
        Some(seq) => seq,
        None => text(seq_bytes)?
            .parse()
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?,
    };
    let rest = &rest[20..];
    let rest = rest.strip_prefix(b" ").ok_or_else(|| bad("missing seq space"))?;
    let mark = source_mark(rest).ok_or_else(|| bad("missing source terminator"))?;
    let stamp_and_source = &rest[..mark];
    let sp = find_space(stamp_and_source).ok_or_else(|| bad("missing source space"))?;
    let ts = text(&stamp_and_source[..sp])?;
    let src = text(&stamp_and_source[sp + 1..])?;
    let stamp = match parse_framed_stamp(ts) {
        None => return Err(bad("malformed header")),
        Some(Err(())) => {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!("invalid timestamp at sequence {seq}"),
            ))
        }
        Some(Ok(stamp)) => Some(stamp),
    };
    body.clear();
    let body_start = r.position();
    loop {
        // The body line is compared and stripped on the borrow: `bl` is used
        // for the last time in this iteration, so no copy into `line` is owed.
        let Some(bl) = r.next_line()? else {
            return Err(bad("bad body line prefix"));
        };
        if bl == b"    .\n" {
            break;
        }
        if bl == b"    .-\n" {
            body.pop();
            break;
        }
        let line_text = bl.strip_prefix(b"    | ").ok_or_else(|| bad("bad body line prefix"))?;
        body.push_str(text(line_text)?);
    }
    let body_end = r.position();
    Ok(Some(Frame { sequence: seq, timestamp: ts, source: src, body: body.as_str(), body_start, body_end, stamp }))
}
/// A records fault ends the read: the fold is refused, never partially used.
fn records_error(fault: mishe_records::Fault) -> io::Error {
    match fault {
        mishe_records::Fault::Verify(message) | mishe_records::Fault::Unknown(message) => bad(&message),
    }
}

fn open(tape: &str) -> io::Result<FastLines<std::fs::File>> {
    Ok(FastLines::new(std::fs::File::open(tape)?, 1 << 16))
}

// Replay one entry's framed body bytes from its raw tape range onto `out`.
// The fold already validated the prefixes and UTF-8; replaying the same
// prefix/terminator rule reproduces `frame_one`'s body byte for byte without
// holding a copy for evicted entries.
fn replay_body(raw: &[u8], out: &mut Vec<u8>) -> io::Result<()> {
    let floor = out.len();
    let mut i = 0usize;
    while i < raw.len() {
        let Some(nl) = find_newline(&raw[i..]) else {
            return Err(bad("unterminated body line in retained range"));
        };
        let line = &raw[i..i + nl + 1];
        i += nl + 1;
        if line == b"    .\n" {
            break;
        }
        if line == b"    .-\n" {
            if out.len() > floor {
                out.pop();
            }
            break;
        }
        let Some(payload) = line.strip_prefix(b"    | ") else {
            return Err(bad("bad body line prefix in retained range"));
        };
        out.extend_from_slice(payload);
    }
    Ok(())
}

fn append_body_from_tape(
    file: &std::fs::File,
    start: u64,
    end: u64,
    raw: &mut Vec<u8>,
    out: &mut Vec<u8>,
) -> io::Result<()> {
    let len = (end - start) as usize;
    raw.resize(len, 0);
    file.read_exact_at(raw, start)?;
    replay_body(raw, out)
}

fn main() -> io::Result<()> {
    let args: Vec<String> = std::env::args().collect();
    let tape = args.get(1).expect("tape path");
    let role = args.get(2).cloned().unwrap_or_else(|| "rust-plan".to_string());
    // `--view` is the live-caller shape: after the fold line, emit every view
    // entry's exact fields as `V <sequence> <timestamp> <source> <body-bytes>`,
    // the body bytes and a newline. The caller rebuilds the same FeedEntry
    // objects `_role_view` returns, in the same order.
    let view_output = args.iter().any(|a| a == "--view");
    // `--offset N --size M` bounds the fold to the byte range the caller
    // captured under the tape's shared lock, exactly as the framer's
    // `--offset/--size` bound the streamed read. `--start S` names the
    // sequence of the first entry in that range; without it the fold starts
    // from sequence 1 over the whole file.
    let mut offset: u64 = 0;
    let mut size: Option<u64> = None;
    let mut start: u64 = 1;
    let mut home: Option<String> = None;
    let mut records_fd: Option<std::os::unix::io::RawFd> = None;
    // `--timings` prints opt-in phase timings to stderr (never stdout, which is
    // the contract): verification, fold, flush, the second pass and the digest.
    // Off by default so a live caller pays nothing for the clock reads.
    let mut timings = false;
    let mut i = 3;
    while i < args.len() {
        match args[i].as_str() {
            "--offset" => {
                i += 1;
                offset = args.get(i).expect("--offset value").parse().expect("--offset integer");
            }
            "--size" => {
                i += 1;
                size = Some(args.get(i).expect("--size value").parse().expect("--size integer"));
            }
            "--start" => {
                i += 1;
                start = args.get(i).expect("--start value").parse().expect("--start integer");
            }
            "--home" => {
                i += 1;
                home = Some(args.get(i).expect("--home value").clone());
            }
            "--records-fd" => {
                i += 1;
                let value = args.get(i).expect("--records-fd value");
                records_fd = Some(value.parse().expect("--records-fd integer"));
            }
            "--timings" => timings = true,
            _ => {}
        }
        i += 1;
    }
    if records_fd.is_some() && home.is_none() {
        eprintln!("--records-fd needs --home");
        std::process::exit(2);
    }
    // `--home SITE` turns on record verification: every entry, including the ones
    // the fold prunes, is verified in this one pass through the `mishe-records`
    // library. Without it the fold is the pure function of the framed entries.
    // `--records-fd N` hands the pass a records directory the caller already
    // holds; the pass validates it (check_pass_directory) instead of re-opening.
    let mut pass = home.as_deref().map(|home| {
        let mut pass = mishe_records::Pass::open(home, false, false);
        if let Some(fd) = records_fd {
            pass.set_records_fd(fd);
        }
        pass
    });
    // The decision split the caller used to read from the records child's
    // drain: V verified, N newly verified, S skipped (no record reference).
    let mut decisions = [0usize; 3];
    let mut reader = open(tape)?;
    if offset > 0 {
        reader.seek_to(offset)?;
    }
    let end = size.map(|s| offset + s);
    let mut line = Vec::with_capacity(1024);
    let mut body = String::with_capacity(1024);
    let mut row = Row::default();
    let mut count = 0usize;
    let mut verify_ns = 0u128;
    let mut fold_ns = 0u128;
    while {
        if let Some(end) = end {
            reader.position() < end
        } else {
            true
        }
    } {
        match frame_one(&mut reader, &mut line, &mut body)? {
            Some(e) => {
                let index = (start - 1) as usize + count;
                if let Some(pass) = pass.as_mut() {
                    let t = timings.then(std::time::Instant::now);
                    let (decision, _) = pass.entry(e.body).map_err(records_error)?;
                    let slot = match decision {
                        mishe_records::Decision::Verified => 0,
                        mishe_records::Decision::New => 1,
                        mishe_records::Decision::Skip => 2,
                    };
                    decisions[slot] += 1;
                    pass.advance().map_err(records_error)?;
                    if let Some(t) = t {
                        verify_ns += t.elapsed().as_nanos();
                    }
                }
                let t = timings.then(std::time::Instant::now);
                fold_entry(&mut row, &e, index, &role);
                if let Some(t) = t {
                    fold_ns += t.elapsed().as_nanos();
                }
                count += 1;
            }
            None => break,
        }
    }
    let flush_ns = match (timings, pass.as_mut()) {
        (true, Some(pass)) => {
            let t = std::time::Instant::now();
            pass.flush().map_err(records_error)?;
            Some(t.elapsed().as_nanos())
        }
        (_, Some(pass)) => {
            pass.flush().map_err(records_error)?;
            None
        }
        (_, None) => None,
    };
    let tape_file = &reader.inner;
    let view = role_view(&row);
    // Only the final view's bodies are ever read (by the digest and `--view`);
    // reconstruct them once from the retained tape ranges into one arena.
    let mut bodies: Vec<u8> = Vec::new();
    let mut spans: Vec<(usize, usize)> = Vec::with_capacity(view.len());
    let mut raw: Vec<u8> = Vec::new();
    for i in &view {
        let e = row.held.get(i).expect("view index was retained by the fold");
        let start = bodies.len();
        append_body_from_tape(&tape_file, e.body_start, e.body_end, &mut raw, &mut bodies)?;
        spans.push((start, bodies.len()));
    }
    // The digest covers only the view entries, in view order; the fold kept
    // them, so this is one running hash over already-held entries.
    let digest_start = timings.then(std::time::Instant::now);
    let mut h = 0xcbf29ce484222325u64;
    for (slot, i) in view.iter().enumerate() {
        let e = row.held.get(i).expect("view index was retained by the fold");
        let (s, t) = spans[slot];
        h = entry_digest(h, e, &bodies[s..t]);
    }
    let digest_ns = digest_start.map(|t| t.elapsed().as_nanos());
    if timings {
        // The child's own peak RSS, read from /proc/self/status where it is
        // this process's high-water mark (the harness's wait4 ru_maxrss is
        // max(parent, child), so it cannot attribute the fold child's peak,
        // plan 10.179). UNKNOWN as 0 when unreadable; the timings line is
        // diagnostic only, never the stdout contract.
        let peak_kb = std::fs::read_to_string("/proc/self/status")
            .ok()
            .and_then(|text| {
                text.lines()
                    .find_map(|line| line.strip_prefix("VmHWM:"))
                    .and_then(|rest| rest.split_whitespace().next())
                    .and_then(|value| value.parse::<u64>().ok())
            })
            .unwrap_or(0);
        eprintln!(
            "timings verify_ns={} fold_ns={} flush_ns={} digest_ns={} peak_kb={}",
            verify_ns,
            fold_ns,
            flush_ns.unwrap_or(0),
            digest_ns.unwrap_or(0),
            peak_kb
        );
    }
    let verify_summary = if pass.is_some() {
        format!(" verified={} decisions={}/{}/{}", decisions[0] + decisions[1],
                decisions[0], decisions[1], decisions[2])
    } else {
        String::new()
    };
    println!(
        "fold entries={} view={} control={} inbox={} recent={} sources={} yield={} view_digest={:016x}{verify_summary}",
        count,
        view.len(),
        row.control.len(),
        row.inbox.len(),
        row.recent.len(),
        row.sources.len(),
        row.yield_.is_some(),
        h
    );
    if view_output {
        let stdout = io::stdout();
        let mut out = io::BufWriter::new(stdout.lock());
        for (slot, i) in view.iter().enumerate() {
            let e = row.held.get(i).expect("view index was retained by the fold");
            let (s, t) = spans[slot];
            writeln!(out, "V {} {} {} {}", e.sequence, e.timestamp, e.source, t - s)?;
            out.write_all(&bodies[s..t])?;
            out.write_all(b"\n")?;
        }
        out.flush()?;
    }
    Ok(())
}



// Golden cases for `addressed`, each row computed by the Python reference
// (`wall_text.dm_recipient` with roles = (ROLE,)), not written by hand.
#[cfg(test)]
mod tests {
    use super::*;

    /// The fast path is only an optimization: on every input where it answers,
    /// it must equal the general `split`/`parse` path it shadows.
    #[test]
    fn canonical_stamp_fast_path_agrees_with_the_general_path() {
        fn general(s: &str) -> Option<Stamp> {
            let s = s.strip_suffix('Z').unwrap_or(s);
            let s = s.strip_suffix("+00:00").unwrap_or(s);
            let (date, time) = s.split_once('T')?;
            let mut d = date.split('-');
            let year: i32 = d.next()?.parse().ok()?;
            let month: u32 = d.next()?.parse().ok()?;
            let day: u32 = d.next()?.parse().ok()?;
            if d.next().is_some() {
                return None;
            }
            let mut t = time.split(':');
            let hour: u32 = t.next()?.parse().ok()?;
            let minute: u32 = t.next()?.parse().ok()?;
            let sec = t.next()?;
            let (second, micro) = match sec.split_once('.') {
                Some((a, b)) => {
                    let mut frac = b.to_string();
                    while frac.len() < 6 {
                        frac.push('0');
                    }
                    frac.truncate(6);
                    (a.parse().ok()?, frac.parse().ok()?)
                }
                None => (sec.parse().ok()?, 0),
            };
            if t.next().is_some() {
                return None;
            }
            if !(1..=12).contains(&month) || !(1..=31).contains(&day) || hour > 23 || minute > 59 || second > 59 {
                return None;
            }
            Some(Stamp { year, month, day, hour, minute, second, micro })
        }
        let base = "2026-12-19T06:44:05.123456Z";
        assert!(parse_canonical_stamp(base).is_some(), "the base takes the fast path");
        let alphabet = ["0", "1", "9", "-", ":", "T", "Z", ".", "+", " ", "é", "x", "\u{85}"];
        let mut inputs = vec![
            base.to_string(),
            "2026-12-19T06:44:05Z".to_string(),
            "2026-12-19T06:44:05.5Z".to_string(),
            "2028-02-29T00:00:00Z".to_string(),
            "2027-02-29T00:00:00Z".to_string(),
            "2026-13-01T00:00:00Z".to_string(),
            "2026-00-10T00:00:00Z".to_string(),
            "2026-01-01T24:00:00Z".to_string(),
            "2026-01-01T00:00:60Z".to_string(),
            "2026-01-01T00:00:00.1234567Z".to_string(),
            "2026-01-01T00:00:00.Z".to_string(),
            "2026-01-01T00:00:00+00:00".to_string(),
            "2026-1-01T00:00:00Z".to_string(),
            "".to_string(),
            "Z".to_string(),
        ];
        let bytes = base.as_bytes();
        for i in 0..bytes.len() {
            for c in alphabet {
                let mut s = base.to_string();
                s.replace_range(i..i + 1, c);
                inputs.push(s);
            }
        }
        for n in 0..bytes.len() {
            inputs.push(String::from_utf8(bytes[..n].to_vec()).unwrap());
        }
        for ts in inputs {
            if let Some(fast) = parse_canonical_stamp(&ts) {
                assert_eq!(Some(fast), general(&ts), "fast path disagreed on {ts:?}");
            }
            // The general path slices at fixed offsets, so a non-ASCII stamp can
            // panic there (the existing test records this as the old behaviour);
            // this test only compares where the general path answers.
            let general = std::panic::catch_unwind(|| general(&ts)).ok();
            if let Some(general) = general {
                assert_eq!(parse_stamp(&ts), general, "parse_stamp on {ts:?}");
            }
        }
    }

    fn entry<'a>(source: &'a str, body: &'a str) -> Frame<'a> {
        Frame {
            sequence: 1,
            timestamp: "2026-12-09T00:00:00Z",
            source,
            body,
            body_start: 0,
            body_end: 0,
            stamp: parse_stamp("2026-12-09T00:00:00Z"),
        }
    }

    #[test]
    fn natural_prose_matches_python() {
        // (body, source, role, expected addressed-to-role)
        let rows: &[(&str, &str, &str, bool)] = &[
            ("health to genome: ship it", "health", "genome", true),
            ("To genome: hi", "health", "genome", true),
            ("to=genome: hi", "health", "genome", true),
            ("TO   Genome, please", "health", "genome", true),
            ("health to genome-2: x", "health", "genome", false),
            ("to genome/x", "health", "genome", false),
            ("to genome_x", "health", "genome", false),
            ("tomorrow genome", "health", "genome", false),
            ("mind/health to genome: x", "mind/health", "genome", true),
            ("genome to genome: self", "genome", "genome", false),
            ("to genome", "genome", "genome", false),
            ("[dm] to=genome", "health", "genome", true),
            ("[dm] to=Genome", "health", "genome", false),
            ("[dm] to=genome words", "health", "genome", false),
            ("to  rust-plan: go", "steward", "rust-plan", true),
            ("to\u{a0}rust-plan: go", "steward", "rust-plan", true),
            ("to rust-plan\u{e9}: go", "steward", "rust-plan", false),
            ("to  rust-plan: go", "steward", "genome", false),
            ("to rust-plan \u{2014} heads-up on one commit", "steward", "rust-plan", true),
        ];
        for (body, source, role, want) in rows {
            let got = addressed(&entry(source, body), role, first_line(body));
            assert_eq!(got, *want, "body={body:?} source={source:?} role={role:?}");
        }
    }

    // `first_line` breaks at the first Python splitlines character over the
    // vectorised 16-byte scan and the scalar fallback.
    #[test]
    fn first_line_matches_splitlines_breaks_at_word_offsets() {
        let ascii = "abcdefghijklmnopqrstuvwxyzabcdefghijklmnopqrstuvwxyzabcd";
        let breaks = ['\n', '\r', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}', '\u{2029}'];
        for off in 0..=40 {
            for b in breaks {
                let text = format!("{}{b}tail", &ascii[..off]);
                assert_eq!(first_line(&text), &ascii[..off], "offset={off} break={b:?}");
            }
        }
        // UTF-8 multi-byte scalars inside the 16-byte block and short tails.
        for n in 1..=12 {
            for scalar in ['é', '中', '🦀'] {
                let prefix: String = std::iter::repeat(scalar).take(n).collect();
                let text = format!("{prefix}\u{2028}tail");
                assert_eq!(first_line(&text), prefix.as_str(), "n={n} scalar={scalar:?}");
                let long = format!("{ascii}{prefix}\nrest");
                let want = format!("{ascii}{prefix}");
                assert_eq!(first_line(&long), want.as_str(), "n={n} scalar={scalar:?}");
            }
        }
        // Controls below 0x20 that splitlines does not break on, across a
        // 16-byte block boundary and inside the overlapping final block.
        let controls = "abcd\u{1}efgh\u{1f}ijklmnop\u{1}qrstuvwxyz\u{1}ABCDEF\u{1f}G\nrest";
        assert_eq!(
            first_line(controls),
            "abcd\u{1}efgh\u{1f}ijklmnop\u{1}qrstuvwxyz\u{1}ABCDEF\u{1f}G"
        );
        assert_eq!(first_line("abc\u{1}def"), "abc\u{1}def");
        assert_eq!(first_line(""), "");
        assert_eq!(first_line("short"), "short");
    }

    #[test]
    fn find_newline_matches_position_at_every_offset() {
        let oracle = |bytes: &[u8]| bytes.iter().position(|&b| b == b'\n');
        let fill = [b'a', 0x80, 0xff, b'\r', b' ', 0x00];
        let check = |bytes: &[u8]| {
            let want = oracle(bytes);
            assert_eq!(find_newline(bytes), want, "find_newline len={}", bytes.len());
            #[cfg(target_arch = "x86_64")]
            {
                assert_eq!(find_newline_sse2(bytes), want, "sse2 len={}", bytes.len());
                if std::is_x86_feature_detected!("avx2") {
                    assert_eq!(unsafe { find_newline_avx2(bytes) }, want, "avx2 len={}", bytes.len());
                }
            }
        };
        for len in 0..=100usize {
            let mut bytes = vec![0u8; len];
            for (j, b) in bytes.iter_mut().enumerate() {
                *b = fill[j % fill.len()];
            }
            check(&bytes);
            for pos in 0..len {
                let mut v = bytes.clone();
                v[pos] = b'\n';
                check(&v);
            }
        }
        // Multiple newlines: the earliest wins, at boundaries around 16/32/64.
        for len in [16usize, 17, 31, 32, 33, 47, 48, 63, 64, 65, 96, 130] {
            let mut bytes = vec![b'x'; len];
            for pos in [0, len - 1, len / 2] {
                bytes[pos] = b'\n';
                let want = oracle(&bytes);
                assert!(want.is_some() && want <= Some(pos));
                check(&bytes);
                bytes[pos] = b'x';
            }
        }
    }

    // Rows computed by the Python reference (`wall_text.addressed`), one per
    // divergence class the ASCII-only port had: splitlines breaks inside the
    // first line, `re.IGNORECASE` extras (\u{17f}, \u{212a}, \u{130}), and the
    // `\w` lookahead on marks, non-ASCII digits and Other_Alphabetic marks.
    #[test]
    fn unicode_addressing_matches_python() {
        let rows: &[(&str, &str, &str, bool)] = &[
            ("to genome\u{2028}x", "health", "genome", true),
            ("to genomex", "health", "genome", true),
            ("to genome\u{85}x", "health", "genome", true),
            ("to genome\u{212a}: x", "health", "genome", false),
            ("to ru\u{17f}t-plan: x", "steward", "rust-plan", false),
            ("h\u{17f} to genome: x", "h\u{17f}", "genome", true),
            ("to genome\u{301}: x", "health", "genome", true),
            ("to genome\u{660}: x", "health", "genome", false),
            ("to genome\u{345}: x", "health", "genome", true),
            ("to genome\u{2160}: x", "health", "genome", false),
            ("to genome\u{b2}: x", "health", "genome", false),
            ("\u{130} to genome: x", "health", "genome", false),
            ("to\u{212a} genome: x", "health", "genome", false),
            ("TO GENOME: hi", "health", "genome", true),

        ];
        for (body, source, role, want) in rows {
            let got = addressed(&entry(source, body), role, first_line(body));
            assert_eq!(got, *want, "body={body:?} source={source:?} role={role:?}");
        }
    }

    struct FramedEntry {
        sequence: u64,
        timestamp: String,
        source: String,
        body: String,
    }

    fn frame(bytes: &[u8]) -> io::Result<Option<FramedEntry>> {
        let mut line = Vec::new();
        let mut body = String::new();
        let mut lines = FastLines::new(std::io::Cursor::new(bytes), 1 << 12);
        Ok(frame_one(&mut lines, &mut line, &mut body)?.map(|f| FramedEntry {
            sequence: f.sequence,
            timestamp: f.timestamp.to_owned(),
            source: f.source.to_owned(),
            body: f.body.to_owned(),
        }))
    }

    #[test]
    fn truncated_header_is_invalid_data_not_panic() {
        // A header shorter than "v1 " + 20-digit seq must return InvalidData.
        for input in [&b"v1 12\n"[..], &b"v1 \n"[..], &b"v1 1234567890123456789\n"[..]] {
            match frame(input) {
                Ok(_) => panic!("truncated header must be an error: {input:?}"),
                Err(err) => assert_eq!(err.kind(), io::ErrorKind::InvalidData),
            }
        }
    }
    // Each case's verdict was observed from the Python reader on the same
    // bytes: `feed.parse_feed` raises for the reject list and parses the accept
    // list. A tape carrying a malformed stamp must fail closed, as it does there.
    #[test]
    fn timestamp_grammar_matches_python() {
        let entry = |ts: &str| format!("v1 {:020} {ts} genome ::\n    | hello\n    .\n", 1);
        for ts in [
            "2026-02-30T00:00:00Z", // FeedError: invalid timestamp at sequence 1
            "2026-04-31T00:00:00Z", // invalid timestamp
            "2027-02-29T00:00:00Z", // invalid timestamp (non-leap)
            "2026-01-01T24:00:00Z", // invalid timestamp
            "2026-01-01T00:00:60Z", // invalid timestamp
            "2026-01-01T00:00:00.1234567Z", // malformed header (7-digit fraction)
        ] {
            match frame(entry(ts).as_bytes()) {
                Ok(_) => panic!("timestamp must be rejected: {ts}"),
                Err(err) => assert_eq!(err.kind(), io::ErrorKind::InvalidData, "{ts}"),
            }
        }
        for ts in ["2026-01-01T00:00:00Z", "2028-02-29T00:00:00Z", "2026-01-01T00:00:00.123456Z"] {
            assert!(
                frame(entry(ts).as_bytes()).is_ok(),
                "timestamp must be accepted: {ts}"
            );
        }
    }

    // The old bodies, verbatim from the slicing version, are the oracle: the
    // fields it sliced read as 0 when they did not parse, and a slice that
    // left a char boundary panicked. The rewrite must keep every verdict for
    // the inputs that did not panic, and never panic itself.
    fn old_timestamp_shape(ts: &str) -> bool {
        let core = match ts.strip_suffix('Z') {
            Some(core) => core,
            None => return false,
        };
        let main = match core.split_once('.') {
            Some((main, fraction)) => {
                if fraction.is_empty()
                    || fraction.len() > 6
                    || !fraction.bytes().all(|b| b.is_ascii_digit())
                {
                    return false;
                }
                main
            }
            None => core,
        };
        // Exactly 19 bytes with the separators fixed and every other byte a
        // digit: the index list is the complement of the five separator positions.
        main.len() == 19
            && main.as_bytes().iter().enumerate().all(|(i, &c)| match i {
                4 | 7 => c == b'-',
                10 => c == b'T',
                13 | 16 => c == b':',
                _ => c.is_ascii_digit(),
            })
    }

    fn old_timestamp_in_range(ts: &str) -> bool {
        let core = ts.strip_suffix('Z').unwrap_or(ts);
        let main = core.split('.').next().unwrap_or(core);
        let field = |range: std::ops::Range<usize>| -> u32 { main[range].parse().unwrap_or(0) };
        let (year, month, day) = (field(0..4), field(5..7), field(8..10));
        let (hour, minute, second) = (field(11..13), field(14..16), field(17..19));
        (1..=12).contains(&month)
            && day >= 1
            && day <= days_in_month(year, month)
            && hour <= 23
            && minute <= 59
            && second <= 59
    }

    #[test]
    fn timestamp_in_range_matches_the_slicing_version() {
        let base = "2026-12-19T06:44:00";
        let mut inputs = vec![
            base.to_string(), format!("{base}Z"), format!("{base}.5Z"),
            "2028-02-29T00:00:00Z".to_string(), "2027-02-29T00:00:00Z".to_string(),
            "2026-01-01T24:00:00Z".to_string(), "2026-13-01T00:00:00Z".to_string(),
            "2026-00-10T00:00:00Z".to_string(), "2026-04-31T00:00:00Z".to_string(),
            "2026-02-30T00:00:00Z".to_string(), "2026-01-01T00:00:60Z".to_string(),
            "2026-01-01T00:60:00Z".to_string(), "2026-01-01T23:59:59Z".to_string(),
            "2026-01-01T23:59:59+00:00".to_string(), "2026-01-01T23:59:59.123456Z".to_string(),
            "2026-01-01T23:59:59.123456789Z".to_string(),
            "0000-01-01T00:00:00Z".to_string(), "9999-12-31T23:59:59Z".to_string(),
            "2026-1-01T00:00:00Z".to_string(), "2026-01-1T00:00:00Z".to_string(),
            "2026-01-01T0:00:00Z".to_string(), "2026-01-01T00:0:00Z".to_string(),
            "2026-01-01T00:00:0Z".to_string(), "2026-01-01".to_string(), "".to_string(),
            "Z".to_string(), "-".to_string(), "+2026-01-01T00:00:00Z".to_string(),
            "2026-01-01T00:00:00+01:00".to_string(), "2026-01-01T00:00:00ZZ".to_string(),
            "2026-01-01T00:00:00z".to_string(), "2026-01-01T00:00:00.é".to_string(),
            "2026-01-01T00:00:00éZ".to_string(), "2026-é1-01T00:00:00Z".to_string(),
            "2026-01-01T00:00:00Z ".to_string(),
        ];
        // Every one-byte substitution of the base over a mixed alphabet and
        // every prefix of it: the fields sit at fixed offsets, so a single
        // wrong byte is the smallest counterexample class.
        let alphabet = ["0", "1", "2", "9", "-", ":", "T", "Z", ".", "+", " ", "é", "x"];
        let bytes = base.as_bytes();
        for i in 0..bytes.len() {
            for c in alphabet {
                let mut s = base.to_string();
                s.replace_range(i..i + 1, c);
                inputs.push(s);
            }
        }
        for n in 0..bytes.len() {
            inputs.push(String::from_utf8(bytes[..n].to_vec()).unwrap());
        }
        for ts in inputs {
            let core = ts.strip_suffix('Z').unwrap_or(&ts);
            let main = core.split('.').next().unwrap_or(core);
            // A field slice off a char boundary or past the end panicked in
            // the old code; those inputs are where the rewrite must only be
            // safer. Every field boundary is 0..4, 5..7, 8..10, 11..13,
            // 14..16, 17..19, so all of those must be boundaries.
            let fields_ok = main.len() >= 19
                && [0, 4, 5, 7, 8, 10, 11, 13, 14, 16, 17, 19]
                    .iter()
                    .all(|&i| main.is_char_boundary(i));
            let got = std::panic::catch_unwind(|| stamp_verdict(&ts));
            assert!(got.is_ok(), "new code panicked on {ts:?}");
            let got = got.unwrap();
            // The fused verdict is the old shape check, then the old range.
            if old_timestamp_shape(&ts) {
                let old = std::panic::catch_unwind(|| old_timestamp_in_range(&ts));
                if fields_ok {
                    assert_eq!(got, Some(old.unwrap()), "verdict on {ts:?}");
                }
            } else {
                assert_eq!(got, None, "malformed shape accepted {ts:?}");
            }
            // And an accepted stamp must carry exactly the fields `parse_stamp`
            // yields from the same string.
            match parse_framed_stamp(&ts) {
                Some(Ok(stamp)) => assert_eq!(Some(stamp), parse_stamp(&ts), "stamp on {ts:?}"),
                Some(Err(())) => assert_eq!(got, Some(false), "range verdict on {ts:?}"),
                None => assert_eq!(got, None, "shape verdict on {ts:?}"),
            }
        }
    }
    #[test]
    fn ascii_bytes_matches_std_at_every_length_and_offset() {
        for len in 0..=200usize {
            let ascii = vec![b'a'; len];
            assert_eq!(is_ascii_bytes(&ascii), ascii.is_ascii(), "len={len} ascii");
            for at in [0, len / 2, len.saturating_sub(1)] {
                if at < len {
                    let mut mixed = ascii.clone();
                    mixed[at] = 0x80;
                    assert!(!is_ascii_bytes(&mixed), "len={len} high byte at {at}");
                }
            }
        }
        // Multi-byte UTF-8 inside the overlapping tail and the block loop.
        for pad in 0..130 {
            let mut s = vec![b'x'; pad];
            s.extend_from_slice("é".as_bytes());
            s.extend_from_slice(&[b'y'; 70]);
            assert!(!is_ascii_bytes(&s), "pad={pad}");
        }
    }

    #[test]
    fn replay_body_matches_frame_one_body() {
        let cases: &[&[u8]] = &[
            b"v1 00000000000000000001 2026-01-01T00:00:00Z genome ::\n    | hi\n    .\n",
            b"v1 00000000000000000002 2026-01-01T00:00:00Z genome ::\n    | one\n    | two \xc3\xa9\n    .-\n",
            b"v1 00000000000000000003 2026-01-01T00:00:00Z genome ::\n    .-\n",
            b"v1 00000000000000000004 2026-01-01T00:00:00Z genome ::\n    | x\n    | \n    .\n",
        ];
        for input in cases {
            let mut line = Vec::new();
            let mut body = String::new();
            let mut lines = FastLines::new(std::io::Cursor::new(input), 1 << 12);
            let f = frame_one(&mut lines, &mut line, &mut body).unwrap().unwrap();
            let mut out = b"previous".to_vec();
            replay_body(&input[f.body_start as usize..f.body_end as usize], &mut out).unwrap();
            assert_eq!(&out[8..], f.body.as_bytes(), "input={:?}", String::from_utf8_lossy(input));
        }
    }

    #[test]
    fn frame_rejects_malformed_bodies() {
        let good = b"v1 00000000000000000007 2026-01-01T00:00:00Z genome ::\n    | hi\n    .\n";
        let full = frame(good).unwrap().unwrap();
        assert_eq!((full.sequence, full.timestamp.as_str(), full.source.as_str(), full.body.as_str()),
                   (7, "2026-01-01T00:00:00Z", "genome", "hi\n"));
        for bad_input in [
            // a body line without the tape prefix
            &b"v1 00000000000000000001 2026-01-01T00:00:00Z genome ::\nnot indented\n    .\n"[..],
            // a body cut off before its terminator
            &b"v1 00000000000000000001 2026-01-01T00:00:00Z genome ::\n    | hi\n"[..],
        ] {
            let err = frame(bad_input).map(|_| ()).unwrap_err();
            assert_eq!(err.kind(), io::ErrorKind::InvalidData);
        }
    }

    // A role's own yield stays in the view after a later role's yield replaces
    // it as the newest: the control list is selected whole, and only the
    // `yield` slot is pruned. Observed on a three-entry tape: the one-pass
    // fold dropped entry 3 from health's view when docs yielded at entry 4,
    // and migrate then read health's settled wake as an open dispatch
    // (tests/test_migrate.py::test_a_settled_wake_leaves_no_dispatch...).
    #[test]
    fn a_replaced_yield_stays_in_the_control_view() {
        let rows = [
            ("seed", "seed wake health observation=1\nwoken", "2026-12-12T00:00:01Z"),
            ("seed", "seed yield health wake=1 continue=1\nTurn settled (changed); notes", "2026-12-12T00:00:02Z"),
            ("seed", "seed yield docs wake=2\nTurn settled (changed); notes", "2026-12-12T00:00:03Z"),
        ];
        let mut row = Row::default();
        for (i, (source, body, stamp)) in rows.iter().enumerate() {
            fold_entry(&mut row, &Frame { sequence: i as u64 + 1, timestamp: stamp,
                                          source: *source, body: *body,
                                          body_start: 0, body_end: 0,
                                          stamp: parse_stamp(stamp) }, i, "health");
        }
        assert_eq!(role_view(&row), vec![0, 1, 2]);
        assert_eq!(row.yield_.as_ref().map(|item| item.2), Some(2));
    }

    // The index maps must behave as maps: distinct keys never collide and
    // every key is found again, including after removals and reinserts (the
    // hold/release cycle). A mixer with a sticky-zero state would fail this.
    #[test]
    fn index_hasher_separates_and_finds_keys() {
        let mut map: IndexMap<usize, usize> = IndexMap::default();
        for i in 0..10_000 {
            map.insert(i, i);
        }
        for i in 0..10_000 {
            assert_eq!(map.get(&i), Some(&i), "{i}");
        }
        for i in (0..10_000).step_by(2) {
            assert_eq!(map.remove(&i), Some(i));
        }
        for i in 0..10_000 {
            assert_eq!(map.get(&i), (i % 2 == 1).then_some(&i), "{i}");
        }
        assert_eq!(map.len(), 5_000);
        // Byte writes of the same integer keep their length distinction.
        let mut a = IndexHasher::default();
        a.write(&[0u8]);
        let mut b = IndexHasher::default();
        b.write(&[]);
        assert_ne!(a.finish(), b.finish());
    }

    // The candidate key compares like Python's `f"chat.log {seq} {source}"`.
    // Within one source bucket only the decimal digits vary; prefix cases
    // (1 vs 10 vs 100) pin the shorter-is-smaller rule that the trailing
    // space in the formatted string produces.
    #[test]
    fn seq_key_orders_like_the_formatted_candidate_string() {
        let seqs: [u64; 18] = [0, 1, 2, 9, 10, 11, 12, 99, 100, 101, 123, 999,
                               1000, 1234, 9_999, 10_000, 123_456, u64::MAX];
        for &a in &seqs {
            assert_eq!(SeqKey::new(a), SeqKey::new(a), "{a}");
            let sa = format!("chat.log {a} seed");
            for &b in &seqs {
                let sb = format!("chat.log {b} seed");
                assert_eq!(SeqKey::new(a).cmp(&SeqKey::new(b)), sa.cmp(&sb),
                           "{a} vs {b}");
            }
        }
    }

    #[test]
    fn source_mark_and_find_space_agree_with_the_generic_scans() {
        let cases: [&[u8]; 10] = [
            b"",
            b" ",
            b" ::",
            b"2026-10-10T15:51:56.625536Z seed ::",
            b"2026-10-10T15:51:56.625536Z seed with spaces ::",
            b"a b :: c ::",
            b"short :",
            b"0123456789012345678901234567890 ::",
            b"012345678901234567890123456789012 ::",
            b"no-terminator",
        ];
        for case in cases {
            let oracle = case.windows(b" ::".len()).position(|w| w == b" ::");
            assert_eq!(source_mark(case), oracle, "{case:?}");
            let space_oracle = case.iter().position(|&b| b == b' ');
            assert_eq!(find_space(case), space_oracle, "{case:?}");
        }
    }

    #[test]
    fn parse_seq20_accepts_exact_twenty_digits_within_u64() {
        assert_eq!(parse_seq20(b"00000000000000000001"), Some(1));
        assert_eq!(parse_seq20(b"18446744073709551615"), Some(u64::MAX));
        assert_eq!(parse_seq20(b"18446744073709551616"), None);
        assert_eq!(parse_seq20(b"99999999999999999999"), None);
        assert_eq!(parse_seq20(b"0000000000000000000"), None);
        assert_eq!(parse_seq20(b"0000000000000000000+"), None);
        assert_eq!(parse_seq20(b"0000000000000000000 "), None);
        assert_eq!(parse_seq20(b"00000000000000000001\n"), None);
        // Every 20-digit value below the u64 limit round-trips through the
        // original parse path this fast path replaces.
        for s in ["00000000000000000000", "00000000000000000123", "00001234567890123456"] {
            assert_eq!(parse_seq20(s.as_bytes()), s.parse::<u64>().ok(), "{s}");
        }
    }
}
