# Network view and router log

The network view (`tools/network_view.py`, outer window `plants:network`) shows the home
connection in plain words. Every number carries its age, and anything unmeasured says UNKNOWN.

## Start here

- Read the window top to bottom: `HOME INTERNET` gives the verdict (OK, DEGRADED, DOWN or
  UNKNOWN), and the lines under it say what that verdict rests on.
- UNKNOWN means the view could not measure it, not that all is well. A stale probe
  (`STALE` after 5 minutes) keeps its last numbers on screen, so check the age before trusting them.
- Speed and upload run only once a night, 02:00–04:59 local, so an old speed number is expected.
- A pane that says `N reading(s) cut to fit the pane` names the readings it dropped to fit the
  screen. To see all of them, run `python3 tools/network_view.py --once --full` (one uncut frame,
  not the pane's fitted layout; add `--full` only with `--once`).
- A question about one household device (is it lossy, is it silent, is it on 2.4 or 5 GHz)
  is answered by the `DEVICE PING` line under "What the view says about it", not by the router table.
- The router log fields below are for whoever reads `network/router.jsonl` directly. You can skip
  them on a first read and go to "What the view says about it".

## Router log: `network/router.jsonl`

Written by `tools/network_router.py` every 300 s (duty `network-router`, timeout 30 s).
The probe is read-only: it reads the router's status, Wi-Fi clients, DHCP names and each
radio's channel and noise floor over LAN.

One JSON object per line, oldest first.

| field | meaning |
| --- | --- |
| `ts` | epoch seconds (float), when the read ran |
| `ok` | `true` if the read worked, `false` if it failed or the pass was skipped |
| `radios` | only when `ok` is true: one object per known radio, `{"band": str, "channel": int or null, "freq_ghz": float or null, "noise_dbm": int or null, "stats": object or null}`, from a read-only `iwinfo <radio> info` pass; `[]` when the router did not report channel/noise. `stats` is `{"tx_ok", "tx_fail", "rx_ok", "rx_crc", "temp_c"}` from a read-only `iwpriv <radio> stat` pass, cumulative since the router booted, `null` when the driver printed no counters; `tx_per` (float percent) is the driver's own frame-error rate printed after `Tx fail count`, absent on rows written before 2026-11-18. No SSID, MAC or signal is stored here |
| `clients` | only when `ok` is true: list of Wi-Fi clients |
| `uptime_s` | only when `ok` is true: router uptime in seconds |
| `wan` | only when `ok` is true: `{"up": bool, "uptime_s": int}` |
| `uplink` | only when `ok` is true and the WAN link device is named: `{"device": str, "rx_errors": int, "rx_dropped": int, "tx_errors": int, "tx_dropped": int}`, cumulative since the router booted; `null` when the device is not named |
| `wan_link` | only when `ok` is true and the default route's device was named: `{"device": str, "speed_mbps": int or null, "duplex": str or null, "carrier_up": int or null, "carrier_down": int or null, "rx_packets": int or null, "rx_dropped": int or null}` from the router's own `/sys/class/net/<device>/{speed,duplex,carrier_up_count,carrier_down_count}` and `/sys/class/net/<device>/statistics/{rx_packets,rx_dropped}`; the carrier and packet counts are cumulative since boot, a field the kernel did not report is `null` (never zero), absent on rows written before 2026-12-16, `null` when no device was named |
| `router_load` | only when `ok` is true: `{"load_1m": float, "load_5m": float, "mem_available_mb": float}` from the router's `/proc/loadavg` and `MemAvailable`; `null` when the read carries neither a load nor free RAM |
| `router_top` | only when `ok` is true: `{"command": str, "cpu_pct": float}`, the router's busiest process from one bounded `top -b -n1` row, so a load rise can be attributed to a process rather than a bare number; `null` when the router's `top` printed no parsable row or the command is unknown, never a guessed name |
| `vpn` | only when `ok` is true: `{"ps_ok": bool, "sing_box": bool or null, "tun0": "up" or "down" or "absent", "tun0_rx_bytes": int or null, "tun0_tx_bytes": int or null}` from the router's process list and `/sys/class/net/tun0`; `ps_ok` false means the process list could not be read, so `sing_box` is `null` (unknown, not "not running"), and a byte counter that was not read is `null`, never zero, so a missing read cannot look like an idle tunnel |
| `tcp` | only when `ok` is true: `{"out_segs": int, "retrans_segs": int}` from the router's `/proc/net/snmp` `Tcp` row, cumulative segments sent and retransmitted since the router booted; `null` when either counter was not read, never zero |
| `error` | only when `ok` is false: the failure text, or a `skipped: …` reason when the pass was held off over the router's self-limit (see `docs/network-router-monitoring.md`) |
| `last_load` | only on a skipped row, and only when an earlier row carried a real `router_load`: that newest reading, copied as it was (same shape as `router_load`), so the window can still show the last load while the probe holds off |
| `last_load_age_s` | only on a skipped row that carries `last_load`: whole seconds between that reading's `ts` and the skipped row's `ts` |
| `boot_log` | only on the first good read after a router restart (uptime lower than the previous good read, or under 10 min with no earlier read kept): the file name of the boot evidence saved under `network/`, e.g. `router-boot-20261220T203000Z.log`; a saved capture is not repeated |
| `boot_log_error` | only when that boot evidence capture failed: the ssh or output error; retried on the next reads while the boot is under 10 min old, then left as the recorded failure |

Each client:

- `id`: hashed MAC, 8 hex characters. The MAC itself is not stored.
- `name`: from the DHCP leases. If no lease name is known, it is `unnamed device`.
- `band`: `"2.4"` or `"5"`.
- `dbm`: signal strength. Higher is stronger, so -9 is stronger than -36.
- `rx`, `tx`: rates in MBit/s. These can be `null` if the router did not report them.

Retention: rows older than 8 days are dropped (`KEEP_S`: `SLEEP_LOOKBACK_DAYS + 1` days, so the
7-day sleep lookback sees complete prior days). Failed and skipped rows are kept, so a dead probe
shows as UNKNOWN in the view, not as a calm network.

Boot evidence: the router's `logread` ring keeps only about 14 minutes and is mostly our own
dropbear ssh lines, so the 2026-12-20 18:10Z restart left no cause (the ring had rolled; pstore
empty). On the first good read that shows a restart, the producer runs one extra read-only ssh and
writes the full `logread`, `dmesg`, `/proc/cmdline`, `/proc/uptime` and `/sys/fs/pstore` listing to
`network/router-boot-<UTC>.log` (UTC stamp, header line with capture time); the newest 20 such files
are kept and older ones removed. A read held off by the router's over-limit cooldown does not ssh,
so a restart during a 15-minute hold-off is captured only when reads resume — as late as the
evidence allows, and the error is recorded if the capture fails.

Exit codes: 0 when the read worked, 3 when it failed or was skipped over the self-limit
(UNKNOWN in the duty contract, not RED).

The rows are also the input to the `network-uplink` duty, which runs every 300 s
(`checks/network-care.py`, subcommand `uplink`) and judges the rows of the newest
two hours. It is RED when the newest row reports a receive error (`rx_errors`
above zero), or when `rx_dropped` grew by more than 400 per hour across a span of
at least 1.8 h, or when the physical link went down (`carrier_down`) three or more
times inside the window — a cable or port fault, not ISP maintenance. It is UNKNOWN
when no row is newer than 15 minutes, when fewer than two rows fall in the window,
when the newest row carries no `wan_link` or no negotiated speed, when a counter
restarted inside the window and the drops counted since stayed below those bounds,
or when the log is unreadable — an alarm that cannot read the log is UNKNOWN, never a quiet pass. A
row whose `uplink` object is missing or `null` is skipped, so a reading that does not
carry the counters can neither raise nor clear the alarm. Both counters are cumulative
since the router booted, so the duty sums the steps between readings instead of
subtracting the endpoints: a step backwards is a reboot or driver reset, the drops
seen on either side still count (a lower bound, since what happened between the last
reading before the restart and the restart itself was never observed), three or more
observed link drops are still RED, and a restarted window below that is UNKNOWN — a
reboot can neither look like a flapping cable nor hide one.

The `network-wifi` duty (same checker, subcommand `wifi`, every 300 s, `max_age` 900 s,
resolver `network`) watches that sub-reading separately: the router read can succeed while
`iwinfo` silently yields no channel/noise lines. It is UNKNOWN when no fresh reading carries
them or a field is missing, RED only on impossible values (channel outside 1–196 or noise
outside -120…0 dBm), GREEN when both known radios report plausible numbers. It is also UNKNOWN
when a band's transmission counters are there but the driver's own `PER` is not: the frame-loss
reading is part of what the window promises, and a driver that stops printing it must not leave
a GREEN on the strength of the attempts share alone. The channel survey is judged the same way:
the duty is UNKNOWN when the newest read carries no survey at all or no neighbour count for a
band, so a survey that yielded nothing never reads as "no neighbours" (the `WI-FI RADIO` row says
`neighbours UNKNOWN` in that case).

The `network-wifi-quality` duty (same checker, subcommand `wifi-quality`, every 300 s, `max_age`
900 s, resolver `network`) turns the band retry trend into a signal. It compares each band's
last-hour failed-transmit share with the baseline from the completed hours before the newest
bad run (the same rule the window prints), and is RED when the newest completed run of hours
above usual has at least two hours and includes a `much worse` hour (twice the usual share and
ten points above it) while the current rolling hour is still worse, or when the current hour is
much worse after one completed much-worse hour. Once armed it stays RED while the current hour
is still worse and clears on a calm hour, so a sustained run does not blink GREEN when its
rolling hour dips just under the much-worse bar (live 2026-12-25 04:34Z: 19.2% against usual
9.4%). One bad hour, a band with no usual yet, and a band that is merely busier than a quiet
median stay GREEN. Missing, stale or incomplete transmit counters are UNKNOWN. The duration
printed in the RED message is that unbroken run: a hole or calm hour stops it, matching the
window's `worse 3h+` wording rather than counting earlier hours behind the gap. The share counts
retries, so RED says the radio is working harder than usual, not why; the first run was 5 GHz
from around 2026-12-24 13Z.

The `network-router-load` duty (same checker, subcommand `load`, every 300 s, `max_age` 900 s,
resolver `network`) watches the router's own self-limit — the same 5-minute load above 1.0 or
free RAM below 120 MB that makes the producer back off and that `ROUTER LOAD` prints. A single
spiky sample is GREEN but the message names the breach; an unbroken run of over-limit readings
spanning at least 30 minutes is RED, so a persistently busy router wakes a person instead of
only changing one line in the window. A throttled read carries no load numbers, so it neither
raises nor hides the alarm; a gap of more than 20 minutes between load readings ends the run
rather than joining two breaches; no load reading in six hours, or a newest one over 15 minutes
old, is UNKNOWN. The window prints the same run — `ROUTER LOAD` says "over the self-limit for 12
min, alarm at 30 min" instead of only the instant — because one walk
(`tools/network_boundary.py`, `load_run`) feeds both the line and the duty, so they cannot
disagree about how long a breach has lasted.

The `ROUTER` line prints its three load averages as `1/5/15 min` from a separate live read (cached for
a minute), so its 5-minute figure can differ from the `ROUTER LOAD` line's: that one comes from the
recording made every five minutes. Both carry their own read age, so two different numbers for
"5-minute load" in the same pane are two moments, not a contradiction. `ROUTER LOAD` also names the
busiest process of the read it quotes (`router_top`, one bounded `top` row), so "load 2.5" reads as
"sing-box 62% CPU" when that is what the router was doing.

`ROUTER LOAD` is cut late (after `RECORDED 5-MIN`, with the router counters), because it is the row
that says why the router read is held off or why the load alarm is RED: on 2026-12-15 01:15Z the
53-row pane had cut it while a 53-minute breach was RED.

The same checker also guards the network area's own continuity. The
`network-progress` duty (`checks/network-care.py`, subcommand `progress`, every
900 s, `max_age` 1800 s, resolver `network`) is RED when the network mind's wall
(`SITE_HOME/walls/network.md`) is missing or more than six hours old, or when none
of `tools/network_view.py`, `tools/network_boundary.py`, `rust/mishe-network-probe`
or `checks/network-care.py` was committed in the last 48 hours — the area has gone
quiet. It is UNKNOWN when `git log` cannot be read, so a shallow or damaged checkout
is not mistaken for a quiet mind.

The `network-probe-shape` duty (every 300 s, `max_age` 900 s) is a different check.
It runs `checks/network-care.py probe` against the newest complete row that
`rust/mishe-network-probe` appends to `network/probe.jsonl`: the probe appends
concurrently, so the tail can be a partial row mid-write, and the checker walks
back to the newest line that parses (decoded as utf-8 explicitly, so a partial
row cannot be misread as utf-32) instead of failing UNKNOWN on the torn line;
the previous row is still fresh, and freshness is still judged on that row's own
timestamp, so a genuinely stale probe still reads UNKNOWN. GREEN when that row is
fresh and carries the 0.2.0 host block, RED when it lacks the block or no site
reported a lookup time, UNKNOWN when the log is missing, stale or unreadable. The
router pass (`network-router`, above) is a separate writer and does not feed it.

The probe's gateway echo goes from an unprivileged ICMP datagram socket in
the probe process, not the `ping` binary (contract 0.4.0, 2026-12-26). iputils
`ping` calls `setuid()` and becomes non-dumpable, so any `/proc/<pid>` read
while that child lived failed and the fail-closed `drift-across-sites` probe
marked the whole `network-probe` producer unit unreadable; that residual
window is now closed for both the gateway probe and the device probe.

## What the view says about it

- `last probe` header: the age of the newest probe, the measured cadence, and `STALE` once that age
  passes 5 minutes; `N unreadable log line(s) skipped, not calm` when `probe.jsonl` holds a line with
  no readable row in it, so the rows around it are not read as a whole log. The router (LAN),
  per-site HTTPS and DNS rows repeat that probe row's age as `sample N s old` (or `sample age
  UNKNOWN` if its timestamp cannot be read), so a number remains dated even when the header is out
  of view. Both the repeated age and header say `STALE` after five minutes; a dead probe leaves the
  last numbers on screen, and `failed in last 40: 0` is not calm.

  A per-site row also names its own host's usual when the newest page time is 1.5x or more the
  median of that host's earlier answers (the newest 60 left out, at least 60 earlier answers):
  `gstatic.com ... ; sample 0 s old; newest 2.0x usual 900 ms`. `USUAL` judges the mean of both
  hosts, so one slow site could hide behind the other's faster answer (live 2026-12-23 22:02Z:
  gstatic 1752 ms beside cloudflare 986 ms read `about usual`). Below that ratio, or with too few
  earlier answers, the row adds nothing.

  A shortened row (below 120 columns) keeps a verdict marker beside its reading when the pane
  has room: `STALE`, `WEAK SIGNAL` and `COLLAPSE` are verdicts, not age clauses or detail, so
  the shortening reserves their width instead of letting them fall off the end. The marker is
  what survives, wherever it sits in the row (the Wi-Fi row prints `WEAK SIGNAL` before its
  read age), and the clause around it is what the cut may spend. An age written
  as `N <unit> old` (EXIT NODE's `oldest 5 min old`, HOST BUSY's
  `(probe ..., 99 s old)`) is kept even when a parenthetical or trailing note
  follows it, so a shortened row never looks undated. `DEVICE PING` shortens
  its own tail the same way: when all four devices and the loss pair fill an
  80-column row, the read age stays as `; 2 min ago` instead of disappearing
  (a roomier pane keeps the full `; read 2 min ago`).
  A `ROUTER LOAD` row reporting the router over its self-limit is kept on the
  narrow pane ahead of the lower-ranked counters, shortened to
  `ROUTER LOAD   load 2.10 (5 min), over the self-limit for 53 min; read 10 s ago`
  (free RAM, the alarm-at-N-min clause, the limit parenthetical and the busiest
  process are spent first; a 12-minute breach reads
  `ROUTER LOAD   load 2.10 (5 min), over the self-limit for 12 min; read 10 s ago`),
  so a sustained router overload stays visible at 80x24 while the calm row is
  still cut there.
- `N row(s) kept from lines damaged at a restart`: a log line that begins with a run of NUL bytes and
  carries a complete, valid row behind them. The decoder strips the zeros and keeps the row, and the
  header says so instead of hiding the damage. Found 2026-12-18 on the rows at 2026-12-11T10:54:03Z
  and 2026-12-15T06:16:32Z: each line is ~300 NUL bytes, starting exactly at a line boundary and
  ending where the next valid row begins, and the zero run is the length of one row at that period
  (neighbouring rows are 294-299 bytes). Both lines sit at the append that follows a host boot (boots
  at 2026-12-11T10:41Z and 2026-12-15T06:08Z). [INFERENCE] the shape of one row allocated in the file
  at shutdown whose bytes never reached disk, with the next probe's append landing after the zeros.
  Not reproduced, so the cause stays open; what is settled is that the row after the zeros is intact
  and was being dropped, and that the two silences it hid (09:59-10:54Z and 05:23-06:16Z) are drawn
  as `NO PROBES ... UNKNOWN, not calm` in the outage list.
- `HOME INTERNET`: the reachability verdict from the newest probe — DOWN when the router or the
  secure sites stop answering, DEGRADED on loss or absolute slowness, UNKNOWN when the probe is stale
  or older than the web checks. An otherwise OK headline also names a sustained relative slowdown
  measured by the same ten-probe median and baseline as `USUAL`: `OK, but much slower than usual
  over the last 31 min`, with `for the evening` added during the evening hours, where the baseline
  is the evenings' own. The window is named so a fast newest probe below does not look like a
  contradiction; a stale or unmeasurable baseline leaves the headline at plain OK. `verdict` itself
  is unchanged, so the outage list still counts only DOWN probes.
- `SPEED` and `UPLOAD`: the last good download and upload with the method and age of each. One
  5 MB download and one 2 MB upload per night, only in 02:00–04:59 local, at most every 12 h;
  both are single bounded requests against Cloudflare's speed endpoint, so the times include
  connection setup and are a trend, not a calibrated line test. A failed last try shows its error
  instead of the older good number; no reading at all, or one older than 36 h, is UNKNOWN. The
  upload has its own log and its own 30-minute retry inside the night, so a failed upload does not
  erase the download and a transient failure does not cost the whole night. The duty that produces
  both follows the upload as well: a failed upload attempt, a good upload older than 36 h, or no
  attempt at all once the night window is open makes the `network-speed` signal UNKNOWN, so a night
  of failing uploads wakes the network mind instead of passing as GREEN. Both lines also answer
  "was that usual?": tonight's figure is compared with the median of the earlier measured nights
  (one row a night, bounded to tonight plus the last 13 earlier nights), so `about usual vs 35 Mbps
  over 6 earlier nights (28.1 to 41.1)` or `faster than usual` tells a reader whether the number is
  a bad night. One or two earlier nights are named instead of being called typical, and with none
  the line says `first night measured, no usual yet` rather than inventing a baseline.
- `TUNNEL TRANSFER`: one 10 MB download through the tunnel and the same request bound to the WAN
  interface, read-only on the router, at most once per 30 min per view process (forced at most
  every 3 min while the verdict is DOWN, below; a redraw within 5 s of the last try reuses it,
  since this is the only reading that leaves the host and the pane redraws every few seconds): `tunnel 0.48 MB/s
  vs direct 5.5 MB/s, tunnel 11x slower COLLAPSE`. It is the bulk counterpart of the handshake
  figures, and the rate still includes connection setup: on 2026-12-20 the same router read 1 MB
  tunnel downloads at 0.70-1.52 MB/s (0.66-1.43 s), dominated by the tunnel's ~1 s setup, 5 MB at
  1.95-4.15 MB/s and 10 MB at 4.46-5.55 MB/s, against direct 10 MB at 10.9-35.4 MB/s. The tunnel's
  steady ceiling is ~5-6 MB/s (~40-48 Mbps); 30 MB across three parallel tunnel flows stayed
  ~6.2 MB/s while the two-core router was 78% busy (sing-box about one core), so the ceiling was
  not the WAN link and not outer-path packet loss (4 retransmitted segments per ~6 MB). The 1 MB
  probe was retired because its ratio read a healthy tunnel as a collapse; the 10 MB sample costs
  two 10 MB requests every half hour and measures near the steady ceiling. The direction is read
  from the two rates: `tunnel 2.0x faster` when
  the tunnel wins (live 2026-12-14 06:41Z the line said `tunnel 0.5x slower` for a tunnel that was
  faster), `the same rate` when they match, and `COLLAPSE` appears when the tunnel is at least ten
  times slower than the direct path. A healthy 10 MB pair already measures 2.4-8x (direct 10.9-35.4
  against tunnel 4.46-5.55 MB/s), so the old 4x mark mislabelled ordinary pairs; the marker also
  keeps the noise margin of a run, not one sample. So the line is judged on a run, not one
  pair: the last six complete pairs are kept, the shown rates are their medians (`median of N
  pairs, tunnel LO-HI`), and `COLLAPSE` needs at least three of them, the median then clearing the
  same mark. The tunnel range stays beside the median because the median hides the spread that
  made the marker unreliable: a reader can see whether every pair agreed or one wild one moved it.
  The run is written to `network/transfer-run.json` with the time of its last pair and reloaded
  when the view starts, so a re-exec onto a new pin or a release restart keeps the history instead
  of resetting it to one pair (which is why a steadily slow tunnel rarely showed the marker); the
  run records its transfer size, so pairs from the retired 1 MB probe are dropped instead of being
  folded into a 10 MB median; the loaded run shows with the age of its last pair, never as freshly
  measured. The loaded pair's time is also the cache clock: a restarted view waits out the rest
  of the 30 minutes from that pair instead of taking a fresh 10 MB pair on every re-exec. A saved
  read time a minute or so ahead is clock skew and is clamped to now (the pair is not spent
  again); a run stamped further ahead than that is untrusted and dropped whole, so a host clock
  stepped back or a damaged file cannot suppress fresh pairs or show a negative age. A single
  outlier pair
  moves the median by at most one rank. A latest pair
  with a missing leg is shown as it is (`tunnel UNKNOWN, direct ...`), never folded into the
  medians, so older good numbers cannot hide a tunnel that just stopped answering. A failed read
  is never a rate: a failed retry keeps the last number but
  marks it `FAILED RETRY` with the age of the last good read, and a reading older than an hour is
`STALE`. A short or failed request on one path shows that path as UNKNOWN, never zero, and so does
an HTTP error response: curl reports a speed and a byte count for an error page too, so a line
counts as a rate only when curl exited 0, it was an HTTP 200, and the whole body arrived (the read
prints curl's exit code beside the code and sizes; a transfer cut off mid-body can still report the
requested size). An ssh transport failure is UNKNOWN too, never a parsed partial. While the
`HOME INTERNET` verdict is DOWN the 15-minute cache cannot tell tunnel from ISP in the moment, so a
fresh bounded pair is forced at most every 3 min and the line appends `during DOWN checked N s ago:`
plus what that pair measured: a direct download beside a missing tunnel download names the tunnel
leg as the one not answering (and the mirror image names the direct WAN leg), both paths measured
names no leg, and neither measured says the check cannot tell tunnel from ISP. A measured DOWN pair
also refreshes the cached line; a failed one keeps the older number.
- `PAPERVPN END`: the newest round-trip time from the router to the PaperVPN endpoint, per
  endpoint address, from `network/endpoint-rtt.jsonl` (one row per probe: `at`, `target`,
  `from`, `avg_ms`, `loss`, `packets`, `handshake_ms`). Only the newest batch is shown — the same batch the
  detector judges — so after an endpoint rotation a retired address drops off the line instead
  of reading UNKNOWN (last reading N h old) forever. Each address in that batch shows its
  average, loss and age; an address that did not answer, a batch older than 2.5 h, or no
  reading at all is UNKNOWN, never a calm number. The 2.5 h bound sits above the producer's
  2 h period (plus timer jitter and a 90 s run timeout, so a healthy batch can be ~2.04 h
  old) and below one missed run: at the older 3 h bound a batch 4 h old still read GREEN
  while this line already said UNKNOWN (2026-12-18). If a reading is older than 2.5 h while the host guard
  reports a trip, the UNKNOWN line says the reading was held back by the host guard; it remains
  UNKNOWN rather than implying a current endpoint failure. When a target reports loss above
  zero and its row carries the ping count, the share is followed by that count (`loss 12% (1
  of 8 pings)`), so a single lost reply out of the eight-ping probe does not read as a lossy
  link. It measures the real path (router eth0), so the ~1 ms ping via tun0 is sing-box answering the SYN, not this figure (see `WHERE
  TIME GOES` above). The `network-endpoint-rtt` producer (`tools/network_endpoint_rtt.py`)
  writes it: every 2 h it reads the sing-box outbound server addresses and `server_name` from the
  router's own config, pings each address via eth0, and takes one bounded `curl --interface eth0`
  direct TLS handshake to the endpoint's front (`handshake_ms`; null when the handshake did not
  complete), so an endpoint rotation is followed automatically. In the same ssh pass it also takes
  one bounded `curl --interface eth0` handshake to `www.gstatic.com` and `www.cloudflare.com` and
  appends one row per host to `network/direct-handshake.jsonl` (`at`, `host`, `from`,
  `handshake_ms`; null when that host did not answer), the live direct reference that
  `WHERE TIME GOES` prints. The
  `network-endpoint` detector (`checks/network-care.py`, subcommand `endpoint`) judges only the
  newest batch of each log: GREEN when both are under 2.5 h old, every endpoint target answered
  both ping and direct handshake, and at least one ordinary host answered the direct handshake
  (a silent ordinary host is named beside the reading); UNKNOWN otherwise.
- `EXIT NODE`: each client's exit-node state from that client's `egress-<client>` duty file with the file's age
  (`oldest N min old`), the clients that are not GREEN named first (a narrow pane cuts the row at a clause and keeps the head, so a
  green client listed first would push the one client that is not GREEN off the pane). The short age tail matters at 80 columns: the longer
  `oldest reading N min ago` cut the first non-GREEN client's state word off (live 2026-12-15 00:27Z).

  An unreachable phone's producer reason (`the client could not be reached: adb: device '<serial>'
  not found`) is shown as `the phone is not connected over USB`: the serial is an
  internal id that adds nothing for a reader, and `adb` is machinery. Other reasons keep the
  producer's words, cut at a word boundary to `REASON_CHARS`.

  On a pane below 120 columns `DEVICE PING` gets its own one-row shortening
  (`_device_ping_one_row`): whole device heads if they fit, else compact
  heads that name each loss pass when they fit (`name 20% burst/74% spaced
  loss`), else the same compact heads with the short loss pair left
  unlabeled (`name 80/94% loss` — at 80 columns that short pair stays so
  it cannot cost a device its name), else the problem word
  shortened to `silent`, and a final bare tier drops the millisecond values
  (the read age is kept when it still fits) and shortens long names
  (`android-…`, first 8 chars plus `…` when longer than 11), keeping every
  device, the silent marker and any loss pair. An UNKNOWN row is tried with
  its `UNKNOWN: ` prefix first and then without it, because at 80 columns the
  prefix can cost a device's loss pair (live 2026-12-24 21:56Z: with the
  prefix, the four-device row fell from every device and `40/69% loss` to a
  two-device prefix). When even the bare all-device row is too wide, one
  summary tier groups the devices that left Wi-Fi (`Redmi-10, android-… left
  Wi-Fi`, or `2 left Wi-Fi` when the names do not fit), keeps the silent and
  lossy devices named and keeps the `UNKNOWN: ` prefix (live 80-column row:
  `UNKNOWN: 2 left Wi-Fi; iMac-Roz… silent; iPad-Roz… 85/75% loss …`). When
  healthy devices are present and no all-device tier (including the summary)
  fits, a problem-only tier drops the healthy ones and shortens names longer
  than 11 characters that contain a dash to the part before the first dash
  (`android left Wi-Fi; iMac silent; iPad 85/90% loss …; 2 min ago`, live
  2026-12-26 14:47Z) so every problem device, its loss pair and the read age
  survive together. Only
  when no all-device tier fits does it fall back to leading-device prefixes: the full-word prefixes
  naming two or more devices (descending device count) come first, then the
  shortened-name and short-problem prefixes naming two or more devices, then
  the single-device prefixes last (full wording before shortened), so one
  device's full clause never hides a second problem device that could still
  be named (live 2026-12-22 00:50Z at 80 columns: `iMac-Rozalia not
  answering …` had won over the two-device row naming `android-… left
  Wi-Fi`, the fact that made the line UNKNOWN). A burst-dead device whose spaced
  pass answered is never shortened to `silent` or `no reply` in any tier: the
  compact and short tiers name it `burst dead, spaced N% loss` (short:
  `burst-dead spaced N% loss`) and the bare tier names the loss alone (`N% loss`,
  or `burst-dead` when no loss figure is recorded) — live 2026-12-15 10:02Z the
  192-column compact row said `iPad-Rozalia no reply` while the full line said
  the spaced pass answered at 54% loss. Its device heads stop at
  per-device history clauses (`silent in N runs`, `answers by UTC hour`):
  those describe past runs, and compacted as devices they would read
  `iMac-Rozalia silent`. The generic cut kept one
  silent device's 100+ char clause and hid the other devices' losses (live
  2026-12-15 00:27Z and 00:45Z at 80 columns). A silent device keeps the distinction the full
  line makes: one the router no longer lists reads `name left Wi-Fi`, one still associated
  reads `name not answering` (live 2026-12-15 16:28Z the 192-column row said only
  `Redmi-10 not answering` while the device had left the Wi-Fi, which reads as a fault on
  our side). A client that is not GREEN
  gets an indented line with that duty's own first reason, cut to one
  line at a word boundary, for at most three clients, so an UNKNOWN or RED client says why it is
  not GREEN (for example "the client could not be reached: …"). When that client is still in the
  newest recorded router read, the line instead names the fact a household can see for itself,
  cross-checked against the newest fresh per-device ping reading: a client that answered its
  latest LAN ping reads `awake, ssh not answering (on Wi-Fi at -29 dBm; LAN reply 2 min ago)`,
  while a silent one reads `may be asleep, ssh not answering (Wi-Fi -29 dBm; LAN reply 4.2 h ago)`
  with the age of its last LAN reply, because an associated device that has gone to sleep and a
  real connectivity fault produce the same `No route to host`. Without a fresh ping reading (or
  when it never answered in the retained log) it keeps the older
  `may be asleep (on Wi-Fi at -29 dBm); not answering ssh`. An
  older read (over 15 minutes) or a failed read (`ok` false) is not used for that, so a stale or
  failed listing cannot explain a live fault. Device names match the way the view matches them:
  case and punctuation do not matter. UNKNOWN when the file is missing, unreadable or over 15 minutes old.
- `RECORDED 5-MIN`: the recorded router read (one per 5 minutes): client count by band, weakest
  device by name and dBm, the age of that read and the client count over the last hour. It is the
  read that supplies the device names the live `WI-FI` line shows. When at least one client moved
  across the last six good reads but a named client's rx, tx and signal stayed identical for all six,
  the line adds `unchanged over the last 6 reads (rates and signal): <names>`. That is an observation
  only: an idle or dead device looks the same, so it is not a fault verdict. When every read of the
  last hour listed the same number of clients the count is written out (`steady at 7 clients over
  11 reads`) instead of bars: a sparkline scales each bar between the hour's lowest and highest
  count, so an unchanged count drew identical full-height bars a reader had to compare (2026-12-19).
  When the newest row is a self-limit skip it says `UNKNOWN (no new read N s ago: skipped: …;
  last good listing: <count>; read M s ago)`, with STALE on that listing past 15 minutes, or
  `no successful client listing recorded` when none exists; a real failed read says
  `last router read failed` and shows no listing.
- `OUTAGES`: each run of DOWN probes with its start and end, plus a trailing span line saying how many
  probe rows were read and how much time they cover, prefixed by a total of the DOWN time
  (`(5 DOWN runs totalling 1.9 h; over the last 1440 probes in 3.4 days (11-14 16:57Z to 11-18 02:06Z))`),
  so the span's total damage is visible without adding the episodes by hand. On a narrow pane the
  span line drops the `over the last` wording and, if needed, the probe count so the start and end
  dates stay whole (`(1 DOWN run totalling 7 min; over 3.4 days (12-18 11:49Z to 12-21 20:56Z))`)
  instead of being cut mid-date. A silence of more than 15
  minutes between two probe rows (the probe runs every 3 minutes) is listed too, as
  `NO PROBES <start> to <end> (N min): UNKNOWN, not calm`, in time order with the DOWN runs; a silence
  is never read as a calm stretch, and with one present the list no longer says `none`. A DOWN run
  shorter than one probe interval (3 minutes) is a single flaky probe and is listed but left out of the
  total; the span line names it apart (`1 DOWN run totalling 3.1 h plus 1 short DOWN flake (2 min,
  not counted)`) so the total never says one run beside two listed DOWN lines. A run still down at
  the last probe is counted up to that probe and marked `so far` (`1 DOWN run so far totalling
  5 min`), never dropped from the total. When the journal shows a containment skip of the probe units inside the
  silence, the line names it (`NO PROBES ... host paused by containment trip HH:MMZ to HH:MMZ,
  UNKNOWN not calm`): the guard held the producers back, the router and probe did not fail. A pause
  that covers only part of the silence says so (`... (7 min of 123)`), so a short trip inside a long
  hole is not read as the cause of all of it (2026-12-13: 122 min of silence, 7 min of trip record).
  A host reboot or shutdown inside the silence is named as a cause too, first on the line, when the
  system's boot records are readable (`last -x -F reboot shutdown` over the current wtmp and its
  rotated `/var/log/wtmp.<N>` archives, read at most once per ten minutes; the archives keep a
  shutdown that ended before a log rotation, e.g. the 12-27 18:04Z to 12-31 08:06Z host-off silence
  on 2027-01-01). A clean shutdown is shown as the whole time the host was off, not just the boot stamp:
  `host off 14:56Z to 16:49Z` (from the shutdown record's down and up times). Without a shutdown
  record (an unclean crash) the boot stamp is the only evidence and the line says `host rebooted at
  16:49Z` instead. Either is a cause, not a full explanation (the probes were already late before
  the host went off), and the line stays UNKNOWN. If the pause record spans all but at most two
  minutes of the silence, no separate host cause is shown: the trip can itself hold units across a
  reboot. Otherwise, a readable boot record may add the host cause beside a partial pause. An
  unreadable boot record currently adds no host cause, so the absence of such a stamp does not
  establish that no reboot occurred. A failed or timed-out journal read is
  named too (`pause check failed: journal
  unread, silence unexplained AND unchecked`), never counted as a verified "no trip logged";
  a verified no-pause verdict is remembered on disk (`network/pause-cache.json` under the site
  home), so a redraw does not ask the journal again, while a failed read is never stored.
  An empty window is a verified verdict, not a failure: journalctl exits 1 when no line matches
  (systemd prints `-- No entries --`), so that exact output counts as "no containment skip" and
  is cached like any other answered read; any other non-zero exit stays a failed check.
  The start of every outage carries the month and day
  (`11-25 18:19Z to 18:22Z`, the end only repeating the date when it falls on another day), so an outage
  read later cannot pass for today's, and a multi-day span or an outage across midnight cannot read as a few hours; an outage still in progress
  says "still down at the last probe" instead of inventing an end. When the router's recorded uptime
  steps backwards inside an outage (a reboot, read at most one 5-minute poll later), the line names it
  (`DOWN 12-12 14:26Z to 14:50Z (24 min); router restarted at 12-12 14:28Z`): the restart is the cause a
  reader looks for first, and it is a cause, not the whole story. The stamp is the read that showed the
  restart, up to one poll after it; the router's own return is that read minus its uptime. When the
  router row that showed the restart carries `boot_log`, the line adds `; boot log kept for
  diagnosis`; when it carries `boot_log_error`, it adds `; boot log could not be kept (why the
  router restarted stays UNKNOWN)`. When a probe
  was still DOWN more than ten minutes after the router was back, the line says so with that probe's
  time (`...; but a probe was still DOWN at 12-12 14:47Z, 23 min after the router was back, so the reboot
  does not explain all of it`), because the 2026-12-12 episode kept timing out on secure pages for 22
  minutes after the router had WAN up and a DHCP lease (see `network/outage-2026-12-12-1426-diagnosis.md`).
  The line also names the failing leg when sing-box's own collected log proves one: with at least
  20 dial timeouts on one outbound and at least ten times the other inside the episode, it says
  `sing-box logged N tunnel dial timeouts reaching its server (179.255.188.206) and 0 direct dial
  timeouts inside it, so tunnel dials were not reaching the server (the server or the path to it),
  not a direct-WAN failure` — the 2026-12-12 14:26-14:50Z episode reads 778 such proxy dial timeouts
  inside the probed window (854 in the log from 14:26:03Z, before the first DOWN probe) and no direct
  ones, and the new sing-box pid at 14:50Z matches the probes recovering. The tunnel
  wording never claims the server itself is down, since the ISP path to it times out the same way;
  a direct-dominated episode says the failing leg was the direct WAN instead. Mixed or few
  timeouts, timeouts outside the episode, or a missing log name nothing. When a router restart
  is inside the episode, timeouts during the restart (up to ten minutes after the router was
  back) are explained by it and are not counted; only the unexplained tail past that cutoff can
  name a leg, so a reboot episode is never told its direct WAN was fine while its probes were
  DOWN (2026-12-20 18:10-18:17Z: 355 proxy timeouts while WAN came back, no leg clause).
  A reboot outside every episode names no cause. The view reads the last 1440 probe
  rows (`rows()`), which at the current cadence is a few days, and the span line states that length.
- `WAN LINK`: the WAN device's negotiated speed and duplex from the router's own
  `/sys/class/net` files, plus how many times the cable's carrier dropped since the router booted
  and how many of those were in the last hour. The last-hour count sums the counter's
  steps between the readings inside that hour, so an old boot does not hide a fresh drop.
  A downgraded negotiation (for example 100 Mb/s) or repeated drops is the physical cause
  the page-load lines cannot name. UNKNOWN when the newest read failed, carries no
  `wan_link`, or the kernel reports no speed; during a self-limit hold (`skipped: …`) it keeps the
  last good link under UNKNOWN (`last good: eth0 1000 Mb/s, link down 2 times since boot; read 900 s
  ago`) with its own age, because the hold is not a failed measurement and the link state should
  not vanish exactly while the router is busy. A step backwards in the last hour (a reboot
  or driver reset) still counts the drops since it and reads "at least N in the last hour
  (counters reset by a reboot)", never "none". STALE past 15 minutes.
- `UPLINK RATE`: receive drops over the last hour (`uplink_rate_line()`), restarted by a reboot,
  with a trend clause against the six earlier hours and, once the router has been up an hour, the
  average since its last boot. Since 2026-12-16 it also gives the count a scale: the drops as a
  share of the WAN packets received over the hour (`N% of rx packets`, from `wan_link`'s
  `rx_packets` beside `uplink`'s `rx_dropped`), so 355 drops an hour reads at once as a rounding
  error or a real loss. The share is taken over the reads carrying both counters, from the first
  such read at or after the last reboot in the window to the last one — so a window that straddles
  the start of `rx_packets` recording, or a reboot, spans its packet-carrying reads instead of
  pairing a pre-recording or pre-reboot endpoint with a post-change one. Fewer than two carrying
  reads says `share UNKNOWN: packets not recorded` rather than assuming a small share; too few
  reads, under ten minutes of counters, or counters that did not rise say `share UNKNOWN` the
  same way. It carries the newest read's age and `STALE` past 15 minutes.
- `TCP RETRANS`: the share of the router's TCP segments that were retransmissions over the last
  hour, from the kernel's own `OutSegs`/`RetransSegs` counters in `/proc/net/snmp` (recorded as the
  row's `tcp` field). A WAN link can report zero errors while most of what TCP sends is sent again,
  so this is the number that separates "the cable is fine" from "the path is fine". The share is
  `retrans / (out + retrans)` over the counter steps between the first and last read in the hour (a
  reboot restarts the span, and so does any counter that goes backwards, e.g. after a probe change).
  The display rounds shares of 1% or more to a whole percent, but keeps two significant digits below
  1% (for example, `0.7%` stays `0.7%` rather than rounding up to `1%`). After the share it says
  whether that is usual: `about usual` or `worse than usual` against the median of the completed
  hours before it (up to six, at least three needed, else `no usual yet`), with the usual share and
  how many hours it came from. A worse hour must also be at least one point above the usual, so a
  quiet hour's noise is not an alarm; but a share at least four times the usual that stays under
  that floor reads `higher than usual but under the alarm floor` rather than `about usual`, which
  beside a number many times the usual reads as a contradiction (2026-12-15: 0.51% against a
  0.024% usual). A bare percentage cannot tell a quiet network from a rising path:
  the share sat below 0.1% for hours before it climbed past 3%. An hour counts only with reads
  across most of it and no 15-minute gap. A step between reads with more retransmissions than
  sends restarts the span, both in the hour the line shows and in the earlier hours: a
  retransmission is itself a sent segment, so that step mixes two counter scales, as the old
  positional decode did. On 2026-12-11 18-20Z every step mixed them and the line still said 53%,
  because only the earlier-hours arithmetic had the restart; now the shown hour restarts too and
  reads only the 10 minutes after the last mixed step.
  The first hours above the usual share after that fix (2026-12-11 23:43Z to 2026-12-12
  03:44Z, hourly shares 0.87% then 2.3%, 1.7%, 2.4%, 1.8%) were read against the same
  steps' other counters: 44 of the 45 steps over 1% ended with one extra 5 GHz client
  (9 clients instead of the usual 8) present, the share fell to 0.1–0.3% within one step
  of its departure at 03:44Z, and rose again for exactly its two reads at 04:48–04:53Z. The
  competing counters did not move with it: eth0 receive drops stayed at their usual
  ~355/hour, radio tx_fail/rx_crc steps were ordinary in both bands, tunnel byte volume
  was lower in the high hours than in the calm evening before, and the web probes were
  faster then (median 365 ms, no failures) than in the calm hours (993 ms). On a `worse than
  usual` hour the line now adds `coinciding with <name> present` when one recorded client name
  appears in at least 80% of that hour's reads but in at most 20% of the reads in the six hours
  before it: a coincidence recorded by the router, never a claim that the client caused the
  retransmissions, and never on a calm hour. The brief recurrence at 04:48-04:53Z (two reads,
  1.04% and 1.72%, with the same client present, and no other step over 0.5% since) is why the
  wording is generic and threshold-based rather than naming that client or episode.
  The columns are matched by header name: the `Tcp:` header's own field is column 1, and a
  positional read once recorded `InSegs`/`OutSegs` as out/retransmissions. UNKNOWN with fewer than
  two reads in the hour, under 10 minutes of counters since a reboot or reset, or counters that did
  not rise; STALE past 15 minutes.
- `HOST BUSY` reports how busy this machine was when the newest probe ran: the kernel's CPU and
  disk/IO pressure (the share of time tasks waited, from `/proc/pressure`, as in `network-probe`
  0.2.0 rows). When CPU waiting is 50% or more and the best web check took over 1.5 s, it adds
  one of `SLOW HERE: busy host, pages N ms vs M ms calm, likely this machine` or `... but pages N ms
  vs M ms calm, so not the host alone`, decided by the recorded rows: the median page time of all
  busy-host probes against the calm-host ones (at least 20 busy and 60 calm, a rise of 2x or more
  blames the host), so one slow probe beside a busy host is never enough; with too few busy probes
  the line says it cannot tell yet. A probe older than 0.2.0 carries no host reading, so the line
  says UNKNOWN for CPU rather than zero. The line shows UNKNOWN when no probe row exists yet.
- `DEVICE PING` shows each named household device's two ping shapes and loss, along with the age
  of the newest reading in `network/devices.jsonl`. `tools/device_loss_probe.py` answers the same
  question once, by hand: it pings every named device in `tools/network_devices.py` with one
  bounded shape each (30 echoes a second apart; `--count`, `--interval` and `--device` narrow it)
  and prints each device's loss and average side by side, read-only and with no address in the
  output. Four devices are named (iMac-Rozalia,
  iPad-Rozalia, Redmi-10 and android-c8555260fe2d8f99, added 2026-12-14); the other Wi-Fi
  clients (iPhone, WIN-Q6GL9FIR3QI, DZHAMALOVA-R-01, tv8cd9ff85f1ea) are not pinged — the first
  two do not answer ICMP though associated, the last two are occasional guests — but the WI-FI
  line still names all clients with signal and band. A named device's address and MAC are
  not stable either: iOS private Wi-Fi addressing rotated iPad-Rozalia on 2026-12-15 from
  192.168.8.201 / 6C:4A:85:D4:CA:1E to 192.168.8.235 / 2A:D9:79:2A:70:D3, so the old address
  answered nothing and the window read "off the Wi-Fi" while the router listed the iPad
  associated at -31 dBm. It rotated back to .201 on 2026-12-21 and to .235 / 2A:D9 again on
  2026-12-22 22:03Z (still the lease on 2026-12-24), where the stale .201 entry again read "off
  the Wi-Fi" while the router listed the iPad associated at -28 dBm. A rotated identity looks
  exactly like a device that left; re-read
  the current lease and association (`ssh router 'cat /tmp/dhcp.leases; iwinfo ra0
  assoclist'`) when a device reads absent for long. Since 2027-01-01 the ping itself follows
  the router's lease: `lease_address` in `tools/network_devices.py` takes the lease whose
  hostname matches the device from the newest fresh router read, and tries that address first
  (still gated by the neighbour table), so a rotated address is followed without an edit. The
  listed address and MAC in `tools/network_devices.py` are the fallback when the router read is
  stale or no lease matches the hostname; update that entry then. The Wi-Fi association check
  (2026-12-24) also matches the router's shorter lease hostname against the first word of the
  household label (lease `iPad`, label `iPad-Rozalia`), so a private-MAC rotation still reads
  ASSOCIATED. A device whose router lease changed address within the last day also gets a
  clause on its own row, `moved to a new address at HH:MMZ` (`devices_line` and
  `lease_move_text` in `tools/network_view.py`, from 2027-01-01 22:35Z; it was first put in
  the DEVICE PING trend appendix, which the 192-column pane cuts, so from 2027-01-01 23:35Z
  it rides the device clause and the compact row reattaches it when room remains). It names
  the device and when, never the addresses; it stays silent when the address never changed,
  when fewer than two leases were read, or when the reads failed. On a 192-column pane it is
  shown beside every device's latency and loss; a narrower pane drops the move note before it
  shortens devices to bare names. Each run sends twenty echoes back to back
  (the burst, raised from five on 2026-12-15: a five-echo burst on a lossy link read
  100% loss whenever all five landed in a drop spell — iPad-Rozalia had burst
  ok=False in 56 of the last 60 runs while its spaced pass answered every time, and
  three bursts seconds apart read 100%, 0%, 0% loss; at twenty echoes a silent burst
  is evidence, and a partial burst reports its loss% and stays usable; the detector
  verdict is unchanged) and then forty more, one every quarter second
  (the spaced pass, whose average is the latency the device actually lives on), with the four
  devices pinged in parallel under a 45 s deadline so one silent device cannot stretch the run.
  The echoes go from an unprivileged ICMP socket inside the producer process (`network_boundary.icmp_echo`),
  not the `ping` binary: `ping` calls `setuid()` and becomes non-dumpable, which made the fail-closed
  drift-across-sites probe read the whole producer unit as unreadable during every ping pass (2026-12-26).
  The two are printed apart and never averaged together, because on this LAN they disagree:
  measured on 2026-11-30, when the burst was still five, five back-to-back echoes averaged 172 ms while 200 spaced ones from
  the same device ran at a 0.9 ms median, since five echoes a second apart can land on one of
  the link's rare multi-hundred-millisecond spikes. Silent devices are printed first, then the
  healthy heads, then the trends: with four heads the pane cut keeps leading clauses, so a
per-device trend must not push another device's reading off the line. Both passes' loss
counts: when the spaced pass's loss differs from the burst's, the line names each
(`0% loss burst, 7% loss spaced out` — live 2026-12-13, where a bare `0% loss` hid the spaced
drops); an equal non-zero loss names both too (`20% loss burst, 20% loss spaced out`), since a
bare `N% loss` would let a reader attribute the drops to either pass. Only the healthy equal
0%/0% stays as the bare `N% loss`. A spaced pass that did not answer is UNKNOWN on the line
in a usable burst reading (`steady pass no steady pass (UNKNOWN)`, `steady pass steady pass
unreadable (UNKNOWN)` in the window), never a fast average. When the burst also failed and the
spaced pass carries no figures at all, the spaced verdict is `no reply`.
When both passes got no reply, one bounded TCP connect to a closed port (port 9, 2 s timeout)
decides whether the device is dead or only drops ICMP: a refusal is a real answer from the
device's own stack, a timeout is no evidence. On a refusal the row records `tcp_alive: true` and
the line reads `reachable, but not answering ICMP` instead of `no reply` (live 2026-12-15,
iPad-Rozalia: ARP answered and TCP refused in 0.1 s while 81% of 60 spaced echoes were lost,
against 0% for the iMac in the same minute). The device stays UNKNOWN: it is reachable, and the
ping that would show its loss never came back. A timeout leaves the row exactly as before.
A device counts as answered when either pass measured a reply: a usable burst, or a usable
spaced pass (a recorded spaced average with loss under 100%) whatever the burst did. When the
burst got no reply but the spaced pass answered, the line names that instead of silence —
`burst pass got no reply, spaced pass answered (74% loss spaced out)` (live 2026-12-15,
iPad-Rozalia: burst 100% loss, spaced pass answered at 74% loss) — and the device is still
UNKNOWN, because the burst failed; it is answered badly, not silent. That either-pass rule
feeds the silence runs and their durations, the history phrase, `last answered` in the
`network-device-reach` reason, and the `answers by UTC hour` strip. A burst failure with a
usable spaced pass does not get the `associated but silent` / `not answering since` duration:
the line says `still on Wi-Fi` when associated, and no silence is claimed.
A device that lost any echo on either pass also carries its router place, band and signal
(`(2.4 GHz -24 dBm from router)`): the same newest router read that decides association, and
`(band UNKNOWN: no fresh router read)` when there is none. Signal alone does not explain loss
(iPad-Rozalia sat at -24 dBm, strong, while losing most echoes on 2026-12-15), but the band
can: a device alone on 5 GHz and one sharing the crowded 2.4 GHz radio are different stories.
The band is not assumed to be the cause, though: on 2026-12-19 the iPad lost 45-85% on 2.4 GHz
at -30 dBm while the two other 2.4 GHz clients answered clean in every lossy run, so the peer
clause below names the device when its same-band neighbours are clean.
A healthy device gets no band clause, so its head stays short enough for all four names.
Any answered device carries its 24 h median spaced loss when the day holds at least
20 answered spaced passes and the median is 5% or more (`60% median spaced loss over 24 h`),
including on a clean 0% pass: live 2026-12-27 the iPad alternated 70% and 0% passes and read
`0% loss` between them; the median is what says the condition is day-long, not a moment.
The narrow tier keeps it as `N%/24h` in place of an empty current figure (`iPad-Rozalia 70%
loss/24h`). When the device is in the intermittent echo-loss state (6 of the newest 12 spaced
reads at or above 50%, the same measure as the reach signal `attention:` clause), the compact
row shows `lossy K/W` (e.g. `iPad lossy 6/12`) even on a clean pass. A healthy-median device
gets no such token; the compact 192-column tier keeps it as `med N%/24h` beside the labelled
loss pair. When the labelled pair with full names and the median
overflows the 192-column row, the compact tier drops the median and shortens long device names
(`android-…`) before it would leave the pair unlabeled: live 2026-12-18 02:36Z four devices with
bands and a median fell back to `0/2% loss`; the pane now keeps `0% burst/2% spaced loss` and
`85% burst/75% spaced loss` in the same width.
A lossy device also carries a peer clause when the last day holds at least 20 lossy runs of it
and at least 5 answered readings from devices on the same band in those same runs:
`same-band peers clean in the same runs (N reads, worst M%): the device, not the band`
(live 2026-12-19, iPad-Rozalia: 45-85% loss on 2.4 GHz at -30 dBm while the other 2.4 GHz
clients answered clean in all 546 lossy runs, worst 5%). One same-band peer losing 30% or more
in any of those runs stops the claim: a band-wide moment must never be called a device problem.
The clause rides the wide row. In the compact tiers it shortens to `peers clean` and is
listed directly before the tier that would otherwise carry the 24 h median (the peer
statement answers the band figure beside it); each peer variant precedes its peerless
twin because the tiers are first-fit, so a shorter peerless tier listed earlier would
always win and the peer evidence would never reach the pane.
The `network-device-reach` duty reason also carries an `attention:` clause when a device is losing
  echoes day- or week-long: `attention: <name> N% median spaced loss over M readings over the last 7
  h (or in an open loss session since at least HH:MMZ) while others answer (<peer figures>): the
  device drops echoes, not the network`. The median needs at least 12 readings and a 70% floor. A
  younger open session is named with its own 6-reading floor. A device that alternates clean and
  high-loss passes (live 2026-12-27 iPad: 70-85% spaced loss in 6 of its last 12 reads over 36 min
  while the 7 h median was 0 and one clean pass kept resetting the session) is named by a third
  measure: at least 6 of the newest 12 usable spaced reads at or above the 50% floor (half
  the echoes lost; a 50-69% pass must not clear an otherwise 70%+ oscillating stretch),
  reported as `in 6 of the last 12 spaced reads over 36 min`; a full 12-read clean window
  clears it. When a
  same-band peer also loses at least 30%, the clause says a shared band or uplink instead; silent
  devices get no clause.
In the 192-column compact row the band survives as `2.4GHz-24dBm` while the wordier figures go.
A narrower pane drops the band, then the millisecond values, before giving up the labels: the
labelled pair with all four names, the read age and `(trend cut)` fits from about 137 columns.
Below that (down to the 120-column row cut) the short unlabeled pair stays, because otherwise
every device name, both losses and the age cannot all fit; at 120 columns the four names, both
losses and the age still show.

The line shows UNKNOWN when a device did not answer on either pass or its result is unreadable, and names
the affected device.
  When the reading's neighbour state is `FAILED` or `INCOMPLETE`, ARP itself got no answer, so
  the line says
  `not answering the LAN (no ARP answer)`: the device is asleep or firewalled, not a fault on the
  router side. When the newest successful router read does not list that device as a client, it has
  left the Wi-Fi, and the line says `off the Wi-Fi (not listed by the router) and not answering the
  LAN` instead: absent from Wi-Fi must not read the same as a powered-on device that
  dropped ARP. A poll the router skipped for its own load limit (`ok: false`, no client list)
  does not count as a read: the listing just before it still decides, and its age is measured
  from its own timestamp. A device that is still associated on Wi-Fi also gets
  `still on Wi-Fi` on the same line. When that device's own rx/tx rates have not
  moved over the last six good reads — a one-step dBm wobble does not reset them,
  and no other client needs to have moved — it gets
  `(associated since HH:MMZ, N min; counters unchanged, sleep or dead link)`. Unchanged rates cannot
  separate a sleeping device from a dead link, so that case stays neutral. An
  associated silent device whose own rates have not been seen frozen gets
  `(associated but silent since HH:MMZ, N min; sleep or dead link unknown)`. The "sleeping device,
  not a network fault" verdict is never shown: no line claims "not a network
  fault" without evidence the counters are moving. The silence duration rides
  that head clause (`since HH:MMZ` plus how long, in the frozen and the
  unfrozen forms alike, and `not answering since HH:MMZ` when the device is not
  associated), because the history clause below is the first thing the pane cut
  drops: live 2026-12-13 the window showed a silent iMac with no duration while
  the signal named when it last answered. A silence that began before today's
  UTC date reads `since MM-DD HH:MMZ` (the compact row keeps the same dated stamp
  when it keeps the start time), so a device gone since yesterday cannot read as
  one that just dropped today. For a device whose newest router read reports it absent from
  Wi-Fi (`wifi: ABSENT`), the duration instead anchors at the last sample where it was not
  absent (`device_last_on_wifi`), so a measurement gap in the log does not under-report how
  long it has been gone; when the retained rows never show the device on Wi-Fi, or the device
  is associated but silent, the duration is the still-open failed run's start (consecutive
  failed samples, a gap over 15 minutes ends the run unmeasured, a run whose last failed
  sample is older than that is no longer known to be open), and it is omitted when no such
  run is known. When the pane cuts this long
  line it cuts at a whole clause boundary and keeps the read age, never
  mid-parenthesis. Loss rides that first clause, before either trend clause: because the
  pane cuts at whole `;` clauses, a loss printed after the trends was cut away on the live
  pane (2026-12-12 21:25Z), so any cut that keeps the first clause keeps the loss with it.
  A missing or unreadable per-device ping reading, one stamped more than five seconds in the
  future, or one older than 15 minutes also shows UNKNOWN. Ping readings older than 15 minutes are marked STALE.
  (The Wi-Fi verdict beside it comes from the router read, whose own future bound is wider; see below.)

  A router read a few seconds ahead of the window's own clock still counts: the producer
  stamps the row when its ssh read finishes, so a run that started just before the window's
  `now` can land slightly after it (live 2026-12-15 13:11Z, every device briefly UNKNOWN for
  that one run). Only a read more than 15 minutes in the future is not trusted, since then
  the clock, not the read, is what is wrong.
  A device that failed to answer in consecutive samples during the last 24 hours also gets
  a history phrase on the same line. A gap of more than 15 minutes between two samples was
  not measured, so it ends a run rather than extending it, e.g. `iMac-Rozalia silent in 1
  run over the last 24 h (longest 3.2 h, last ended HH:MMZ)`. Start and end times on an
  earlier UTC day carry `MM-DD` like the head clause (`last ended 12-19 15:23Z`). A run that
  is still silent at the newest sample says `still running since HH:MMZ` (or the dated form)
  with the open run's real start instead of an end time, even when that start is older than
  the 24 h window (otherwise the clock would name the moving window edge), so an ongoing
  silence cannot read as one that already ended.
  A run whose newest failed sample the router reports absent from Wi-Fi (`wifi: ABSENT`) reads
  `1 off the Wi-Fi` instead of the unexplained `with no containment trip logged, UNKNOWN not calm`
  wording, because the departure explains the silence (live 2026-12-19: iPad-Rozalia left the Wi-Fi
  after two associated failures and the history read as an unexplained silence). A run whose newest
  sample is still associated, or has no router listing, keeps the unexplained wording.
  The phrase is shown beside the verdict and does not change it: a device that answers again still reads
  as answering. The five-minute
  `network-device-reach` duty (`checks/network-care.py`, subcommand `devices`) logs the same problems
  and lets its last GREEN expire 15 minutes after the last usable observation. Its reason carries the
  history too, on both branches: GREEN appends `history: …` for every device with a silent run in the
  last 24 h, and UNKNOWN appends it for each silent device after the last-answered phrase — since
  2026-12-15, so one answered ping inside a two-hour silence (silent 22:41–00:42Z, one ok ping, silent
  again) cannot read as just-answered from that tail alone. The phrase never changes the verdict.

  When those runs follow a daily rhythm the history phrase says so: `looks asleep (answers
  04 to 21Z)` beside the run history, in the window and in the duty's reason. It is added only
  when a contiguous band of hours answered at least 90% of their readings, at least 8
  readings per hour, and at least two clearly-off hours (at least 8 readings each, the band's
  two edges excluded since those are the wake and sleep transitions — one off hour alone is
  one bad hour, not a rhythm) answered at most 10% taken together: a lossy device is never
  called asleep. The usual hours are learned from complete UTC days before today (up to 7
  days); the rolling last 24 hours are used only when no earlier day has enough readings. The
  producer keeps `(SLEEP_LOOKBACK_DAYS + 1)` days of `network/devices.jsonl` (`KEEP_S`, 8
  days) so those complete days are actually present; it kept only 2 days until 2026-12-21,
  which pruned the history to one complete day and made the phrase vanish for iMac-Rozalia. A
  rolling window would rewrite the usual 04Z wake to 07Z, 08Z, 09Z as a silent morning
  passes (live iMac-Rozalia 2026-12-16), always calling the silence normal sleep. While the
  newest sample is still failing inside the usual awake band, the phrase adds `; silent at
  08Z past its usual wake hour`. The phrase never changes the verdict; only the words
  change, so four runs of one night's sleep read as a sleep pattern rather than four faults,
  and a missed morning reads as a device past its usual wake hour rather than calm sleep.

  When a device has at least three answered spaced passes in the last hour, the line adds
  `spaced trend` beside the newest average: those averages as a sparkline, how many readings in
  the drawn run answered (`6 of the last 19 readings`) and the largest of them (`max 21 ms`), so a
  reader can judge "was it worse than usual?" without a threshold. Readings whose spaced pass did
  not answer count as readings without the answer, not as fast ones. A producer gap longer than
  15 minutes starts the trend over: only the run after the latest such gap is drawn (the newest
  run, not the oldest one), and the readings before it are left out rather than joined to it as
  one series. Below three
  answered readings no trend is drawn at all and the newest number stands alone, because two
  samples are not a baseline. With at least twenty answered spaced passes in the last day the
  line also adds `day trend`: a sparkline of the whole day, the day's typical (median of the
  earlier readings, recent ones left out so a spike cannot inflate it), the recent median, and
  whether that is `about usual` / `slower than usual` / `much slower than usual` against the
  typical, with the span named. A producer gap longer than a day does not join two days into
  one series, and below twenty answered readings no day trend is drawn.
