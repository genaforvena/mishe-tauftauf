//! `mishe-records` — record verification and the shared verified store.
//!
//! The Rust counterpart of `records.envelope`/`cached_payload`/`VerifiedStore` as they
//! are run by `feed._VerificationPass`. The contract this program is checked against is
//! `CONTRACT.md` next to this file; the caller composes it with `mishe-tape frames`
//! through a pipe. The verification logic itself lives in `lib.rs` (`Pass`) so
//! `mishe-role-view` can run it in-process on the same entries it folds.

use mishe_records::{Decision, Fault, Pass};
use std::io::{BufRead, BufReader, BufWriter, Write};
use std::os::unix::io::RawFd;

/// A tape entry body larger than this is not a record reference.
const MAX_BODY: usize = 64 * 1024 * 1024;

const USAGE: &str = "mishe-records verify --home SITE [--payloads] [--records-fd N]";

struct Args {
    home: String,
    payloads: bool,
    records_fd: Option<RawFd>,
}

fn main() {
    let args = match parse_args(std::env::args().skip(1).collect()) {
        Ok(args) => args,
        Err(message) => {
            eprintln!("{message}");
            eprintln!("{USAGE}");
            std::process::exit(1);
        }
    };
    let mut pass = Pass::open(&args.home, args.payloads, true);
    if let Some(fd) = args.records_fd {
        pass.set_records_fd(fd);
    }

    let stdout = std::io::stdout();
    let mut out = BufWriter::new(stdout.lock());
    let stdin = std::io::stdin();
    let mut reader = BufReader::new(stdin.lock());
    // One body buffer for the whole pass: entries are read one at a time and the
    // largest seen so far sizes the next allocation, not each entry's own.
    let mut body = Vec::new();
    loop {
        // The entry's body is borrowed from `body`, which is reused for the next
        // entry: the pass reads it in place, so no entry is ever copied.
        let (sequence, text) = match read_entry(&mut reader, &mut body) {
            Ok(Some(entry)) => entry,
            Ok(None) => break,
            Err(fault) => exit_with(&mut out, fault),
        };
        let decision = match pass.entry(text) {
            Ok(decision) => decision,
            Err(fault) => exit_with(&mut out, fault),
        };
        // Write the decision first, then the pass's bookkeeping: the original binary
        // did both inside `Pass::entry`, so a flush fault is reported after the last
        // decision line, not before it.
        let written = match decision {
            (Decision::Skip, _) => write_out(&mut out, &format!("S {sequence}\n")),
            (decision, Some(kind)) => {
                let head = match decision {
                    Decision::Verified => 'V',
                    Decision::New => 'N',
                    Decision::Skip => unreachable!(),
                };
                if args.payloads {
                    let payload = pass.last_payload();
                    write_payload(&mut out, sequence, head, &kind, payload)
                } else {
                    write_out(&mut out, &format!("{head} {sequence} {kind}\n"))
                }
            }
            (_, None) => unreachable!(),
        };
        if let Err(fault) = written.and_then(|()| pass.advance()) {
            exit_with(&mut out, fault);
        }
    }
    if let Err(fault) = pass.flush() {
        exit_with(&mut out, fault);
    }
    if let Err(error) = out.flush() {
        eprintln!("mishe-records: {error}");
        std::process::exit(1);
    }
}

/// Write what the pass decided so far, report the fault, and end with its status.
fn exit_with(out: &mut impl Write, fault: Fault) -> ! {
    out.flush().ok();
    match fault {
        Fault::Verify(message) => {
            eprintln!("{message}");
            std::process::exit(2);
        }
        Fault::Unknown(message) => {
            eprintln!("{message}");
            std::process::exit(1);
        }
    }
}

