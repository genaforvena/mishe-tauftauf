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
use std::collections::{BTreeMap, HashMap};
use std::io;

struct Entry {
    sequence: u64,
    timestamp: String,
    source: String,
    body: String,
}
// The tape header grammar mishe-tape's framer enforces: the timestamp shape
// `\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z` and the calendar/clock
// ranges `datetime.fromisoformat` rejects (Feb 30, hour 24, leap second).
fn timestamp_shape(ts: &str) -> bool {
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
    let b = main.as_bytes();
    b.len() == 19
        && b[4] == b'-'
        && b[7] == b'-'
        && b[10] == b'T'
        && b[13] == b':'
        && b[16] == b':'
        && [0, 1, 2, 3, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18]
            .iter()
            .all(|&i| b[i].is_ascii_digit())
}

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

fn timestamp_in_range(ts: &str) -> bool {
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

fn fnv(mut h: u64, bytes: &[u8]) -> u64 {
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

fn entry_digest(h: u64, e: &Entry) -> u64 {
    let mut h = fnv(h, &e.sequence.to_le_bytes());
    for part in [e.timestamp.as_bytes(), e.source.as_bytes(), e.body.as_bytes()] {
        h = fnv(h, part);
        h = fnv(h, &[0]);
    }
    h
}

fn first_line(text: &str) -> &str {
    match text.find('\n') {
        Some(i) => &text[..i],
        None => text,
    }
}

// ISO timestamp -> a comparable key, ordering like the aware datetimes Python
// compares. All stamps on the tape are UTC with the same shape; the parsed key
// makes that an explicit assumption rather than a string-luck one.
#[derive(PartialEq, Eq, PartialOrd, Ord, Clone, Debug)]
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

// OBS_RE.fullmatch("seed observation <role>( sha256=<64 hex>)?")
fn obs_match(line: &str) -> Option<&str> {
    let rest = line.strip_prefix("seed observation ")?;
    let (role, tail) = match rest.find(' ') {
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
    // Python str.splitlines splits on more breaks than '\n'. Bodies holding
    // any of them are counted by `splitlines_diff` in the harness, so the limit
    // is measured, not assumed.
    let header = match body.split('\n').next() {
        Some(h) => h,
        None => return Ok(None),
    };
    if let Some(rest) = header.strip_prefix("seed wake ") {
        // seed wake <role> observation=N( event=M)?( task=S)?
        let mut it = rest.split(' ');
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
        let mut it = rest.split(' ');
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
        let mut it = rest.split(' ');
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
            if rest == kw || rest.starts_with(&format!("{kw} ")) {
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
fn addressed(e: &Entry, role: &str) -> bool {
    let first = first_line(&e.body);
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
    if e.source == role || e.source == format!("mind/{role}") {
        return false;
    }
    let me = e.source.strip_prefix("mind/").unwrap_or(&e.source);
    // feed/wall_text `_dm_recipient_of`: a line that fullmatches `[dm] to=X` is canonical and never falls
    // through to prose; anything else goes to the natural-prose pattern.
    if let Some(recip) = dm_canonical(first) {
        if recip == me || recip == format!("mind/{me}") {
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

// One alternative of `(?:SOURCE\s+|ME\s+)?to[=\s]\s*([a-z][a-z0-9-]*)(?![\w/-])` anchored at the start
// (`_natural_dm_pattern`, re.IGNORECASE). `prefix` is None for the skipped optional group. Returns the
// lower-cased name group when this alternative matches.
fn natural_alt(s: &str, prefix: Option<&str>) -> Option<String> {
    let mut rest = s;
    if let Some(p) = prefix {
        let pb = p.as_bytes();
        if rest.len() < pb.len() || !rest.as_bytes()[..pb.len()].eq_ignore_ascii_case(pb) {
            return None;
        }
        rest = &rest[pb.len()..];
        let trimmed = rest.trim_start_matches(is_py_space);
        if trimmed.len() == rest.len() {
            return None;
        }
        rest = trimmed;
    }
    if rest.len() < 2 || !rest.as_bytes()[..2].eq_ignore_ascii_case(b"to") {
        return None;
    }
    rest = &rest[2..];
    let sep = rest.chars().next()?;
    if sep != '=' && !is_py_space(sep) {
        return None;
    }
    rest = rest[sep.len_utf8()..].trim_start_matches(is_py_space);
    let first_byte = *rest.as_bytes().first()?;
    if !first_byte.is_ascii_alphabetic() {
        return None;
    }
    let len = rest.bytes().take_while(|b| b.is_ascii_alphanumeric() || *b == b'-').count();
    if let Some(next) = rest[len..].chars().next() {
        if next.is_alphanumeric() || next == '_' || next == '/' || next == '-' {
            return None;
        }
    }
    Some(rest[..len].to_ascii_lowercase())
}

// `_dm_recipient_of` for the prose path with roles = (role,): the named role counts only when it is ROLE
// and the sender is not ROLE. Alternatives are tried in the regex's order: source, own role, none.
fn natural_names(first: &str, source: &str, me: &str, role: &str) -> bool {
    for prefix in [Some(source), Some(me), None] {
        if let Some(name) = natural_alt(first, prefix) {
            return name == role && role != me;
        }
    }
    false
}

#[derive(Default)]
struct Row {
    control: Vec<usize>,
    inbox: Vec<usize>,
    recent: Vec<usize>,
    sources: HashMap<String, (Stamp, String, usize)>,
    yield_: Option<(Stamp, String, usize)>,
}

fn push_bounded(v: &mut Vec<usize>, item: usize, cap: usize) {
    if v.len() == cap {
        v.remove(0);
    }
    v.push(item);
}

fn newer(cand: &(Stamp, String, usize), prev: &(Stamp, String, usize)) -> bool {
    (&cand.0, &cand.1) > (&prev.0, &prev.1)
}

fn fold(entries: &[Entry], role: &str) -> Row {
    let mut row = Row::default();
    for (i, e) in entries.iter().enumerate() {
        if e.source == "seed" {
            let receipt = first_line(&e.body);
            match obs_match(receipt) {
                Some(r) => {
                    if r == role {
                        row.control.push(i);
                    }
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
                        row.control.push(i);
                    }
                    if let Some((kind, _)) = control {
                        if kind == "yield" {
                            match parse_stamp(&e.timestamp) {
                                None => row.control.push(i),
                                Some(stamp) => {
                                    let cand = (stamp, format!("chat.log {} {}", e.sequence, e.source), i);
                                    if row.yield_.as_ref().map_or(true, |p| newer(&cand, p)) {
                                        row.yield_ = Some(cand);
                                    }
                                }
                            }
                        }
                    }
                }
            }
        } else {
            push_bounded(&mut row.recent, i, 12);
            match parse_stamp(&e.timestamp) {
                None => row.control.push(i),
                Some(stamp) => {
                    let cand = (stamp, format!("chat.log {} {}", e.sequence, e.source), i);
                    let better = row.sources.get(&e.source).map_or(true, |p| newer(&cand, p));
                    if better {
                        row.sources.insert(e.source.clone(), cand);
                    }
                }
            }
        }
        if addressed(e, role) {
            push_bounded(&mut row.inbox, i, 12);
        }
    }
    row
}

fn role_view(row: &Row) -> Vec<usize> {
    let mut selected: BTreeMap<usize, ()> = BTreeMap::new();
    for i in row.control.iter().chain(row.inbox.iter()).chain(row.recent.iter()) {
        selected.insert(*i, ());
    }
    for (_, _, i) in row.sources.values() {
        selected.insert(*i, ());
    }
    if let Some((_, _, i)) = &row.yield_ {
        selected.insert(*i, ());
    }
    selected.into_keys().collect()
}

fn frame_tape(data: &[u8]) -> io::Result<Vec<Entry>> {
    let mut out = Vec::new();
    let mut i = 0usize;
    while i < data.len() {
        let h_end = data[i..]
            .iter()
            .position(|&b| b == b'\n')
            .map(|p| i + p)
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "unterminated header"))?;
        let header = &data[i..h_end];
        if !header.starts_with(b"v1 ") {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "bad header magic"));
        }
        let rest = &header[3..];
        if rest.len() < 20 {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "truncated header"));
        }
        let seq: u64 = std::str::from_utf8(&rest[..20])
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?
            .parse()
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
        let rest = &rest[20..];
        let rest = rest.strip_prefix(b" ").ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "missing seq space"))?;
        let mark = rest
            .windows(b" ::".len())
            .position(|w| w == b" ::")
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "missing source terminator"))?;
        let stamp_and_source = &rest[..mark];
        let sp = stamp_and_source
            .iter()
            .position(|&b| b == b' ')
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "missing source space"))?;
        let ts = String::from_utf8(stamp_and_source[..sp].to_vec())
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
        let src = String::from_utf8(stamp_and_source[sp + 1..].to_vec())
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
        if !timestamp_shape(&ts) {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "malformed header"));
        }
        if !timestamp_in_range(&ts) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!("invalid timestamp at sequence {seq}"),
            ));
        }
        let mut pos = h_end + 1;
        let mut body = String::with_capacity(1024);
        loop {
            if data[pos..].starts_with(b"    .\n") {
                pos += 6;
                break;
            }
            if data[pos..].starts_with(b"    .-\n") {
                body.pop();
                pos += 7;
                break;
            }
            if !data[pos..].starts_with(b"    | ") {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "bad body line prefix"));
            }
            let line_start = pos + 6;
            let line_end = data[line_start..]
                .iter()
                .position(|&b| b == b'\n')
                .map(|p| line_start + p)
                .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "unterminated body line"))?;
            let line = &data[line_start..=line_end];
            body.push_str(std::str::from_utf8(line).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?);
            pos = line_end + 1;
        }
        out.push(Entry { sequence: seq, timestamp: ts, source: src, body });
        i = pos;
    }
    Ok(out)
}