- `router (LAN)` (in the reachability table): the newest probe's latency, loss and jitter beside a
  sparkline, then the worst packet loss across all loaded probe rows. That worst spans the whole
  loaded window, not the 40 probes in the sparkline next to it, so the line names its span
  (`worst loss 0% (over 3.4 days)`); a loss blip outside the sparkline stays visible and is dated
  by that span instead of reading as a fresh problem. UNKNOWN when no loaded row measured loss.
- `DNS lookup`: the home resolver's time for a fresh lookup in the newest probe, with a sparkline.
  The note on the line matters: the probe's curl `%{time_connect}` (the `connect_ms` that "WHERE
  TIME GOES" prints below) counts name lookup as well as the TCP connect, while this is one separate
  lookup of another name. A cached answer can make that part of a connect far quicker, so
  "reaching the site 41 ms" under "DNS lookup 102 ms" is not a contradiction. UNKNOWN when the
  newest probe carries no lookup time.
  When the newest lookup is at least 1.5x the median of the earlier loaded rows (the newest five
  left out, at least 60 earlier rows), the line adds the multiple and that usual figure, for example
  `5.4x usual 70 ms`. The absolute SLOW verdict only names a lookup over 500 ms, while the cold
  lookup sat at ~380 ms (about 5x the ~70 ms usual) for minutes on 2026-12-10 and ~366 ms for
  three hours on 12-09; the relative note makes those visible. It is descriptive: it says the
  resolver leg is slower than its own usual, not why. The line keeps its own 172-column budget
  (inside the 192-column pane): the explanation shortens (and then the sparkline) before the
  note is ever dropped.
