//! `mishe-snapshot read PATH --home SITE [--start N] [--offset N] [--size N] [--records-fd N]`
//!
//! The one-pass snapshot reader: it frames the tape, computes each entry's
//! eligibility facts and verifies record references through the
//! `mishe-records` library in a single stream, so the Python reader no longer
//! pipes every reference-bearing body back into a records child.
//!
//! Output (stdout), per entry in tape order:
//!
//! ```text
//! E <sequence> <timestamp> <source> <body-bytes> <reserved> <references> <sole-final> <single-line> <digest> <kind> <offset>\n
//! <body bytes, exactly body-bytes long>\n
//! ```
//!
//! `<digest>` and `<kind>` are `-` when absent; `<offset>` is the absolute
//! byte offset of the entry's header line in the tape. Exit status: 0 when the whole
//! range parses and verifies; 2 on a framing fault (`FeedError` text on
//! stderr); 3 on a verification result (`ValueError` text on stderr); 4 on a
//! records fault that is not a verification result; 1 on a usage or I/O error.
//! Every entry before a fault is written before the fault is reported.

mod fold;
mod project;

use mishe_records::{Decision, Fault, Pass};
use mishe_tape::{facts, frames};
use std::io::{self, BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::os::unix::io::RawFd;
use std::process::ExitCode;

fn usage() -> ExitCode {
    eprintln!(
        "usage: mishe-snapshot read PATH --home SITE [--start N] [--offset N] [--size N] [--records-fd N]"
    );
    ExitCode::from(1)
}

fn parse_u128(value: &str) -> Option<u128> {
    value.parse().ok()
}

fn records_code(fault: &Fault) -> i32 {
    match fault {
        Fault::Verify(_) => 3,
        Fault::Unknown(_) => 4,
    }
}

fn records_message(fault: Fault) -> String {
    match fault {
        Fault::Verify(message) | Fault::Unknown(message) => message,
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) != Some("read") || args.len() < 2 {
        return usage();
    }
    let path = &args[1];
    let mut home: Option<String> = None;
    let mut start: u128 = 1;
    let mut base_offset: u64 = 0;
    let mut size: Option<u64> = None;
    let mut records_fd: Option<RawFd> = None;
    let mut project_mode = false;
    let mut fold_mode = false;
    let mut window_start: Option<String> = None;
    let mut roles: Option<Vec<String>> = None;
    let mut i = 2;
    while i < args.len() {
        match args[i].as_str() {
            "--home" => {
                let Some(value) = args.get(i + 1) else {
                    return usage();
                };
                home = Some(value.clone());
                i += 2;
            }
            "--start" => {
                let Some(value) = args.get(i + 1).and_then(|v| parse_u128(v)) else {
                    return usage();
                };
                start = value;
                i += 2;
            }
            "--offset" => {
                let Some(value) = args.get(i + 1).and_then(|v| parse_u128(v)) else {
                    return usage();
                };
                base_offset = value as u64;
                i += 2;
            }
            "--size" => {
                let Some(value) = args.get(i + 1).and_then(|v| parse_u128(v)) else {
                    return usage();
                };
                size = Some(value as u64);
                i += 2;
            }
            "--records-fd" => {
                let Some(value) = args.get(i + 1).and_then(|v| v.parse::<RawFd>().ok()) else {
                    return usage();
                };
                records_fd = Some(value);
                i += 2;
            }
            "--project" => {
                project_mode = true;
                i += 1;
            }
            "--fold" => {
                fold_mode = true;
                project_mode = true;
                i += 1;
            }
            "--window-start" => {
                let Some(value) = args.get(i + 1) else {
                    return usage();
                };
                window_start = Some(value.clone());
                i += 2;
            }
            "--roles" => {
                let Some(value) = args.get(i + 1) else {
                    return usage();
                };
                roles = Some(
                    value
                        .split(',')
                        .filter(|role| !role.is_empty())
                        .map(str::to_string)
                        .collect(),
                );
                i += 2;
            }
            _ => return usage(),
        }
    }
    let Some(home) = home else {
        return usage();
    };

    let mut file = match std::fs::File::open(path) {
        Ok(file) => file,
        Err(err) => {
            eprintln!("mishe-snapshot: cannot open {}: {}", path, err);
            return ExitCode::from(1);
        }
    };
    if base_offset > 0 {
        if let Err(err) = file.seek(SeekFrom::Start(base_offset)) {
            eprintln!("mishe-snapshot: cannot seek {}: {}", path, err);
            return ExitCode::from(1);
        }
    }
    let stdout = io::stdout();
    let mut out = BufWriter::new(stdout.lock());
    // --size is an absolute end offset, as in mishe-tape frames.
    let input: Box<dyn io::BufRead> = match size {
        Some(end) => Box::new(BufReader::new(
            Read::take(file, end.saturating_sub(base_offset)),
        )),
        None => Box::new(BufReader::new(file)),
    };

    let mut pass = Pass::open(&home, false, true);
    if let Some(fd) = records_fd {
        pass.set_records_fd(fd);
    }
    let mut record_fault: Option<Fault> = None;
    // The fold's window and tracked roles are the scan's own, passed by the
    // consumer so both sides fold one window: the consumer took `now` and the
    // role set before spawning, and re-deriving them here would drift across
    // the spawn. Without them the defaults are the disposition window ending
    // now and the site's seated roles.
    let mut fold = match (window_start, roles) {
        (None, None) => {
            let now = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_secs())
                .unwrap_or(0);
            fold::Fold::new(
                fold::seated_roles(&home),
                fold::utc_stamp(now.saturating_sub(fold::DM_DISPOSITION_WINDOW_SECONDS)),
            )
        }
        (window_start, roles) => {
            let (Some(window_start), Some(roles)) = (window_start, roles) else {
                return usage();
            };
            fold::Fold::new(roles, project::stamp(&window_start))
        }
    };

    let result = frames::read(input, start, base_offset, |entry| {
        if record_fault.is_some() {
            return Ok(());
        }
        let f = facts::facts(&entry.body);
        let mut kind: Option<String> = None;
        if f.references > 0 {
            match pass.entry(&entry.body) {
                Ok((decision, cited)) => {
                    if decision != Decision::Skip {
                        kind = cited;
                    }
                }
                Err(fault) => {
                    record_fault = Some(fault);
                    return Err(io::Error::new(io::ErrorKind::Other, "records fault"));
                }
            }
            if let Err(fault) = pass.advance() {
                record_fault = Some(fault);
                return Err(io::Error::new(io::ErrorKind::Other, "records fault"));
            }
        }
        if project_mode {
            if fold_mode {
                let p = project::project(&entry.body);
                fold.observe(&fold::Entry::new(
                    entry,
                    &p,
                    f.reserved
                        || p.outcome_role.is_some()
                        || (f.references > 0
                            && (kind.is_none() || kind.as_deref() == Some("wall-outcome"))),
                ));
                return project::write_projected(&mut out, entry, &f, kind.as_deref(), &p);
            }
            return project::write(&mut out, entry, &f, kind.as_deref());
        }
        write!(
            out,
            "E {} {} {} {} {} {} {} {} {} {} {}\n",
            entry.sequence,
            entry.timestamp,
            entry.source,
            entry.body.len(),
            u8::from(f.reserved),
            f.references,
            u8::from(f.sole_final),
            u8::from(f.single_line),
            f.digest.as_deref().unwrap_or("-"),
            kind.as_deref().unwrap_or("-"),
            entry.offset,
        )?;
        out.write_all(entry.body.as_bytes())?;
        out.write_all(b"\n")
    });

    if let Some(fault) = record_fault {
        out.flush().ok();
        let code = records_code(&fault);
        eprintln!("{}", records_message(fault));
        return ExitCode::from(code as u8);
    }
    match result {
        Ok(()) => {
            if let Err(fault) = pass.flush() {
                out.flush().ok();
                let code = records_code(&fault);
                eprintln!("{}", records_message(fault));
                return ExitCode::from(code as u8);
            }
            if fold_mode {
                let stderr = io::stderr();
                let mut err_out = BufWriter::new(stderr.lock());
                if let Err(err) = fold.write(&mut err_out).and_then(|()| err_out.flush()) {
                    eprintln!("mishe-snapshot: fold write failed: {}", err);
                    return ExitCode::from(1);
                }
            }
            match out.flush() {
                Ok(()) => ExitCode::from(0),
                Err(err) => {
                    eprintln!("mishe-snapshot: write failed: {}", err);
                    ExitCode::from(1)
                }
            }
        }
        Err(frames::Stop::Fault(err)) => {
            let _ = out.flush();
            eprintln!("{}", err.message);
            ExitCode::from(2)
        }
        Err(frames::Stop::Io(message)) => {
            let _ = out.flush();
            eprintln!("mishe-snapshot: {}", message);
            ExitCode::from(1)
        }
    }
}
