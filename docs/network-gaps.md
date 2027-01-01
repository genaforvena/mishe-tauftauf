# Network window: what is promised versus built

One line per promised slot in the network charter. Checked against `tools/network_view.py`
(`draw()` and its helpers) and `tools/network_router.py` and `rust/mishe-network-probe`, on 2026-11-13.
Speed, day-trend, baseline and Wi-Fi channel/noise/counter rows rechecked 2026-11-17; the upload
duty's verdict, the live Wi-Fi line's device naming and the driver's error-rate wording rechecked
2026-11-18; the day-trend label and its empty-bucket gap rechecked 2026-11-19; the "Worse than
usual?" busy-hour baseline rechecked 2026-11-20; the per-device reach row (the DEVICE PING
freshness, future-timestamp and reply rules, and the `network-device-reach` duty) rechecked 2026-11-21;
the outage list's probe-silence lines and the sing-box/tun0 terms rechecked 2026-11-24; the
PAPERVPN END line (the endpoint round trip and its direct TLS handshake figure — newest batch
only since 2026-12-12, its 2.5 h UNKNOWN bound and the host-guard wording on a stale
reading) rechecked 2026-12-20 (the handshake was added to the producer and the detector that
day; the bound was 3 h until 2026-12-18); the garbled-received share on `WI-FI QUALITY`
rechecked 2026-12-12;
the sustained-run baseline and its separate 24 h median label rechecked 2026-12-13; the Wi-Fi
quality band-row order rechecked 2026-12-14; the sing-box LOG retried-handshake cost rechecked 2026-12-15;
the per-device reach row's day median loss token rechecked 2026-12-15; the PAPERVPN END loss ping count rechecked 2026-12-16;
the Wi-Fi channel-survey crowd count and the `network-wifi` UNKNOWN it adds rechecked 2026-12-19;
the 80-column DEVICE PING prefix order (every multi-device prefix before a single device)
rechecked 2026-12-22; its UNKNOWN-prefix fallback and the grouped `2 left Wi-Fi` summary tier
rechecked 2026-12-24; the WHERE TIME GOES live direct WAN handshake (newest ordinary-host batch,
median with age, 2.5 h UNKNOWN, and the endpoint detector requiring at least one answer)
rechecked 2026-12-23; the per-device reach row's intermittent echo-loss state and its compact
`lossy K/W` token rechecked 2026-12-27.

Status words: **BUILT** (the window shows it with an age or UNKNOWN), **PARTLY** (some of it is
shown), **MISSING** (not measured or not shown).

Terms used below:

- **window**: the network pane that the household reads (`tools/network_view.py`, described in [network view](network-view.md)).
- **producer**: the job that measures one reading and reports it as a signal. Its age is the time of the last observation, and a silent or missing
  reading is UNKNOWN, not GREEN. An unchanged value is not a stopped producer; see [budget-json-contract](budget-json-contract.md) (signals and their
  freshness).
- **GREEN / RED / UNKNOWN**: a duty's verdict. GREEN is OK, RED is a failure that wakes its resolver, UNKNOWN means no fresh evidence. See [how a mind
  chooses](how-a-mind-chooses.md).
- **duty** and **detector**: a duty is one entry in `duties.json` that checks a producer's reading against a maximum age and names a resolver; its
  detector is the check that turns the reading into GREEN, RED or UNKNOWN.
- **STALE**: the window's word for a reading older than its limit: 15 minutes for router and egress readings, 5 minutes for the HOME INTERNET verdict
  (`STALE_S` and `STALE_ROUTER_S` in `tools/network_view.py`); the value is still shown, marked with its age.
- **sparkline**: a row of block characters, one per probe or time bucket, showing the shape of recent values.
- **iwinfo / iwpriv**: the router's read-only Wi-Fi tools. `iwinfo` reports a radio's channel and noise; `iwpriv ... stat` prints the driver's own
  counters.
- **PER**: packet error rate, the share of frames the driver counts as lost. **tx_per** is that figure as stored in the router read.
- **self-limit**: the load and free-RAM level above which the measuring job backs off on the router.
- **sing-box / tun0**: sing-box is the VPN program on the router; tun0 is the virtual network interface it creates for the tunnel. The VPN row reads
  whether both exist and whether bytes move through tun0.

