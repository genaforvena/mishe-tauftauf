//! mishe-network-probe: one bounded network probe row.
//!
//! Contract: rust/mishe-network-probe/CONTRACT.md. One JSONL row appended to
//! HOME/network/probe.jsonl; exit 0 (network answered), 2 (network down),
//! 3 (UNKNOWN: the probe could not run). A probe that cannot run never
//! reports a quiet network.
//!
//! std only: no crates, no TLS stack. The secure page load stays with curl
//! (the system tool already doing certificate verification), so "the internet
//! answered" is still proven by a verified HTTPS status, not by a connect.

use std::fmt::Write as _;
use std::io::Write as _;
use std::net::{Ipv4Addr, ToSocketAddrs};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

#[cfg(test)]
mod tests;

/// name -> (url, the HTTP status that proves the real site answered)
const INTERNET: [(&str, &str, u16); 2] = [
    ("gstatic", "https://www.gstatic.com/generate_204", 204),
    ("cloudflare", "https://www.cloudflare.com/cdn-cgi/trace", 200),
];
const DNS_NAME: &str = "www.wikipedia.org";
const CURL_FMT: &str = "%{http_code} %{time_connect} %{time_appconnect} %{time_total} %{time_namelookup} %{remote_ip}";

/// Exit codes of the contract.
const EXIT_OK: i32 = 0;
const EXIT_DOWN: i32 = 2;
const EXIT_UNKNOWN: i32 = 3;

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut home: Option<String> = None;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--home" => {
                i += 1;
                if i >= args.len() {
                    usage("--home needs a path");
                }
                home = Some(args[i].clone());
            }
            "--help" | "-h" => {
                println!("usage: mishe-network-probe --home PATH");
                std::process::exit(EXIT_OK);
            }
            other => usage(&format!("unknown argument {other}")),
        }
        i += 1;
    }
    let home = match home {
        Some(h) => h,
        None => usage("--home is required"),
    };

    let row = match probe() {
        Ok(row) => row,
        Err(why) => {
            eprintln!("mishe-network-probe: {why}");
            std::process::exit(EXIT_UNKNOWN);
        }
    };

    if let Err(why) = append_row(&home, &row) {
        eprintln!("mishe-network-probe: {why}");
        std::process::exit(EXIT_UNKNOWN);
    }

    let gateway_down = match &row.gateway {
        None => true,
        Some(g) => g.loss_pct >= 50.0,
    };
    let internet_down = !row.internet.iter().any(|site| site.ok);
    if gateway_down || internet_down {
        println!(
            "network down: {}{}",
            if gateway_down { "router/LAN not answering" } else { "" },
            if internet_down { " internet unreachable (no secure site answered)" } else { "" }
        );
        std::process::exit(EXIT_DOWN);
    }
    std::process::exit(EXIT_OK);
}

fn usage(why: &str) -> ! {
    eprintln!("mishe-network-probe: {why}");
    eprintln!("usage: mishe-network-probe --home PATH");
    std::process::exit(1);
}

// ---------------------------------------------------------------- the probe

struct Gateway {
    loss_pct: f64,
    min_ms: Option<f64>,
    avg_ms: Option<f64>,
    max_ms: Option<f64>,
    jitter_ms: Option<f64>,
}

struct Site {
    name: String,
    ok: bool,
    curl_exit: Option<i32>,
    connect_ms: Option<f64>,
    tls_ms: Option<f64>,
    total_ms: Option<f64>,
    /// curl `%{time_namelookup}`: the name lookup alone, so a slow connect can be split into
    /// "the resolver answered slowly" and "the TCP connect was slow".
    lookup_ms: Option<f64>,
    /// curl `%{remote_ip}`: the socket peer used for this HTTPS request.
    remote_ip: Option<String>,
}

struct Row {
    at: String,
    gateway_ip: Option<String>,
    gateway: Option<Gateway>,
    internet: Vec<Site>,
    dns_ms: Option<f64>,
    host: Host,
}