- `WHERE TIME GOES`: of the page-load time just above, three disjoint phases that add up to it for
  the newest probe only: reaching the site (`time_connect`), the secure handshake
  (`time_appconnect` minus `time_connect`), and the rest of the page (`time_total` minus
  `time_appconnect`). curl reports all three as cumulative checkpoints from the start of the
  request, so printing them raw would double count the connect and leave the figures short of the
  page total. When the newest probe carries curl's name lookup (`lookup_ms`, `time_namelookup`),
  the reaching-the-site figure also names that lookup as "(name lookup N ms of it)": the lookup is
  inside the connect, not a fourth phase. Rows without the field show no such clause.
  Reading the split: the router's sing-box sends every foreign address (all but `.ru`, `.su` and
  private addresses) through one proxy outbound, so gstatic and cloudflare take the same path. A
  connect of about 2 ms is the local tunnel stack answering, not the web server. A slow handshake
  that moves from one host to the other between probes is therefore variance on that one proxy
  leg, not a routing split between hosts. Both hosts slow in one row means the shared leg was slow
  right then; one host slow alone means that single request was slow.
  Where a big reconnect really goes (measured 2026-12-09 on the retained rows and live repeats): a
  connect over 300 ms usually IS the first name lookup, which curl counts inside the connect
  (lookup 290-370 ms of a 370 ms connect in the 12-09 rows; the lookup is the tunneled resolver's
  leg). Rarely it is the TCP path itself: about 70 connects in 3.6 days over 300 ms with no lookup
  to explain them (up to 7.3 s on 11-26). With a cached name the connect is 1-2 ms whether or not
  the handshake that follows is slow.
  Where the handshake's extra time sits (measured 2026-12-09 with source-bound
  curl on the router, so "direct" means eth0 and needs no routing-rule change):
  the handshake to 1.1.1.1 has a ~0.12 s median direct and a ~0.92 s median
  through the tunnel. The proxy endpoint 144.225.67.36 answers a direct TLS
  handshake in ~0.83 s itself, so the tunnel figure is about that plus the
  direct one; ping to it loses nothing, and twenty endpoint handshakes
  retransmitted one segment of about 2600 (2026-12-10), so loss is not the cause.
  Path round-trip time (RTT; how long a packet takes to go to the endpoint and
  back) is not zero, but it has moved a lot and the old figure is not the
  current path: ping from the router on eth0 averages ~26 ms to 1.1.1.1 and to
  the endpoint (5 packets each, 0% loss, 2026-12-23 19:46Z; ~43 ms to
  8.8.8.8), against ~199 ms measured the same way on 2026-12-10 and 202 ms on
  2026-12-11. So a plain connect takes one RTT and a TLS round trip of the
  endpoint's answer another, at whatever the path is when it is measured.
  Through the tunnel the
  connect still returns in 2 ms because sing-box answers the first TCP
  connection packet (the SYN) locally, and ping via tun0 (~1 ms) measures
  sing-box, not the path, so neither short figure says the path is short.
  A control shows the same thing: ping via tun0 to 198.51.100.7 (a TEST-NET
  address that cannot be on the internet) also loses nothing at ~0.8 ms, while
  the same ping bound to eth0 loses everything. The "~1 ms ping" to the
  endpoint is the tun0 figure, not the path. That points at the endpoint's TLS
  answer, not at a per-packet tunnel penalty. The outer
  connections churn rather than pool: the vless outbound sets no multiplexing
  (router config, read 2026-12-10), so each inner connection needs its own outer
  one, and while requests ran the established count to the endpoint moved
  192->206->198->200 with 4-17 new source ports per few seconds (also household
  traffic, so a single request cannot be attributed). An earlier note read a
  steady total as proof of pooling; a steady total with equal creates and closes
  does not prove that. Small samples; the endpoint figure may follow REALITY's
  decoy fallback.
  It also gives the handshake's usual median from up to 10,000 retained probe rows (about 25
  days at the current cadence), excluding the newest 60 measured handshakes so the current slowdown
  cannot set its own reference. The displayed span names the baseline rows actually used; the other
  network trends remain on their shorter loaded window. When both have at least `PHASE_BASELINE_MIN`
  rows, it also gives medians for overnight (00:00–05:59) and the busier afternoon/evening hours
  (16:00–20:59). The daypart medians help distinguish a time-of-day pattern from the all-hours
  reference; they are descriptive and do not identify a cause. Each daypart omits its newest 60
  measured handshakes when enough earlier samples remain. The line says where
  the time went, not why:
  household traffic and the ISP's evening peak look the same from here. Probe cadence does not
  vary by time of day: the thin evening counts in the eight-day log come from a partial first day
  and the host reboot of 2026-11-10 (boot ended 18:15Z, next probe 19:54Z), not evening load, and
  at the current 180 s timer period every clock hour carries 17–19 probes. UNKNOWN when the newest
  probe is stale or did not carry all three checkpoints.
  When one host's handshake is at least `PHASE_SPLIT_RATIO` (2x) the other's and at least
  `PHASE_SPLIT_MS` (200 ms) apart, a second indented line names both hosts and the slower one.
  The printed figure is still the mean of the two, so a 710 ms handshake built from gstatic 229 ms
  and cloudflare 1192 ms is explained instead of looking like a general secure-setup problem.
  One host failing to answer is not a divergence: it leaves one sample, with no second line.
  When the headline flags a sustained slowdown, a second indented line names the phase that accounts
  for it, using the same ten-probe window and day baseline as `USUAL` (for example `slowdown is in
  the secure handshake: last 10 probes (31 min) 375 ms vs typical 222 ms (21 h of samples)`). The span
  after the typical names the phase-measured baseline rows, which leave out the newest 60 good samples,
  not all baseline rows, the recent window or the whole loaded day: phase support can be sparse, so the
  web baseline's span would overstate what the typical actually used. This matters because the
  three figures above are the newest probe only: it can be back to normal while the median stays
  slow, and the two lines would otherwise disagree. A phase is named only when it adds at least half
  the extra time and at least 20 ms; when the increase is spread across phases, no line is printed
  rather than a guess. On 2026-11-18 the handshake added 154 of the 178 ms extra (recent median
  375 ms against a 221 ms baseline), and every sliding slowdown window in the last 1440 probes was
  handshake-led; the reply phase stayed near its usual 71 ms (10th–90th percentile 67–83 ms), so
  it needs no standing explanation.
  The comparison uses only probes where one host reported all three checkpoints, so the extra time
  and the three phases come from the same rows and stay additive. When fewer than half the recent
  window, or fewer than `PHASE_BASELINE_MIN` baseline rows, have those checkpoints, the line says
  `slowdown phase UNKNOWN (phases measured on N of M recent probes, K baseline rows)` instead: a
  median from one probe must not be printed as a ten-probe median. With partial but adequate support
  the line names the measured count and the span of those rows, for example `5 of last 10 probes
  (14 min) measured`: the minutes come from the five phase-measured probes, not all ten web-good
  probes that supplied the web median.
  On a narrow pane (below 120 columns) that whole section is cut first, so while a slowdown is
  flagged the view prints one short `SLOW PHASE` row instead: the same phase and support test,
  reduced to the label and both medians (`SLOW PHASE    secure handshake: 375 ms vs usual 220`),
  or `phase UNKNOWN` when the checkpoints are too sparse. It is a reading, not trend commentary,
  so the fitting spares it while the surrounding trend rows go. Wide panes do not get it: there
  the full line above already names the phase and its baseline span.
  When the newest handshake is at least twice the direct WAN figure (`DIRECT_HANDSHAKE_MS`, 200 ms,
  the upper of `DIRECT_HANDSHAKE_LO_MS`-`DIRECT_HANDSHAKE_MS` = 90-200 ms, the dated
  2026-12-09/11 range measured from the router with source-bound curl on eth0 to ordinary
  hosts), one more indented line names the live direct handshake and the exit endpoint's own direct
  handshake: `direct 141 ms (gstatic, 20 min ago); the exit endpoint's own handshake, measured
  20 min ago, was 790 ms, so the endpoint is the slow leg`. The dated range now only sets the
  "clearly slower" threshold; the live figure comes from the newest batch of
  `network/direct-handshake.jsonl` (`at`, `host`, `from`, `handshake_ms`), which the
  `network-endpoint-rtt` producer writes every 2 h in the same read-only router pass as the
  endpoint measurements, taking one bounded `curl --interface eth0` handshake to each of
  `www.gstatic.com` and `www.cloudflare.com` (the same ordinary sites the tunnel probe uses). The
  line prints the median of the hosts that answered in that newest batch (one host by name, more
  as `N hosts`) with its age; a host that did not answer is left out of the figure, and a missing,
  stale (older than 2.5 h) or all-unanswered batch prints `direct UNKNOWN (no reading in 2.5 h)`,
  never the old range as if it were today's path. The endpoint figure
  comes from the `network-endpoint-rtt`
  producer, which every 2 h measures the endpoint's direct TLS handshake outside the tunnel from
  router eth0 (`curl --interface eth0` to the sing-box `server_name`, stored as `handshake_ms` in
  `network/endpoint-rtt.jsonl`). The usual figure beside it is the median of earlier same-target
  handshake reads in that log (`usually 767 ms; 29 reads`), so the reader can tell an endpoint that
  is always this slow from one that just became slow; a rotated-out address's reads do not set it,
  and fewer than `ENDPOINT_USUAL_MIN` (3) earlier reads names no usual. The slow-leg conclusion is
  printed only when that newest reading is at least twice the direct path; a newest handshake under
  that mark beside a slow page handshake reads `so not the slow leg now` instead, because the usual
  alone must not blame an endpoint that is fast right now. The first manual
  measurement was 0.73-0.84 s on 2026-12-15 while
  plain HTTP through the tunnel (no site TLS at all) still waited ~1 s for its first byte against
  0.017 s direct, so sing-box is not what the handshake waits on; it separates an endpoint problem
  from an ISP one, which the measured number alone cannot. The clause prints the age of the newest
  measured value and reads `UNKNOWN (last measured N h ago at M ms)` when that reading is older
  than the 2.5 h endpoint freshness bound, or `UNKNOWN (not measured outside the tunnel)` when no
  handshake value exists.