## Reachability and quality

| slot | status | evidence |
| --- | --- | --- |
| Is the internet reachable from home | BUILT | `verdict()` in the HOME INTERNET line (OK / DEGRADED / DOWN / UNKNOWN) |
| Latency to the router (LAN) | BUILT | `gateway_line()`, average of 5 pings, with sparkline |
| Latency to 1.1.1.1 and 8.8.8.8 | MISSING | deliberately not used: the router answers public pings itself, so they look fast when the internet is down (note in `draw()`) |
| Latency to a couple of regional hosts | MISSING | only two secure sites are checked (gstatic, cloudflare) |
| Packet loss | PARTLY | loss to the router only (`loss_pct`, "worst loss"); no loss to the internet |
| Jitter | BUILT | `jitter_ms` is the mdev of the 5 gateway pings from ping's summary line (`rust/mishe-network-probe`, `ping()`/`rtt()`); it is the spread of the round-trip times, not RFC 3550 jitter. Shown as "jitter N ms" in `gateway_line()`, or "jitter UNKNOWN" when absent |
| Per-device reach (each named household device) | BUILT | The [DEVICE PING line](network-view.md) shows each device's average ping, loss and the reading's age. Failed replies, unreadable results and invalid or expired readings show UNKNOWN. A lossy device also carries its median spaced loss over the last day (`60% median spaced loss over 19 h`, spanning its answered passes; `med N%/24h` in the compact tier) once the day holds at least 20 answered spaced passes and the median is 5% or more, so one bad pass is told from a day-long condition. The compact row also shows `lossy K/W` (e.g. `iPad lossy 6/12`) when the device is in the intermittent echo-loss state — at least 6 of the newest 12 usable spaced reads at or above 50% loss, the same measure as the reach signal's `attention:` clause — even on a clean pass, so an oscillating loss condition is not hidden by a clean sample. When the last day holds at least 20 lossy runs and at least 5 answered same-band peer readings, a lossy device also names its peers' evidence (`same-band peers clean in the same runs (N reads, worst M%): the device, not the band`), and one peer losing 30% or more in those runs stops the claim. Its detector is `network-device-reach` in `duties.json`
| DNS lookup time | BUILT | `dns_ms` line with sparkline |
| HTTPS time to stable sites | PARTLY | two sites (gstatic.com, cloudflare.com), full time, "failed in last 40" and, when the newest answer is 1.5x or more its own earlier median, that host's usual (`newest 2.0x usual 900 ms`); still only two sites |
| PaperVPN endpoint round-trip | BUILT | `endpoint_rtt_line()` shows only the newest batch — the same batch the `network-endpoint` detector judges — each endpoint's average, loss and age, so a rotated-out address drops off instead of reading UNKNOWN forever. The direct TLS handshake is in the same batch rows and judged by the detector, but the line does not print it yet: it appears in the WHERE TIME GOES clause, which names the endpoint's own handshake with its age and the usual of its earlier same-target reads (`usually 767 ms; 29 reads`). A batch no ping answered, no reading or a batch older than 2.5 h is UNKNOWN (one missed producer run; the 2 h period plus jitter and the run timeout keeps a healthy batch under ~2.04 h); when a stale reading coincides with a host-guard trip holding router units back, the line names that hold while remaining UNKNOWN |

## Speed

| slot | status | evidence |
| --- | --- | --- |
| Download speed | PARTLY | `speed_line()`: last good 5 MB download in `speed.jsonl`, age shown, one night-time try (02-05 local) |
| Upload speed | BUILT | `speed_up_line()` reads `speed-up.jsonl`: last good 2 MB upload with age, written by the same night-time duty with its own 30-minute failed-retry; UNKNOWN when never measured, last try failed, or older than 36 h. The producing duty's verdict follows a failed or stale upload and no attempt once the 02-05 window is open (`upload_state()` in `tools/network_speed.py`), so a night of failing uploads is UNKNOWN, not GREEN |
| Method and age shown | BUILT | both speed lines give the method and hours since the reading |
| Tunnel transfer vs direct | BUILT | `transfer_line()`: one 10 MB download through sing-box and one bound to `eth0`, cached 30 min (a redraw within 5 s of the last try reuses it; a fresh pair is forced at most every 3 min while the `HOME INTERNET` verdict is DOWN, and the line then names which leg did not answer, or says the check cannot tell), with the ratio judged on a run: the last six complete pairs are kept, their medians shown (`median of N pairs`), and `COLLAPSE` needs at least three pairs with the median at least 10x slower (a healthy 10 MB pair runs 2.4-8x), and a stored run from another size is dropped; the run is written to `network/transfer-run.json` with its last read time and reloaded at view start, so a re-exec or restart keeps it, the loaded line shows its real age, and that last-pair time is the cache clock so the restarted view waits out the rest of the 30 minutes instead of forcing a fresh pair; a latest pair with a missing leg is shown as it is, never folded into the medians. Read-only on the router; a failed retry keeps the last rate marked `FAILED RETRY`, an hour-old one `STALE` |