/// How busy this machine was when the row was taken: the `some avg10` share
/// of time at least one task waited for CPU or IO (kernel PSI). A slow TLS
/// handshake on a busy host is not an uplink problem; the window needs this
/// number next to the timings. `None` when /proc/pressure could not be read.
#[derive(Default)]
struct Host {
    cpu_some10: Option<f64>,
    io_some10: Option<f64>,
}

fn probe() -> Result<Row, String> {
    let gateway_ip = gateway_ip()?;
    let gateway = match &gateway_ip {
        None => None,
        Some(ip) => Some(ping(ip)?),
    };
    let mut internet = Vec::new();
    for (name, url, status) in INTERNET {
        internet.push(fetch(name, url, status)?);
    }
    let dns_ms = dns_ms();
    Ok(Row { at: utc_now(), gateway_ip, gateway, internet, dns_ms, host: host_pressure() })
}

fn host_pressure() -> Host {
    Host {
        cpu_some10: pressure_some10("/proc/pressure/cpu"),
        io_some10: pressure_some10("/proc/pressure/io"),
    }
}

/// The `some avg10` value from a PSI file, e.g. `some avg10=86.00 avg60=...`.
fn pressure_some10(path: &str) -> Option<f64> {
    let text = std::fs::read_to_string(path).ok()?;
    parse_some10(&text)
}

fn parse_some10(text: &str) -> Option<f64> {
    let line = text.lines().find(|l| l.starts_with("some "))?;
    let token = line.split_whitespace().find_map(|t| t.strip_prefix("avg10="))?;
    token.parse::<f64>().ok().filter(|v| v.is_finite())
}

/// The default route's address. `Ok(None)` when there is no default route;
/// `Err` when `ip` could not be run at all (UNKNOWN, not a quiet network).
fn gateway_ip() -> Result<Option<String>, String> {
    let out = run("ip", &["route", "show", "default"], Duration::from_secs(5))?;
    let text = match out {
        None => String::new(),
        Some((_code, text)) => text,
    };
    Ok(gateway_address(&text))
}

/// The default route's address: the token after `default via`. `None` when
/// there is no default route.
fn gateway_address(route: &str) -> Option<String> {
    let words: Vec<&str> = route.split_whitespace().collect();
    words
        .windows(3)
        .find(|w| w[0] == "default" && w[1] == "via")
        .map(|w| w[2].to_string())
}

const ICMP_ECHO_REQUEST: u8 = 8;
const ICMP_ECHO_REPLY: u8 = 0;
const ECHO_COUNT: u32 = 5;
const ECHO_INTERVAL: Duration = Duration::from_millis(200);
const ECHO_PER_REPLY_TIMEOUT: Duration = Duration::from_secs(2);

type CInt = i32;
type CUlong = u64;

const AF_INET: CInt = 2;
const SOCK_DGRAM: CInt = 2;
const IPPROTO_ICMP: CInt = 1;
const POLLIN: i16 = 1;
const MSG_DONTWAIT: CInt = 0x40;

#[repr(C)]
struct PollFd {
    fd: CInt,
    events: i16,
    revents: i16,
}

#[repr(C)]
struct SockAddrIn {
    sin_family: u16,
    sin_port: u16,
    sin_addr: u32,
    sin_zero: [u8; 8],
}

extern "C" {
    fn socket(domain: CInt, ty: CInt, protocol: CInt) -> CInt;
    fn sendto(fd: CInt, buf: *const u8, len: usize, flags: CInt, addr: *const SockAddrIn, addrlen: u32) -> isize;
    fn recvfrom(fd: CInt, buf: *mut u8, len: usize, flags: CInt, addr: *mut SockAddrIn, addrlen: *mut u32) -> isize;
    fn close(fd: CInt) -> CInt;
    fn poll(fds: *mut PollFd, nfds: CUlong, timeout_ms: CInt) -> CInt;
}

/// ICMP echo request header plus payload. The kernel fills the checksum and
/// rewrites the identifier on an unprivileged ping socket; only the sequence
/// number round-trips. The echo runs in this process on a datagram socket so
/// no `ping` child (which setuid() makes non-dumpable) is spawned.
fn echo_request(identifier: u16, seq: u16) -> Vec<u8> {
    let mut packet = Vec::with_capacity(8 + b"mishe-network-probe".len());
    packet.push(ICMP_ECHO_REQUEST);
    packet.push(0);
    packet.extend_from_slice(&0u16.to_be_bytes());
    packet.extend_from_slice(&identifier.to_be_bytes());
    packet.extend_from_slice(&seq.to_be_bytes());
    packet.extend_from_slice(b"mishe-network-probe");
    packet
}

