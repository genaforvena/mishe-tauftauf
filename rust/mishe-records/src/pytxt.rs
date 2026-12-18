//! The CPython `str` behaviours record verification depends on.
//!
//! `records.payload`/`records.envelope` select the record reference with
//! `body.splitlines()` and `line.lstrip().startswith("[record]")`, and match it with
//! `re.fullmatch`. Rust's `lines()` and `trim_start()` are not the same functions, so
//! the Python rules are written out here instead of assumed.

/// `str.splitlines()`: the Unicode line boundaries Python splits on are not just `\n`.
///
/// A trailing separator produces no final empty line, and `\r\n` counts once.
#[cfg(test)]
pub fn splitlines(s: &str) -> Vec<&str> {
    Lines::new(s).collect()
}

/// The same split, lazily: the pass needs only the first line, the second and
/// the `[record]`-selected lines of each body, so materialising every line is
/// wasted work (58% of the warm pass's instructions, plan 10.161).
///
/// The scan is byte-wise over a SIMD search for the ASCII separators, and a
/// line boundary is always ASCII except `\x85`, `\u2028` and `\u2029`: only a
/// `0xc2`/`0xe2` lead byte needs the UTF-8 lookahead, and a body without them
/// costs one memchr pass with no per-character decode.
pub struct Lines<'a> {
    text: &'a str,
    start: usize,
}

impl<'a> Lines<'a> {
    pub fn new(text: &'a str) -> Lines<'a> {
        Lines { text, start: 0 }
    }
}

impl<'a> Iterator for Lines<'a> {
    type Item = &'a str;

    fn next(&mut self) -> Option<&'a str> {
        let bytes = self.text.as_bytes();
        if self.start >= bytes.len() {
            return None;
        }
        // A line boundary is one of six single-byte ASCII separators, `\r\n`,
        // or one of three UTF-8 sequences (`\x85`, `\u2028`, `\u2029`) whose
        // lead bytes are 0xc2/0xe2. Three SIMD searches cover every candidate
        // byte; a candidate that is only a lead byte is tested in place.
        let mut at = self.start;
        while at < bytes.len() {
            let rest = &bytes[at..];
            // The three needle sets are disjoint, so the nearest hit of the
            // first bounds where the other two can matter: search them only
            // up to it instead of sweeping the whole remaining body three
            // times per line (the scan was the role read's top self cost).
            let newline = memchr::memchr3(b'\n', 0x1d, 0x1e, rest);
            let span = &rest[..newline.unwrap_or(rest.len())];
            let rel = [
                newline,
                memchr::memchr3(0x0b, 0x0c, 0x1c, span),
                memchr::memchr3(b'\r', 0xc2, 0xe2, span),
            ]
            .into_iter()
            .flatten()
            .min();
            let Some(rel) = rel else { break };
            let end = at + rel;
            let width = match bytes[end] {
                b'\n' | 0x0b | 0x0c | 0x1c | 0x1d | 0x1e => Some(1),
                b'\r' => Some(if bytes.get(end + 1) == Some(&b'\n') { 2 } else { 1 }),
                // A UTF-8 lead byte for `\x85` (0xc2 0x85), `\u2028` (0xe2 0x80 0xa8)
                // or `\u2029` (0xe2 0x80 0xa9).
                0xc2 if bytes.get(end + 1) == Some(&0x85) => Some(2),
                0xe2 if bytes.get(end + 1) == Some(&0x80)
                    && matches!(bytes.get(end + 2), Some(0xa8) | Some(0xa9)) =>
                {
                    Some(3)
                }
                _ => None,
            };
            if let Some(width) = width {
                let line = &self.text[self.start..end];
                self.start = end + width;
                return Some(line);
            }
            at = end + 1;
        }
        let line = &self.text[self.start..];
        self.start = bytes.len();
        Some(line)
    }
}

/// `str.lstrip()`: Python's whitespace, which is Unicode `White_Space` plus the
/// `\x1c`-`\x1f` separators that Rust's `char::is_whitespace` does not include.
pub fn lstrip(s: &str) -> &str {
    s.trim_start_matches(is_python_space)
}

pub fn is_python_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}' | '\u{1d}' | '\u{1e}' | '\u{1f}')
}

/// `REFERENCE_RE.fullmatch` against `refs[0]`, the line as written (not stripped):
/// `\[record\] records/([0-9a-f]{64})\.json sha256=([0-9a-f]{64})\Z`.
///
/// Returns `(digest, expected)`. The two groups are returned apart because the caller
/// treats their disagreement as a fall-back, exactly as `cached_payload` does.
pub fn parse_reference(line: &str) -> Option<(&str, &str)> {
    let rest = line.strip_prefix("[record] records/")?;
    let (digest, rest) = rest.split_at_checked(64)?;
    if !is_lower_hex(digest) {
        return None;
    }
    let rest = rest.strip_prefix(".json sha256=")?;
    if rest.len() != 64 || !is_lower_hex(rest) {
        return None;
    }
    Some((digest, rest))
}

fn is_lower_hex(s: &str) -> bool {
    s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
