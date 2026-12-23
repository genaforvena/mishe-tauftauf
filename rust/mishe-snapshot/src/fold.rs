//! The scan's fold: folds projection entries into the three readings'
//! aggregates (named records, first-citation times, wake history, window DMs,
//! wall outcomes) and emits the contract lines Python consumes instead of
//! re-folding every entry in Python.
//!
//! Output contract (one aggregate stream, written after all entries are folded):
//! ```text
//! N <named,...|->                       the named-record set, tape order
//! R <digest> <timestamp>                first in-window citation, tape order
//! W <role> <observation> <timestamp>    wake history, tape order
//! D <sequence> <timestamp> <source> <target>
//! O <timestamp> <role> <body-bytes>     then the body bytes, then \n
//! X omitted-outcome-body | -            a wall-outcome body the projection omitted
//! S <seen> <tape-start|->               the pass's entry count and first timestamp
//! ```

use std::collections::{HashMap, HashSet};
use std::io::{self, Write};

use crate::project;

/// The fields of one projected entry the fold reads.
pub struct Entry<'a> {
    pub sequence: u128,
    pub timestamp: &'a str,
    pub source: &'a str,
    pub named: &'a [String],
    pub wake: Option<(&'a str, &'a str)>,
    pub dm_target: Option<&'a str>,
    pub ref_digest: Option<&'a str>,
    pub outcome_role: Option<&'a str>,
    pub body: Option<&'a str>,
}

impl<'a> Entry<'a> {
    /// One entry's fold fields, from the framed entry and its projection.
    /// `keep_body` is the projection's own rule for whether the body followed
    /// the P line, so the fold sees exactly the bodies the Python side does.
    pub fn new(
        entry: &'a mishe_tape::frames::Entry,
        p: &'a project::Projection,
        keep_body: bool,
    ) -> Self {
        Entry {
            sequence: entry.sequence,
            timestamp: &entry.timestamp,
            source: &entry.source,
            named: &p.named,
            wake: p.wake.as_ref().map(|(role, observation)| (role.as_str(), observation.as_str())),
            dm_target: p.dm_target.as_deref(),
            ref_digest: p.ref_digest.as_deref(),
            outcome_role: p.outcome_role.as_deref(),
            body: if keep_body { Some(&entry.body) } else { None },
        }
    }
}

/// One DM in the window: `(timestamp, source, target, sequence)`.
#[derive(Debug, PartialEq, Eq)]
pub struct Dm {
    pub timestamp: String,
    pub source: String,
    pub target: String,
    pub sequence: u128,
}

/// One wall-outcome entry in the window: `(timestamp, role, body)`.
#[derive(Debug, PartialEq, Eq)]
pub struct Outcome {
    pub timestamp: String,
    pub role: String,
    pub body: String,
}

/// One wake event: `(observation, timestamp)`. The observation is its decimal
/// text, as `chat_protocol._WAKE_RE` captures it and Python's `int` accepts it
/// at any width; the fold only compares and counts them.
pub type Wake = (String, String);

/// The fold's accumulators, plus the window start for byte-stamp comparison.
#[derive(Debug, Default)]
pub struct Fold {
    pub named: HashSet<String>,
    pub ref_time: Vec<(String, String)>,
    ref_seen: HashSet<String>,
    pub wake: HashMap<String, Vec<Wake>>,
    pub roles: HashSet<String>,
    pub dms: Vec<Dm>,
    pub outcomes: Vec<Outcome>,
    pub window_stamp: String,
    pub seen: u64,
    pub tape_start: Option<String>,
    pub omitted_outcome_body: bool,
}

impl Fold {
    /// `roles` are the tracked wake roles; `window_stamp` is the window start in
    /// [`crate::project::stamp`] form.
    pub fn new(roles: impl IntoIterator<Item = String>, window_stamp: String) -> Self {
        Fold {
            roles: roles.into_iter().collect(),
            window_stamp,
            ..Fold::default()
        }
    }