## Home Wi-Fi

| slot | status | evidence |
| --- | --- | --- |
| Number of clients | BUILT | `wifi_facts()`: total and per band (2.4 / 5 GHz) |
| Who is weak, by a name the household knows | BUILT | the live `WI-FI` line names the weakest client from the recorded read's id-to-name map (`client_names()`, ids are the same short hash the router row stores), and every client below `WEAK_WIFI_DBM` by name and band when there is more than one weak or a weak client on the other band; a client the recorded read has not seen yet shows its dBm only. The `RECORDED 5-MIN` line names the weakest device of the last 5-minute read |
| Noisy or channel trouble | BUILT | `WI-FI RADIO` shows each known radio's channel and frequency from a read-only `iwinfo <radio> info` pass in the router read, with age and UNKNOWN/STALE guards; the noise floor is the router driver's one figure for every radio, so it is named once (`noise N dBm on every radio`) and only split per band when the bands disagree (see [the network view](network-view.md)). How crowded the channel is comes from the same pass's read-only `get_site_survey` (since 2026-12-19): the row counts the access points listed on our channel per band (`2.4 GHz 16 APs on ch 4`) and, from the survey's channel histogram and the radio's `HT Mode` width, those sharing the wider spectrum (`2.4 GHz 31 APs overlap ch 13 (23 on ch 13)`, `5 GHz 6 APs overlap its 80 MHz channel (3 on ch 48)`), a band the survey did not count reads `neighbours UNKNOWN`, and `network-wifi` turns UNKNOWN when the survey carries no count for a band. `WI-FI QUALITY` shows, one line per band, the last-hour share of transmit attempts that failed and its usual comparison, with the since-boot share as trailing context; the `received frames with errors` share over the last hour has the same usual comparison as the attempts share, or UNKNOWN when the driver printed no rx counters. It also shows the driver's transmit failure rate (`tx_per` in the router row, shown as `sent-frame failure rate (radio driver) N%`, with the trailing line saying `sent-frame failure rate (radio driver) averaging window unknown` when a read disagrees), so the attempts and receive-error figures remain distinct from the driver's own frame-error rate. |
| Weak-signal flag | BUILT | `WEAK SIGNAL` when any client is below `WEAK_WIFI_DBM`; the line then names every weak device with its band (capped at three, remainder counted), so several weak devices are not hidden behind one minimum. The threshold is printed beside the live line; the healthy case still shows only the single weakest client |

## Router and uplink

