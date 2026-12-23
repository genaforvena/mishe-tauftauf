//! The scan's projection: the per-entry facts `discovery._scan_tape_readings`
//! folds three readings from, computed in the same pass that frames the tape.
//!
//! Scope: this module re-implements, over one entry, exactly what the Python
//! folds read from it:
//!
//! - `store_census._add_named`: the `[record] records/<64 hex>` digests a body
//!   names (every occurrence, not only the first line).
//! - `discovery._recurrence_observe`: for a `seed` entry whose body decodes as a
//!   `seed wake <role> observation=<n> ...` lifecycle header, the role and the
//!   observation number (only when the role is one the reading tracks).
//! - `discovery._disposition_observe`: the entry's timestamp, whether it is a
//!   `[dm] to=<target>` (in the window), the first `[record] ... sha256=` digest,
//!   and a `Wall outcome <kind> by <role>` body in the window.
//!
//! The Python regexes are not approximated by hand: each is a small exact
//! matcher below, and the differential test checks them against the Python
//! functions on the live tape.
//!
//! Numbers are decimal text, not machine words: `_WAKE_RE` accepts an unbounded
//! digit run and Python's `int` is arbitrary-precision, so `observation` and
//! `event` stay `String`s here. Parsing them into a `u64` dropped a whole wake
//! header whose observation did not fit (independent review of a239eb6d,
//! 2026-12-23), and the recurrence reading lost that wake silently. The only
//! consumer compares observations for equality and counts distinct ones, which
//! canonical decimal text answers exactly; `mishe-snapshot read --project`
//! prints a header with a 20-digit observation unchanged.

use mishe_tape::{facts, frames};
use std::io::{self, Write};

/// Prefix `store_census.RECORD_MARKER`.
const RECORD_MARKER: &str = "[record] records/";
/// Prefix `discovery.DM_TO_RE`'s match: `^\[dm\] to=([A-Za-z0-9_.-]+)`.
const DM_PREFIX: &str = "[dm] to=";
/// Prefix `discovery.RECORD_REF_RE`'s search: `\[record\] records/([0-9a-f]{64})\.json sha256=`.
const REF_PREFIX: &str = "[record] records/";
const REF_SUFFIX: &str = ".json sha256=";
/// Prefix `discovery.WALL_OUTCOME_RE`'s match: `^Wall outcome \S+ by ([A-Za-z0-9_.-]+)`.
const OUTCOME_PREFIX: &str = "Wall outcome ";
const OUTCOME_BY: &str = " by ";
/// `chat_protocol._WAKE_RE`'s prefix: `seed wake <role> observation=`.
const WAKE_PREFIX: &str = "seed wake ";

/// One entry's projection, as the folds read it.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Projection {
    /// Named record digests, in body order, with repeats kept (the consumer
    /// folds them into a set).
    pub named: Vec<String>,
    /// `Some((role, observation))` when the body is a decodable wake header;
    /// the observation is its canonical decimal text (`[1-9][0-9]*`, as
    /// `_WAKE_RE` accepts it), not a machine integer.
    pub wake: Option<(String, String)>,
    /// The `[dm] to=` target, if the body opens with one.
    pub dm_target: Option<String>,
    /// The digest of the first full `[record] records/<d>.json sha256=<d>` match.
    pub ref_digest: Option<String>,
    /// The `Wall outcome ... by <role>` role, if the body opens with one.
    pub outcome_role: Option<String>,
}

fn is_hex(b: u8) -> bool {
    b.is_ascii_digit() || (b'a'..=b'f').contains(&b)
}

/// The charset of `[A-Za-z0-9_.-]`, used by the DM target and the outcome role.
fn is_name_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_' || b == b'.' || b == b'-'
}

/// `store_census._add_named`: every `[record] records/` marker's following
/// 64 *characters*, exactly as Python slices and tests them: a slice of 64 that
/// is not all `[0-9a-f]` is skipped, and a shorter tail (even empty) is added as
/// it is. The search resumes at the marker's end, as Python's does.
pub fn named(body: &str, out: &mut Vec<String>) {
    let mut start = 0usize;
    while let Some(index) = body[start..].find(RECORD_MARKER) {
        start += index + RECORD_MARKER.len();
        let digest: String = body[start..].chars().take(64).collect();
        let hex = digest.chars().all(|c| c.is_ascii_digit() || ('a'..='f').contains(&c));
        if digest.chars().count() == 64 && !hex {
            continue;
        }
        out.push(digest);
    }
}