- `SLOW SINCE`: since when the secure handshake has stayed above 600 ms
  (`SLOW_HANDSHAKE_MS`), counted in whole UTC hours. It walks back from the
  newest hour while each hour's median stays slow; an hour with fewer than three
  measured rows is UNKNOWN and ends the run, so the start is then only
  `at least`, and the start of the retained probe history also ends it (the
  window passes the full `PHASE_HISTORY_ROWS` history, about 25 days, the
  same rows the handshake baseline uses; the 1440-row trend slice understated
  a run the longer history showed: 82 h vs 164 h on 2026-12-24 08:12Z). When the newest
  hour is not slow it says `not slow in the newest hour (median N ms)`; with no
  measured rows it says UNKNOWN, and a newest hour that is still below the
  three-row minimum says it is still filling
  (`newest hour 21:00Z still filling: 2 of 3 handshake rows so far; expected this early in the hour`),
  because probes land every ~3.4 minutes and every hour starts that way. When a
  probe silence longer than 15 minutes (`PROBE_GAP_S`) sits just before that
  start, the line names the gap (`no probes 11-29 07:16Z–11:09Z`) and what the
  earlier measured hours showed — `earlier slow too`, `earlier not slow` or
  `earlier UNKNOWN`. When the hours before the gap were also slow, the line
  names the longer run across the gap too
  (`57 h across the gap since 11-28 05:00Z`), so a resume after a silence does
  not read as a fresh onset. That hour count adds only the measured slow hours
  on both sides of the gap; the unmeasured silence is not counted as slow. A
  long line continues on an indented row under `SLOW SINCE` rather than wrapping
  at the pane edge. The resume time is not the onset: a gap must not be read as
  a fresh start of the slowdown.