/// ICMP latency and loss to the router on the LAN, from an unprivileged
/// datagram socket in this process rather than the iputils `ping` binary.
/// `Err` when the socket or send cannot run at all (UNKNOWN, not a quiet
/// network); `Ok` with `loss_pct` 100 and no RTTs when nothing answered.
fn ping(host: &str) -> Result<Gateway, String> {
    let ip: Ipv4Addr = host
        .parse()
        .map_err(|_| format!("ping did not run: gateway {host} is not IPv4"))?;
    let fd = unsafe { socket(AF_INET, SOCK_DGRAM, IPPROTO_ICMP) };
    if fd < 0 {
        return Err(format!("ping did not run: {}", std::io::Error::last_os_error()));
    }
    let result = icmp_echo(fd, ip);
    unsafe { close(fd) };
    result
}

fn icmp_echo(fd: CInt, ip: Ipv4Addr) -> Result<Gateway, String> {
    let identifier = (std::process::id() & 0xffff) as u16;
    let start = Instant::now();
    let deadline = start + ECHO_INTERVAL * ECHO_COUNT + ECHO_PER_REPLY_TIMEOUT;
    let destination = SockAddrIn {
        sin_family: AF_INET as u16,
        sin_port: 0,
        sin_addr: u32::from_ne_bytes(ip.octets()),
        sin_zero: [0; 8],
    };
    let mut pending: Vec<(u16, Instant)> = Vec::new();
    let mut rtts: Vec<f64> = Vec::new();
    let mut next_seq: u32 = 1;
    let mut sent: u32 = 0;
    loop {
        let now = Instant::now();
        if now >= deadline {
            break;
        }
        if next_seq <= ECHO_COUNT && now >= start + ECHO_INTERVAL * (next_seq - 1) {
            let packet = echo_request(identifier, next_seq as u16);
            let written = unsafe {
                sendto(
                    fd,
                    packet.as_ptr(),
                    packet.len(),
                    0,
                    &destination,
                    std::mem::size_of::<SockAddrIn>() as u32,
                )
            };
            if written < 0 {
                return Err(format!("ping did not run: {}", std::io::Error::last_os_error()));
            }
            pending.push((next_seq as u16, now));
            sent += 1;
            next_seq += 1;
            continue;
        }
        if sent >= ECHO_COUNT && pending.is_empty() {
            break;
        }
        // An echo older than the per-echo wait is unanswered; drop it.
        pending.retain(|(_, at)| now.duration_since(*at) < ECHO_PER_REPLY_TIMEOUT);
        let mut wait = deadline - now;
        if next_seq <= ECHO_COUNT {
            wait = wait.min((start + ECHO_INTERVAL * (next_seq - 1)).saturating_duration_since(now));
        }
        if let Some(oldest) = pending.iter().map(|(_, at)| *at).min() {
            wait = wait.min((oldest + ECHO_PER_REPLY_TIMEOUT).saturating_duration_since(now));
        }
        let timeout_ms = wait.as_millis().min(CInt::MAX as u128) as CInt;
        let mut ready = PollFd { fd, events: POLLIN, revents: 0 };
        let rc = unsafe { poll(&mut ready, 1, timeout_ms) };
        if rc < 0 {
            let error = std::io::Error::last_os_error();
            if error.kind() == std::io::ErrorKind::Interrupted {
                continue;
            }
            break;
        }
        if rc == 0 {
            continue;
        }
        loop {
            let mut buf = [0u8; 2048];
            let mut source = SockAddrIn { sin_family: 0, sin_port: 0, sin_addr: 0, sin_zero: [0; 8] };
            let mut source_len = std::mem::size_of::<SockAddrIn>() as u32;
            let n = unsafe {
                recvfrom(fd, buf.as_mut_ptr(), buf.len(), MSG_DONTWAIT, &mut source, &mut source_len)
            };
            if n < 0 {
                break;
            }
            let len = n as usize;
            if len < 8 || buf[0] != ICMP_ECHO_REPLY || buf[1] != 0 {
                continue;
            }
            let seq = u16::from_be_bytes([buf[6], buf[7]]);
            if let Some(pos) = pending.iter().position(|(s, _)| *s == seq) {
                let (_, asked_at) = pending.remove(pos);
                rtts.push(asked_at.elapsed().as_secs_f64() * 1000.0);
            }
        }
    }
    if sent == 0 {
        return Err("ping did not run: no echo sent".to_string());
    }
    Ok(summarize_echoes(sent, &rtts))
}