| slot | status | evidence |
| --- | --- | --- |
| Router uptime | BUILT | `router_facts()`: "router up 3.4 days" from `/proc/uptime`, in the unit a reader would use ("45 min", "9.1 h", "3.4 days": a 3.3 h boot reads "3.3 h", not "0.1 days", since 2026-12-20); the `WAN LINK` since-boot drop count carries the same form |
| WAN link state | BUILT | `router_facts()`: "WAN up" or "UNKNOWN/down" from `ubus`. The physical link is its own line: `WAN LINK` shows the default-route device's negotiated speed and duplex and its carrier drops since boot (with the last hour summed across a reboot or driver reset) from `/sys/class/net`, so a down-negotiated port or a flapping cable is visible; UNKNOWN when the newest read has no `wan_link` or no speed; `network-uplink` is UNKNOWN on the same gap, sums the counter steps so a mid-window reset neither hides nor invents flaps, and is RED on three link drops inside the two-hour window |
| Errors and drops | BUILT | WAN link errors and drops from `ip -s link` on the router, shown as the UPLINK line `uplink_line()`: totals since router boot, from the last recorded router read; "STALE" past 15 min, UNKNOWN when the read failed or has no WAN counters. On a self-limit skip it stays UNKNOWN but shows the last good counters with both ages, so a busy hold hides neither the errors nor the read's age; a real read failure still shows no counters. `uplink_rate_line()` adds receive drops over the last hour, restarted by a reboot, and a trend clause comparing that rate with the six earlier hours (same, higher or lower; UNKNOWN-style "no comparison" with fewer than three earlier hours). Since 2026-12-16 it also names the drops as a share of the WAN packets received over that hour (`N% of rx packets`, from `wan_link.rx_packets` beside `uplink.rx_dropped`), taken over the reads carrying both counters from the first such read at or after the last reboot to the last one — so a window straddling the start of `rx_packets` recording, or a reboot, spans its packet-carrying reads instead of pairing a pre-recording endpoint; fewer than two carrying reads says `share UNKNOWN: packets not recorded` rather than assuming a small one. Once the router has been up an hour it also names the average since its last boot, per hour, as the scale to judge the rate against (`rx_dropped` divided by the newest read's uptime; omitted before then). It carries the newest read's age and "STALE" past 15 min too: the rate stays computable for up to an hour after the producer dies, so an undated "about the same" would read as a calm current trend |
| TCP retransmission share | BUILT | `tcp_retrans_line()` reports retransmitted TCP segments over the last hour from the router’s `/proc/net/snmp` `OutSegs` and `RetransSegs` counters; the window uses the counter steps between reads, restarting the span after a reboot. Fewer than two reads, under 10 minutes of counters, or counters that did not rise is UNKNOWN; the reading is STALE past 15 minutes |
| Load | BUILT | `router_facts()`: 1/5/15-minute load from `/proc/loadavg`. `ROUTER LOAD` compares the 5-minute average and free RAM with the self-limit the producer backs off on (load 1.0, free RAM 120 MB) and prints how long the current breach has lasted (`network_boundary.load_run`) and names the busiest process of the quoted read with its CPU share (`router_top`); the `network-router-load` duty turns the same run into an alarm after 30 unbroken minutes over it |
| VPN state (sing-box) | BUILT | `vpn_line()` reads the router's process list, `tun0` and the tunnel's `rx_bytes`/`tx_bytes` in the read-only router pass: "sing-box running" / "NOT running", "tun0 up/DOWN/absent", then the bytes the tunnel moved since the previous read that carried counters ("20.7 MB through tun0 in 53 s", or "nothing through tun0 in 5 min"). It says the tunnel exists and whether it carries traffic, not which clients use it. UNKNOWN when the process list was not read or no reading exists; `tun0 traffic UNKNOWN` when the read carries no counters (or there is no earlier counter read — not "no traffic"); a counter that went backwards names a recreated `tun0`; STALE after 15 min. `network-vpn` is UNKNOWN on a fresh read without the counters |
| sing-box LOG | BUILT | `singbox_line()` counts the error lines the router's sing-box logged in the last hour from the collector's stored lines (`analysis/router-singbox-stream.log`, duty `network-singbox-stream` every 2 min), names the total stored in the retained log (the collector drops lines older than three days, `RETENTION_S`), the collector's last successful read (STALE after 15 min) and a per-minute spark once 40 minutes of the hour carry lines. When one error kind or one destination is at least half the hour, it is named after the count ("mostly dial timeout (1,144 of 1,327) to 45.15.184.29:443"), so a flood says what it is, not only how many lines it made; a spread-out hour names neither. When the lines that name an outbound are at least half the hour, it names the split (`2 tunnel, 1 direct (of 3 that name an outbound)`, or `245 of 245 tagged lines direct` when only one outbound appears), because a failing proxy transport and a failing direct dial are different problems. Beside them, the failed handshake reports' own durations are summarized (`retried handshakes cost a median 0.65 s (max …, N of them)`, `_singbox_retry_cost`) when at least three reports carry a duration (`SINGBOX_RETRY_MIN`): each is the encrypted setup time spent before the attempt failed and was retried — what a person waiting for a page pays per attempt. On 2026-12-15 that median was 0.65 s while the same-minute direct WAN handshake from the router took 0.15 s, so the figure ties the log to the slow secure handshake the WHERE TIME GOES line shows. The span named is only the time the newest stored line reaches, so an hour with no stored line says `over the last 0 s`, never a calm hour; UNKNOWN when no log exists yet. The VPN row names which clients use the tunnel, not this row |
| Tailscale exit-node path | BUILT | the exit-node duties are one per client (`egress-mesh-home`, `egress-note3`, `egress-imac-rozalia`, each writing `health/egress-<client>.json` every 5 min, so one asleep client cannot hide the others). `exit_line()` reads the three per-client files (`health/egress-<client>.json`, since 46f9ec23) and shows each client's state with the file's age; a missing or over-15-min file is that client's UNKNOWN (the live pin 7fca8acb predates the split, so the files appear only after delivery); a non-GREEN client also gets its own indented line with the producer's first reason in plain words (`first_reason()`, one line, cut at a word boundary to `REASON_CHARS`), up to `REASON_CLIENTS` clients, so "imac-rozalia UNKNOWN" says why instead of leaving the cause in the file. UNKNOWN when the file is missing, unreadable or over 15 min old. It does not read tailscale itself |