- `USUAL`: is the web slower than usual? The recent figure is the **median of the last ten web
  samples**, and the line names that window — `last 10 probes (31 min)` — because at the current
  cadence it covers about half an hour, not the instant: the `gstatic.com` and `cloudflare.com`
  lines above show the newest probe only, and two different numbers both labelled as "now" made
  the pane look self-contradictory (on 2026-11-18 09:36Z the newest probe read 371 ms while the
  half-hour median read 664 ms). The
  typical is phase matched: during the busy hours (16–20 UTC, where pages run structurally
  elevated — on the 2026-11-20 17:20Z loaded window the 16/17/18h web medians were 609/671/562 ms
  against about 350 ms overnight) it is the median of the retained busy-hour samples with the newest
  60 of them left out, then the median of each clock hour's own median (hours with at least three
  samples; at least three such hours, else the plain pooled median), labelled `of evenings`, so an
  ordinary peak hour no longer reads `slower than
  usual` against a baseline biased low by the quiet hours, and one hour sampled far more often
  (a busy hour whose slow probes mostly succeed while others fail) cannot set it alone; the
  headline then says `for the evening`.
  Outside those hours,
  or without enough evening samples, it is the median of the last day's samples with the last
  `USUAL_EXCLUDE` (60) samples left out, labelled `of samples`, so a spike cannot inflate its own
  baseline; fewer than `USUAL_MIN_SAMPLES` (120) samples is UNKNOWN. `about usual` below 1.25×,
  `slower than usual` below 2×, `much slower than usual` at 2× or more; `STALE` past 15 minutes.
  The trend
  sparkline buckets the whole loaded day into `USUAL_BUCKETS` (40) means and is labelled `trend 24 h`
  at the line: the header's "last 40 probes" is only a default, and says wider windows are labelled.
  Without that label a day-long ramp read as a two-hour ramp.
  A bucket with no answered check draws as `·` rather than being skipped, so a dead
  stretch keeps its place on the trend instead of closing up and looking continuous.
  The span after the comparison names the baseline's own sample window (about `21 h of samples` at
  the current cadence), not the duration of the slowdown — the headline above already says how long
  that lasted; a bare "over 24 h" read here as a day-long slowdown that contradicted it. The
  `trend 24 h` label still names the whole loaded day, a wider window than the baseline.
  Spans of two days or more are written in days with two decimals (`24.34 d`), so a long baseline
  is not rounded to a coarse day count; spans under two days stay in whole hours (`21 h`).