/// Loss percentage and min/avg/max/mdev milliseconds, rounded to three
/// decimals like the retired ping output and Python icmp_echo.
fn summarize_echoes(sent: u32, rtts: &[f64]) -> Gateway {
    let loss_pct = round3((sent as f64 - rtts.len() as f64) * 100.0 / sent as f64);
    if rtts.is_empty() {
        return Gateway { loss_pct, min_ms: None, avg_ms: None, max_ms: None, jitter_ms: None };
    }
    let min = rtts.iter().cloned().fold(f64::INFINITY, f64::min);
    let max = rtts.iter().cloned().fold(f64::NEG_INFINITY, f64::max);
    let avg = rtts.iter().sum::<f64>() / rtts.len() as f64;
    let variance = rtts.iter().map(|v| (v - avg) * (v - avg)).sum::<f64>() / rtts.len() as f64;
    Gateway {
        loss_pct,
        min_ms: Some(round3(min)),
        avg_ms: Some(round3(avg)),
        max_ms: Some(round3(max)),
        jitter_ms: Some(round3(variance.sqrt())),
    }
}

fn round3(value: f64) -> f64 {
    format!("{value:.3}").parse::<f64>().unwrap_or(value)
}

/// One secure page load. `ok` only when curl succeeded and the expected
/// status came back: a router that answers for every address answers the
/// connection, never the verified page.
fn fetch(name: &str, url: &str, expected: u16) -> Result<Site, String> {
    let out = run(
        "curl",
        &["-s", "-o", "/dev/null", "-m", "10", "-w", CURL_FMT, url],
        Duration::from_secs(15),
    )?;
    let (code, stdout) = match out {
        None => (None, String::new()),
        Some((code, stdout)) => (Some(code), stdout),
    };
    let curl_exit = code.unwrap_or(-1);
    if !site_ok(&stdout, code, expected) {
        return Ok(Site {
            name: name.to_string(),
            ok: false,
            curl_exit: Some(curl_exit),
            connect_ms: None,
            tls_ms: None,
            total_ms: None,
            lookup_ms: None,
            remote_ip: None,
        });
    }
    let lookup_ms = lookup(&stdout);
    let (connect, tls, total) = match timings(&stdout) {
        Some(values) => values,
        // A timing line that does not parse is not a successful measurement.
        None => {
            return Ok(Site {
                name: name.to_string(),
                ok: false,
                curl_exit: Some(curl_exit),
                connect_ms: None,
                tls_ms: None,
                total_ms: None,
                lookup_ms: None,
                remote_ip: None,
            })
        }
    };
    Ok(Site {
        name: name.to_string(),
        ok: true,
        curl_exit: None,
        connect_ms: Some(connect),
        tls_ms: Some(tls),
        total_ms: Some(total),
        lookup_ms,
        remote_ip: remote_ip(&stdout),
    })
}

/// `ok` only when curl succeeded and the expected status came back: a router
/// that answers for every address answers the connection, never the page.
fn site_ok(stdout: &str, code: Option<i32>, expected: u16) -> bool {
    if code != Some(0) {
        return false;
    }
    let parts: Vec<&str> = stdout.split_whitespace().collect();
    parts.len() == 6 && parts[0] == expected.to_string() && remote_ip(stdout).is_some()
}