/// `chat_protocol._WAKE_RE.fullmatch` on the header line, reduced to the fields
/// the recurrence fold keeps: role and observation.
///
/// `seed wake ([a-z0-9-]+) observation=([1-9][0-9]*)(?: event=([1-9][0-9]*))?(?: task=(\S+))?\Z`
/// on the first line. A malformed reserved header raises in Python (the fold
/// catches it and skips); both skip the entry, so a non-decoding header is
/// simply `None` here. The numbers stay text: Python's `int` has no width
/// limit, so any digit count is a valid header.
fn wake(body: &str) -> Option<(String, String)> {
    let header = first_line(body);
    let rest = header.strip_prefix(WAKE_PREFIX)?;
    let (role, rest) = take_while(rest, is_role_byte);
    if role.is_empty() {
        return None;
    }
    let rest = rest.strip_prefix(" observation=")?;
    let (observation, rest) = take_number(rest)?;
    let mut rest = rest;
    if let Some(after) = rest.strip_prefix(" event=") {
        let (_, after) = take_number(after)?;
        rest = after;
    }
    if let Some(after) = rest.strip_prefix(" task=") {
        let (task, after) = take_while_chars(after, |c| !c.is_whitespace());
        if task.is_empty() {
            return None;
        }
        rest = after;
    }
    if !rest.is_empty() {
        return None;
    }
    // A trailing '\r' is not a fullmatch: `\Z` is the true end and `\S`/digits
    // do not accept it. The header split above keeps it, so the checks fail it.
    Some((role.to_string(), observation.to_string()))
}

/// Python `str.splitlines()`'s first line: the header ends at the first line
/// break, including a bare `\r`, and a `\r\n` pair still yields the text
/// before the `\r` (Python strips it; splitting on `\n` alone kept it and
/// failed a valid CRLF wake header).
fn first_line(body: &str) -> &str {
    body.char_indices()
        .find(|&(_, c)| matches!(c, '\n' | '\r' | '\x0b' | '\x0c' | '\x1c' | '\x1d' | '\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}'))
        .map(|(i, _)| &body[..i])
        .unwrap_or(body)
}

/// `[a-z0-9-]+` for the wake role.
fn is_role_byte(b: u8) -> bool {
    b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-'
}

/// `([1-9][0-9]*)`: a positive decimal, returned as its own text.
fn take_number(s: &str) -> Option<(&str, &str)> {
    let (digits, rest) = take_while(s, |b| b.is_ascii_digit());
    if digits.is_empty() || digits.starts_with('0') {
        return None;
    }
    Some((digits, rest))
}

fn take_while(s: &str, pred: impl Fn(u8) -> bool) -> (&str, &str) {
    let bytes = s.as_bytes();
    let mut end = 0;
    while end < bytes.len() && pred(bytes[end]) {
        end += 1;
    }
    (&s[..end], &s[end..])
}

/// `discovery.DM_TO_RE.match`: at the start, `[dm] to=` then a name of at least
/// one `[A-Za-z0-9_.-]` byte.
fn dm_target(body: &str) -> Option<String> {
    let rest = body.strip_prefix(DM_PREFIX)?;
    let (target, _) = take_while(rest, is_name_byte);
    if target.is_empty() {
        None
    } else {
        Some(target.to_string())
    }
}

/// `discovery.RECORD_REF_RE.search`: `[record] records/([0-9a-f]{64})\.json sha256=[0-9a-f]{64}`
/// anywhere, the first match's digest.
fn ref_digest(body: &str) -> Option<String> {
    let bytes = body.as_bytes();
    let mut start = 0usize;
    while let Some(index) = body[start..].find(REF_PREFIX) {
        let at = start + index + REF_PREFIX.len();
        start = at;
        let end = at + 64;
        if end > bytes.len() || !bytes[at..end].iter().all(|&b| is_hex(b)) {
            continue;
        }
        let tail = &body[end..];
        let Some(tail) = tail.strip_prefix(REF_SUFFIX) else {
            continue;
        };
        let tail_bytes = tail.as_bytes();
        if tail_bytes.len() >= 64 && tail_bytes[..64].iter().all(|&b| is_hex(b)) {
            return Some(body[at..end].to_string());
        }
    }
    None
}

/// `discovery.WALL_OUTCOME_RE.match`: `^Wall outcome \S+ by ([A-Za-z0-9_.-]+)`.
fn outcome_role(body: &str) -> Option<String> {
    let rest = body.strip_prefix(OUTCOME_PREFIX)?;
    // `\S+` cannot cross whitespace, so the kind is exactly the first
    // non-space run and ` by ` can only bind right after it.
    let (kind, rest) = take_while_chars(rest, |c| !c.is_whitespace());
    if kind.is_empty() {
        return None;
    }
    let after = rest.strip_prefix(OUTCOME_BY)?;
    let (role, _) = take_while(after, is_name_byte);
    if role.is_empty() {
        None
    } else {
        Some(role.to_string())
    }
}