    /// Fold one entry, exactly as the observe body does.
    pub fn observe(&mut self, entry: &Entry) {
        if self.seen == 0 {
            self.tape_start = Some(entry.timestamp.to_string());
        }
        for digest in entry.named {
            if !self.named.contains(digest) {
                self.named.insert(digest.clone());
            }
        }
        if entry.source == "seed" {
            if let Some((role, observation)) = entry.wake {
                if self.roles.contains(role) {
                    self.wake
                        .entry(role.to_string())
                        .or_default()
                        .push((observation.to_string(), entry.timestamp.to_string()));
                }
            }
        }
        let in_window = project::stamp(entry.timestamp) >= self.window_stamp;
        if in_window {
            if let Some(target) = entry.dm_target {
                self.dms.push(Dm {
                    timestamp: entry.timestamp.to_string(),
                    source: entry.source.to_string(),
                    target: target.to_string(),
                    sequence: entry.sequence,
                });
            }
        }
        if let Some(digest) = entry.ref_digest {
            if !self.ref_seen.contains(digest) {
                self.ref_seen.insert(digest.to_string());
                // Only an in-window first citation can disposition a DM in the
                // window (`_coord_dm_disposition_age` skips the rest), so a
                // pre-window citation is kept for the dedup and never emitted.
                if in_window {
                    self.ref_time.push((digest.to_string(), entry.timestamp.to_string()));
                }
            }
        }
        if in_window {
            if let Some(role) = entry.outcome_role {
                match entry.body {
                    Some(body) => self.outcomes.push(Outcome {
                        timestamp: entry.timestamp.to_string(),
                        role: role.to_string(),
                        body: body.to_string(),
                    }),
                    None => self.omitted_outcome_body = true,
                }
            }
        }
        self.seen += 1;
    }

    /// The fold's aggregates as the contract lines Python reads.
    pub fn write(&self, out: &mut impl Write) -> io::Result<()> {
        out.write_all(b"N ")?;
        {
            let mut first = true;
            for digest in &self.named {
                if !first {
                    out.write_all(b",")?;
                }
                first = false;
                out.write_all(digest.as_bytes())?;
            }
            if first {
                out.write_all(b"-")?;
            }
        }
        out.write_all(b"\n")?;
        for (digest, timestamp) in &self.ref_time {
            writeln!(out, "R {} {}", digest, timestamp)?;
        }
        for (role, history) in &self.wake {
            for (observation, timestamp) in history {
                writeln!(out, "W {} {} {}", role, observation, timestamp)?;
            }
        }
        for dm in &self.dms {
            writeln!(out, "D {} {} {} {}", dm.sequence, dm.timestamp, dm.source, dm.target)?;
        }
        for outcome in &self.outcomes {
            writeln!(out, "O {} {} {}", outcome.timestamp, outcome.role, outcome.body.len())?;
            out.write_all(outcome.body.as_bytes())?;
            out.write_all(b"\n")?;
        }
        writeln!(
            out,
            "X {}",
            if self.omitted_outcome_body {
                "omitted-outcome-body"
            } else {
                "-"
            }
        )?;
        writeln!(
            out,
            "S {} {}",
            self.seen,
            self.tape_start.as_deref().unwrap_or("-")
        )?;
        Ok(())
    }
}

/// Roles tracked by the recurrence reading: the seated roles from the site home.
///
/// `discovery` imports `roles.declared`, which is one `charters/<role>.md` per
/// role; reading any other directory would silently empty the wake history.
pub fn seated_roles(home: &str) -> Vec<String> {
    let charters = std::path::Path::new(home).join("charters");
    match std::fs::read_dir(&charters) {
        Ok(entries) => {
            let mut roles: Vec<String> = entries
                .filter_map(|e| e.ok())
                .filter_map(|e| {
                    let name = e.file_name().into_string().ok()?;
                    name.strip_suffix(".md").map(str::to_string)
                })
                .collect();
            roles.sort();
            roles
        }
        Err(_) => Vec::new(),
    }
}

/// Six-hour disposition window (matches Python's DM_DISPOSITION_WINDOW_SECONDS).
pub const DM_DISPOSITION_WINDOW_SECONDS: u64 = 6 * 60 * 60;