/// The three timings of curl's `-w` line, in milliseconds with one decimal.
fn timings(stdout: &str) -> Option<(f64, f64, f64)> {
    let parts: Vec<&str> = stdout.split_whitespace().collect();
    if parts.len() != 6 {
        return None;
    }
    let connect = parts[1].parse::<f64>().ok().map(|v| round1(v * 1000.0))?;
    let tls = parts[2].parse::<f64>().ok().map(|v| round1(v * 1000.0))?;
    let total = parts[3].parse::<f64>().ok().map(|v| round1(v * 1000.0))?;
    Some((connect, tls, total))
}

/// The name lookup alone, from curl's `%{time_namelookup}` (the last field), in milliseconds.
/// `None` when it does not parse: the site is still measured, the lookup just is not known.
fn lookup(stdout: &str) -> Option<f64> {
    let parts: Vec<&str> = stdout.split_whitespace().collect();
    if parts.len() != 6 {
        return None;
    }
    parts[4].parse::<f64>().ok().map(|v| round1(v * 1000.0))
}

/// Curl's socket peer, accepted only when it is a valid IPv4 or IPv6 address.
fn remote_ip(stdout: &str) -> Option<String> {
    let parts: Vec<&str> = stdout.split_whitespace().collect();
    if parts.len() != 6 || parts[5].parse::<std::net::IpAddr>().is_err() {
        return None;
    }
    Some(parts[5].to_string())
}

/// DNS resolution time through the home resolver.
fn dns_ms() -> Option<f64> {
    let started = Instant::now();
    match (DNS_NAME, 443u16).to_socket_addrs() {
        Ok(_) => Some(round1(started.elapsed().as_secs_f64() * 1000.0)),
        Err(_) => None,
    }
}

// ------------------------------------------------------------------- output

fn append_row(home: &str, row: &Row) -> Result<(), String> {
    let dir = std::path::Path::new(home).join("network");
    std::fs::create_dir_all(&dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
    let path = dir.join("probe.jsonl");
    let mut file = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
        .map_err(|e| format!("cannot open {}: {e}", path.display()))?;
    let mut line = json_row(row);
    line.push('\n');
    file.write_all(line.as_bytes()).map_err(|e| format!("cannot write {}: {e}", path.display()))
}

fn json_row(row: &Row) -> String {
    let mut out = String::from("{");
    let _ = write!(out, "\"at\":{}", json_str(&row.at));
    let _ = write!(out, ",\"gateway_ip\":{}", match &row.gateway_ip {
        Some(ip) => json_str(ip),
        None => "null".to_string(),
    });
    let _ = write!(out, ",\"gateway\":{}", match &row.gateway {
        Some(g) => {
            let mut s = String::from("{\"loss_pct\":");
            s.push_str(&json_f64(g.loss_pct));
            if let Some(v) = g.min_ms {
                let _ = write!(s, ",\"min_ms\":{}", json_f64(v));
            }
            if let Some(v) = g.avg_ms {
                let _ = write!(s, ",\"avg_ms\":{}", json_f64(v));
            }
            if let Some(v) = g.max_ms {
                let _ = write!(s, ",\"max_ms\":{}", json_f64(v));
            }
            if let Some(v) = g.jitter_ms {
                let _ = write!(s, ",\"jitter_ms\":{}", json_f64(v));
            }
            s.push('}');
            s
        }
        None => "null".to_string(),
    });
    let _ = write!(out, ",\"internet\":{{");
    for (index, site) in row.internet.iter().enumerate() {
        if index > 0 {
            out.push(',');
        }
        let _ = write!(out, "{}:", json_str(&site.name));
        if site.ok {
            let _ = write!(out, "{{\"ok\":true");
            if let Some(v) = site.connect_ms {
                let _ = write!(out, ",\"connect_ms\":{}", json_f64(v));
            }
            if let Some(v) = site.tls_ms {
                let _ = write!(out, ",\"tls_ms\":{}", json_f64(v));
            }
            if let Some(v) = site.total_ms {
                let _ = write!(out, ",\"total_ms\":{}", json_f64(v));
            }
            if let Some(v) = site.lookup_ms {
                let _ = write!(out, ",\"lookup_ms\":{}", json_f64(v));
            }
            if let Some(ip) = &site.remote_ip {
                let _ = write!(out, ",\"remote_ip\":{}", json_str(ip));
            }
            out.push('}');
        } else {
            let _ = write!(out, "{{\"ok\":false,\"curl_exit\":{}", site.curl_exit.unwrap_or(-1));
            out.push('}');
        }
    }
    out.push('}');
    let _ = write!(out, ",\"dns_ms\":{}", match row.dns_ms {
        Some(v) => json_f64(v),
        None => "null".to_string(),
    });
    let _ = write!(out, ",\"host\":{{\"cpu_some10\":{},\"io_some10\":{}}}", opt_f64(row.host.cpu_some10), opt_f64(row.host.io_some10));
    out.push('}');
    out
}

fn json_str(value: &str) -> String {
    let mut out = String::from("\"");
    for ch in value.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// One decimal place, rounded like Python's `round(value, 1)`: the nearest
/// double to the correctly rounded one-decimal value.
fn round1(value: f64) -> f64 {
    format!("{value:.1}").parse::<f64>().unwrap_or(value)
}

/// The shortest form that reads back as the same double, like Python's repr.
fn json_f64(value: f64) -> String {
    format!("{value:?}")
}

fn opt_f64(value: Option<f64>) -> String {
    match value {
        Some(v) => json_f64(v),
        None => "null".to_string(),
    }
}

// -------------------------------------------------------------------- tools

/// Run a helper and return its exit code and stdout. `Err` when the helper
/// could not be run or did not finish in time (UNKNOWN). `Ok(None)` when it
/// ran and failed; the caller decides what that means.
/// A timed-out helper is killed and reaped before this returns, so it cannot
/// outlive the probe as an orphan.
fn run(program: &str, args: &[&str], timeout: Duration) -> Result<Option<(i32, String)>, String> {
    let mut child = Command::new(program)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("cannot run {program}: {e}"))?;
    let stdout = drain(child.stdout.take());
    let stderr = drain(child.stderr.take());
    let deadline = Instant::now() + timeout;
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                let out = stdout.join().unwrap_or_default();
                let _ = stderr.join();
                return Ok(Some((
                    status.code().unwrap_or(-1),
                    String::from_utf8_lossy(&out).into_owned(),
                )));
            }
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(10)),
            Ok(None) => {
                let _ = child.kill();
                let _ = child.wait();
                let _ = stdout.join();
                let _ = stderr.join();
                return Err(format!("{program} did not finish in time"));
            }
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                let _ = stdout.join();
                let _ = stderr.join();
                return Err(format!("{program} failed: {e}"));
            }
        }
    }
}