## Trend and outages

| slot | status | evidence |
| --- | --- | --- |
| Sparkline (last hour) | BUILT | sparklines on gateway, web and DNS lines (last 40 probes, about 40 minutes) |
| Last day sparkline | BUILT | `usuality_line()` / `day_spark()` show a 40-bucket trend of web latency over the loaded day's rows, labelled `trend 24 h` at the line (the loaded span, not the 40-probe window); the header now says "sparklines = last 40 probes unless labelled", and the per-site lines keep their 40-probe (~40 min) sparklines. A bucket with no answered check draws as `·` (a gap), not skipped, so a dead stretch stays visible |
| "Worse than usual?" | BUILT | `usuality_line()` compares the median of the last 10 web samples with a typical and shows both numbers, with UNKNOWN / STALE guards. The typical is the busy hours' own median (retained busy-hour samples excluding the newest 60, still labelled "of evenings") during the 16-20 UTC busy hours, where pages run structurally elevated (16/17/18h web medians 609/671/562 ms on 2026-11-20 17:20Z, against about 350 ms overnight) and the pooled day median reads "slower than usual" on every ordinary peak hour; outside them (or without enough busy-hour samples) it is the last-day median excluding the most recent 60, labelled "of samples". The headline qualifies a flagged slowdown with "for the evening" so it cannot read as a whole-day claim |
| Outages with start and end | BUILT | `outage_lines()` from `outage_episodes()`; a silence of more than 15 min between two probe rows is listed as `NO PROBES ... UNKNOWN, not calm` (`probe_gaps()`, rechecked 2026-11-25), never as calm; when the journal shows a containment skip of the probe units inside it, the line names the pause (`host paused by containment trip ...`) and stays UNKNOWN (`containment_pause()`) |

## Next gaps, in order of value

