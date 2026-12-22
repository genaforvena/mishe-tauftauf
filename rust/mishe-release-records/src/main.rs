//! mishe-release-records: read `work/releases/*.json` and print every top-level
//! field of each record except the three large payload blobs, while still
//! validating the full document. Skipped blobs are not allocated.
//!
//! Contract: see CONTRACT.md. Usage: `mishe-release-records DIR`.
//! stdout is one JSON object per `*.json` file in DIR, sorted by file name:
//!   {"file":"<name>","fields":{<present non-blob keys>}}
//!   {"file":"<name>","error":"unreadable|invalid|not-object"}
//! Exit 0 on a completed directory scan (per-file errors are data lines),
//! 2 when DIR exists but cannot be listed, 1 on usage/argv error.

use serde::de::{IgnoredAny, MapAccess, Visitor};
use serde::Deserialize;
use serde_json::Value;
use std::collections::BTreeMap;
use std::fmt;
use std::io::{self, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

/// The three top-level keys the caller never reads: large payload blobs whose
/// contents are skipped without allocation.
const SKIP: [&str; 3] = ["check", "config_before", "config_after"];

struct Rec(BTreeMap<String, Value>);

struct RecVisitor;
impl<'de> Visitor<'de> for RecVisitor {
    type Value = BTreeMap<String, Value>;
    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("a JSON object")
    }
    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Self::Value, A::Error> {
        let mut out = BTreeMap::new();
        while let Some(key) = map.next_key::<String>()? {
            if SKIP.contains(&key.as_str()) {
                // Payload blobs: validate without allocating strings or containers.
                let _: IgnoredAny = map.next_value()?;
            } else {
                // Duplicate keys: Python json.loads keeps the last, so inserting
                // again after decoding this one does the same.
                let value: Value = map.next_value()?;
                out.insert(key, value);
            }
        }
        Ok(out)
    }
}

impl<'de> Deserialize<'de> for Rec {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        d.deserialize_map(RecVisitor).map(Rec)
    }
}


fn first_non_ws(bytes: &[u8]) -> Option<u8> {
    bytes
        .iter()
        .copied()
        .find(|b| !matches!(b, b' ' | b'\t' | b'\n' | b'\r'))
}

enum Parsed {
    Fields(BTreeMap<String, Value>),
    NotObject,
    Invalid,
}

fn parse_record(bytes: &[u8]) -> Parsed {
    let mut de = serde_json::Deserializer::from_slice(bytes);
    if first_non_ws(bytes) == Some(b'{') {
        match Rec::deserialize(&mut de).and_then(|r| de.end().map(|_| r)) {
            Ok(rec) => Parsed::Fields(rec.0),
            Err(_) => Parsed::Invalid,
        }
    } else {
        match IgnoredAny::deserialize(&mut de).and_then(|_| de.end()) {
            Ok(_) => Parsed::NotObject,
            Err(_) => Parsed::Invalid,
        }
    }
}

fn escape_name(name: &str) -> String {
    serde_json::to_string(name).unwrap_or_else(|_| "\"\"".to_string())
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
        // Missing or non-directory: Python treats this as an empty ledger.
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
        match parse_record(&bytes) {
            Parsed::Fields(fields) => {
                let fields_json = serde_json::to_string(&fields)
                    .unwrap_or_else(|_| "{}".to_string());
                let _ = writeln!(out, "{{\"file\":{escaped},\"fields\":{fields_json}}}");
            }
            Parsed::NotObject => {
                let _ = writeln!(out, "{{\"file\":{escaped},\"error\":\"not-object\"}}");
            }
            Parsed::Invalid => {
                let _ = writeln!(out, "{{\"file\":{escaped},\"error\":\"invalid\"}}");
            }
        }
    }
    if out.flush().is_err() {
        return ExitCode::from(2);
    }
    ExitCode::SUCCESS
}
