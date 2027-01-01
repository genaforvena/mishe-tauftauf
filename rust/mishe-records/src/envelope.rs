//! `records.envelope`: verify the immutable record an entry references.
//!
//! The read goes through the records directory's own descriptor, exactly as
//! `records._read` does, and every failure keeps the Python `ValueError` text so a
//! caller cannot tell the two implementations apart.

use serde::de::{self, Deserialize, IgnoredAny, MapAccess, SeqAccess, Visitor};
use serde::Deserializer;
use serde_json::{Map, Value};
use std::fmt;
use std::os::unix::io::RawFd;

use crate::{fdops, sha256, Fault};

/// `records.MAX_BYTES`.
const MAX_BYTES: usize = 1024 * 1024;

/// What the envelope's `payload` last value was. Duplicate keys are last-wins,
/// matching `serde_json::Value`'s object map. With `NEED = false` the object is
/// validated without materialising its value tree.
enum PayloadOut {
    Map(Option<Map<String, Value>>),
    NotObject,
}

struct PayloadField<const NEED: bool>(PayloadOut);

impl<'de, const NEED: bool> Deserialize<'de> for PayloadField<NEED> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct PayloadVisitor<const NEED: bool>;
        impl<'de, const NEED: bool> Visitor<'de> for PayloadVisitor<NEED> {
            type Value = PayloadOut;
            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str("a JSON value")
            }
            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<PayloadOut, A::Error> {
                if NEED {
                    let mut fields = Map::new();
                    while let Some((key, value)) = map.next_entry::<String, Value>()? {
                        fields.insert(key, value);
                    }
                    Ok(PayloadOut::Map(Some(fields)))
                } else {
                    while map.next_entry::<IgnoredAny, IgnoredAny>()?.is_some() {}
                    Ok(PayloadOut::Map(None))
                }
            }
            fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<PayloadOut, A::Error> {
                while seq.next_element::<IgnoredAny>()?.is_some() {}
                Ok(PayloadOut::NotObject)
            }
            fn visit_bool<E: de::Error>(self, _: bool) -> Result<PayloadOut, E> {
                Ok(PayloadOut::NotObject)
            }
            fn visit_i64<E: de::Error>(self, _: i64) -> Result<PayloadOut, E> {
                Ok(PayloadOut::NotObject)
            }
            fn visit_u64<E: de::Error>(self, _: u64) -> Result<PayloadOut, E> {
                Ok(PayloadOut::NotObject)
            }
            fn visit_f64<E: de::Error>(self, _: f64) -> Result<PayloadOut, E> {
                Ok(PayloadOut::NotObject)
            }
            fn visit_str<E: de::Error>(self, _: &str) -> Result<PayloadOut, E> {
                Ok(PayloadOut::NotObject)
            }
            fn visit_unit<E: de::Error>(self) -> Result<PayloadOut, E> {
                Ok(PayloadOut::NotObject)
            }
        }
        deserializer
            .deserialize_any(PayloadVisitor::<NEED>)
            .map(PayloadField)
    }
}

struct ParsedEnvelope {
    version: Option<Value>,
    kind: Option<Value>,
    payload: Option<PayloadOut>,
}

struct EnvelopeVisitor {
    need_payload: bool,
}

impl<'de> Visitor<'de> for EnvelopeVisitor {
    type Value = ParsedEnvelope;
    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("a JSON object")
    }
    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<ParsedEnvelope, A::Error> {
        let mut version = None;
        let mut kind = None;
        let mut payload = None;
        while let Some(key) = map.next_key::<String>()? {
            match key.as_str() {
                "version" => version = Some(map.next_value::<Value>()?),
                "kind" => kind = Some(map.next_value::<Value>()?),
                "payload" if self.need_payload => {
                    payload = Some(map.next_value::<PayloadField<true>>()?.0);
                }
                "payload" => {
                    payload = Some(map.next_value::<PayloadField<false>>()?.0);
                }
                _ => {
                    map.next_value::<IgnoredAny>()?;
                }
            }
        }
        Ok(ParsedEnvelope { version, kind, payload })
    }
}

fn classify(error: serde_json::Error) -> Fault {
    if error.is_data() {
        Fault::Verify("invalid immutable record envelope".to_string())
    } else {
        Fault::Verify(format!("record is not JSON: {error}"))
    }
}

/// Verify `SITE/records/<digest>.json` and return its `kind` and the envelope's
/// `payload` object.
///
/// `expected` is the digest the entry's reference names; the caller has already
/// established that it equals `digest`. `need_payload = false` still validates
/// that `payload` is an object but returns no value tree (the caller will not
/// serialise it), avoiding allocation on the common store refresh path.
pub fn verify(
    dirfd: RawFd,
    digest: &str,
    expected: &str,
    need_payload: bool,
) -> Result<(String, Option<Value>), Fault> {
    if digest != expected {
        return Err(Fault::Verify("record digest mismatch or missing site context".to_string()));
    }
    let name = format!("{digest}.json");
    let fd = fdops::openat_nofollow(dirfd, &name)
        .map_err(|error| Fault::Verify(format!("record unavailable: {error}")))?;
    let raw = read_record(fd);
    fdops::close(fd);
    let raw = raw?;
    if sha256::hex_digest(&raw) != expected {
        return Err(Fault::Verify("immutable record checksum mismatch".to_string()));
    }
    let mut deserializer = serde_json::Deserializer::from_slice(&raw);
    let parsed = deserializer
        .deserialize_map(EnvelopeVisitor { need_payload })
        .map_err(classify)?;
    deserializer.end().map_err(classify)?;
    // `record.get("version") != 1`: Python's `1.0` and `True` both equal `1`.
    let version_ok = matches!(&parsed.version, Some(Value::Number(n)) if n.as_f64() == Some(1.0))
        || matches!(&parsed.version, Some(Value::Bool(true)));
    // `kind_ok`: a non-empty string. The kind is kept — the caller reports it on the
    // decision line, so a repeat reference never re-reads the record to learn it.
    let kind = match parsed.kind {
        Some(Value::String(kind)) if !kind.is_empty() => kind,
        _ => return Err(Fault::Verify("invalid immutable record envelope".to_string())),
    };
    if !version_ok {
        return Err(Fault::Verify("invalid immutable record envelope".to_string()));
    }
    match parsed.payload {
        Some(PayloadOut::Map(Some(map))) => Ok((kind, Some(Value::Object(map)))),
        Some(PayloadOut::Map(None)) => Ok((kind, None)),
        _ => Err(Fault::Verify("invalid immutable record envelope".to_string())),
    }
}

/// `records._read`: a regular file of 1 byte to 1 MiB, read in full.
fn read_record(fd: RawFd) -> Result<Vec<u8>, Fault> {
    let stat = fdops::fstat(fd).map_err(|error| Fault::Verify(format!("record unavailable: {error}")))?;
    if !stat.is_reg() || stat.size <= 0 || stat.size > MAX_BYTES as i64 {
        return Err(Fault::Verify("record must be a regular file of 1 byte to 1 MiB".to_string()));
    }
    let raw = fdops::read_up_to(fd, MAX_BYTES)
        .map_err(|error| Fault::Verify(format!("record unavailable: {error}")))?;
    if raw.len() > MAX_BYTES {
        return Err(Fault::Verify("record exceeds 1 MiB".to_string()));
    }
    Ok(raw)
}