1. What the radio fail counter means, and when it deserves a threshold. The counters exist now
   (`iwpriv <radio> stat`), and since 2026-11-18 the window shows the driver's transmit PER
   next to the attempts share as `sent-frame failure rate (radio driver) N%`, from `tx_per` on the newest recorded
   read (the first such read is 2026-11-18 05:17Z; it is UNKNOWN before that field existed). This
   is a transmit metric; received CRC errors are shown separately. The
   number is the driver's, and its averaging window is the driver's: on 2026-12-18,
   across 360 consecutive router reads (47.9 h), it matched the since-boot
   failed-attempt share on both bands to within 0.1 points at worst and 0.05 on
   average (the driver prints one decimal), while the last-hour share differed by
   up to 30.7 points (2.4 GHz) and 13.1 (5 GHz) -- so it divides lifetime attempts,
   and the 2026-11-18 disagreements (14.5% failed attempts against PER 3.4% on 2.4 GHz, 6.2%
   against 0.1% on 5 GHz, receive-side CRC 15.7% against 0.7%) compared an hour with
   a lifetime. The trailing line says `sent-frame failure rate (radio driver) averaging window unknown` when
   a read disagrees with the since-boot share, and otherwise names that the PER
   rests on lifetime attempts (the same 0.1-point agreement); the "since boot"
   wording of 2026-11-18 was an inference and was withdrawn. The attempts
   percentages were read directly from `iwpriv` in that experiment, not from a window
   reading. The window compares the last hour with the baseline from completed hours before the
   newest sustained bad run; if every completed hour is in that run, it uses the lifetime share
   since boot. At 2× and ten points above the baseline the line says `much worse
   (usual N%)`. For a baseline found behind a run, it also names the run length and the median of
   the loaded 24 h separately, so the baseline does not read as the band's current ordinary level
   (2026-12-13: 5 GHz receive share 76% against an 11.8% earlier baseline, with the other loaded
   hours from 19% to 88%). The lifetime share beside the hour reads `N% failed since boot`
   (shortened from `N% of attempts failed since boot` on 2026-12-14: at 80 columns
   the 30-char clause was dropped whole beside a verdict while the calm band kept
   it; verdict+share need 48 chars against a 35-char budget there, so the verdict
   correctly wins at 80 and both show from 120 columns). **Decision 2026-11-18:**
   that comparison is shown, but it is not yet an alarm duty. Reason: the attempts
   share counts retries, the retained log is two days, and the paired error-rate
   history is hours old (20 reads over 1.8 hours by 07:05Z that day, flat at 3.4% on
   2.4 GHz and 0.1% on 5 GHz), so it cannot yet tell a busy radio from a failing one.
   **Precondition for an alarm:** at least a day of reads with `tx_per` on both bands, and at least
   one "much worse" hour in that history. The driver's rate cannot discriminate in that test even
   then: if it is cumulative, as the counters beside it are, one hour's failures are about 0.3% of
   the 11.26 million failed transmits accumulated over 12.66 days of router uptime, so an hour with
   twice the usual failures moves the printed rate by about 0.01 points — below the 0.1% it prints
   — and an hour would have to fail about five times as often as usual before the printed number
   moved at all. A flat reading beside a worse hour is the expected result in every case, not
   evidence of a healthy radio; the hour comparison is the detector to watch. The run baseline is
   not a rolling 24 h median: it takes the earlier level before the newest bad run, falling back
   to since-boot when the run fills the completed-hour history. The separately displayed 24 h
   median describes the loaded level; it does not replace the baseline. The since-boot attempts
   share and the driver's rate stay the absolute readings. The
   earlier "two APs on channel 13" question is closed: `ra0` is the 2.4 GHz access point, `rax0` the
   5 GHz one, and `apcli0`/`apclix0` are client-mode interfaces on the same radios.
   **Recheck 2026-11-20:** the retained log held 514 good reads over 2.0 days; 34 complete hourly
   windows could be scored, and each band had exactly one `much worse` hour (2.4 GHz 27.8% failed
   attempts against a 12.7% usual at 11-19 04:00Z; 5 GHz 16.0% against 5.9% at 11-18 22:00Z).
   The longest run of consecutive `much worse` hours on either band was one, so the comparison
   stays display-only and no alarm duty is warranted. The trigger to revisit is two consecutive
   `much worse` hours on one band, or a sustained run that the window already labels `Nh+`
   (e.g. `2h+`); both are visible in the pane before any new signal is added.

   **Recheck 2026-12-24 23:30Z:** the trigger was met on 5 GHz. The window read `5 GHz 23.0%
   last 58 min, much worse 11h+ (usual 7.1%; the band has run above it for at least 11 h,
   median of 23 measured hours 9.7%)`; hourly counters show the failed share jumped from
   7-10% through 12-24 12Z to 19-27% from 13Z onward (RX CRC also rose, 2.3M at 19Z). The only
    client on 5 GHz is WIN-Q6GL9FIR3QI at -34 dBm, so this is retry/contention on a strong
    link, not distance. **Decision:** add the `network-wifi-quality` duty (checker subcommand
    `wifi-quality`): RED when a band is `much worse` than its rested baseline for two
    consecutive completed hours or in the current hour after one such hour; a single bad hour
    and a band with no usual stay GREEN; missing/stale counters are UNKNOWN. The window
    comparison stays as it was; the duty reuses its hourly scoring. Recheck the first run
    after delivery and confirm one calm hour clears it.
    **Follow-up fix (2026-12-24 23:40Z):** that parenthetical was one 105-char clause (`_clause_bounds`
    does not split inside parentheses), so `_value_first` dropped it whole at 80 and 120 columns; the
    live 80-column pane showed `5 GHz 24.2% last 52 min, 10.5% failed since boot …` with no `much
    worse`. The run note is now a separate clause after the short verdict (`much worse 11h+ (usual
    7.1%), the band has run above it for at least 11 h, median of 23 measured hours 9.7%`), so the
    verdict survives at 80 columns and the note returns at 192; a regression test pins both widths.
    **Follow-up (2026-12-25 04:45Z):** the duty flapped off during the same run: recorded rows
    read RED 18:01Z, GREEN 02:00Z, RED 04:04Z, GREEN 04:34Z. At 04:34Z the rolling hour was
    19.2% against usual 9.4% (`worse`, just under the 19.4% much-worse bar) while completed
    hours were 21.2%, 15.5%, a hole, 20.7%, 22.4%: the band had been elevated for 14 h. The
    detector now keeps RED while the current rolling hour is still worse once the completed
    run has at least two hours and includes a much-worse hour, and clears on a calm hour. The
    causal test also closed the load hypothesis: 5 GHz stayed ~15% failed when traffic fell
    to ~2.5 tx/s in 02:30-03:30Z against ~1% at the same idle traffic before the change, and
    the onset at 11:50Z coincided with the only 5 GHz client WIN-Q6GL9FIR3QI dropping from
    -32.6 dBm / 433 Mbps to -34.9 dBm / 269 Mbps; channel, noise and survey neighbours held.
    **Follow-up (2026-12-25 05:28Z):** after `3f50fc5b1` delivered, the signal message read
    `for 15h+` while the same window called the band `worse 3h+`: the 01Z completed hour had
    49 min of counter span (under the 50-min coverage bar, a hole), and the baseline helper
    bridged it to report 15 known hours. The state message now uses the unbroken run length
    (3 completed hours), so signal and window agree; a regression test pins a hole at three
    hours back and the live message was re-read as `for 3h+`; the pin now contains the fix
    (`bc93ba0b5`; live cause file at 06:37Z read `for 4h+`).
    **Follow-up (2026-12-25 07:00Z):** the window could not show the rate step itself: `WI-FI`
    carries dBm only (live iwinfo) and `RECORDED 5-MIN` compared just the last six reads, so the
    11:44Z drop from rx/tx 390/433 to 292/325 Mbps was invisible. The view adds one indented
    `rate` continuation row per client step under `WI-FI QUALITY` when a present client's
    combined hourly rx/tx rate (the geometric mean of the two hourly medians) is at least 12%
    below the geometric mean of its level over up to six completed hours before the step, for
    two or more consecutive completed hours (hole or recovery ends the run; `wifi_rate_steps`,
    `wifi_rate_step_note`; tests in `tests/test_network_view.py`). It moved there from
    `RECORDED 5-MIN` on 2026-12-25 07:40Z because `RECORDED 5-MIN` is the first row the fitting
    cuts at the household 192x42 pane, leaving the step invisible beside the visible 5 GHz
    verdict. A single 120-character `link rate:` row lost its onset and every later step on the
    narrow 80-column window (live 12:02Z), so since `3a02b4e68` each step is its own row,
    longest held first (up to two), with the head before the first comma fitting 64 columns:
    `rate WIN-Q6GL9FIR3QI 5GHz 390/433→292/325, since 12-24 12Z, held 19.1 h; observed, not a
    verdict`.
    **Follow-up (2027-01-01 12:00Z):** the frame grew to 61 rows at 192x42, so the wide fitting
    kept the rate-step rows (and the bonus TCP RETRANS / PAPERVPN END / TUNNEL TRANSFER rows)
    and cut `ROUTER LOAD`, `ROUTER`, `UPLINK` and `WAN LINK` every frame, hiding the charter's
    router/uplink answers. Link-rate steps now yield before those counters when the wide pane
    is over budget (and the note-making drop spends them first), as do those bonus rows; the
    step still shows when the room exists. Regression test:
    `test_fit_pane_wide_cuts_rate_steps_and_bonus_rows_before_router_counters`.