/// Project one entry body.
pub fn project(body: &str) -> Projection {
    let mut named_digests = Vec::new();
    named(body, &mut named_digests);
    Projection {
        named: named_digests,
        wake: wake(body),
        dm_target: dm_target(body),
        ref_digest: ref_digest(body),
        outcome_role: outcome_role(body),
    }
}

/// The sortable fixed-width form of a tape timestamp, `YYYYMMDDhhmmssffffff`,
/// so a consumer compares and windows entries as bytes instead of parsing each
/// timestamp back into a datetime. The framer already rejected a timestamp out
/// of `datetime`'s range, so every field is in range; a missing fraction is
/// zero.
pub fn stamp(timestamp: &str) -> String {
    let core = timestamp.strip_suffix('Z').unwrap_or(timestamp);
    let (main, fraction) = match core.split_once('.') {
        Some((main, fraction)) => (main, fraction),
        None => (core, ""),
    };
    let digits: String = main.chars().filter(|c| c.is_ascii_digit()).collect();
    let mut micros = fraction.to_string();
    micros.truncate(6);
    while micros.len() < 6 {
        micros.push('0');
    }
    format!("{}{}", digits, micros)
}

/// Write one entry's projection line:
///
/// ```text
/// P <seq> <offset> <timestamp> <source> <body-bytes> <reserved> <refs> <sole-final> <single-line> <digest> <kind> <named,...|-> <wake-role:wake-obs|-> <dm-target|-> <ref-digest|-> <outcome-role|->
/// ```
///
/// The fields up to `kind` are the framing facts `mishe-snapshot` already
/// emits, so a consumer reads them without re-deriving anything; `timestamp`
/// stays verbatim because the disposition reading compares and reports real
/// datetimes. `named` repeats are kept in body order (the consumer folds them
/// into a set). The body follows the line only when the entry's facts do not
/// settle the classification (a reserved header, or a reference-bearing entry
/// whose kind is unresolved or a wall outcome), because those are the entries
/// the Python classifier still reads line by line.
pub fn write(
    out: &mut impl Write,
    entry: &frames::Entry,
    f: &facts::Facts,
    kind: Option<&str>,
) -> io::Result<()> {
    write_projected(out, entry, f, kind, &project(&entry.body))
}

/// [`write`] over an already computed projection, so a caller that folds the
/// same fields does not parse the body twice.
pub fn write_projected(
    out: &mut impl Write,
    entry: &frames::Entry,
    f: &facts::Facts,
    kind: Option<&str>,
    p: &Projection,
) -> io::Result<()> {
    write!(
        out,
        "P {} {} {} {} {} {} {} {} {} {} {} ",
        entry.sequence,
        entry.offset,
        entry.timestamp,
        entry.source,
        entry.body.len(),
        u8::from(f.reserved),
        f.references,
        u8::from(f.sole_final),
        u8::from(f.single_line),
        f.digest.as_deref().unwrap_or("-"),
        kind.unwrap_or("-"),
    )?;
    if p.named.is_empty() {
        out.write_all(b"-")?;
    }
    for (n, digest) in p.named.iter().enumerate() {
        if n > 0 {
            out.write_all(b",")?;
        }
        out.write_all(digest.as_bytes())?;
    }
    match &p.wake {
        Some((role, observation)) => write!(out, " {}:{}", role, observation)?,
        None => out.write_all(b" -")?,
    }
    write!(
        out,
        " {} {} {}",
        p.dm_target.as_deref().unwrap_or("-"),
        p.ref_digest.as_deref().unwrap_or("-"),
        p.outcome_role.as_deref().unwrap_or("-"),
    )?;
    let keep_body = f.reserved
        || p.outcome_role.is_some()
        || (f.references > 0 && (kind.is_none() || kind == Some("wall-outcome")));
    out.write_all(b"\n")?;
    if keep_body {
        out.write_all(entry.body.as_bytes())?;
        out.write_all(b"\n")?;
    }
    Ok(())
}

