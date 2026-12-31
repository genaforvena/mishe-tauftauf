//! mishe-release-records: read `work/releases/*.json` and print every top-level
//! field of each record except the four large payload blobs, while still
//! validating the full document. Skipped blobs are not allocated or traversed.
//!
//! Contract: see CONTRACT.md. Usage: `mishe-release-records DIR`.
//! stdout is one JSON object per `*.json` file in DIR, sorted by file name:
//!   {"file":"<name>","fields":{<present non-blob keys>}}
//!   {"file":"<name>","error":"unreadable|invalid|not-object"}
//! Exit 0 on a completed directory scan (per-file errors are data lines),
//! 2 when DIR exists but cannot be listed, 1 on usage/argv error.

use serde::de::Deserialize as _;
use serde_json::Value;
use std::io::{self, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

/// The top-level keys the caller never reads: large payload blobs whose
/// contents are skipped entirely (not even traversed) without allocation.
const SKIP: [&str; 4] = ["check", "config_before", "config_after", "command_artifacts"];

fn escape_name(name: &str) -> String {
    serde_json::to_string(name).unwrap_or_else(|_| "\"\"".to_string())
}

/// Skip a JSON value starting at `bytes[pos]` (which must be the first char of
/// the value), returning the position just past it. Validates structure
/// (matching braces/brackets/quotes, escapes) but does not allocate or decode
/// any of the skipped content.
fn skip_value(bytes: &[u8], pos: usize) -> Result<usize, ()> {
    match bytes.get(pos) {
        Some(b'{') => skip_object(bytes, pos),
        Some(b'[') => skip_array(bytes, pos),
        Some(b'"') => skip_string(bytes, pos),
        Some(b't') => {
            if bytes[pos..].starts_with(b"true") {
                Ok(pos + 4)
            } else {
                Err(())
            }
        }
        Some(b'f') => {
            if bytes[pos..].starts_with(b"false") {
                Ok(pos + 5)
            } else {
                Err(())
            }
        }
        Some(b'n') => {
            if bytes[pos..].starts_with(b"null") {
                Ok(pos + 4)
            } else {
                Err(())
            }
        }
        Some(b'-') | Some(b'0') | Some(b'1') | Some(b'2') | Some(b'3') | Some(b'4')
        | Some(b'5') | Some(b'6') | Some(b'7') | Some(b'8') | Some(b'9') => skip_number(bytes, pos),
        _ => Err(()),
    }
}

fn skip_object(bytes: &[u8], mut pos: usize) -> Result<usize, ()> {
    pos += 1; // skip '{'
    skip_ws(bytes, &mut pos);
    if bytes.get(pos) == Some(&b'}') {
        return Ok(pos + 1);
    }
    loop {
        skip_ws(bytes, &mut pos);
        pos = skip_string(bytes, pos)?; // key
        skip_ws(bytes, &mut pos);
        if bytes.get(pos) != Some(&b':') {
            return Err(());
        }
        pos += 1;
        skip_ws(bytes, &mut pos);
        pos = skip_value(bytes, pos)?; // value
        skip_ws(bytes, &mut pos);
        match bytes.get(pos) {
            Some(b',') => pos += 1,
            Some(b'}') => return Ok(pos + 1),
            _ => return Err(()),
        }
    }
}

fn skip_array(bytes: &[u8], mut pos: usize) -> Result<usize, ()> {
    pos += 1; // skip '['
    skip_ws(bytes, &mut pos);
    if bytes.get(pos) == Some(&b']') {
        return Ok(pos + 1);
    }
    loop {
        skip_ws(bytes, &mut pos);
        pos = skip_value(bytes, pos)?;
        skip_ws(bytes, &mut pos);
        match bytes.get(pos) {
            Some(b',') => pos += 1,
            Some(b']') => return Ok(pos + 1),
            _ => return Err(()),
        }
    }
}

fn skip_string(bytes: &[u8], mut pos: usize) -> Result<usize, ()> {
    pos += 1; // skip opening quote
    while let Some(&b) = bytes.get(pos) {
        match b {
            b'"' => return Ok(pos + 1),
            b'\\' => {
                pos += 2;
                // \uXXXX is a 6-char escape: \ + u + 4 hex digits
                if bytes.get(pos - 1) == Some(&b'u') {
                    pos += 4;
                }
            }
            _ => pos += 1,
        }
    }
    Err(())
}

fn skip_number(bytes: &[u8], mut pos: usize) -> Result<usize, ()> {
    // Optional minus
    if bytes.get(pos) == Some(&b'-') {
        pos += 1;
    }
    // Integer part
    if bytes.get(pos) == Some(&b'0') {
        pos += 1;
    } else if let Some(b'1'..=b'9') = bytes.get(pos).copied() {
        while matches!(bytes.get(pos), Some(b'0'..=b'9')) {
            pos += 1;
        }
    } else {
        return Err(());
    }
    // Fraction
    if bytes.get(pos) == Some(&b'.') {
        pos += 1;
        if !matches!(bytes.get(pos), Some(b'0'..=b'9')) {
            return Err(());
        }
        while matches!(bytes.get(pos), Some(b'0'..=b'9')) {
            pos += 1;
        }
    }
    // Exponent
    if bytes.get(pos) == Some(&b'e') || bytes.get(pos) == Some(&b'E') {
        pos += 1;
        if bytes.get(pos) == Some(&b'+') || bytes.get(pos) == Some(&b'-') {
            pos += 1;
        }
        if !matches!(bytes.get(pos), Some(b'0'..=b'9')) {
            return Err(());
        }
        while matches!(bytes.get(pos), Some(b'0'..=b'9')) {
            pos += 1;
        }
    }
    Ok(pos)
}

fn skip_ws(bytes: &[u8], pos: &mut usize) {
    while let Some(&b) = bytes.get(*pos) {
        match b {
            b' ' | b'\t' | b'\n' | b'\r' => *pos += 1,
            _ => break,
        }
    }
}

/// A collected non-skipped field: key plus its serialized JSON value.
struct Field {
    key: String,
    value: Value,
}

/// Parse a top-level JSON object, collecting non-skipped key-value pairs.
/// Skipped keys have their values byte-level-skipped without allocation.
/// Returns fields sorted by key, or None if invalid.
fn parse_top_level(bytes: &[u8]) -> Option<Vec<Field>> {
    if bytes.first() != Some(&b'{') {
        return None;
    }
    let mut pos = 1;
    skip_ws(bytes, &mut pos);
    if bytes.get(pos) == Some(&b'}') {
        return Some(Vec::new());
    }
    let mut fields: Vec<Field> = Vec::new();
    loop {
        skip_ws(bytes, &mut pos);
        let key_start = pos;
        pos = skip_string(bytes, pos).ok()?; // validates key string (includes quotes)
        let key = std::str::from_utf8(&bytes[key_start + 1..pos - 1]).ok()?; // strip quotes
        skip_ws(bytes, &mut pos);
        if bytes.get(pos) != Some(&b':') {
            return None;
        }
        pos += 1;
        skip_ws(bytes, &mut pos);

        if SKIP.contains(&key) {
            pos = skip_value(bytes, pos).ok()?; // skip blob without allocation
        } else {
            let val_start = pos;
            let val_end = skip_value(bytes, pos).ok()?; // find value end + validate structure
            let value: Value = serde_json::from_slice(&bytes[val_start..val_end]).ok()?;
            fields.push(Field {
                key: key.to_string(),
                value,
            });
            pos = val_end;
        }

        skip_ws(bytes, &mut pos);
        match bytes.get(pos) {
            Some(b',') => pos += 1,
            Some(b'}') => {
                // Validate nothing but whitespace follows the object
                let mut tail = pos + 1;
                skip_ws(bytes, &mut tail);
                if tail != bytes.len() {
                    return None;
                }
                fields.sort_by(|a, b| a.key.cmp(&b.key));
                return Some(fields);
            }
            _ => return None,
        }
    }
}

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    let dir = match (args.next(), args.next()) {
        (Some(d), None) => PathBuf::from(d),
        _ => {
            eprintln!("usage: mishe-release-records DIR");
            return ExitCode::from(1);
        }
    };
    if !Path::new(&dir).is_dir() {
        return ExitCode::SUCCESS;
    }
    let entries = match std::fs::read_dir(&dir) {
        Ok(e) => e,
        Err(err) => {
            eprintln!("mishe-release-records: cannot list {}: {err}", dir.display());
            return ExitCode::from(2);
        }
    };
    let mut files: Vec<(String, PathBuf)> = Vec::new();
    for entry in entries {
        let entry = match entry {
            Ok(e) => e,
            Err(err) => {
                eprintln!("mishe-release-records: directory entry error: {err}");
                return ExitCode::from(2);
            }
        };
        let path = entry.path();
        if path.extension().and_then(|s| s.to_str()) != Some("json") {
            continue;
        }
        let Some(name) = path.file_name().and_then(|s| s.to_str()) else {
            continue;
        };
        files.push((name.to_string(), path));
    }
    files.sort_by(|a, b| a.0.cmp(&b.0));
    let stdout = io::stdout();
    let mut out = BufWriter::new(stdout.lock());
    for (name, path) in files {
        let escaped = escape_name(&name);
        let bytes = match std::fs::read(&path) {
            Ok(b) => b,
            Err(_) => {
                let _ = writeln!(out, "{{\"file\":{escaped},\"error\":\"unreadable\"}}");
                continue;
            }
        };
        match parse_top_level(&bytes) {
            Some(fields) => {
                let _ = write!(out, "{{\"file\":{escaped},\"fields\":{{");
                for (i, field) in fields.iter().enumerate() {
                    if i > 0 {
                        let _ = write!(out, ",");
                    }
                    let _ = write!(out, "{}", escape_name(&field.key));
                    let _ = write!(out, ":");
                    let _ = write!(out, "{}", serde_json::to_string(&field.value)
                        .unwrap_or_else(|_| "null".to_string()));
                }
                let _ = writeln!(out, "}}}}");
            }
            None => {
                // Could be invalid JSON or valid non-object JSON
                let mut de = serde_json::Deserializer::from_slice(&bytes);
                if Value::deserialize(&mut de).and_then(|_| de.end()).is_ok() {
                    // Valid JSON but not an object
                    let _ = writeln!(out, "{{\"file\":{escaped},\"error\":\"not-object\"}}");
                } else {
                    let _ = writeln!(out, "{{\"file\":{escaped},\"error\":\"invalid\"}}");
                }
            }
        }
    }
    if out.flush().is_err() {
        return ExitCode::from(2);
    }
    ExitCode::SUCCESS
}
