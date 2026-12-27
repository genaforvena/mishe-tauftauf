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
/// The scan is byte-wise over one SIMD search for every byte that can start a
/// line boundary: the ASCII separators, plus the `0xc2`/`0xe2` lead bytes for
/// `\x85`, `\u2028` and `\u2029`. A candidate that is only a lead byte is
/// tested in place, so a body without them costs one pass with no decode.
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
        // lead bytes are 0xc2/0xe2. One SIMD search covers every candidate
        // byte; a candidate that is only a lead byte is tested in place.
        let mut at = self.start;
        while at < bytes.len() {
            let Some(rel) = find_candidate(&bytes[at..]) else { break };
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

/// First byte that can be or start a `str.splitlines()` boundary: the seven
/// single-byte ASCII separators and the two UTF-8 lead bytes for
/// `\x85` (`0xc2`) and `\u2028`/`\u2029` (`0xe2`). The caller validates a hit,
/// so a lead byte that does not form its sequence costs one extra step, not a
/// false line break.
///
/// Hand-written single-pass scan (AVX2, SSE2 baseline on x86_64, scalar
/// elsewhere) replaces three `memchr3` calls per line: the 2026-12-26 `--home`
/// callgrind profile (`cg.home.new`) put 194M Ir in the memchr layers plus
/// 93M in `Lines::next` self over 617k lines (10.3% of the 3.07B-Ir fold with
/// `lstrip`), and most of that was three scans and their call setup per line.
#[inline]
fn find_candidate(haystack: &[u8]) -> Option<usize> {
    #[cfg(target_arch = "x86_64")]
    {
        if haystack.len() < 32 {
            return find_candidate_scalar(haystack);
        }
        if std::is_x86_feature_detected!("avx2") {
            return unsafe { find_candidate_avx2(haystack) };
        }
        return find_candidate_sse2(haystack);
    }
    #[cfg(not(target_arch = "x86_64"))]
    find_candidate_scalar(haystack)
}

#[inline]
fn find_candidate_scalar(haystack: &[u8]) -> Option<usize> {
    haystack
        .iter()
        .position(|&b| matches!(b, 0x0a..=0x0d | 0x1c..=0x1e | 0xc2 | 0xe2))
}

#[cfg(target_arch = "x86_64")]
#[inline]
fn find_candidate_sse2(haystack: &[u8]) -> Option<usize> {
    let len = haystack.len();
    if len < 16 {
        return find_candidate_scalar(haystack);
    }
    unsafe {
        use std::arch::x86_64::*;
        let ptr = haystack.as_ptr();
        let nine = _mm_set1_epi8(9);
        let fourteen = _mm_set1_epi8(14);
        let twentyseven = _mm_set1_epi8(27);
        let thirtyone = _mm_set1_epi8(31);
        let c2 = _mm_set1_epi8(0xc2u8 as i8);
        let e2 = _mm_set1_epi8(0xe2u8 as i8);
        let mut i = 0usize;
        while i + 16 <= len {
            let v = _mm_loadu_si128(ptr.add(i) as *const __m128i);
            let ranges = _mm_or_si128(
                _mm_and_si128(_mm_cmpgt_epi8(v, nine), _mm_cmpgt_epi8(fourteen, v)),
                _mm_and_si128(_mm_cmpgt_epi8(v, twentyseven), _mm_cmpgt_epi8(thirtyone, v)),
            );
            let leads = _mm_or_si128(_mm_cmpeq_epi8(v, c2), _mm_cmpeq_epi8(v, e2));
            let m = _mm_movemask_epi8(_mm_or_si128(ranges, leads)) as u32;
            if m != 0 {
                return Some(i + m.trailing_zeros() as usize);
            }
            i += 16;
        }
        if i < len {
            // Overlapping final block; positions before `i` were already checked.
            let start = len - 16;
            let v = _mm_loadu_si128(ptr.add(start) as *const __m128i);
            let ranges = _mm_or_si128(
                _mm_and_si128(_mm_cmpgt_epi8(v, nine), _mm_cmpgt_epi8(fourteen, v)),
                _mm_and_si128(_mm_cmpgt_epi8(v, twentyseven), _mm_cmpgt_epi8(thirtyone, v)),
            );
            let leads = _mm_or_si128(_mm_cmpeq_epi8(v, c2), _mm_cmpeq_epi8(v, e2));
            let m = _mm_movemask_epi8(_mm_or_si128(ranges, leads)) as u32;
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
unsafe fn find_candidate_avx2(haystack: &[u8]) -> Option<usize> {
    use std::arch::x86_64::*;
    let len = haystack.len();
    if len < 32 {
        return find_candidate_scalar(haystack);
    }
    let ptr = haystack.as_ptr();
    let nine = _mm256_set1_epi8(9);
    let fourteen = _mm256_set1_epi8(14);
    let twentyseven = _mm256_set1_epi8(27);
    let thirtyone = _mm256_set1_epi8(31);
    let c2 = _mm256_set1_epi8(0xc2u8 as i8);
    let e2 = _mm256_set1_epi8(0xe2u8 as i8);
    let mut i = 0usize;
    while i + 32 <= len {
        let v = _mm256_loadu_si256(ptr.add(i) as *const __m256i);
        let ranges = _mm256_or_si256(
            _mm256_and_si256(_mm256_cmpgt_epi8(v, nine), _mm256_cmpgt_epi8(fourteen, v)),
            _mm256_and_si256(_mm256_cmpgt_epi8(v, twentyseven), _mm256_cmpgt_epi8(thirtyone, v)),
        );
        let leads = _mm256_or_si256(_mm256_cmpeq_epi8(v, c2), _mm256_cmpeq_epi8(v, e2));
        let m = _mm256_movemask_epi8(_mm256_or_si256(ranges, leads)) as u32;
        if m != 0 {
            return Some(i + m.trailing_zeros() as usize);
        }
        i += 32;
    }
    if i < len {
        // Overlapping final block; positions before `i` were already checked.
        let start = len - 32;
        let v = _mm256_loadu_si256(ptr.add(start) as *const __m256i);
        let ranges = _mm256_or_si256(
            _mm256_and_si256(_mm256_cmpgt_epi8(v, nine), _mm256_cmpgt_epi8(fourteen, v)),
            _mm256_and_si256(_mm256_cmpgt_epi8(v, twentyseven), _mm256_cmpgt_epi8(thirtyone, v)),
        );
        let leads = _mm256_or_si256(_mm256_cmpeq_epi8(v, c2), _mm256_cmpeq_epi8(v, e2));
        let m = _mm256_movemask_epi8(_mm256_or_si256(ranges, leads)) as u32;
        if m != 0 {
            let pos = start + m.trailing_zeros() as usize;
            if pos >= i {
                return Some(pos);
            }
        }
    }
    None
}

/// `str.lstrip()`: Python's whitespace, which is Unicode `White_Space` plus the
/// `\x1c`-`\x1f` separators that Rust's `char::is_whitespace` does not include.
///
/// Almost every line the records pass checks starts with a printable ASCII
/// byte, which can never be Python whitespace; test that byte first and skip
/// the char decoder and `trim_start_matches` iterator on that common case.
pub fn lstrip(s: &str) -> &str {
    if let Some(&first) = s.as_bytes().first() {
        if first > b' ' && first < 0x80 {
            return s;
        }
    }
    s.trim_start_matches(is_python_space)
}

pub fn is_python_space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}' | '\u{1d}' | '\u{1e}' | '\u{1f}')
}

/// The literal prefix that opens a record-reference line.
const RECORD_PREFIX: &[u8; 8] = b"[record]";

/// `lstrip(line).startswith("[record]")` over `body`'s `str.splitlines()`,
/// returning the count capped at two (the pass errors on any count != 1) and
/// the first matching line as written, without its line boundary.
///
/// One SIMD search for `'['` followed by an 8-byte compare replaces the two
/// full-body scans the pass used to run: `contains("[record]")` plus a line
/// walk over every line (`Lines::next` + `lstrip`). `'['` is rare in prose,
/// so the candidate compare almost never runs.
pub fn record_refs(body: &str) -> (usize, Option<&str>) {
    let bytes = body.as_bytes();
    let mut refs = 0usize;
    let mut first = None;
    let mut from = 0usize;
    while from < bytes.len() {
        let Some(rel) = find_record_start(&bytes[from..]) else { break };
        let pos = from + rel;
        let line_start = line_start_at(bytes, pos);
        if lstrip(&body[line_start..pos]).is_empty() {
            refs += 1;
            if first.is_none() {
                first = Lines::new(&body[line_start..]).next();
            }
            if refs == 2 {
                break;
            }
        }
        // The needle has no self-overlap (`'['` occurs only at index 0), so no
        // later match can start inside the one just checked.
        from = pos + RECORD_PREFIX.len();
    }
    (refs, first)
}

/// Start of the `str.splitlines()` line that holds `pos`: one past the last
/// line boundary before it. Boundaries are the single-byte ASCII separators,
/// `\r\n` (the `\n` is the last byte, so the same rule holds), `\x85` (UTF-8
/// `0xc2 0x85`) and `\u2028`/`\u2029` (`0xe2 0x80 0xa8|0xa9`). Continuation
/// bytes of other characters are rejected by the preceding-byte checks.
fn line_start_at(bytes: &[u8], pos: usize) -> usize {
    let mut i = pos;
    while i > 0 {
        i -= 1;
        let boundary = match bytes[i] {
            0x0a | 0x0b | 0x0c | 0x0d | 0x1c | 0x1d | 0x1e => true,
            0x85 => i > 0 && bytes[i - 1] == 0xc2,
            0xa8 | 0xa9 => {
                i >= 2 && bytes[i - 1] == 0x80 && bytes[i - 2] == 0xe2
            }
            _ => false,
        };
        if boundary {
            return i + 1;
        }
    }
    0
}

#[inline]
fn find_record_start(hay: &[u8]) -> Option<usize> {
    let n = RECORD_PREFIX.len();
    if hay.len() < n {
        return None;
    }
    #[cfg(target_arch = "x86_64")]
    {
        if hay.len() >= 32 && std::is_x86_feature_detected!("avx2") {
            return unsafe { find_record_avx2(hay) };
        }
        if hay.len() >= 16 {
            return unsafe { find_record_sse2(hay) };
        }
    }
    find_record_scalar(hay)
}

#[inline]
fn find_record_scalar(hay: &[u8]) -> Option<usize> {
    let n = RECORD_PREFIX.len();
    let mut i = 0usize;
    while i + n <= hay.len() {
        if hay[i] == b'[' && &hay[i..i + n] == RECORD_PREFIX.as_slice() {
            return Some(i);
        }
        i += 1;
    }
    None
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn find_record_avx2(hay: &[u8]) -> Option<usize> {
    use std::arch::x86_64::*;
    let n = RECORD_PREFIX.len();
    let len = hay.len();
    let max_start = len - n;
    let needle = _mm256_set1_epi8(b'[' as i8);
    let ptr = hay.as_ptr();
    let mut i = 0usize;
    while i + 32 <= len {
        let v = _mm256_loadu_si256(ptr.add(i) as *const __m256i);
        let mut mask = _mm256_movemask_epi8(_mm256_cmpeq_epi8(v, needle)) as u32;
        while mask != 0 {
            let idx = i + mask.trailing_zeros() as usize;
            if idx > max_start {
                break;
            }
            if &hay[idx..idx + n] == RECORD_PREFIX.as_slice() {
                return Some(idx);
            }
            mask &= mask - 1;
        }
        i += 32;
    }
    // Hits whose 8-byte compare would cross the end were not checked above;
    // the remaining start positions are the few bytes in the final block.
    let mut j = i;
    while j <= max_start {
        if hay[j] == b'[' && &hay[j..j + n] == RECORD_PREFIX.as_slice() {
            return Some(j);
        }
        j += 1;
    }
    None
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "sse2")]
unsafe fn find_record_sse2(hay: &[u8]) -> Option<usize> {
    use std::arch::x86_64::*;
    let n = RECORD_PREFIX.len();
    let len = hay.len();
    let max_start = len - n;
    let needle = _mm_set1_epi8(b'[' as i8);
    let ptr = hay.as_ptr();
    let mut i = 0usize;
    while i + 16 <= len {
        let v = _mm_loadu_si128(ptr.add(i) as *const __m128i);
        let mut mask = _mm_movemask_epi8(_mm_cmpeq_epi8(v, needle)) as u32;
        while mask != 0 {
            let idx = i + mask.trailing_zeros() as usize;
            if idx > max_start {
                break;
            }
            if &hay[idx..idx + n] == RECORD_PREFIX.as_slice() {
                return Some(idx);
            }
            mask &= mask - 1;
        }
        i += 16;
    }
    let mut j = i;
    while j <= max_start {
        if hay[j] == b'[' && &hay[j..j + n] == RECORD_PREFIX.as_slice() {
            return Some(j);
        }
        j += 1;
    }
    None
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

/// `[0-9a-f]` over every byte (`REFERENCE_RE`'s character class).
///
/// 153.2M Ir was spent in the scalar `is_ascii_digit` per-byte loop plus
/// 90.1M in its iterator over 128 hex characters per reference (198,851
/// references, 10.347 live profile). One vector range check (AVX2, SSE2
/// fallback on x86_64, scalar elsewhere) validates 32/16 bytes at a time:
/// a byte is accepted when `b - '0' <= 9` or `b - 'a' <= 5` (unsigned).
#[inline]
fn is_lower_hex(s: &str) -> bool {
    let bytes = s.as_bytes();
    #[cfg(target_arch = "x86_64")]
    {
        if bytes.len() >= 32 && std::is_x86_feature_detected!("avx2") {
            return unsafe { is_lower_hex_avx2(bytes) };
        }
        if bytes.len() >= 16 {
            return unsafe { is_lower_hex_sse2(bytes) };
        }
    }
    is_lower_hex_scalar(bytes)
}

#[inline]
fn is_lower_hex_scalar(bytes: &[u8]) -> bool {
    bytes.iter().all(|&b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn is_lower_hex_avx2(bytes: &[u8]) -> bool {
    use std::arch::x86_64::*;
    let nine = _mm256_set1_epi8(9);
    let five = _mm256_set1_epi8(5);
    let digit_base = _mm256_set1_epi8(b'0' as i8);
    let alpha_base = _mm256_set1_epi8(b'a' as i8);
    let mut chunks = bytes.chunks_exact(32);
    for chunk in &mut chunks {
        let v = _mm256_loadu_si256(chunk.as_ptr() as *const __m256i);
        let d = _mm256_sub_epi8(v, digit_base);
        let digit_ok = _mm256_cmpeq_epi8(_mm256_min_epu8(d, nine), d);
        let a = _mm256_sub_epi8(v, alpha_base);
        let alpha_ok = _mm256_cmpeq_epi8(_mm256_min_epu8(a, five), a);
        let ok = _mm256_or_si256(digit_ok, alpha_ok);
        if _mm256_movemask_epi8(ok) != -1 {
            return false;
        }
    }
    is_lower_hex_scalar(chunks.remainder())
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "sse2")]
unsafe fn is_lower_hex_sse2(bytes: &[u8]) -> bool {
    use std::arch::x86_64::*;
    let nine = _mm_set1_epi8(9);
    let five = _mm_set1_epi8(5);
    let digit_base = _mm_set1_epi8(b'0' as i8);
    let alpha_base = _mm_set1_epi8(b'a' as i8);
    let mut chunks = bytes.chunks_exact(16);
    for chunk in &mut chunks {
        let v = _mm_loadu_si128(chunk.as_ptr() as *const __m128i);
        let d = _mm_sub_epi8(v, digit_base);
        let digit_ok = _mm_cmpeq_epi8(_mm_min_epu8(d, nine), d);
        let a = _mm_sub_epi8(v, alpha_base);
        let alpha_ok = _mm_cmpeq_epi8(_mm_min_epu8(a, five), a);
        let ok = _mm_or_si128(digit_ok, alpha_ok);
        if _mm_movemask_epi8(ok) != 0xffff {
            return false;
        }
    }
    is_lower_hex_scalar(chunks.remainder())
}

#[cfg(test)]
mod tests {
    use super::find_candidate_scalar;

    /// Every portable and SIMD candidate scanner must return the same first
    /// candidate for every length and placement around the 16/32-byte blocks.
    #[test]
    fn simd_candidate_scanners_match_scalar() {
        let mut cases: Vec<Vec<u8>> = Vec::new();
        for pad in 0..=48usize {
            for fill in [b'x', 0xc3u8] {
                let mut base = vec![fill; pad + 40];
                cases.push(base.clone());
                for byte in [0x0au8, 0x0bu8, 0x0cu8, 0x0du8, 0x0eu8, 0x1bu8, 0x1cu8, 0x1du8, 0x1eu8, 0x1fu8, 0x80u8, 0xc2u8, 0xe2u8, 0xffu8] {
                    let mut c = base.clone();
                    c[pad] = byte;
                    cases.push(c);
                }
                base[pad] = b'q';
                cases.push(base);
            }
        }
        for case in &cases {
            let expected = find_candidate_scalar(case);
            assert_eq!(super::find_candidate(case), expected, "{case:?}");
            #[cfg(target_arch = "x86_64")]
            unsafe {
                assert_eq!(super::find_candidate_sse2(case), expected, "sse2 {case:?}");
                if std::is_x86_feature_detected!("avx2") {
                    assert_eq!(super::find_candidate_avx2(case), expected, "avx2 {case:?}");
                }
            }
        }
    }

    /// The leading-byte fast path in `lstrip` must equal the full Python-space
    /// trim for every ASCII byte and for multi-byte whitespace/non-whitespace
    /// starts.
    #[test]
    fn lstrip_fast_path_matches_the_char_trim() {
        fn trim(s: &str) -> &str {
            s.trim_start_matches(super::is_python_space)
        }
        let mut cases: Vec<String> = vec![
            String::new(),
            "plain".to_string(),
            "\u{85}x".to_string(),
            "\u{a0}x".to_string(),
            "\u{1680}x".to_string(),
            "\u{2000}x".to_string(),
            "\u{3000}x".to_string(),
            "\u{2028}x".to_string(),
            "éx".to_string(),
            "\u{feff}x".to_string(),
            "  \t\r\n[record]".to_string(),
            " \u{85}[record]".to_string(),
        ];
        for byte in 0u8..=127 {
            let mut s = String::from(byte as char);
            s.push('x');
            cases.push(s);
        }
        for case in &cases {
            assert_eq!(super::lstrip(case), trim(case), "{case:?}");
        }
    }

    fn record_oracle(body: &str) -> (usize, Option<&str>) {
        let mut lines = super::Lines::new(body);
        let first = lines.next();
        let second = lines.next();
        let mut refs = 0usize;
        let mut first_ref = None;
        for line in first.into_iter().chain(second).chain(lines) {
            if super::lstrip(line).starts_with("[record]") {
                refs += 1;
                if first_ref.is_none() {
                    first_ref = Some(line);
                } else {
                    break;
                }
            }
        }
        (refs, first_ref)
    }

    /// The merged `[record]` scan must match the line-walk oracle on every
    /// boundary, whitespace and block-alignment case (including non-ASCII
    /// characters whose continuation bytes look like line boundaries).
    #[test]
    fn record_refs_matches_the_line_walk() {
        let separators = [
            "\n", "\r", "\r\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\u{85}", "\u{2028}",
            "\u{2029}",
        ];
        let needle = "[record] records/a.json sha256=a";
        let mut cases: Vec<String> = vec![
            String::new(),
            "plain note".to_string(),
            "x[record] mid-line".to_string(),
            format!("abc\u{0145}{needle}"),
            format!("abc\u{10028}{needle}"),
            format!("\u{3000}{needle}"),
            format!("\t \u{1c}{needle}\r\n"),
            format!("{needle}\n{needle}\n{needle}"),
            format!("{needle}\u{2028}{needle}"),
            format!("pre\n{needle}\npost"),
        ];
        for pad in [0usize, 5, 6, 7, 8, 15, 16, 17, 23, 24, 25, 31, 32, 33, 48, 64] {
            for sep in separators {
                cases.push(format!("{}{sep}{needle}", "x".repeat(pad)));
                cases.push(format!("{}{needle}", "x".repeat(pad)));
                cases.push(format!("{}{sep}\t{needle}\n{needle}", "x".repeat(pad)));
                cases.push(format!("{}{sep}{needle}{sep}{}", "x".repeat(pad), "y".repeat(pad)));
            }
            cases.push(format!("{}[{needle}", "x".repeat(pad)));
        }
        for body in &cases {
            assert_eq!(super::record_refs(body), record_oracle(body), "{body:?}");
        }
    }

    /// AVX2/SSE2 dispatch and scalar must find the same first literal start on
    /// every length and placement around the block widths.
    #[test]
    fn simd_record_finder_matches_scalar() {
        const NEEDLE: &[u8] = super::RECORD_PREFIX;
        let mut cases: Vec<Vec<u8>> = Vec::new();
        for pad in 0..80usize {
            for needle_at in [0usize, 1, 15, 16, 17, 31, 32, 33] {
                let mut v = vec![b'x'; pad + 12];
                if needle_at + NEEDLE.len() <= v.len() {
                    v[needle_at..needle_at + NEEDLE.len()].copy_from_slice(NEEDLE);
                    cases.push(v);
                }
            }
            let mut decoy = vec![b'x'; pad + 12];
            decoy[pad] = b'[';
            cases.push(decoy);
            cases.push(vec![b'['; pad]);
        }
        for case in &cases {
            let expected = case.windows(NEEDLE.len()).position(|w| w == NEEDLE);
            assert_eq!(super::find_record_start(case), expected, "{case:?}");
            #[cfg(target_arch = "x86_64")]
            unsafe {
                if case.len() >= 16 {
                    assert_eq!(super::find_record_sse2(case), expected, "sse2 {case:?}");
                }
                if case.len() >= 32 && std::is_x86_feature_detected!("avx2") {
                    assert_eq!(super::find_record_avx2(case), expected, "avx2 {case:?}");
                }
            }
        }
    }

    /// AVX2/SSE2 hex validation must accept exactly `[0-9a-f]` per byte at
    /// every position around the block widths, including non-ASCII UTF-8
    /// bytes and the characters adjacent to the two ranges.
    #[test]
    fn simd_hex_validator_matches_the_byte_oracle() {
        let oracle = |s: &str| s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'));
        let mut cases = vec![String::new()];
        for len in [1usize, 15, 16, 17, 31, 32, 33, 63, 64, 65] {
            cases.push("a".repeat(len));
            for (pos, bad) in [
                (0, "A"), (len - 1, "g"), (len / 2, "/"), (0, ":"), (len - 1, "`"),
                (0, "@"), (len - 1, "é"), (len / 2, "0"), (len / 2, "f"),
            ] {
                let mut s: Vec<char> = "a".repeat(len).chars().collect();
                s[pos] = bad.chars().next().unwrap();
                for c in bad.chars().skip(1) {
                    s.push(c);
                }
                cases.push(s.into_iter().collect());
            }
        }
        for case in &cases {
            let expected = oracle(case);
            assert_eq!(super::is_lower_hex(case), expected, "{case:?}");
            assert_eq!(super::is_lower_hex_scalar(case.as_bytes()), expected, "{case:?}");
            #[cfg(target_arch = "x86_64")]
            unsafe {
                if case.len() >= 16 {
                    assert_eq!(super::is_lower_hex_sse2(case.as_bytes()), expected, "sse2 {case:?}");
                }
                if case.len() >= 32 && std::is_x86_feature_detected!("avx2") {
                    assert_eq!(super::is_lower_hex_avx2(case.as_bytes()), expected, "avx2 {case:?}");
                }
            }
        }
    }
}