fn parse_args(argv: Vec<String>) -> Result<Args, String> {
    let mut argv = argv.into_iter();
    match argv.next().as_deref() {
        Some("verify") => {}
        Some(other) => return Err(format!("unknown subcommand: {other}")),
        None => return Err("no subcommand".to_string()),
    }
    let mut home: Option<String> = None;
    let mut payloads = false;
    let mut records_fd: Option<RawFd> = None;
    while let Some(flag) = argv.next() {
        match flag.as_str() {
            "--home" => {
                home = Some(argv.next().ok_or_else(|| "--home needs a value".to_string())?);
            }
            "--payloads" => payloads = true,
            "--records-fd" => {
                let value = argv.next().ok_or_else(|| "--records-fd needs a value".to_string())?;
                records_fd = Some(value.parse().map_err(|_| format!("--records-fd is not a number: {value}"))?);
            }
            other => return Err(format!("unknown argument: {other}")),
        }
    }
    Ok(Args {
        home: home.ok_or_else(|| "--home is required".to_string())?,
        payloads,
        records_fd,
    })
}

/// Read one `mishe-tape frames` entry: `E <sequence> <timestamp> <source> <body-bytes>`,
/// the body bytes, and the newline the framer writes after them.
fn read_entry<'a>(reader: &mut impl BufRead, body: &'a mut Vec<u8>) -> Result<Option<(u64, &'a str)>, Fault> {
    let mut header = Vec::new();
    let read = reader
        .read_until(b'\n', &mut header)
        .map_err(|error| Fault::io("mishe-records input error", error))?;
    if read == 0 {
        return Ok(None);
    }
    if header.last() != Some(&b'\n') {
        return Err(Fault::Unknown("mishe-records input truncated mid-header".to_string()));
    }
    header.pop();
    // Five space-separated fields, parsed in place: no Vec of slices per entry.
    let mut fields = header.splitn(5, |byte| *byte == b' ');
    let tag = fields.next().unwrap_or(b"");
    let sequence = fields.next().ok_or_else(|| Fault::Unknown("mishe-records input is not a framed entry stream".to_string()))?;
    let _timestamp = fields.next().ok_or_else(|| Fault::Unknown("mishe-records input is not a framed entry stream".to_string()))?;
    let _source = fields.next().ok_or_else(|| Fault::Unknown("mishe-records input is not a framed entry stream".to_string()))?;
    let length = fields.next().ok_or_else(|| Fault::Unknown("mishe-records input is not a framed entry stream".to_string()))?;
    if tag != b"E" || fields.next().is_some() {
        return Err(Fault::Unknown("mishe-records input is not a framed entry stream".to_string()));
    }
    let parse = |raw: &[u8], what: &str| -> Result<u64, Fault> {
        std::str::from_utf8(raw)
            .ok()
            .and_then(|text| text.parse().ok())
            .ok_or_else(|| Fault::Unknown(format!("mishe-records input {what} invalid")))
    };
    let sequence = parse(sequence, "sequence")?;
    let length = parse(length, "body length")? as usize;
    if length > MAX_BODY {
        return Err(Fault::Unknown("mishe-records input body exceeds 64 MiB".to_string()));
    }
    body.clear();
    body.resize(length, 0);
    reader
        .read_exact(body)
        .map_err(|error| Fault::io("mishe-records input error", error))?;
    let mut terminator = [0u8; 1];
    reader
        .read_exact(&mut terminator)
        .map_err(|error| Fault::io("mishe-records input error", error))?;
    if terminator[0] != b'\n' {
        return Err(Fault::Unknown("mishe-records input body length disagrees with header".to_string()));
    }
    let text = std::str::from_utf8(body)
        .map_err(|_| Fault::Unknown("mishe-records input body is not UTF-8".to_string()))?;
    Ok(Some((sequence, text)))
}

fn write_out(out: &mut impl Write, text: &str) -> Result<(), Fault> {
    out.write_all(text.as_bytes()).map_err(|error| Fault::io("mishe-records output error", error))
}

/// `P <sequence> <payload-bytes>\n<payload bytes>\n`, after the `<decision> <sequence> <kind>\n`
/// line that introduces it.
fn write_payload(out: &mut impl Write, sequence: u64, decision: char, kind: &str, payload: &[u8]) -> Result<(), Fault> {
    let header = format!("{decision} {sequence} {kind}\nP {sequence} {}\n", payload.len());
    out.write_all(header.as_bytes())
        .and_then(|()| out.write_all(payload))
        .and_then(|()| out.write_all(b"\n"))
        .map_err(|error| Fault::io("mishe-records output error", error))
}