- `SPIKES`: how many of the same last ten web probes took over 1 s (`SPIKE_WEB_MS`). A median
  hides intermittent spikes, so this row names the count beside `USUAL`, on its own line because
  `USUAL` is already at the pane width. It counts the web samples in the window even when the
  `USUAL` baseline is too thin, and reads `UNKNOWN` only when there are no web samples at all.
  It is a count, not a verdict: it does not turn the headline into a warning.
- `WI-FI`: the live listing, one read a minute: client count per band and the weakest client with
  its dBm, its band and the name the household knows it by when the recorded read has that client;
  a device that only just joined shows as its dBm until the next recorded read names it. When any
  device is below -75 dBm (the threshold is printed beside the line), the line names every weak
  device on its own band instead of hiding the others behind one global minimum; at most three are
  named and any remainder counted. `WEAK SIGNAL` marks that state. When the names would run past the
  pane's width, the rest continues on an indented row below rather than wrapping over the frame's
  title; nothing is truncated. The listing is read over ssh and nothing is written; the MAC the
  router prints is mapped to the same short hash the router row stores and never shown. A band the
  listing did not show (its radio gave nothing) is named `UNKNOWN` there, so a silent 5 GHz radio
  is not read as "0 clients on 5 GHz". During a router self-limit hold the line does not run another
  listing pass: it shows the last good recorded clients, says `live listing held while router is
  busy`, and gives that recorded read's age. No recorded listing means UNKNOWN, not a cached calm
  line. The hold ends automatically when the producer's 15-minute cooldown ends.
- `WI-FI RADIO`: each known radio's channel and frequency from the read-only router pass, with the
  age of the reading; UNKNOWN when the sub-reading is absent, STALE past 15 minutes. The router has
  one access point per band (`ra0` on 2.4 GHz, `rax0` on 5 GHz), so a band the newest read does not
  carry is named `UNKNOWN (missing from the newest read)` instead of quietly leaving a one-band
  line; the same gap turns `network-wifi` UNKNOWN. On a pane below 120 columns the row has its own
  shortener (`_wifi_radio_one_row`): both bands' channels/UNKNOWN come before noise and age, and it
  drops the parenthetical frequencies, then shortens shared noise to `noise N dBm`, then shortens
  `2.4 GHz ch 4` to `2.4 ch 4` before it will drop a band. Live 2026-12-17 17:11Z at 80 columns the
  generic cut had kept only `2.4 GHz ch 4 (2.427 GHz) …; read 128 s ago`, hiding the 5 GHz channel;
  it now reads `2.4 GHz ch 4; 5 GHz ch 40; noise -54 dBm; read 128 s ago`. `STALE` is kept beside
  the age as on every shortened row.
  The noise floor is the router driver's **one** figure for every radio, not a per-band
  measurement: `iwinfo` and `/proc/net/wireless` print the same value for `ra0`, `ra1`, `rax0`,
  `rax1` and `apcli0`, and all 405 stored reads on 2026-12-15 carried an identical value on both
  bands. So the row names it once, after the bands, as `noise N dBm on every radio (the driver's
  one figure, not per band)`; two inline per-band clauses would read as two measurements and could
  make a reader blame a band's own noise for its garbled frames. Only when the two bands report
  different numbers does each band keep its own `noise N dBm` beside it.
  How crowded the channel is comes from the router's own survey (`iwpriv <radio> get_site_survey`):
  the read emits the survey's channel histogram per band, and the row counts both the access points
  on our channel and those whose primary channel shares our radio's spectrum: `2.4 GHz 31 APs
  overlap ch 13 (23 on ch 13)` for a 20 MHz 2.4 GHz channel (neighbours up to three channels away
  share it), and `5 GHz 6 APs overlap its 80 MHz channel (3 on ch 48)` for an 80 MHz radio on
  ch 48 (APs whose primary is ch 36, 40 or 44 share the block). The width comes from the same `iwinfo`
  line's `HT Mode`; a read whose width is missing shows the same-channel count only (overlap
  UNKNOWN, never a guess). This is the population the CRC counter also receives frames from, so it
  is the number to read beside a high `received frames with errors` share; it does not prove which network caused
  a garbled frame, and our own AP may be counted among them. A band whose survey yielded nothing
  reads `neighbours UNKNOWN` (never 0), and `network-wifi` turns UNKNOWN when the survey carries
  no count for a band.
- `WI-FI QUALITY`: one line per radio — the share of transmit attempts that failed over the last
  hour (the difference between two recorded counter reads, at least 10 minutes apart) with its
  usual comparison, the share that failed since the router booted as the trailing context, and
  the driver's receive-with-errors share over the last hour from the same reads (`received frames
  with errors N% last hour (N/s rejected)`, or UNKNOWN when the driver printed no rx counters or a reboot restarted
  them). The share is a ratio and moves with how much good traffic the band carries: over 249
  ten-minute buckets it tracked the received-frames rate (r = -0.69; median share 74% under 38
  good frames/s against 12% over 152), so the rejected rate rides beside it and a high share at
  little traffic reads as that, not as a worse band
  (`network/wifi-crc-volume-2026-12-19.md`). The transmit attempts the failed share divides ride
  beside it as `N sends/s` (attempts per second over the same window, one decimal below 10/s): a
  radio that goes quiet can fall back to its usual share because it sent little, not because the
  air improved (2026-12-25 01Z: 5 GHz's failed share fell from ~21% to 9.5% as its successful
  transmissions fell from ~4700 to 164 per minute). The hour
  and its verdict come first because a narrow pane keeps the shortest clauses first and used to
  leave only the lifetime share visible. This is a driver counter, not a diagnosis of interference
  or proof of client impact. The router's station rows carry device name, band, signal and RX/TX
  rates, but no per-client CRC or retry counters; this radio-wide share cannot identify which
  device drove it. The receive counter rejects every frame the radio receives, neighbours'
  networks on the same channel included, so a high share is not by itself our retry rate
  (2026-12-19 00:45Z: 5 GHz read 85% while its clients answered with 0% loss). When the newest
  device read places clients on that band and every one of them answered at 5% loss or less, the
  line adds `, but this band's clients answer`; a missing read, no client on the band, or one
  lossy or silent client adds nothing.
  A client whose combined hourly rx/tx rate (the geometric mean of the two hourly medians) is at
  least 12% below the geometric mean of its level over up to six completed hours before the step,
  and stays there for two or more consecutive completed hours ending at the newest completed hour,
  adds its own indented continuation row under this section, one row per client step and longest
  held first (up to two):
  `rate WIN-Q6GL9FIR3QI 5GHz 390/433→292/325, since 12-24 12Z, held 19.1 h; observed, not a
  verdict`. The head through the onset (`since MM-DD HHZ`) fits the 80-column pane, so the same
  row reads on the narrow household window (which dropped the onset and every later step from a
  single 120-character line on 2026-12-25 12:02Z); rates are rounded to the whole Mbps the
  router reports. A short 2.4 GHz wobble stays behind a day-long 5 GHz step.
  A hole, an hour back at the earlier level, or a client no
  longer in the newest read leaves no row; the rates depend on traffic and rate adaptation, so it
  is an observation, not a fault verdict. The onset and baseline of a detected step are kept in
  `SITE_HOME/network/link-rate-steps.json` (onset, baseline rx/tx and the last hour verified
  held) and carried past the 48 h router read log: each redraw re-checks every newer completed
  hour against that baseline, so the step keeps its original onset and earlier level instead of
  vanishing when the baseline hours roll out of retention, and drops as soon as an hour recovers
  or is missing (2026-12-24 12Z step: its 06-11Z baseline leaves the log on 12-26 06-10Z). It sits
  here rather than under `RECORDED 5-MIN`, which is
  the first row the fitting cuts at the wide 192x42 pane: the step explains the band's quality
  trouble and stays beside it. It exists because the live `WI-FI` line carries dBm only and the
  recorded client read compared just the last few reads, so a step that began hours earlier was
  invisible (2026-12-24 11:44Z, the only 5 GHz client dropping 390/433 → 292/325 Mbps).
  The CRC "worse than usual" verdict compares the rejected rate in frames/s, not the share, against
  the median rejected rate of the last 24 completed clock hours (or the lifetime rejected rate since
  boot when no calm hour is left), so a busy radio reads `worse 1h+ (usual 182.0/s)` while a quiet
  hour whose share jumps only because good traffic stopped stays `about usual`. The share itself is
  still printed beside the rate.
  and the driver's transmit failure rate (`sent-frame failure rate (radio driver) N%`, the
  driver's own `tx_per` after its transmit fail counter) — then a short trailing line with the highest radio temperature, the caveat
  below and the age of the reading, so no band line overflows the pane. Read from the driver's own
  `iwpriv <radio> stat` counters. On 2026-12-12, 479 recorded steps: on 2.4 GHz the garbled share
  tracked the failed-attempt share (per-step correlation 0.45; median failed attempts 26.7% when
  garbled was at least 50% against 19.4% at 20–50%), while 5 GHz received just as garbled (32%
  lifetime) yet rarely failed to transmit — the two halves of a noisy radio, shown apart.
  Attempts, not frames given up on:
  the driver counts each try, so the attempts share is "how often the radio had to send again or
  gave up" (the 2026-11-18 `iwpriv` experiment read 14.5% attempts against 3.3% PER on 2.4 GHz).