fn main() -> io::Result<()> {
    let args: Vec<String> = std::env::args().collect();
    let tape = args.get(1).expect("tape path");
    let role = args.get(2).cloned().unwrap_or_else(|| "rust-plan".to_string());
    let data = std::fs::read(tape)?;
    let entries = frame_tape(&data)?;
    let row = fold(&entries, &role);
    let view = role_view(&row);
    let mut h = 0xcbf29ce484222325u64;
    for i in &view {
        h = entry_digest(h, &entries[*i]);
    }
    println!(
        "fold entries={} view={} control={} inbox={} recent={} sources={} yield={} view_digest={:016x}",
        entries.len(),
        view.len(),
        row.control.len(),
        row.inbox.len(),
        row.recent.len(),
        row.sources.len(),
        row.yield_.is_some(),
        h
    );
    Ok(())
}

// Golden cases for `addressed`, each row computed by the Python reference
// (`wall_text.dm_recipient` with roles = (ROLE,)), not written by hand.
#[cfg(test)]
mod tests {
    use super::*;

    fn entry(source: &str, body: &str) -> Entry {
        Entry {
            sequence: 1,
            timestamp: "2026-12-09T00:00:00Z".to_string(),
            source: source.to_string(),
            body: body.to_string(),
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
            let got = addressed(&entry(source, body), role);
            assert_eq!(got, *want, "body={body:?} source={source:?} role={role:?}");
        }
    }

    #[test]
    fn truncated_header_is_invalid_data_not_panic() {
        // A header shorter than "v1 " + 20-digit seq must return InvalidData.
        for input in [&b"v1 12\n"[..], &b"v1 \n"[..], &b"v1 1234567890123456789\n"[..]] {
            match frame_tape(input) {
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
            match frame_tape(entry(ts).as_bytes()) {
                Ok(_) => panic!("timestamp must be rejected: {ts}"),
                Err(err) => assert_eq!(err.kind(), io::ErrorKind::InvalidData, "{ts}"),
            }
        }
        for ts in ["2026-01-01T00:00:00Z", "2028-02-29T00:00:00Z", "2026-01-01T00:00:00.123456Z"] {
            assert!(
                frame_tape(entry(ts).as_bytes()).is_ok(),
                "timestamp must be accepted: {ts}"
            );
        }
    }
}