/// Format a Unix second count as the padded byte stamp
/// `YYYYMMDDhhmmssffffff` [`crate::project::stamp`] produces, so the window
/// test is one byte comparison without a datetime crate.
pub fn utc_stamp(secs: u64) -> String {
    // Days since the Unix epoch.
    let days = secs / 86400;
    let secs_of_day = secs % 86400;
    // Civil-from-days algorithm (Howard Hinnant).
    let z = days + 719468;
    let era = z / 146097;
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = if m <= 2 { y + 1 } else { y };
    let hour = secs_of_day / 3600;
    let minute = secs_of_day % 3600 / 60;
    let second = secs_of_day % 60;
    format!("{year:04}{m:02}{d:02}{hour:02}{minute:02}{second:02}000000")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry<'a>(ts: &'a str, source: &'a str) -> Entry<'a> {
        Entry {
            sequence: 1,
            timestamp: ts,
            source,
            named: &[],
            wake: None,
            dm_target: None,
            ref_digest: None,
            outcome_role: None,
            body: None,
        }
    }

    #[test]
    fn window_is_the_padded_stamp_compare() {
        let mut fold = Fold::new(Vec::<String>::new(), "20261223030000000000".to_string());
        fold.observe(&entry("2026-12-23T02:59:59.999999Z", "chat"));
        fold.observe(&entry("2026-12-23T03:00:00Z", "chat"));
        fold.observe(&entry("2026-12-23T03:00:00.5Z", "chat"));
        fold.observe(&entry("2026-12-23T02:59:59.5Z", "chat"));
        let mut out = Vec::new();
        fold.write(&mut out).unwrap();
        let text = String::from_utf8(out).unwrap();
        assert!(text.contains("S 4 2026-12-23T02:59:59.999999Z\n"), "{text}");
    }

    #[test]
    fn ref_time_keeps_the_first_citation() {
        let mut fold = Fold::new(Vec::<String>::new(), "19700101000000000000".to_string());
        let mut first = entry("2026-01-01T00:00:00Z", "chat");
        first.ref_digest = Some("a");
        fold.observe(&first);
        let mut second = entry("2026-01-02T00:00:00Z", "chat");
        second.ref_digest = Some("a");
        fold.observe(&second);
        assert_eq!(
            fold.ref_time,
            vec![("a".to_string(), "2026-01-01T00:00:00Z".to_string())]
        );
    }

    #[test]
    fn ref_time_emits_only_in_window_first_citations() {
        let mut fold = Fold::new(Vec::<String>::new(), "20261223030000000000".to_string());
        let mut early = entry("2026-12-23T02:00:00Z", "chat");
        early.ref_digest = Some("a");
        fold.observe(&early);
        let mut late = entry("2026-12-23T03:00:00Z", "chat");
        late.ref_digest = Some("a");
        fold.observe(&late);
        let mut fresh = entry("2026-12-23T03:00:01Z", "chat");
        fresh.ref_digest = Some("b");
        fold.observe(&fresh);
        assert_eq!(
            fold.ref_time,
            vec![("b".to_string(), "2026-12-23T03:00:01Z".to_string())]
        );
    }

    #[test]
    fn an_omitted_outcome_body_is_a_fault_not_a_shorter_reading() {
        let mut fold = Fold::new(Vec::<String>::new(), "19700101000000000000".to_string());
        let mut e = entry("2026-01-01T00:00:00Z", "chat");
        e.outcome_role = Some("witness");
        fold.observe(&e);
        assert!(fold.omitted_outcome_body);
        assert!(fold.outcomes.is_empty());
    }

    #[test]
    fn utc_stamp_is_ordered_and_wide() {
        assert_eq!(utc_stamp(0), "19700101000000000000");
        assert_eq!(utc_stamp(86400), "19700102000000000000");
        assert_eq!(utc_stamp(1_735_000_000), "20241224002640000000");
        assert!(utc_stamp(1_735_000_000) < utc_stamp(1_735_000_001));
    }
}