The driver's PER is shown as the driver's own number, and its averaging window is
the driver's, not a period this line measured. What it divides is measured: on
2026-12-18, across 360 consecutive router reads (47.9 h), it matched the
since-boot failed-attempt share (fail / (ok + fail)) on both bands to within 0.1
points at worst and 0.05 points on average, which is the resolution at which the
driver prints it (one decimal) -- so PER is the driver's lifetime figure, not the
hour, while the last-hour share differed from it by up to 30.7 points (2.4 GHz)
and 13.1 points (5 GHz). The trailing line says `sent-frame failure rate (radio driver) averaging window
unknown` when a read disagrees, and otherwise `sent-frame failure rate (radio driver) rests on lifetime
attempts (within 0.1 pt of the since-boot share on N reads), its averaging window
unknown` -- it never invents a period finer than the measured agreement (the
`since boot` wording of 2026-11-18 was withdrawn the same day). N counts the
reads that carry both the driver's PER and its transmit counters, over every
radio, and the comparison is the worst band's; a tail naming only some of the
reads the paragraph above measured would overstate what it checked. The old
disagreement with the counters (14.5% attempts against PER 3.4% on 2.4 GHz, 6.2%
against 0.1% on 5 GHz) came from an hour against a lifetime. The failure-rate clause is a number when the
  newest read carries `tx_per` (recorded since the 2026-11-18 05:17Z router read), and `sent-frame
  failure rate (radio driver) UNKNOWN` when the newest read has no `tx_per` — a read written before that field
  existed, or a driver that stopped printing it, is never shown as a quiet radio. UNKNOWN when the
  newest read carries no counters on any radio (a
  band whose counters are missing from the newest read is named "UNKNOWN (missing from the newest
  read)" rather than dropped, and `network-wifi` turns UNKNOWN too; a band absent from the newest read
  altogether says `radio missing from the newest read`), or when a reboot has left fewer
  than two counter reads (10 minutes apart) in the hour, which shows as `(last hour UNKNOWN)`. A reboot
  restarts the counters from zero, so only reads after it bracket a rate; with two post-reboot reads
  the line shows that shorter span instead of UNKNOWN. After the last-hour share the line says how
  that hour compares with the completed hours held in the two-day router
  log (`about usual`; `worse (usual N%)` at 1.5× and at least five points above it;
  `much worse (usual N%)` at 2× and at least ten points above; `no usual yet` with fewer
  than three completed hours). The labels are short on purpose: at 80 columns the band row has
  about 30 characters left after the rate, and the earlier `worse than usual for at least 2 h
  (usual 5.0%)` was 45 and was cut exactly when it mattered (live 2026-12-14 09:13Z). The comparison
  is taken from the hours *before* a sustained bad run, not from a median the run would inflate:
  a radio busy for twelve hours still reads "worse" instead of quietly becoming its own
  normal.
  If every completed hour is in the run, the baseline is the lifetime share since router boot
  and the line says `(usual N% since boot)`.
  When the baseline was found behind such a run, the line also says how long the band has run
  above it and the median of the measured hours in the window (`much worse 13h+ (usual 5.0%),
  the band has run above it for at least 13 h, median of 24 measured hours 15.0%`), because a
  run can hide how elevated the band is. The run note is a separate clause after the verdict,
  not part of its parenthetical: `_value_first` cuts at clause boundaries, so a 100-char
  parenthetical made the verdict clause vanish at 80 and 120 columns (live 2026-12-24 23:34Z)
  while the short verdict survives at 80. A comparison clause without a number ranks with the
  numbered readings instead of after them: the code promotes any clause containing ` usual` or
  `worse` (`about usual`, `no usual yet`, `slower than usual`, `worse`), so the calm band keeps
  its verdict at 80 columns too (it had kept only `N% failed since boot`). The duration is the
  unbroken run, so a gap or calm hour stops it; the
  median names how many hours it actually rests on, so a 24 h window with producer gaps does
  not read as a full day.
  A run is only reported when the baseline is the band's typical hour, not its quietest: with at
  least three hours behind it, at least half of them must read about usual against it. On a band
  that swings all day (2026-12-13, 5 GHz receive share 19-88% in 24 h) the median of those hours
  was one quiet hour (11.8%) and `much worse (usual 11.8%)` sent a reader to wait for
  a normal the band never had, so such a run is refused and the plain 24 h median is used.
  The run counts known hours only, so it reads `at least`.
  When the current hour is flagged, consecutive completed hours that cleared the `worse` bar add
  ` Nh+` (`2h+` = at least two whole completed hours), so a five-hour streak does not read like a
  fresh blip;
  a calm hour or a hole in the log stops the count; a hole does not let a long bad run become its own
  baseline. An hour needs at least 50 minutes between readings and no gap over 15 minutes to count;
  insufficient history says `no usual yet`.
  It is a symptom, not a
  diagnosis: the attempts figure counts retries, and a radio can work harder at a busy hour without
  losing frames. STALE past 15 minutes.
- `UNKNOWN`: the log has no reading, or the last read failed.
- `STALE`: the last good reading is older than 15 minutes.
- A too-old router uplink, VPN, Wi-Fi or router load reading says `newest <reading> reading is N min old`.
  When the journal shows network producers skipped by their containment condition in that gap, it adds
  `; N network producer run(s) were skipped by their containment condition`: the host was paused by a
  containment trip, not a dead network. The reading stays UNKNOWN, never calm. With no skip in the gap it
  says `no producer was skipped by a condition in that gap, so check the producer itself`.
- Trends and weekday baselines are UNKNOWN until two days of comparable rows exist.
- sing-box LOG: the error lines the router's sing-box logged in the last hour, counted from the
  collector's stored lines (`analysis/router-singbox-stream.log`, duty `network-singbox-stream`),
  with the total stored in the retained log (the collector drops lines older than three days,
  `RETENTION_S`, so the file no longer grows without limit: it held 32.6 MB and 161,912 lines on
  2026-12-14 and every run read all of it), the collector's last successful read and a
  per-minute spark once 40 minutes of the hour carry lines. When one error kind or one
  destination is at least half the hour's lines it is named after the count
  (`mostly dial timeout (1,144 of 1,327) to 45.15.184.29:443`), so a flood says what it is,
  not only how many lines it made; a spread-out hour names neither. When the lines that name an
  outbound are at least half the hour, it names the split (`2 tunnel, 1 direct (of 3 that name an
  outbound)`, or `245 of 245 tagged lines direct` when only one outbound appears): a failing proxy
  transport and a failing direct dial are different problems, and the error text alone cannot tell
  them apart. The kinds are kept apart too: every `report handshake success` error is the
  inbound connection's failed handshake report after the outbound connected (route/conn.go;
  sing-tun's gvisor TCP endpoint raises it, the UDP path cannot), not a refused dial, so
  `handshake reply refused`, `handshake reply reset` and `handshake reply timed out` are named
  separately from `connection refused` and `dial timeout` rather than folded into either or
  into `other`. Beside them, the failed handshake reports' own durations are summarized
  (`retried handshakes cost a median 0.65 s (max 1.9 s, 125 of them)`): each is the encrypted
  setup time spent before the attempt failed and was retried, which is what a person waiting for
  a page pays per attempt. On 2026-12-15 that median was 0.65 s while the same-minute direct WAN
  handshake from the router took 0.15 s, so the number ties the log to the slow handshake the
  WHERE TIME GOES line shows; it is omitted when fewer than three reports carry a duration.
  Beside it, the hour is compared with every complete earlier hour of the stored log
  (`about usual (236 per hour over 72 earlier hours)`, or `busier`/`quieter than usual` beyond a
  quarter of that median): the 3-day retention is the baseline, the current partial hour is
  never one of it, and fewer than 12 earlier hours names nothing rather than guess. On
  2026-12-18 06:44Z the hour had 371 lines against 232 per hour over 72 earlier hours.
  The span named is only the time the newest stored line reaches, so an hour with no
  stored line says `over the last 0 s`, not a calm hour. `STALE` when the collector has not
  succeeded for 15 minutes, `UNKNOWN` when no log exists yet. The VPN line says the tunnel process
  and link are up and whether they carried bytes; this line says whether the tunnel's own dials are
  failing, which those counters cannot show.

## Limits

- Signal values are one sample per 5 minutes. A single strong reading is not a finding; it
  becomes one only when it repeats over a day.