/// Read a child's pipe on its own thread so a chatty helper cannot block on a
/// full pipe while the probe polls for its exit.
fn drain<R: std::io::Read + Send + 'static>(pipe: Option<R>) -> std::thread::JoinHandle<Vec<u8>> {
    std::thread::spawn(move || {
        let mut bytes = Vec::new();
        if let Some(mut pipe) = pipe {
            let _ = pipe.read_to_end(&mut bytes);
        }
        bytes
    })
}

// --------------------------------------------------------------------- time

/// UTC as `YYYY-MM-DDTHH:MM:SSZ`, the format the probe rows carry.
fn utc_now() -> String {
    let seconds = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let days = (seconds / 86400) as i64;
    let rest = seconds % 86400;
    let (year, month, day) = civil_from_days(days);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}Z",
        rest / 3600,
        (rest % 3600) / 60,
        rest % 60
    )
}

/// Days since 1970-01-01 to (year, month, day), the standard civil calendar.
fn civil_from_days(days: i64) -> (i64, u32, u32) {
    let shifted = days + 719468;
    let era = if shifted >= 0 { shifted } else { shifted - 146096 } / 146097;
    let day_of_era = (shifted - era * 146097) as u64;
    let year_of_era =
        (day_of_era - day_of_era / 1460 + day_of_era / 36524 - day_of_era / 146096) / 365;
    let year = year_of_era as i64 + era * 400;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let mp = (5 * day_of_year + 2) / 153;
    let day = (day_of_year - (153 * mp + 2) / 5 + 1) as u32;
    let month = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    let year = if month <= 2 { year + 1 } else { year };
    (year, month, day)
}
