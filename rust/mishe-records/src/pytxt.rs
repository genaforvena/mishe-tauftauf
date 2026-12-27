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
}