/// `take_while` over characters: Python's `\S` for `str` is Unicode
/// non-whitespace, so a byte predicate would part company on a multi-byte
/// whitespace character.
fn take_while_chars(s: &str, pred: impl Fn(char) -> bool) -> (&str, &str) {
    match s.char_indices().find(|&(_, c)| !pred(c)) {
        Some((index, _)) => (&s[..index], &s[index..]),
        None => (s, ""),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn named_matches_python_s_slice_and_test() {
        let a = "a".repeat(64);
        let b = "b".repeat(64);
        // Python slices 64 characters after the marker whatever follows, so a
        // short remainder is added whole (newline and next marker included),
        // and a trailing marker adds the empty string.
        let body = format!("[record] records/{a} and [record] records/{b}\n[record] records/nothex\n[record] records/");
        let mut out = Vec::new();
        named(&body, &mut out);
        assert_eq!(out, vec![a, b, "nothex\n[record] records/".to_string(), String::new()]);
        // 64 characters, not bytes: a multibyte character counts once, so 64
        // of them plus an 'x' is a 64-char slice that is not hex and is skipped.
        let mut out = Vec::new();
        named(&format!("[record] records/{}x", "é".repeat(64)), &mut out);
        assert!(out.is_empty());
        let mut out = Vec::new();
        named(&format!("[record] records/{}x", "é".repeat(40)), &mut out);
        assert_eq!(out, vec!["é".repeat(40) + "x"]);
    }

    #[test]
    fn wake_decodes_the_tracked_header_shape() {
        assert_eq!(wake("seed wake genome observation=2148\n"), Some(("genome".to_string(), "2148".to_string())));
        assert_eq!(wake("seed wake genome observation=7 event=3 task=x\n"), Some(("genome".to_string(), "7".to_string())));
        assert_eq!(wake("seed wake genome observation=0\n"), None, "observation is [1-9]");
        assert_eq!(wake("seed wake genome observation=7 extra\n"), None, "fullmatch");
        assert_eq!(wake("seed yield genome wake=7\n"), None);
        assert_eq!(wake("seed wake genome observation=9\r\n"), Some(("genome".to_string(), "9".to_string())));
        assert_eq!(wake("seed wake genome observation=9\r"), Some(("genome".to_string(), "9".to_string())));
    }

    #[test]
    fn wake_keeps_an_observation_past_u64() {
        // `_WAKE_RE` has no width limit and Python's `int` is unbounded, so a
        // 20-digit observation is a valid header; parsing it into a u64 dropped
        // the whole wake from the recurrence reading (review of a239eb6d).
        let wide = "seed wake genome observation=18446744073709551616 event=18446744073709551617\n";
        assert_eq!(wake(wide), Some(("genome".to_string(), "18446744073709551616".to_string())));
    }

    #[test]
    fn wake_task_ends_at_unicode_whitespace() {
        // `\S+` in Python is Unicode: U+00A0 ends the task and must fail the
        // fullmatch, not be absorbed into it.
        assert_eq!(wake("seed wake genome observation=1 task=a\u{a0}b\n"), None);
    }

    #[test]
    fn dm_target_is_the_name_at_the_start() {
        assert_eq!(dm_target("[dm] to=genome\n# hi\n").as_deref(), Some("genome"));
        assert_eq!(dm_target("[dm] to=\n"), None);
        assert_eq!(dm_target(" [dm] to=genome\n"), None, "^ anchors");
        assert_eq!(dm_target("[dm] to=op.er-ator_1 x\n").as_deref(), Some("op.er-ator_1"));
    }

    #[test]
    fn ref_digest_needs_both_hex_fields() {
        let d = "c".repeat(64);
        assert_eq!(ref_digest(&format!("x [record] records/{d}.json sha256={d} y\n")).as_deref(), Some(d.as_str()));
        assert_eq!(ref_digest(&format!("[record] records/{d}.json sha256=zz\n")), None);
        assert_eq!(ref_digest(&format!("[record] records/{}x.json sha256={d}\n", "c".repeat(63))), None);
    }

    #[test]
    fn outcome_role_stays_inside_the_first_word() {
        assert_eq!(outcome_role("Wall outcome accepted by genome\n").as_deref(), Some("genome"));
        // `\S+` is any non-space run, not a known kind: the role binds after
        // the first token whatever it is (checked against Python below).
        assert_eq!(outcome_role("Wall outcome 534 by witness\n").as_deref(), Some("witness"));
        // A whitespace "kind" is not `\S+`.
        assert_eq!(outcome_role("Wall outcome \u{a0} by genome\n"), None);
        assert_eq!(outcome_role(" Wall outcome accepted by genome\n"), None, "^ anchors");
    }

    #[test]
    fn stamp_is_fixed_width_and_ordered() {
        assert_eq!(stamp("2026-10-10T15:51:56.625536Z"), "20261010155156625536");
        assert_eq!(stamp("2026-10-10T15:51:56Z"), "20261010155156000000");
        assert!(stamp("2026-10-10T15:51:56.9Z") > stamp("2026-10-10T15:51:56.625536Z"));
        assert!(stamp("2026-10-10T15:51:57Z") > stamp("2026-10-10T15:51:56.9Z"));
    }
}