- The frame is fitted to the pane (`_fit_pane`). Long lines wrap onto indented rows that
  stay with their source line; a source row that already carries a newline is split into
  physical lines for counting and wrapping (the recorded router read appends its hourly
  client trend and frozen-client note on indented lines), because counting it as one row
  let the join print one line more than the pane fits (192x53, 2026-12-15 06:21Z). Those
  split lines stay in one group with their head row, so cutting the head cuts them too:
  otherwise `RECORDED 5-MIN` was dropped while its unlabeled "clients over the last hour"
  and "unchanged over the last 6 reads" lines stayed on the pane under the cut note (live
  2026-12-16 09:10Z). When rows overflow, the OUTAGES list loses its oldest
  episodes first — DOWN runs and `NO PROBES` silences alike — half of the
  evictable ones at a time, each whole with its continuation rows, while the
  newest DOWN episode, the longest DOWN episode and the newest episode
  overall and the span note stay (live 2026-12-17 17:51Z at 192x42 the only
  counted outage, 184 min on 12-15 03:15-06:20Z, was evicted while the newer
  2-min flake stayed and the span note said `1 DOWN run totalling 3.1 h`
  with its start and end nowhere on the pane; ties go to the newer run so
  equal-length history still keeps only its newest row)
  (on repeated cuts, its `... N older outage episodes cut to fit the pane`
  note counts only the DOWN episodes removed, across all passes). Evicted
  `NO PROBES` silences are not listed in the cut note as repeated bare
  names: one `... N older probe silences (UNKNOWN, not calm): <compact
  spans>` row keeps their start and end, joined with the DOWN-cut note on
  the same row (`; `) when it fits, and given its own row otherwise (live
  2026-12-16 07:36Z at 192x42: four bare `NO PROBES` labels lost their
  times and wrapped the cut note onto a second row; the combined row keeps
  the live case in one row and frees a reading). A silence with a named
  cause keeps a short tag beside its span when it fits (`(host off)`,
  `(containment)`, `(reboot)`); a narrow row drops the tag before the
  times, so the span is never lost for it (2027-01-01: the 3.6-day host-off
  silence had read as an unexplained span). With nothing removed it
  writes no note. Older silences no longer hold their rows
  while current router readings are cut below them (live 2026-12-16 04:56Z
  at 192x42: five old silences kept their place while ROUTER, UPLINK and
  VPN readings were cut). The DOWN count is of DOWN episodes, not rows
  (on 2026-12-14 03:44Z the note said "8 older outage episodes cut" with
  nine episodes in the list and no DOWN row kept).
  On a wide pane an episode that must shrink to one row is cut
  from its source row at a clause boundary and marked `…`: shortening the already-fitting
  first wrapped fragment would drop the rest unmarked (`f9eebfecf`). On 2026-12-12 10:50Z
  the cut kept the four oldest episodes and dropped the span note, exactly
  backwards; on 11:32Z a one-at-a-time cut spent the whole slack there and starved the rows
  below). The span note is recognised by its content (`  (` … `over the last`), because it
  may open with the DOWN total: matching its first word only made it an episode, so on
  2026-12-13 11:17Z repeated passes cut the newest DOWN run and kept the span.
  Then blank separator rows go — every one but the blank before the closing note,
  which is the cut note's insertion point: blanks carry no reading, and on 2026-12-12 12:22Z
  five of them survived while eleven sections (UPLINK, WAN LINK, TCP RETRANS, …) were cut,
  so a rising drop counter hid behind whitespace. When the cut note itself needs the row,
  the blank before the closing note goes first (live 2026-12-14 16:04Z at 80x24: the note's
  second row took the OUTAGES heading while that blank stayed), so the note stays under the
  last reading and the heading stays beside its episodes. Then the ranked detail goes in a fixed
  order, each section whole with its wrapped continuation rows: the recorded-clients read
  and the router load; then the router counters (the padded `ROUTER` row, UPLINK,
  WAN LINK, UPLINK RATE, TCP RETRANS) and PAPERVPN END — not the ROUTER AND LOCAL LINK
  heading or ROUTER LOAD, whose single-space prefixes once matched the looser rank;
  then VPN, HOST GUARD and sing-box LOG; then SPEED/UPLOAD; and DEVICE PING last,
  because an UNKNOWN silent device is the reading itself. A rank prefix matches
  only at a label boundary (`_cut_prefix_match`: the next character is a space
  or the row ends), so `UPLINK` no longer spends the `UPLINK RATE` detail row
  under its own prefix (live 2026-12-16 07:45Z: UPLINK RATE was cut ahead of
  WAN LINK), and the note-making drop follows `_CUT_RANK` order rather than
  frame order, so a higher-ranked reading is never kept while a lower-ranked
  one is spent to make room for the note (same live frame: PAPERVPN END kept
  while WAN LINK and TCP RETRANS went). On a wide pane, once trend commentary
  and RECORDED 5-MIN are gone and the frame is still over budget, the
  link-rate step rows and the bonus TCP RETRANS, PAPERVPN END and TUNNEL
  TRANSFER rows yield
  before ROUTER LOAD and the router/uplink counters (ROUTER, UPLINK, WAN LINK,
  UPLINK RATE), and the note-making drop spends them in that same order;
  live 2027-01-01 11:53Z at 192x42 the 61-row frame had cut ROUTER LOAD,
  ROUTER, UPLINK and WAN LINK every frame while two rate-step rows stayed,
  and a slow-cloudflare WHERE TIME GOES row grew the frame by one at 12:16Z
  and ROUTER LOAD went again, hiding the charter's router/uplink answers
  (uptime, load, WAN link state, errors/drops). The narrow pane keeps its own
  rank order (its `narrow_spare` rows stay protected) and already yields rate
  steps in the fallback.
  Trend commentary ranks
  first at either width: HOST BUSY, SPIKES, USUAL and SLOW SINCE go before the
  recorded-clients read and the router counters, because they describe how unusual
  a reading is, not the reading (live 2026-12-16 05:26Z at 192x42: those four
  survived while every router counter was cut). WHERE TIME GOES and TUNNEL TRANSFER
  stay out of that group on a wide pane: they answer what the current slowdown is
  made of and whether the tunnel or the direct line is slow. Before that last cut, a DEVICE PING
  line over 120 columns is shortened to one row, by a different rule at each width. On a pane
  at least 120 columns wide it is the generic cut: as many whole leading `;`-separated clauses
  (followed only at parenthesis depth 0, so never mid-parenthesis) as fit the pane width and
  the age marker together, falling back to the last `;` or `,` before column 118 only when no
  whole clause fits; the `; read N min ago` tail is kept and marked `(trend cut)`, so a
  truncated line still shows how fresh the silence is instead of reading like a current
  failure. The cut never lands inside a loss clause (`0% loss burst,` alone reads as the whole
  loss while the wrapped `5% loss spaced out` looks like other detail; live 2026-12-13 13:49Z
  at 120 columns), and the marker is atomic: a pane too narrow for both loses head words,
  never `ago (trend cut)` onto a second row. The first depth-0 clause is kept whole in that
  generic shortening too: when even that clause plus a bare `…` age marker would overflow, the
  comma fallback still applies, but when it fits the head is kept and the `(trend cut)` tail
  is dropped rather than cutting at column 118 and losing the whole clause — which is where a
  silent device's verdict and duration live (live 2026-12-13 14:28Z at 192 columns).
  But a wide pane is not an excuse to lose devices: when that cut would drop a
  named device, the row takes `_device_ping_one_row`'s all-device summary
  instead, with the read age and the `(trend cut)` marker when the marker
  carried one (live 2026-12-15 00:52Z at 192 columns: the head cut kept only
  iPad's first clause, while iMac's open 2 h silence run, Redmi and android's
  loss fit in one 130-char summary). A tier may itself end in ` …`, so the
  summary is taken whenever it is not worse than the cut, not only when it
  fits strictly. Below 120 columns the row instead goes through
  `_device_ping_one_row` (see `EXIT NODE` above): whole
  device heads if they fit, else compact heads, else `silent`, and a final bare tier drops the
  millisecond values (the read age is kept when it still fits) and shortens long names (`android-…`,
  first 8 chars plus `…` when longer than 11), keeping every device, the silent marker and any loss pair
  at 80 columns instead of one silent device's whole clause spending the row (live 2026-12-15 00:45Z).
  When even the bare row is too wide, a grouped summary tier keeps the silent and lossy devices named
  and counts the ones that left Wi-Fi (`2 left Wi-Fi`), and an UNKNOWN row tries its prefix before
  dropping it; see `EXIT NODE` above for the full order.
  What is cut is named in one pane line before the closing note. The WI-FI block (a band whose row was cut would look calm
  only because it was dropped) keeps its head row: its wrapped continuations are trimmed first, and the head is shortened
  with a marked `…` rather than dropped (review of release ba60db70, 2026-12-19: the fallback drop could remove the whole
  block while less important rows stayed). The DNS lookup row (the charter's name-resolution latency; live
  2026-12-14 13:30Z at 80x24 the note-making drop cut it while trend rows survived in a synthetic
  frame), the EXIT NODE line and the closing note are never cut — nor are the indented
  reason rows that follow EXIT NODE and explain why a non-GREEN client is not GREEN (live
  80x24 2026-12-23 02:25Z: the head read `2 of 3 not GREEN: note3 UNKNOWN …` while note3's
  reason row was dropped by the fallback) — and
  the same holds for the outage list's last reading: the fallback drop after the ranks
  leaves the OUTAGES heading (while a reading of its section survives), the newest DOWN
  episode, the span note and the `... N older outage episodes cut` / `... N older probe
  silences` notes. When only those contract rows remain over budget, link-rate step
  continuations and — while no DOWN run is shown — the span note yield before any
  reading, so SPEED, UPLOAD, VPN and DEVICE PING stay (live 80x24 2026-12-26 11:42Z:
  the span kept its row while the fallback spent UPLOAD, VPN and DEVICE PING, hiding
  two silent household devices; commit `ea640cf17`); the silence episode itself still
  carries its start and end. Live 2026-12-14
  13:17Z at 80x24 the trim had already halved the episodes, then the fallback ate the span
  and the newest episode, so the pane showed only the heading and the cut note -- an
  outage list that read as empty. The two secure-web rows (`gstatic.com`, `cloudflare.com`) are
  spared the same way: live 2026-12-14 14:36Z at 80x24 gstatic survived but cloudflare was the
  fallback's last bite while the outage span and the LAN router ping stayed, so the pane showed
  one web timing where the charter promises the reachability checks; both web rows are now
  spared in the fallback and in the note-making drop (which also no longer spends a WI-FI
  QUALITY band continuation). The LAN router ping (`router (LAN)`) is spared the same way:
  replaying the live 56-line frame at 23 rows on 2026-12-14 15:22Z, sparing it kept every
  other survivor and spent the OUTAGES heading instead -- which the `... N older outage
  episodes` note, the newest DOWN row and the span line still explain -- while the ping is
  how a reader tells a local fault from an ISP one. Later that heading was recovered by
  spending the blank before the closing note first (see above), so the pane keeps both.
  The cut note takes a row of its own first (on
  2026-12-12 the insert pushed the closing note off the pane).
  Two rows above those readings are protected the same way. A short clean sha
  rides in the never-cut title (`code abc1234`) instead of spending its own
  row: live 2026-12-14 17:58Z at 80x24 the standalone view-code row was cut
  every frame, so the pane never proved which snapshot ran; a dirty
  (`+ uncommitted edits`) or UNKNOWN sha keeps the standalone row with its
  committed and loaded ages. The `last probe:` freshness header is spared in
  the fallback and the note-making drop: at 17:58Z it was cut while its age
  and cadence govern every reading below it.
  Before 2026-12-12 the cut kept rows and dropped their continuations,
  which left orphaned fragments ("TCP counters)", a stray sparkline) and pushed EXIT NODE
  and the note off the pane.
- The actual pane size is honoured (`shutil.get_terminal_size`, floored at 40 columns and
  8 rows, capped at 192 columns): the size follows the attached tmux client, so it
  is read at each draw rather than assumed. It was 80x24 on 2026-12-12, when fitting 192x41
  scrolled the header and the verdict off the top, and 192x53 on 2026-12-13. Rows are not
  capped at the default 41: on 2026-12-14 22:20Z the 192x53 pane still lost 9 readings every
  frame (the router and uplink counters, ROUTER LOAD) because draw kept the 41-row cap from
  the 192x42 pane of 2026-12-12, while the frame was 52 rows. `PANE_ROWS` (41) is now only
  `_fit_pane`'s default for callers that pass no size. Below 120 columns every row is kept to **one row**,
  shortened and marked `…`, instead of wrapping into two to five rows. Wrapping, not
  the ranked cut, was what still left SPEED and UPLOAD off the pane on 2026-12-13
  03:52Z. The shortening keeps the label and the first value with its unit
  (`DNS lookup 59 ms`), then the head's own remainder at a clause or word
  boundary, then whole clauses with the ones carrying a number first; a repeated
  clause is dropped rather than printed twice, and the age is kept last even
  when its clause is long — a long age clause (`; measured 6 h ago (5 MB download)`,
  or a nested one such as `(since router boot; read 112 s ago)`) is trimmed to
  the age phrase itself rather than dropped whole (`; read 3 min ago`, `; sample 135 s old`), so a shortened reading
  neither looks complete nor looks current. A plain clause cut had kept the
  leftmost text and dropped the value: on 2026-12-13 05:52Z `SPEED  DOWN …` showed no
  Mbps and `DNS lookup` only its sparkline; on 06:26Z the radio row printed the
  2.4 GHz noise twice and lost the 5 GHz band. In that narrow mode a heading whose
  section was cut anyway and an outage episode's continuation rows go first
  (each episode keeps its first row),
  the trend rows (HOST BUSY, USUAL, SPIKES, SLOW SINCE, WHERE TIME GOES, TUNNEL TRANSFER)
  rank before SPEED/UPLOAD (the `SLOW PHASE` row is not with them: it is the phase behind the
  headline, so it is spared), and SPEED, UPLOAD, the WI-FI block (both WI-FI QUALITY
  bands, including the 5 GHz continuation row), EXIT NODE, VPN and DEVICE PING are
  the last readings a narrow pane gives up. Link-rate step continuations and, while no
  DOWN run is shown, the probe-silence span yield before any of them (commit
  `ea640cf17`). The WI-FI QUALITY radio-temperature
  continuation is not spared with the bands: at 80×24 on 2026-12-14 13:47Z it was
  the row holding the web timings off the pane, and it is a temperature, not a
  band's health. The 2026-12-14 08:54Z observation at
  80×24 that prompted this ordering had HOST BUSY surviving while DEVICE PING and
  the 5 GHz band were cut; HOST BUSY now goes with the trend rows and DEVICE PING
  joins the spared readings, so that exact frame can no longer occur. The cut note is
  capped at two rows narrow (four wide): names fill whole lines and the rest is one `and N
  more`, so a name is never split and the count stays exact. A section heading dropped as
  overhead (`ROUTER AND LOCAL LINK`, `INTERNET`) is not a reading and is not named in the cut
  note: live 2026-12-16 08:02Z at 192×42 the note listed both while the router LAN ping,
  `gstatic.com` and `cloudflare.com` rows stayed visible; the note now says `N reading(s) cut`
  over the readings actually removed. Each name is the row's own
  label, not its first word: a ranked section uses its longest `_CUT_RANK` prefix, any other
  row its leading run of uppercase words up to the label column or 24 characters
  (`_LABEL_MAX`; `HOST BUSY`, `SLOW SINCE`, `WHERE TIME GOES`, `NO PROBES` — the cap stops
  a run from adding a word, it does not trim a lone longer first word), and only a row
  with no such label (a continuation) falls back to one word, or two when the first is a
  number (`5 GHz`); the link-rate step continuation and the probe-silence span line are
  labelled `link-rate step` and `OUTAGES span` (commit `ea640cf17`). Live 2026-12-14 22:44Z at
  80×24 the note said `HOST`, `SLOW`, `WHERE` and `TUNNEL`, which a reader could not
  attribute; the longer names cost list room (`and 18 more` instead of 13) but the count is
  still exact.
- The view redraws every 10 s and reloads its own edited files. A redraw that raises keeps the
  window: it prints `WINDOW ERROR <type>: <message>` and says that nothing in the pane is a reading
  until the error clears, so a partly edited or buggy view is visibly broken instead of making the
  outer window disappear. The five-minute `network-window` check notices a vanished pane and now also
  turns RED when the visible pane says `WINDOW ERROR`: process identity and code freshness alone used
  to call an error frame GREEN, though the frame itself says nothing in it is a reading. Pane text
  that cannot be captured, or an empty pane, is UNKNOWN, never a pass; only the visible pane is read,
  so an old error scrolled off cannot hold a recovered window RED.
  A new copy of the file is only run after it both compiles and starts (its top level is imported
  once in a short subprocess with the main block disabled); a copy that raises at import keeps the
  old pane and the window prints `EDIT REFUSED` with the error, because re-execing into that copy
  is what killed the window on 2026-11-18. A copy with no `if __name__ == "__main__":` block — an
  emptied file, or a save cut at a line before that block, which compiles and imports as a plain
  module — is refused for the same reason: it would exit instead of drawing. A copy that has a main
  block is then launched the way the window launches it (no `--once`) in a throwaway site home and
  kept only if it draws a healthy first frame within five seconds — one whose header carries
  "UNKNOWN if not measured", not any `MISHE NETWORK` bytes — and is still running a second after that;
  a copy cut inside the guard after a complete statement prints one frame and exits, and a copy cut
  inside the redraw loop stays up without drawing: both are refused ("the copy exits at once …",
  "the copy draws one frame and exits", "the copy spins without drawing …"). A copy whose first
  frame is the `WINDOW ERROR` frame is refused the same way on 2026-12-13: accepting any
  `MISHE NETWORK` bytes approved a mid-edit copy that replaced the pane while drawing nothing but
  the error frame, so the gate now tells the healthy header from the error frame by the bytes drawn
  and refuses the latter ("the copy draws an error frame instead of a window: …").
  When the refused copy has exited, the refusal appends its own last error line (or its exit
  status), so a save that dies before its first frame still says why rather than only how. The
  fingerprint of the code the pane actually imported, not the bytes on disk, so a refused edit
  cannot make the five-minute `network-window` check compare the refused file with itself and call
  the old pane current: past the 30 s reload grace that duty is RED with the respawn command.
  Only a process drawing to a terminal records `window.json`; a non-terminal/manual run cannot replace
  the pane's pid and make the live window look stale.
- Channel, noise floor and the driver's transmit counters are measured once per 5 minutes; a single
  reading is not evidence of channel trouble. There is one access point per band (2.4 GHz and 5 GHz),
  so there is no second AP to compare channels with: `iwinfo` also lists `apcli0`/`apclix0`, which
  are client-mode interfaces on the same two radios, not extra access points.
- The negotiated WAN speed is what the router's port and the ISP handoff agreed on, not the plan's
  speed; a 1000 Mb/s negotiation says the cable and port are fine, not that the line delivers it.
  The carrier counters come from the same read as everything else on the router line, so a missing
  router read is UNKNOWN, never "no drops".
- VPN (sing-box) state is shown as "running" and "tun0 up" from the
  router's process list, followed by the tunnel's own kernel byte counters (`tun0` `rx_bytes` +
  `tx_bytes` from `/sys/class/net`) differenced against the previous read that carried them, so a
  tunnel that is up but routes nothing reads as `nothing through tun0 in 5 min` instead of looking
  healthy. This says the tunnel carried traffic, not which clients use it. A read with no counters, or
  the first read after activation, says `tun0 traffic UNKNOWN` — never "no traffic" — and a counter
  that went backwards names a recreated `tun0`, not a negative rate. The WAN error and drop counters
  are measured: the view reports them from the last recorded router read, and the drop
  count over a window needs at least 10 minutes of counters (`_wan_drops` in
  `tools/network_view.py`).
