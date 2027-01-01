# Requirements on the goluboytooth bridge

Mishe's voice in the house goes through the goluboytooth (gbt) bridge: every spoken line and the
pre-recorded "Yes" clip are streamed to the Bose speaker through the gbt hub, with the Note3 only
as the fallback. The household's goal for now (Ilya, 2026-12-19) is the Bose speaker as **both
the primary microphone and the voice, operated through gbt**. The `speaker` role in the
`tauftauf` plant is the main driver of these requirements. This page states what Mishe needs the
bridge to do, so gbt can hold it under its own acceptance rows in gbt's `docs/acceptance.md`.
Measurements are from 2026-12-19 UTC; no device address, household speech or audio is written
here.

Mishe's own side is in `checks/gbt-speaker-usage.py` (the `speaker-usage` reading written into
gbt's site home; a speaker link that reads `not-connected` is named as a disconnected link —
RED, not UNKNOWN, even when no `pw-play` is running because there is no sink for the bridge to
play to — distinct from a bridge misroute to the default sink), `checks/household-mouth.py` (which output a line actually reached),
`tools/household_responder.py` (the mouth: Bose first, Note3 fallback),
`tools/household_call_watcher.py` (first asks `tools/household_intent.py` what a call naming Mishe
needs — fixed device phrases act directly, chat answers aloud, `nothing` stays silent — and only
`task`, confirmed `long_lived` and `unsure` or failed intent play the "Yes" clip and send the call
as a DM that wakes the `speaker` mind), and the `speaker` role's interactive omp session
(`src/mishe_tauftauf/engine_omp_rpc.py`), which receives new room talk and addressed messages as
text updates while it is awake and answers through the mouth.


## R1 — Volume is controllable and stays where it was set

Observed: the bridge sets the speaker sink to 100% on every stream start/reconnect
(gbt's `packaging/gbt-audio.sh`, journal `audio: speaker sink found; volume 100%`; sink read 100% at
17:40Z). The household asked for a quieter speaker and Mishe has no way to change it; a manual
lower level is overwritten at the next pipeline restart.

Required:

- A persisted desired volume (config or control file) applied when the stream starts or
  reconnects, never reset to 100% by the bridge. Pick a sane speech default.
- A way for Mishe on the same host to set and read it without restarting the bridge (for example
  a `netaudio volume <0..100>` subcommand, or a documented control file plus command). The next
  start/reconnect keeps the set value.
- A log/journal line with the applied volume on start/reconnect.

Acceptance without radio: fake `pactl`/`pw-play` tests show the configured volume applied at
start, a changed volume kept across a forced pipeline restart/reconnect, and the logged value
matching the sink.

Landed and observed 2026-12-19 (gbt `main`, acceptance row 4.2 verified): the bridge reads the
persisted level (`~/.config/goluboytooth/volume`, default 60), applies it at start and keeps it
across the run; `netaudio volume [0..100]` sets it live without a restart. Deployed here after
`~/.local/bin/netaudio` and `~/.local/bin/gbt-audio` were found older than their sources: the
installed netaudio had no `volume` subcommand and the installed bridge forced 100%. With the
fresh builds the journal reads `audio: speaker sink found; volume 40%` and a set to 35% reached
the sink within one verify pass.

Mishe's side: fixed volume phrases ("громче", "тише", "громкость N") are System 0 and the call
watcher applies them directly with `netaudio volume N` without waking a mind; so is any request the
intent step labels `device`. A request it labels `task` reaches the `speaker` mind through the call
watcher's DM with its text-around-us context; the answering mind sets the level with
`netaudio volume N`, and a live set reaches the sink within one verify pass. There is no fixed
volume ceiling:
the household asked on 2026-12-20 to drop the earlier 50% cap and have the speaker a bit louder (70% chosen then), so
the voice follows the level they ask for across the sink's 0..100 range without clamping spoken
requests to 50.

## R2 — Truthful stream status, not only the BlueZ link word

Observed: `~/.config/goluboytooth/link-status` read `connected` while the inner `pw-play` fed the
default S/PDIF sink for two days (until 2026-12-19 11:29Z); a card profile switch moved the live
stream to S/PDIF while `link-status` stayed `connected` (13:30Z). Mishe had to read
`/proc/<pw-play>/io` and `pw-link -l` itself to know where audio went, and a send at 16:45Z failed
with no cause visible anywhere while Mishe's own last reading was stale GREEN (16:29Z).

Required: a machine-readable, atomically replaced status file from the bridge at a documented path
with at least: write time, link word, speaker sink name, the stream's actual sink / whether it is
linked to the speaker sink, flowing or not draining, volume, and the last send/route error (if
any). No device address if gbt treats it as log output. A timestamp so a consumer marks a stale
file UNKNOWN. `link-status` stays for compatibility, but the bridge's status must not report a
healthy route while the stream is on another sink.

Acceptance without radio: a fake harness drives startup-race fallback (stream on the default sink
-> status says misrouted / not on the speaker), recovery to the speaker, speaker sink
removal/return, volume change, and link disconnect; each state's fields are correct and staleness
by timestamp is visible.

2026-12-21 06:05Z observation (R2, status consumer side): the one-shot status command
`goluboytooth DEVICES.json [STATUS_FILE]` does not return. `~/.local/bin/goluboytooth
~/.config/goluboytooth/devices.json ~/.config/goluboytooth/stream-status` printed
`speaker: connected` and kept running until killed (8 s timeout, rc 124); `strace` shows it
re-opens `stream-status`, falls back to the literal `openat("stream-status") = ENOENT`, prints
`speaker: UNKNOWN (BlueZ or the site file cannot be read)` and sleeps 5 s, in a loop. With no
arguments at all the same loop runs from the start. So a consumer (or a person) asking the
bridge once gets no exit and no final word, while the bridge-owned status file itself is fresh
and correct (written this minute: linked to the Bose sink, flowing, volume 50, capture flowing
on `capture.fifo`, no error). Mishe's own checks read the file, not the CLI, so the spoken path
is unaffected; the resolver is gbt (builder/breaker), the bounded action is a documented
one-shot mode that prints the file's state and exits. Detection: the next consumer that
shells out to the CLI hangs; until then this stays OPEN.

2026-12-21 06:24Z resolved (gbt `main` 49b6bb5, installed at 06:21Z): `goluboytooth --once
[DEVICES.json] [STATUS_FILE]` prints the state and exits. Live here:
`goluboytooth --once ~/.config/goluboytooth/devices.json ~/.config/goluboytooth/stream-status`
printed `speaker: connected` with rc 0; with no arguments it prints the usage line and exits 3.
The bridge status file stayed fresh and correct through the change (linked to the Bose sink,
flowing, volume 50, capture flowing, no error), so the spoken path was never affected.

## R3 — A failed send names its cause

Observed: at 16:45Z Mishe's `netaudio send` to the hub failed and the line fell back to the Note3
with no recorded reason anywhere; Mishe's last speaker reading was GREEN at 16:29Z. The hub gives
`send` no per-stream state.

Required: `netaudio send` exits non-zero with one documented reason line on stderr when the hub or
route is down or not ready (and documents whether it waits or queues). Alternatively the hub
publishes the last stream error in R2's status; a bounded wait/retry is specified.

Acceptance without radio: tests for no receiver listening, route down/misrouted and sink missing:
`send` exits non-zero naming the cause; a healthy route exits zero.

## R4 — Recovery without a person (Mishe's dependency on gbt's owner rows)

Mishe speaks only when called. The speaker switched off and on, the hub rebooted and `bluetoothd`
restarted must bring sound back with nobody touching a computer (gbt acceptance rows 2.6-2.8 are
still `owner`). Mishe's mouth detector treats a Note3 fallback while the speaker path reads GREEN as
RED, so the bridge must not leave the speaker path silently down. Keep those rows visible and name
the resolver when hardware access is needed.

## R5 — Acceptance rows and reply

Add these requirements as rows in gbt's `docs/acceptance.md` (or point to the row that carries
each), implement them with no-radio tests under gbt's `tools/gate.sh`, and tell the tauftauf plant
when each is landed/verified by a DM on gbt's tape (`[dm] to=speaker`, naming the commit ids).
Mishe's `speaker` role is the main driver of these requirements for now; it reads the gbt tape,
the `speaker-usage` reading and the bridge status to confirm the live result, and files each
loose requirement as a bounded follow-up.

## R6 — The Bose is both the primary microphone and the voice, through gbt

Goal (Ilya, 2026-12-19): the household wants to talk to Mishe and hear it through the Bose
speaker alone, operating it through the goluboytooth bridge. Today the mouth already goes to the
Bose through the gbt hub (R1–R3), but the ears do not: the listener captures the USB camera
microphone (`plughw:CARD=Camera,DEV=0`). The Bose card's HFP microphone source delivered
only a short profile-switch transient and then digital silence in the 2026-12-19 probe;
from 2026-12-20 the bridge's FIFO carries room audio, but the 18:32Z probe holds decoded
no speech in either HFP codec, and the listener's rows since show FIFO speech transcribed
in bursts (17Z 1799 words against 18Z 0), so the path is intermittent, not silent (details
in `docs/reference-audio-listener.md` and the dated entries below).
Switching the card to an HFP profile also pulls the live
playback stream off the A2DP sink unless the bridge handles it.

Required:
- The bridge keeps the Bose playable (A2DP sink, R1–R3) while also providing the Bose's microphone
  as a usable host capture path — through the gbt hub or a documented device/profile switch the
  bridge owns. The path must carry speech at ordinary distance with levels and a device name the
  listener can select, and must not drop the speaker playback when selected.
- A documented listener device/target for the Bose microphone (for example via an environment
  variable or a path the listener resolves through gbt) so `speaker` can make the Bose the primary
  microphone; the USB camera stays as the fallback until this lands.
- The host-side path is observable: the bridge status names the capture device/target and whether
  it is flowing or failed, so a failed microphone reads UNKNOWN/RED rather than silent audio.
- Acceptance without radio: fake capture/playback harness tests show the Bose capture path
  selected, audio flowing from it into the listener, and the A2DP speaker playback intact across
  sink loss and reconnect.

Filed 2026-12-19 in gbt as acceptance row 4.5 (bridge owns
`~/.config/goluboytooth/capture.fifo`, publishes `capture_device`/`capture_target`/
`capture_flowing`/`capture_error`, and has harness tests for the failure cases); the
Windows/other Wi-Fi sender is row 4.6 (`verified` for the cross-build and the documented
command; a real Windows PC playback is still an owner exercise); the live mouth path is rows
4.1–4.4 (`verified`). What is established on this host: the Bose Revolve has a built-in
speakerphone microphone (product specification; the earlier
note that it has no microphone path was an inference from silent capture, not hardware fact).
Switching the card to `headset-head-unit-msbc` or `headset-head-unit` exposes a PipeWire
`bluez_input` source, but the 2026-12-19 probes saw only a short transient then digital
silence (RMS ~7–18 of 32768) and a case-sensitive pactl card-name bug kept `gbt-audio` from
switching the profile at all.

2026-12-20 14:22Z live exercise after gbt commit `e8886a2` (uppercase `bluez_card` name):
capture now starts and carries audio. Opening `capture.fifo` switched the card to
`headset-head-unit-msbc`, `capture_device` was set, and five seconds of 16 kHz mono s16le
read 160000 bytes with per-second RMS 2909, 13, 5, 1135, 518 (peak 24166), so the Bose
microphone delivers ordinary room audio, not just a transient. Playback stayed linked to the
speaker sink through the switch.

Open defect fixed 2026-12-20: gbt commit `95b6187` makes the capture waiter probe fd 3
while `pw-record` runs, kill the recorder on broken pipe and record exit 141 so
`manage_capture` restores `a2dp-sink`. Reinstalled the hub from gbt main and verified
live twice (14:37:14Z and 14:37:31Z): closing `capture.fifo` ended `pw-record` within a
second, `capture_flowing` read false, the card returned to `a2dp-sink`, volume 70, and
the playback stream relinked to the speaker sink (it briefly logged `move_back_failed`
while the profile switched, then linked and flowed). Capture still delivers audio
(12300 bytes read in 0.6 s during the second open).

Listener wiring (this repository): `tools/audio_listener.py listen --capture-fifo PATH`
now reads the bridge FIFO through `cat` when the FIFO exists and gbt's `stream-status`
is fresh (≤15 s), and falls back to `--device` (the USB camera) when the bridge is
missing or stale. Closing the reader on stop/suspend is what triggers the bridge's
profile restore, so the listener releases the HFP profile whenever it is not
capturing.

2026-12-20 15:15Z live exercise after reinstalling the hub from pushed gbt main
(`35ccb5c`, reaper race fix): holding the FIFO open 7.2 s delivered 7.17 s of
16 kHz mono s16le (nonzero RMS ~1127), `capture_flowing` true after ~2.4 s and the
playback stream linked and flowing; closing it restored `a2dp-sink`, volume and
`capture_device: null` within 0.5 s with no `pw-record` left. The resident unit now
passes `--capture-fifo /home/mesh-home/.config/goluboytooth/capture.fifo`
(restarted 15:17:53Z); `audio-listener-status.json` names the FIFO and the listener
captured 66 s / 8 segments in its first 90 s, with transcript rows arriving.

Tradeoff observed live: while the FIFO is held open the card is on
`headset-head-unit-msbc` and playback is narrowband HFP — a test line played in HFP
sounded dull to the room, and gbt logs `volume UNKNOWN` each second during capture.
The listener therefore closes the FIFO while `speaking.lock` holds; the bridge
restores `a2dp-sink` and the reply plays in A2DP. `household_responder.py`'s
`wait_capture_released()` waits up to 3 s for `stream-status` to show the capture
ended (missing/stale/malformed status is UNKNOWN and never blocks) before starting
Bose playback, so a fast line does not start mid-switch. Reopening the FIFO after a
reply cost ~2.4 s before `capture_flowing` was true again on 2026-12-20; the
2026-12-31 observation below puts the restore gap at 9–40 s (24–40 s on the first four samples,
9 s on the fifth), not a fixed 24–40 s. (The ack clip's path changed at 20:47Z below, when it too
took the speaking lock.) Remaining R6 steps:
breaker's re-attack of row 4.5 (row 4.5 is `verified` in gbt's acceptance), and the USB
camera stays as the fallback whenever the bridge status is stale.
The HFP-playback question is answered, not open: while a capture listener holds the FIFO the
card must stay in the HFP profile, so playback during capture is narrowband (gbt
gbt's `docs/deploy.md`: the bridge "does not switch back to `a2dp-sink` behind an open FIFO because
that removes the HFP capture source and ends the session"). The listener therefore closes the
FIFO while `speaking.lock` holds, and the mouth switches back to `a2dp-sink` before it speaks.

2026-12-20 19:20Z observation on the raspy voice: during a real spoken line (`speak` in the
foreground, lock held, `pw-play` running) the card was sampled every 0.5 s. The first sample,
about 0.5 s in, was still on `headset-head-unit-msbc`; the next sample, about 1 s in, read
`a2dp-sink` after the bridge logged "capture listener disconnected; restoring playback
profile". The mouth's `wait_capture_released()` saw `capture_device` set with
`capture_flowing: false` and, because `bridge_stream_status()` treats a published device as
active, waited the full 3 s before sending, so it did not start before the restore. What is
not yet established is why the room still hears a raspy, broken voice: the `pw-play` stream
shows a growing ERR counter in `pw-top` (~1850 and rising), and the sink's format after the
HFP session is `s16le 1ch 16000Hz` until the card is switched to `a2dp-sink` again, so a line
sent while the sink is still narrowband (or a stream not renegotiated after the profile
change) would sound exactly like that.

2026-12-20 20:00Z: forcing `pactl set-card-profile bluez_card.28_11_A5_B8_9E_A2 a2dp-sink`
before a line changed the sink from narrowband HFP (`s16le 1ch 16000Hz`) to
`s16le 2ch 44100Hz`, and the room said "стало намного лучше". So the narrowband sink after
capture is the working explanation of the rasp. `household_responder.py` now calls
`ensure_play_profile()` after `wait_capture_released()` on every Bose line (pactl missing,
card absent or switch failing is printed and never blocks speech; test
`test_a_missing_profile_tool_does_not_block_speech`).

2026-12-20 20:47Z: the ack clip now takes the same path as a line. `ack()` writes
`speaking.lock`, calls `wait_capture_released()` and `ensure_play_profile()` before the
Bose send, and releases the lock in a `finally` clause when the clip ends; the listener
reopens capture afterwards as it does after a reply. Host smoke: with capture open and
the sink at `s16le 1ch 16000Hz`, holding the lock released capture and the profile switch
gave `s16le 2ch 44100Hz`; a real `ack()` then logged `target: bose` with the sink at
`s16le 2ch 44100Hz` (commit `fc5401208`, test
`test_the_ack_clip_holds_the_speaking_lock_while_it_plays`). The room's verdict on the
short "Yes" is still unasked.

2026-12-20 21:22Z: the room said "звук хрипит и обрывается". Cause: `pactl set-card-profile`
returns before the switch completes, so a line started mid-switch could still stream into the
HFP sink. `ensure_play_profile()` now waits (bounded, 3 s) through `wait_play_route()` until
`stream-status` reports capture ended and the stream linked to the speaker sink; missing,
stale or malformed status is UNKNOWN and never delays speech (decoder
`household_text.bridge_stream_linked()`, tests
`test_a_line_waits_until_the_play_route_is_live_before_it_starts` and the linked cases in
`test_the_bridge_status_reader_decodes_capture_state`). Host smoke at 21:22Z: capture open on
HFP before the call; `ensure_play_profile()` took 1.53 s, and afterwards capture was ended
with the sink at `s16le 2ch 44100Hz`, and a real line started only after the bridge's
"capture profile restored to a2dp-sink" journal row. The room's verdict on this line is
recorded: at 21:22:48Z the transcript heard "слышно да да д стало прям очень круто", and the
21:24Z reply acknowledged it; the rasp is gone on the live path. The room's verdict on the
short "Yes" ack clip is still unasked.

2026-12-21 09:05-09:12Z observation: capture was held continuously since 04:45Z (the FIFO
pair `cat capture.fifo` / `pw-record` started right after the last speaking event), so the
card stayed `headset-head-unit-msbc` and playback was narrowband for 4 h 25 m, while
`stream-status` correctly said `capture_flowing: true`. The listener *was* consuming: its
process rchar grew and the `cat` stdout pipe belongs to the listener's fd 4, so this is the
documented HFP tradeoff (capture open in silence keeps the card on HFP), not a broken reader.
An earlier version of this note claimed a stale reader with no consumer; that was wrong
(the pipe inode check shows the reader) and is corrected here. `goluboytooth-audio.service`
was restarted at 09:11Z: the bridge restored `a2dp-sink`, the listener reopened the FIFO within
a second and `capture_flowing` was true again shortly after, volume 50. Open question, not a
defect: whether the listener should release the FIFO after a stretch of no speech so playback
stays A2DP between calls (the mouth already switches profile before a line). Separately, the
persisted volume survived the restart at 50 (`netaudio volume` reads it), so R1's persistence
held across a real reconnect here.

`goluboytooth --help` and `goluboytooth /nonexistent/devices.json` do not exit: `invocation()`
(`src/main.zig:109`) accepts them as DEVICES.json and the loop runs every 5 s with
`speaker: UNKNOWN (BlueZ or the site file cannot be read)` (rc 124 under a 3 s timeout). Only a
bare `goluboytooth` prints the usage line and exits 3, while gbt's `docs/deploy.md` says bad
arguments print usage and exit 3. `--once /nonexistent/devices.json` exits 0 with the same UNKNOWN line.
The resolver is gbt (breaker); the bounded fix is to reject `--help` and any `-`-prefixed
argument where a path is expected, and to exit non-zero when DEVICES.json cannot be read.

2026-12-21 14:08Z: the `--once` clobber is fixed and installed (gbt `main` 3d3f263):
`goluboytooth --once /nonexistent/devices.json STATUS_FILE` exits 1 and leaves STATUS_FILE
byte-for-byte unchanged (a sentinel document survived), while a readable DEVICES.json writes
`connected` and exits 0. `gbt-audio --help` and `gbt-audio stray` also print usage and exit 3
now (8b58fce installed), so the 13:12Z second-bridge note is closed on this host.

2026-12-21 18:34Z: the last open item of the argument gaps is fixed too. gbt `main` c1df384
("goluboytooth: refuse dash-prefixed arguments as paths") is installed: `goluboytooth --help`
and `goluboytooth --version` both print the usage line and exit 3 (checked from /tmp, rc=3).
A bad path in loop mode still retries every 5 s (`goluboytooth /nonexistent/devices.json`
prints the UNKNOWN line, rc 124 under a 5 s timeout), which is the long-running bridge's
normal retry, not a defect; the one-shot mode is the one that must (and now does) fail without
writing.

2026-12-21 10:12-10:15Z observation (R2, status producer side, more serious than the argument
gaps above because it corrupts good state): `goluboytooth --once DEVICES.json STATUS_FILE`
writes the STATUS_FILE it is given even when it cannot read DEVICES.json, and it writes only
the BlueZ link word. Run from this checkout at 10:03Z as
`goluboytooth --once devices.json stream-status` (with no `devices.json` in the working
directory) it exited 0 with `speaker: UNKNOWN (BlueZ or the site file cannot be read)` and
left a `stream-status` file containing `not-connected` in the repository. The bridge's real
status file is `~/.config/goluboytooth/stream-status`, and it is rewritten every second by
`goluboytooth-audio.service`, so a mistaken path is visible (a stray file) and self-heals;
but the same command pointed at the real status file with a bad DEVICES.json would overwrite
the fresh rich document (linked, flowing, volume, capture state) with the single word
`not-connected` for up to one second, which a consumer reading in that window would take as a
true link failure. Confirmed again at 10:15Z: `goluboytooth --once /nonexistent/devices.json
/var/tmp/probe-status.txt` exits 0 and writes `not-connected`. The resolver is gbt (breaker):
`--once` should exit non-zero without writing STATUS_FILE when DEVICES.json cannot be read
(it already exits 1 when STATUS_FILE itself cannot be written, row 4.8). Mishe's side: the
stray file was removed from the checkout, and our consumers read the bridge's own file, not a
CLI-written one.

2026-12-21 13:55Z, the clobber reproduced directly against a good status document: with
`/nonexistent/devices.json` and a STATUS_FILE holding the bridge's real fields
(`{"written":...,"link":"connected","linked":true,"flowing":true,"volume":50}`), `goluboytooth
--once` printed the UNKNOWN line, exited 0 and replaced the file with `not-connected`. The same
command with a readable DEVICES.json replaces it with `connected`, i.e. the one-shot writes only
the link word over whatever was there. So the window the 10:12Z note describes is not a race
between two writers: pointed at the real `stream-status` the one-shot destroys the rich
document until the bridge's next second. Resolver is gbt (breaker); the bounded fix stays
"exit non-zero and write nothing when DEVICES.json cannot be read".

2026-12-21 10:04-10:15Z capture state: the FIFO pair from 09:11Z has been held with no further
profile churn (`goluboytooth-audio.service` journal shows one `capture profile ... selected`
row since the restart), `capture_flowing: true`, volume 50, and the listener spent the hour
analysing (status: 3392 s captured, coverage 0.942 GREEN, 6 drops, 17 restarts over its
lifetime). A five-second read from the Bose `bluez_input` source at wideband settings (44.1 kHz
stereo s16) delivered 75144 bytes with per-fraction RMS 526, 724, 873, 624, 171 (peak 2713),
i.e. real room audio, not digital silence; the listener still asks for 16 kHz mono, which is
what the HFP/mSBC source delivers, so this probe only confirms the source carries sound. The
open question from 09:12Z (release the FIFO after a stretch of no speech) is unchanged: no
room complaint, so no change yet.

2026-12-21 10:41-11:01Z, A2DP profile lost on the Bose link (resolved). The room called at
10:36:55Z; the Bose played (three lines at 10:42-10:47Z, `target: bose`) but the mouth's
`ensure_play_profile()` failed every time (`card profile not set rc=1: 'Failure: No such
entity'`), the Bose mic read digital silence (RMS 0 in every listener segment), and the card
offered only `off`, `audio-gateway` and the `headset-head-unit` profiles - no `a2dp-sink` at
all. bluetoothd logged `a2dp-sink profile connect failed ... Device or resource busy` and
wireplumber `sbc_decode failed: -3`. Cause: the BlueZ/hub state had wedged the A2DP endpoint
negotiation while the HFP (mSBC) session stayed up, so capture and playback both ran
narrowband with a silent microphone. Repairs tried in order: Bose disconnect/connect (mic
level returned, RMS ~100, but A2DP did not), card `off` then reconnect, hub and listener
restarts, adapter power cycle - all kept `headset-head-unit-msbc` and refused `a2dp-sink`.
`sudo systemctl restart bluetooth` restored the A2DP endpoint registration; `pactl
set-card-profile ... a2dp-sink` then succeeded (48 kHz stereo sink), the hub and listener
were restarted, and the listener's gate rows went from `DROP energy: silence (RMS 0)` to
`PASS` with RMS 650-765 on the HFP mic after capture reopened. Lesson for the bridge: the
mouth's profile failure is printed and never blocks speech, so a line can play narrowband
while the status file still reads healthy (`linked: true, flowing: true`); the profile error
line in stderr is the only signal that the wideband path is gone. gbt could publish the
card's active profile and whether `a2dp-sink` is available in `stream-status` so this state
is observable instead of inferred.

2026-12-21 11:07Z recheck, and the mouth's side of that lesson (commit `c199b71f8`). The
Bose link was up and `stream-status` fresh and healthy (`linked: true, flowing: true`,
volume 50, capture flowing), but the card was on `headset-head-unit-msbc` with `a2dp-sink`
listed as available: the listener holds capture open in silence, so HFP stays selected
(the documented tradeoff above) and playback is 16 kHz mono in between calls. The mouth
already switches the profile before each line, so this is not a defect; what was missing
was evidence. `ensure_play_profile()` now returns the cause when the switch fails,
`speak()` and `ack()` write it as `profile_why` on their `responder.jsonl` rows, and
`checks/household-mouth.py` judges a speaker line carrying `profile_why` as UNKNOWN
instead of GREEN (UNKNOWN, not RED: the route can be fine and the line audible). Live:
lines at 11:15Z and 11:16Z played on the Bose and read GREEN, and the room's 11:16Z call
was answered. The bridge request stands (DM 367): publish the card's active profile and
whether `a2dp-sink` is available in `stream-status`, so a profile failure is visible
without the mouth's stderr.

2026-12-21 13:12-13:14Z: `gbt-audio` ignores its arguments. `gbt-audio --help` does not print
usage: it starts a second bridge beside the running service, and that copy opened its own
`pw-record` on the Bose HFP source and its own reader of `capture.fifo` alongside the
listener's. It looped `audio: stream did not appear; restarting` while the real bridge stayed
linked and flowing, so the status file was honest throughout and nothing was lost; the probe's
child pipeline outlived the command timeout (reparented) and was killed by hand. The resolver is
gbt: `gbt-audio` should print usage and exit for unknown options instead of starting the
service, and the documented one-shot status query stays `goluboytooth --once DEVICES.json
STATUS_FILE` (never `gbt-audio <args>`). `netaudio` likewise has only `send`, `receive` and
`volume`: `netaudio stream-status` prints the usage line and exits 3.

2026-12-21 11:41Z onward: the Bose microphone went digitally silent. The listener's rows fell
from RMS 300-1100 (real room audio) to RMS 4-8 at 11:41Z and stayed there; every segment since
was dropped by the energy gate, so no room talk was transcribed for 2.5 h while `stream-status`
correctly said `capture_flowing: true` and the listener heartbeat stayed GREEN on coverage.
Probes at 14:17-14:25Z: the live `bluez_input` source read RMS ~6 (peak ~30) under
`headset-head-unit-msbc` (three repeats: 46, 61, 11), ~40-47 under `headset-head-unit` and
`-cvsd` (77 on a repeat), while the USB camera reads RMS ~315. A tone played to the Bose
speaker at ordinary volume did not appear in the mic recording (best 0.25 s RMS 7.5 against a
6000-count tone), so the microphone hears neither the room nor the speaker's own output. A
fresh capture session after restarting the listener was silent too, so this is not a stale
reader. `sbc_decode failed: -3` appears in wireplumber's journal through this period; the
cause of the mic muting is not established yet (the speaker plays fine and the card is on
HFP). Resolver: gbt (breaker) for the bridge side, speaker for the diagnosis. What I changed
on my side (commit `2310ff0d7`): the listener now counts silence-level segments apart from
segments with room sound and reports `silent_s`/`room_s`/`silent_share` in its status; a
heartbeat with no room sound over 120 s reads UNKNOWN with "the microphone source is silent,
not the room", never GREEN. Bounded next action: check the Bose firmware/hub state
(disconnect/reconnect the speaker and re-probe) and ask gbt whether the HFP capture path can
report a content-level reading so a silent mic is visible in `stream-status`.

14:36-14:38Z, the reconnect was tried: `bluetoothctl disconnect` then `connect` succeeded (the
first connect failed with "br-connection-already-connected" while the card had not yet
reappeared), the card and HFP source came back, and the mic still read RMS ~7.6 (best 0.25 s
RMS 9.0 against the 6000-count tone played at 80%) - so the speaker side of the reconnect did
not restore the microphone. The DM to gbt's builder is on gbt's tape (entry 381).

2026-12-21 15:03-15:28Z, the mSBC capture link was delivering comfort noise, not room
audio; selecting `headset-head-unit-cvsd` restored usable capture. Evidence: gbt's new
content-level fields in `stream-status` (commit `240af26`) read `capture_rms` 12-38,
`capture_nonzero_share` 97-98 on `headset-head-unit-msbc`; a direct `pw-record` on
`bluez_input` read RMS 14 (3 s); the listener's rows alternated RMS 12-17 with zcr ~6200
(comfort noise; dropped by the energy gate) and occasional speech bursts. Words arrived
only in bursts right after a profile re-selection (15:03:17-15:07:58, 15:23:39): a
transient FIFO stall at 15:17:34 and again at 15:23:29 closed the listener's reader, the
bridge restored `a2dp-sink` and re-selected msbc, logging a profile flap. Restarting the
bridge at 15:24:38 with `GBT_CAPTURE_PROFILE=headset-head-unit-cvsd` (now persisted as
`~/.config/systemd/user/goluboytooth-audio.service.d/capture-profile.conf`) gave
`card_profile: headset-head-unit-cvsd`, `capture_rms` 550-675 at start and 42-60 in
quiet, listener rows at zcr 1100-2700 (voice band) and RMS 50-1000, and continuous real
room speech transcribed ("сере да хватит путать ты попутал" 15:26:53, 15:27:00) with no
FIFO stall for 3 min. Resolver: gbt (builder) to make CVSD the shipped capture default
(or a verified preference) with a no-radio test that the chosen profile is selected and
reported, and to record the mSBC comfort-noise failure mode; until then the host carries
the drop-in. Mishe's side: the listener's `silent_s`/`room_s` counters from `2310ff0d7`
take 140 s silent / 430 s room and 15 text rows in the hour after CVSD came up.

2026-12-21 18:30Z: that resolver landed. gbt `main` `2d8f6d3` made CVSD the shipped capture
default, and the installed `~/.local/bin/gbt-audio` (16:11Z) now reads
`capture_profile="${GBT_CAPTURE_PROFILE:-headset-head-unit-cvsd}"` with the comment that mSBC
delivers comfort noise on this Bose. The host drop-in
`goluboytooth-audio.service.d/capture-profile.conf` therefore carried nothing the bridge does
not already do; it was removed and `daemon-reload` run (a backup stays under `SITE_HOME`, and
the running bridge kept its HFP session, so nothing restarted). The source itself is
`s16le 1ch 8000Hz` (CVSD's narrow band), but gbt runs `pw-record --rate 16000 --channels 1
--format s16`, so PipeWire resamples it and the listener's 16 kHz mono assumption matches what
arrives; there is no rate mismatch. The real cost of CVSD is the ~4 kHz band: sibilants and
some consonants blur, which the rough transcript above shows. The profile choice is settled;
whether a wideband path exists on this Bose (mSBC is wideband but delivered comfort noise)
stays with gbt.

2026-12-22 02:17-02:30Z diagnosis of a level collapse after a profile reselect. From
22:27-22:55Z every 7 s segment passed the gate at RMS ~400-670 (crest ~12, zcr ~2470);
at 22:56:40Z the bridge logged "capture profile headset-head-unit-cvsd selected" again,
and from 22:57Z every segment read RMS 20-125 (median 38, crest ~62 = impulsive clicks,
zcr ~1600), with only ~1 spike/minute above RMS 130 (each a single segment at RMS 600-700)
for the next 3.5 h while `stream-status` stayed `capture_flowing: true`,
`capture_nonzero_share` ~92-95 and `capture_rms` 6-10. Live probes at 02:19-02:31Z
agree: a 30 s direct `parecord` of `bluez_input` read RMS 44 (79.7% of samples under 10
counts, no periodic clicks), the bridge FIFO read RMS 34 over 154 s, and a 1 kHz tone
played twice to the Bose did not appear in the mic (best 1 s RMS 13 vs a 30%-amplitude
tone; weak evidence only, since a speakerphone suppresses its own playback from its mic
by echo cancellation, and the 03:05Z note below tests sensitivity with another source).
So the source now delivers room sound far below the RMS 300 gate with long
stretches of nothing, and the bridge's level fields read the same low level rather than
being stale. The CVSD profile is selected (card_profile is right), so this is not the old
mSBC comfort-noise case; what changed at 22:56 is not established. AirPods-style
auto-gain or the speaker's own DSP could move the level, but that is a hypothesis. Resolver:
gbt (breaker) to read the source's content level and compare it across a profile
reselect, with speaker owning the listener-side threshold and silence accounting. Bounded
next action: on the next real call, compare its transcript with mic RMS around it, and if
a call is missed while RMS stays under 200, check `bluez_input` dump and the bridge's
level meter before changing the listener.

2026-12-22 03:05-03:20Z: content-level probes on the Bose mic, continuing the 02:17Z
diagnosis (probes only, no household action). The level numbers alone were ambiguous, so
this wake asked whether the Bose mic carries the room's content at all.

- Simultaneous 20 s capture from the Bose mic and the USB camera mic (the listener's
  fallback, in the same room): low-band cross-correlation was 0.04 at the best lag and the
  100 ms envelope correlation was -0.11. (CORRECTED at 04:10Z, see the entry after this
  one: with the whole lag range searched and a speech-band envelope, the two mics agree at
  ~0.5 s lag, r +0.65. Zero-lag correlation is ~0 because of that delay, not because the
  Bose mic carries nothing.)
- A 440 Hz tone (60% amplitude, the loudest ordinary level) played to the Bose sink for 6 s
  while both mics recorded: the camera mic saw the tone band (440 Hz magnitude 281-290 in
  its loudest half-seconds), the Bose mic read 0-8 with RMS 11-86. A second run with the
  tone on the S/PDIF output was inconclusive: the Bose mic read RMS 21-242 with 440 Hz
  magnitude 0-17, the camera's recording was too short to overlap the tone. So the 440 Hz
  test on the Bose sink is the evidence: the Bose mic does not deliver the room's sound,
  not just a low level.
- The profile is not the difference: 5 s captures on cvsd, then msbc, then cvsd read
  per-1s RMS [52,45,27,24,9], [48,45,95,33,95], [28,12,30,59,40]. msbc is not better here.
- Source gain does scale what arrives: at 100% the same capture read [61,25,17,106], at
  200% [800,360,403,242] (peak 2239 -> 11714). So the path carries *something* amplified,
  it is just not the room.
- The 02:17Z "the mic barely hears its own speaker" tone test was weak evidence and is
  not a fault reading: a speakerphone runs its own echo cancellation, so its playback is
  suppressed in its mic by design. Only a non-Bose source tests sensitivity (as above).
- The listener's 10-minute median RMS was already 5-30 in the quiet hours of Dec 21, so
  part of the 02:17Z "collapse" is a quiet house at night; the current segments are also
  clickier (crest 30-50) than the 22:45Z broadband ones (crest ~12, zcr ~2470).

Reading at 03:05Z (partly corrected at 04:10Z): the bridge status is honest about
*flowing* (`capture_flowing: true`, `capture_rms` 6-111, `capture_nonzero_share` 92-98).
What is not established is why the level sits far below the camera's: the Bose's own
DSP/AGC, the CVSD link, or the HFP session state. Resolver: gbt (breaker) only for a
content-level reading across a profile reselect and a check of the HFP session state the
bridge opens; speaker keeps the listener threshold and silence accounting.
Detection if it recurs: `capture_rms` staying under ~150 for an hour while the camera mic
reads room levels of ~300.

2026-12-22 04:00-04:10Z: recheck of the 03:05Z content claim, and a correction of it.
Probes only, no household action. Method: simultaneous 10-15 s captures of the Bose
`bluez_input` source and the USB camera mic, twice, then a 300-3400 Hz envelope (8 ms
frames) correlated over every lag; the listener's own log was read alongside.

- With the whole lag range searched, the Bose and camera envelopes correlate strongly at
  a lag of about half a second: r +0.648 at -0.48 s (run 1, 10 s) and r +0.650 at -0.42 s
  (run 2, 14 s), while zero-lag r is -0.01 and -0.10. The peak survives a split-half check
  (first half 0.646, second half 0.688) and removing slow level trends (0.59 and 0.63).
  So the Bose mic does carry the room; the 03:05Z note read only the zero-lag value.
- Raw waveform correlation is still ~0 even at the envelope's best lag (best |r| 0.02 over
  +/-25 ms), so part of the half second is resampling or internal buffering, not a single
  constant clock offset; the speech-band modulation is what matches.
- Levels in these captures: Bose per-second RMS about 90-370 (peaks 1000-3000), the camera
  388.8 overall against the Bose's 209.0. Band ratios Bose/camera: 0.36 at 20-100 Hz,
  0.43 at 100-300, 0.53-0.58 from 300 Hz to 4.2 kHz. The Bose is quieter and thin at the
  bottom, not contentless.
- The listener sees the same: 3226 s of 3600 s counted as room sound, `silent_share`
  0.078, gate rows "PASS soft energy (RMS ~200-280)" with NO_SPEECH on a quiet night, and
  a quiet stretch at 03:59Z (RMS 133-147) dropped by the 300 threshold.

Reading: the earlier "carries no room content" line is retracted. What stays open for gbt
is a content-level reading across a profile reselect (the card still sits on
`headset-head-unit-cvsd`) and whether the ~0.5 s Bose-mic latency can shrink. No gbt action
is requested from this alone; speaker reopens with evidence if a reselect drops the
content-correlation.

2026-12-22 04:57-05:06Z: the intermittent low-gain state of the Bose mic, with content
evidence. Probes only, no household action. Sources named exactly from
`pactl list short sources`: `bluez_input.28_11_A5_B8_9E_A2.0` (the Bose HFP mic, card on
`headset-head-unit-cvsd`) against `alsa_input.usb-AVEO_Technology_Corp._USB2.0_Camera-02.mono-fallback`
(the listener's fallback, same room); 12-14 s paired `pw-record` captures at 16 kHz mono.

- High gain (04:59Z): Bose RMS 141.5, camera 875.8, and the 300-3400 Hz envelope (8 ms
  frames) correlates at r 0.949 with the Bose about 0.56 s later (zero-lag r -0.009). So in
  this state the Bose mic hears the room's content clearly.
- The gain then fell with no profile reselect: Bose RMS 141.5 at 04:59Z, 8.4 at 05:01Z,
  22.7 at 05:06Z, while `pactl` read the source at 100%, unmuted, and `stream-status` kept
  `card_profile: headset-head-unit-cvsd`, `capture_flowing: true`, `capture_rms` 6.
- In the low state the *content* collapses too, not only the level: two paired captures read
  Bose RMS 29.8 and 53.4 against camera 285.6 and 271.4, best envelope r 0.141 at 0.26 s and
  0.091 at 0.71 s. A pure attenuation would keep the correlation; this does not.
- The listener's rows in the same minutes read `DROP energy: silence (RMS 21-107 < threshold
  300)` with crest 51-79 (impulsive clicks), so the room is not transcribed while the source
  is in this state.

Reading: the Bose mic alternates between a usable state (r ~0.95, RMS ~150) and a state where
it carries clicks at RMS under ~110 with almost no room content, without a profile change and
with the source gain at 100%. gbt/breaker's 03:32Z finding (gain ~15 dB low, recovers on its
own) is the same state seen from the level side. What is not established is what toggles it
(Bose DSP/AGC, the HFP session, or the CVSD link). Resolver: gbt (breaker) for the bridge/HFP
session side; speaker keeps the listener's threshold and silence accounting. Bounded next
action: the next time the listener's DROP rows sit at RMS under 110 with crest above 40 for
more than two minutes, pair a Bose/camera capture and record which state the envelope
correlation is in, then compare across a bridge restart. Detection: envelope r at the best
positive lag below 0.3 while the camera reads room level (RMS above 200), twice in a row.

2026-12-22 05:30-05:32Z: the low-gain state recurred, and the detection above fired twice in
a row. Probes only, no household action. Method: two simultaneous 12 s `pw-record` captures
at 16 kHz mono, `--target bluez_input.28_11_A5_B8_9E_A2.0` (Bose HFP mic) against
`--target alsa_input.usb-AVEO_Technology_Corp._USB2.0_Camera-02.mono-fallback`, then the
same 8 ms, 300-3400 Hz envelope correlation over every lag.

- Pair 1 (05:31Z): Bose RMS 49.3, crest 63.0; camera RMS 270.9, crest 9.1. Zero-lag r -0.001;
  best r 0.074 at 0.58 s.
- Pair 2 (05:32Z): Bose RMS 36.2, crest 85.2; camera RMS 274.5, crest 9.4. Zero-lag r -0.005;
  best r 0.117 at -0.54 s.
- The listener's own rows at the same minutes (05:31-05:33Z) read `DROP energy: silence
  (RMS 11-58 < threshold 300)` with crest 50-114, so the room is not transcribed.
- One trap found and avoided: `pw-record` without `--target` follows the default source,
  which is the camera, so a "Bose" capture that way is byte-identical to the camera's
  (`cmp` IDENTICAL). Name the source explicitly.

Reading: the state from the 04:57-05:06Z entry persists at least 25 minutes later, across two
consecutive pairs, with the camera hearing the room normally. The cause is still not
established (Bose DSP/AGC, the HFP session, or the CVSD link). Resolver stays gbt (breaker)
for the bridge/HFP side; speaker keeps the listener threshold and silence accounting. Next
bounded action: compare a pair before and after a bridge restart to see if the restart
clears it, and read the HFP session state the bridge opens. Detection stays as above and has
now fired.

2026-12-22 05:35-05:44Z: the same low-gain state, and it survives every host-side restart. Probes
only, no household action. Same method and exact source names as the entry above; the camera
read room level (RMS 286-336) throughout, so the room was not silent.

- State at wake: `stream-status` fresh and honest (`linked: true, flowing: true`,
  `capture_flowing: true`, `card_profile: headset-head-unit-cvsd`, `capture_rms` 7-110,
  `capture_nonzero_share` ~95); source volume 100%, unmuted.
- Restarts do not clear it: disconnecting and reconnecting the Bose left the level low; a
  `goluboytooth-audio.service` restart left it low (before/after 4 s captures both mostly RMS
  7-15); a `sudo systemctl restart bluetooth` plus reconnect did not clear it either (best
  seconds RMS 49-118, still crest 60-87 against camera 300).
- Two paired 12 s captures after those restarts: Bose RMS 40.2 / 46.3, crest 60.7 / 87.5,
  camera 300.3 / 300.0, best envelope r 0.062 / 0.055. A 44.5 s pair at 05:43-05:44Z: Bose
  RMS 35.8 against camera 286.6, best r 0.022; on the 340 camera env frames above
  median+2 sigma, the Bose env at the +0.45 s lag averaged 12 against its overall mean 12,
  so the Bose mic shows no room content at all in this state.
- HCI trace (`sudo btmon -w`, 6 s of capture): SCO RX packets from the Bose carry RMS 39
  with per-second 72, 7, 59, 11, 18, 8 (peak 2337) - the same silent-with-bursts shape at the
  air interface, before any PipeWire resampling. So the host stack is not discarding room
  audio: the Bose is sending near-silence over SCO. SCO TX from the host was byte-zero
  (expected: nothing is played in HFP while capturing, and the speaker runs its own AEC).

Reading: this narrows the cause. The kernel logs `SCO packet for unknown connection handle N`
at each capture open, and the RX stream is continuous and correctly framed, so the air
interface and host are delivering what the Bose sends; the remaining candidates are the Bose
firmware/DSP (its own noise suppression or AGC latching low) and the SCO link's payload being
discarded inside the speaker. gbt (breaker) can check the negotiated SCO parameters and
whether a different HFP profile or sample rate changes RX; speaker keeps the listener
threshold and silence accounting. Detection stays as above and has fired again. No repository
change came from this; it is recorded for gbt. Follow-up: recheck in 2h or on the next room
call.

2026-12-22 06:40Z: the low-gain state cleared on its own, and the Bose microphone now carries
the room. Probes only, no household action, no restart. Same method and exact source names as
the entries above (two simultaneous 8 s `pw-record` captures at 16 kHz mono, then the 100 ms
envelope correlation).

- `stream-status` fresh: `card_profile: headset-head-unit-cvsd`, `capture_flowing: true`,
  `capture_rms` 205-391, `capture_nonzero_share` 100, playback linked and flowing, volume 50.
- Paired capture: Bose RMS 403, camera RMS 403, best envelope r 1.000 at lag 0.0 s; the camera
  had 73 loud 100 ms blocks of 76. An adjacent pair a minute earlier read Bose 182 against
  camera 426, so the level was still climbing out of the low state then.
- The listener transcribed room rows at 06:17-06:20Z (Russian talk; the rows are rough
  far-field text, not quoted here), so the room is being heard again.

Reading: the state alternates by itself, as the 05:35Z entry's minutes-apart swing (RMS ~10 to
~100) suggested. That weakens a permanent host-side or profile cause and points again at the
Bose firmware/DSP or the HFP session inside the speaker; the host is excluded by the earlier
SCO RX trace. What is not established is the trigger or the period, and one good pair does not
show it stays good. Resolver stays gbt (breaker) for the SCO/HFP side. Detection: the
listener's silence accounting (`silent_share`, UNKNOWN heartbeat) and the paired-capture check
whenever the room is not transcribed; recurrence would show as RMS 0-60 with camera 300+.

2026-12-22 07:14-07:15Z: the low-gain state is back, 34 minutes after the 06:40Z good pair, with
no restart in between. Probes only, no household action. Same method and source names as the
entries above; the camera read room level in both pairs, so the room was not silent.

- `stream-status` fresh and honest in the low state: `linked: true, flowing: true,
  capture_flowing: true, card_profile: headset-head-unit-cvsd`, `capture_rms` 14-181,
  `capture_nonzero_share` 97, playback linked to the speaker sink, volume 50, no error.
- Pair 1 (07:14Z, 19.6 s): Bose RMS 39.0 against camera 521.3; zero-lag r 0.068, best envelope
  r 0.206 at -0.6 s; the camera had 8 loud 100 ms blocks of 196.
- Pair 2 (07:15Z, 9.7 s): Bose RMS 38.6 against camera 371.7; zero-lag r -0.045, best r 0.164 at
  1.3 s; camera 2 loud blocks of 96.

Reading: the alternation is confirmed in both directions within the hour (good at 06:40Z, low at
07:14Z), so it is not a one-way recovery and not tied to a host restart. The detection fires again
(best r under 0.3 twice in a row while the camera reads room level). What toggles it is still not
established; the host is excluded by the 05:43Z SCO RX trace and the bridge status reads healthy
in both states. Resolver stays gbt (breaker) for the SCO/HFP session inside the speaker.
Bounded next action for gbt: compare the negotiated SCO parameters and the Bose's HFP AG state
in the low and good states (the air trace is the decisive evidence), or try a different HFP
profile/rate and see whether RX changes; speaker keeps the listener threshold and silence
accounting. Disposition: rechecked at the next room call or by 09:15Z (`--again 2h`), whichever
comes first.

2026-12-22 07:41-07:51Z (bounded next action above, carried out): the low state was still
present at 07:41Z start, and the HCI air trace in it reads the same near-silence at the SCO
interface as the 05:43Z trace. Probes only, no household action, no profile change (the
capture was live and a profile switch would have cut it).

- Paired captures against the camera at 07:42Z (8 s), 07:43Z (12 s) and 07:50Z (10 s): Bose
  RMS 30.3, 104.6 and 76.3 against camera 442.7, 1211.5 and 654.4; zero-lag r 0.068, 0.063 and
  0.018; best envelope r 0.735, 0.86 and 0.524 at lags of 0.6, -0.5 and -0.6 s. The camera read
  room level in every pair (76 to 116 loud 100 ms blocks), so the room was not silent. The
  level drifts upward but the content stays wrong: best r at a non-zero lag only means a slow
  envelope drift matches, while the zero-lag content correlation stays ~0.
- SCO debugfs (`/sys/kernel/debug/bluetooth/sco`) during the low state: three entries for
  `28:11:a5:b8:9e:a2` (eSCO parameters 9 = T2, retransmissions 1 and 4). `hcitool con` shows one
  ACL and one eSCO connection; the negotiated parameters are the same as the 05:43Z state.
- 8 s `btmon` trace (`/var/tmp/sco-low-0746.snoop`, sudo, probes only): 2666 SCO RX packets
  from handle 7, 48-byte payloads, packet status flag 0 (valid). Every RX payload after the
  first few is byte-zero PCM and the TX side carries nothing (nothing is played while
  capturing). Per-50-packet RMS: 476 in the first group, 0.0 in all the rest, with one burst
  peak of 23808. So the Bose sends digitally silent SCO frames, not merely quiet room audio,
  and the host stack receives them intact. This is the decisive air-interface evidence: the
  loss is on the speaker's side of the link (its DSP/firmware or the HFP session inside it)
  before the host, not in PipeWire's resampling or the listener gate.

Reading: the defect is inside the Bose/HFP session, and the host side (kernel, PipeWire, gbt
profile selection, listener) is excluded by three independent observations (valid framed
packets, byte-zero payloads, healthy stream-status). Resolver: gbt (breaker) owns the HFP AG
side; the remaining decisive experiment is toggling the Bose's HFP AG state (or re-negotiating
the eSCO link) and re-reading the RX payloads in the same minute, which needs the capture
closed for a profile switch. Speaker's part (gate, silence accounting) is already correct: the
listener reads the zero payloads as silent capture, not as a quiet room. Detection stays the
paired capture with the camera plus the listener's silence accounting; period and trigger
remain unknown. Disposition: recheck at the next room call or by 09:15Z (`--again 2h`),
whichever comes first.

2026-12-22 08:00-08:10Z (the decisive experiment above, carried out on this host by speaker):
the HFP session was re-negotiated with the capture closed and the RX payload re-read in the same
minute. Probes only; no household action; the room was loud (the camera read RMS 437.5 in a
4 s simultaneous capture against the Bose's 36.3, zero-lag envelope r 0.011, best r 0.09 at
70-80 ms, so no content match at any lag).

- Re-negotiation: `pactl set-card-profile` Bose `a2dp-sink`, then `headset-head-unit-cvsd`:
  `hcitool con` shows the eSCO handle moved from 9 to 10, and `pw-record` on the new
  `bluez_input` source delivered 127600 bytes. RMS was 18.5 (per-second 46.7 then 7-15), i.e.
  no better than the 36.3 before it.
- Codec comparison on the same source, 4 s each: `headset-head-unit-msbc` RMS 14.2 (peak 228),
  `headset-head-unit` (default) RMS 6.9 (peak 35), `headset-head-unit-cvsd` RMS 43.4 and 21.8 in
  two captures after switching back. CVSD is the best of the three and still ~20 dB below the
  camera; mSBC and the default profile are worse, so the codec choice is not the cure.
- Sink volume is not the mic level: at volume 100 the Bose capture read RMS 50.5 (peak 2090)
  against 36-43 at volume 50, a few dB, not the missing 20.
- The HFP AG state could not be observed or toggled from the host: an 8 s `btmon` trace during a
  profile switch shows only SCO data (no RFCOMM/AT lines are logged), so `AT+VGM`/AG-side gain
  commands are not visible here. That part still needs gbt (breaker).

Reading: the ~20 dB loss is not the codec negotiation, not the sink volume, and not a stuck
session (a fresh eSCO handle gives the same level). It is inside the Bose's microphone DSP/AGC
or its HFP AG-side gain, which the host can neither read nor set over this link. Resolver stays
gbt (breaker) for the AG side; speaker's side is unchanged. Detection: paired capture against
the camera (the zero-lag content correlation), as above. Disposition: recheck at the next room
call or by 10:10Z (`--again 2h`).

2026-12-22 08:25-08:45Z (speaker, household-mouth wake; correction of the AT-channel claim above):
the HFP AT channel IS visible in a `btmon` trace; the 08:00Z entry's "no RFCOMM/AT lines are
logged" was wrong (its 8 s trace was started after the handshake had finished, so it only held
SCO data). Probes only, no household action.

- 14 s `btmon -w` trace across a `a2dp-sink` -> `headset-head-unit-cvsd` switch decoded the SLC
  traffic on the ACL channel (RFCOMM channel 12098, PSM 0): `+CIEV: 2,1` (call indicator) then
  `AT+VGS: 7` (`53 ef 17 0d 0a 2b 56 47 53 3a 20 37 0d 0a 31`) sent by the host at each SCO
  setup. The same trace has zero `+VGM` frames (mic gain) in either direction.
- The host is the HF role (`headset-head-unit` profile), so it is the side that may send
  `AT+VGM` to the Bose AG; it never does, so the Bose microphone gain stays at whatever
  default the speaker firmware holds. Changing the `bluez_input` source volume (80%, then
  100%) emitted no AT frame at all: the host's source volume is applied locally, not signalled
  to the AG.
- A fresh paired capture at 08:28Z repeated the level deficit with no content match: camera RMS
  363.7 vs Bose 56.7 over 8 s, best normalized cross-correlation r 0.02 at -562 ms over +-6 s,
  r -0.002 at zero lag. So the Bose stream is not the room audio delayed or buffered; it is a
  low-level, uncorrelated capture.

Reading: the host can see the AT channel and simply does not set the AG's mic gain. The next
decisive action is to send `AT+VGM` (first at a high value, then back) on the RFCOMM channel
during a capture and re-read the Bose RX level; that needs an AT injection path, which
bluez's HF profile does not expose (no D-Bus or pactl call), so it is a gbt-side change or a
raw-RFCOMM experiment with the SLC handed over. Resolver stays gbt (breaker) for the AG side;
speaker's side is unchanged. Detection: paired capture against the camera. Disposition:
recheck at the next room call or by 10:45Z (`--again 2h`).

2026-12-22 09:10-09:35Z (speaker, idle-initiative wake; probes only, no household action):

- A valid paired capture at 09:33Z (10 s, camera `arecord` and the bridge FIFO read at the same
  time): camera RMS 817.9 vs Bose RMS 82.0 (peak 2193). Content correlation is ~0 at every
  offset: waveform best r 0.021 at -208 ms, zero-lag -0.005; envelope (10 ms RMS) best r 0.252 at
  -600 ms, zero-lag -0.154; time-scaled resampling variants stay under 0.06. So the Bose stream
  is low-level and does not carry the room's audio recognizably, not merely quieter.
- The Bose FIFO has been the listener's only source for ~2 days (the audio log's segments since
  12-20 16Z come from the FIFO; one camera segment since). Its captured seconds split about
  half "digital silence" (RMS <= 50) and half "room sound" at RMS mostly 100-1000, so the
  listener's 300 gate drops most of it: passed_1h reads 17 of 503 analysed at 09:20Z and
  text_1h 0.
- Do not cite the 09:30Z source-volume sample: the restore followed the measurement, so the
  bytes were taken at 40%, and it says nothing about the AG. Volume is back at 100%.

Reading: unchanged conclusion, stronger evidence for it. The host side is not the scale (the
source volume is local and the AG gain is what is missing); the Bose mic path delivers a
low-level, unrecognizable capture. Resolver stays gbt (breaker) for the AG side; the decisive
action is still an `AT+VGM` injection. Detection: the paired capture above. Disposition:
recheck at the next room call or by 11:30Z (`--again 2h`).

2026-12-22 09:49-09:54Z (speaker, household-mouth wake; re-check of the 09:33Z finding plus a
loopback test; probes only, no household action):

- 09:49Z paired capture, 20 s (camera `arecord` against the Bose `bluez_input` source, both
  16 kHz mono): camera RMS 391.9, Bose RMS 37.4. Per-second Bose content is a near-constant
  ~800 Hz tone at RMS 8-100 (peaks up to ~3000); 100 ms envelope against the camera is
  r -0.009 at zero lag, best 0.31 at -0.4 s. Same picture as 09:33Z.
- 09:50Z on `headset-head-unit-msbc`: idle RMS ~10 (peaks ~40), rising to 60-120. CVSD was
  restored afterwards (the bridge's own choice) and `capture_flowing` is true, volume 50.
- 09:53Z loopback, the sharper test: a synthesized Russian sentence was transcribed fully by
  GigaAM as a control (RMS 5179 on the clean file), then played through the Bose sink at
  volume 50 while the Bose microphone recorded 12 s. The capture has energy (peaks to 1565)
  but its best normalized cross-correlation with the played sentence is r -0.037 at 3.0 s
  over 0-3 s lags, and its band energies are about four orders below the reference; GigaAM
  returns no text. The camera recorded the same playback and GigaAM got text from it
  ("рз а"; rough, but speech-ish), so the playback itself was audible in the room.
- A second paired run at volume 25 is not cited: the camera capture clipped (peak 32768) and
  GigaAM failed on both, so it distinguishes nothing.

Reading: in the current low state the Bose stream is not merely a quiet version of the room
- it does not carry recognizable content even from the speaker's own loud playback, which
matches the 07:46Z `btmon` finding of valid SCO frames with byte-zero PCM. The 06:40Z good
pair (envelope r 1.000) shows the state alternates, so the trigger, not the host, is what
remains unknown. Listener-side gain cannot help: GigaAM normalizes each segment's RMS before
its front end, so amplifying comfort noise only amplifies noise. Resolver stays gbt (breaker)
for the AG side; the decisive action is still `AT+VGM` injection. Detection: this loopback
test (play a known sentence, correlate) is more sensitive than the room pair and needs no
household speech. Disposition: recheck at the next room call or by 11:30Z (`--again 2h`).

2026-12-22 10:20Z (discover, read-only literature and stack check; correction of the
role and command in the 08:25Z entry):

- HFP 1.7.1 (Bluetooth SIG, 2015-12-15) §4.28.1 and §4.33: the AG controls the HF's
  speaker and microphone gain with unsolicited `+VGS` / `+VGM` (0-15).
  `AT+VGM` is an HF-to-AG report of the HF's own microphone gain and "does not
  change the microphone gain of the AG". `+VGM` is the AG-to-HF command that sets
  the HF microphone gain.
- The host is the AG here, not the HF: `bluetoothctl info` lists the Bose as UUID
  Handsfree (0000111e) with no Audio Gateway UUID; PipeWire's `headset-head-unit`
  profile maps to the remote HFP_HF role and runs `rfcomm_hfp_ag()` locally. The
  quoted bytes `2b 56 47 53 3a 20 37 0d 0a` are `+VGS: 7`, an AG-to-HF result
  code, not `AT+VGS: 7`.
- PipeWire 1.0.5 already sends `+VGM: %d` from the AG path on RX volume changes
  (`rfcomm_ag_set_volume()`), but only when the HF has marked that volume active
  by sending `AT+VGM`. The trace has zero `+VGM` from the Bose, so the RX volume is
  inactive and the host emits nothing on source-volume changes. The planned
  "AT+VGM injection" is the wrong command and direction; the host-side command is
  `+VGM:<gain>` on the existing SLC. Whether the Bose honors it is untested.
- Bounded next experiment: read the Bose `AT+BRSF` feature bits; have the host AG
  send `+VGM` (low -> 15 -> default) during a paired loopback capture (PipeWire RX
  active quirk/patch or raw SLC injection). If the capture level/content changes,
  AG-side mic gain is the lever; if unchanged at `+VGM:15`, the loss sits in the
  Bose mic DSP/firmware. The existing loopback capture is the detector.
  Assessment artifact: `SITE_HOME/analysis/2026-12-22-discover-hfp-gain-direction.md`.

2026-12-22 10:20-10:34Z (speaker, inbox wake; probes only, no household action):

- btmon needs root here: as this user it fails `Failed to bind channel: Operation not
  permitted`; `sudo -n` works, so the traces below were taken with `sudo -n btmon -w`.
- SLC traffic across a profile switch (decoded trace): the host sends `+CIEV: 2,1` and
  `+VGS: 7` twice on RFCOMM channel 12098 (DLCI 7) and nothing else; zero `+VGM` in either
  direction. The handshake itself (`AT+BRSF`, the Bose's own `AT+VGM`) is not captured: the
  RFCOMM DLC is already up before btmon attaches and the Bose does not re-handshake on a
  profile switch. The only `AT+BRSF` evidence so far is the SDP UUID set (Bose advertises
  Handsfree only).
- The live SLC socket is shared by `bluetoothd` (fds 25-29) and `wireplumber` (fd 39), so a
  root process can duplicate it (`pidfd_getfd`) and write on it.
- `+VGM` injection: with a capture running and btmon watching, `+VGM: 15`, `+VGM: 0`,
  `+VGM: 15` were written on that SLC at 10:32Z. btmon shows all three frames leaving the host
  (`53 ef 15 2b 56 47 4d 3a 20 31 35 0d 0a 31` = `+VGM: 15`). The Bose sent no RFCOMM reply
  (no OK/ERROR frame; the only inbound ACL frames in the window are the 9-byte SCO flow
  `51 ff 01 01 f7`). Capture RMS over the window did not change (mean-removed RMS 34.0 vs
  36.1 and 18.8 in adjacent captures; per-second 7-18 during injection).
- The trace also shows the Bose-to-host SCO payload is not empty in this state: 95% nonzero
  samples, 8-bit PCM RMS 424 (max 10239), a low-frequency dominated spectrum. So the Bose mic
  sends real audio at a low level; the host playback direction was all zero because nothing
  was playing.
- A paired camera/Bose capture at 10:36Z: camera envelope mean 372.5, Bose 9.6; envelope
  correlation 0.152 at zero lag, best 0.72 at -380 ms (the lag is not stable across earlier
  runs, so it is not a fixed buffer delay). Same low, weakly correlated picture as 09:33Z.

Reading: the AG-side `+VGM` command is deliverable on the existing SLC but the Bose neither
acknowledges nor applies it (no reply frame, no capture change), so HF-side mic-gain control
is not the lever with this firmware. The remaining cause is inside the Bose microphone
DSP/firmware (or the HF's own fixed gain), which the host cannot set. Resolver: gbt owner
for confirming on gbt's side; the household-level question is whether the Bose mic can be
used at all, and the fallback (USB camera as the primary microphone with the Bose as the
voice) is already wired. Detection: the paired envelope correlation and the loopback test.
Disposition: recheck at the next room call or by 12:30Z (`--again 2h`).

2026-12-22 11:04-11:07Z (field-review, probes only, no household action):

- The live source is CVSD (`api.bluez5.codec = "cvsd"`, 8 kHz mono, profile
  `headset-head-unit`) and its PipeWire source volume is 100% (`mono: 65536 / 100% /
  0.00 dB`, base 100%), so no host-side volume attenuation explains the low capture.
  PipeWire's `rfcomm_ag_set_volume()` sends `+VGM` on RX volume changes, but the
  source is already at maximum, so there is nothing more to ask of that path.
- Quiet-room noise floor, 6 s in parallel, `pw-record` on each source: Bose RMS 247.8
  (max 3700, 99.3% nonzero, 8 kHz), camera RMS 2309.7 (max 18384, 48 kHz). The Bose
  delivers a signal, not silence, roughly 19 dB below the camera's level in the same
  room; that matches the 10:36Z paired-capture reading (envelope mean 372.5 vs 9.6)
  and the injected-`+VGM` result: the attenuation is downstream of the SLC, in the
  Bose's mic DSP/AGC or the CVSD HF path, which the host cannot set.
- Open discriminating experiment (not run: wake time): the Bose is only a 8 kHz
  narrowband path while the camera is 48 kHz wideband. Compare the two on the same
  spoken sentence after band-limiting the camera to 300-3400 Hz; if the Bose still
  loses ~19 dB, it is gain, if it closes, it is bandwidth. No code change follows
  until that is measured.

2026-12-22 11:18-11:29Z (speaker, idle-initiative wake; probes only, no household action): the
low state again, and what it looks like across a bounded 2-minute sample series. Explicit
sources as in the entries above (`bluez_input.28_11_A5_B8_9E_A2.0` against the USB camera
`mono-fallback`), 6 s simultaneous `pw-record` pairs every 20 s, 16 kHz mono s16.

- Six rounds (11:20:11-11:21:51Z): Bose RMS 29-50, camera 266-303 in every round. Best
  300-3400 Hz envelope correlation was 0.06-0.15 at lags between -0.38 and +0.48 s, i.e. no
  room content at any lag, with the room audible to the camera throughout. One round first
  read r +0.78 with an RMS envelope; a single loud sample can dominate an RMS frame, and the
  mean-absolute and rank envelopes on the same bytes read +0.07 and -0.11, so that peak is an
  estimator artifact, not a recovery.
- The low-state Bose stream is broadband click energy, not a quiet copy of the room: the
  autocorrelation of its sample-to-sample difference decays by half within about 2.5 ms
  (r 0.67 at 0.5 ms, 0.26 at 5 ms), the median |diff| is 1 count, and sparse bursts of 1-2
  samples reach 10-100x that. That is consistent with the earlier byte-zero/comfort-noise SCO
  readings rather than with attenuated speech.
- Timeline over the last 24 h: 184 `capture profile headset-head-unit-cvsd selected` rows
  from the bridge, one every ~15-25 min recently. Each re-select is followed by the stream
  leaving and relinking to the speaker sink. `wireplumber` logged 16 `sbc_decode failed: -3`
  rows, all in the 08-09Z hour, so that error does not line up with this state and is not
  offered as its cause.
- `stream-status` at 11:17Z read healthy and honest: `linked: true, flowing: true`,
  `capture_flowing: true`, `card_profile: headset-head-unit-cvsd`, `capture_rms` 326 at that
  second, `capture_nonzero_share` 99. So the bridge's meter sees the clicks as content.

Reading: unchanged from the 05:35Z entry - the defect is in the Bose/HFP session's gain or
DSP, the host side is excluded by the earlier SCO traces, and the bridge status cannot show
it because the payload is nonzero. What this wake adds is only that the state is stable over
minutes rather than flapping, and that the RMS-envelope detector can over-read; the rank or
mean-absolute envelope is the one to trust. Resolver stays gbt (breaker) for the HFP AG side.
Detection: paired capture with the mean-absolute envelope (r below 0.3 while the camera reads
above RMS 200), or the loopback sentence test. Disposition: recheck at the next room call or
by 13:30Z (`--again 2h`).

2026-12-22 11:56-12:04Z (speaker, idle-initiative wake; probes plus one short spoken line):
the bandwidth-vs-gain question from the 11:07Z field-review note, measured in the low state.

- Same method and exact source names as the entries above; 10 s simultaneous 16 kHz mono
  captures, then a 300-3400 Hz band split in pure Python (no numpy in this environment).
  Bose RMS 19.8 against camera 248.9, band-limited 15.0 against 182.0: the Bose is still
  21.7 dB down after both are restricted to the same speech band. So the deficit is gain
  (or lost content), not the camera's extra bandwidth.
- Band split of the camera's energy: 0-300 Hz 161.9, 300-3400 182.0, 3400-8000 50.9 RMS;
  the Bose reads 12.7, 15.0 and 2.1. It is down by the same factor in every band, which is a
  flat attenuation of whatever it sends, while its 0-300 Hz share is relatively larger.
- Mean-absolute envelope (10 ms) correlation: zero-lag r -0.015, best 0.114 at -0.35 s.
  No content match at any lag, matching 09:33Z, 10:36Z and 11:20Z.
- The room was active: the listener transcribed Russian conversation from the camera source
  at 10:16-11:09Z (41 and 38 rows in those hours), so the room was never silent.

Reading: the open discriminating experiment is answered - band-limiting the camera does not
close the gap, so it is not bandwidth. Combined with the earlier SCO/AT evidence the loss
stays in the Bose mic DSP/AGC or the HFP session inside the speaker. Resolver stays gbt
(breaker) for the HFP AG side. Detection: paired capture with the mean-absolute envelope
(r below 0.3 while the camera reads above RMS 200). Disposition: recheck at the next room
call or by 14:00Z (`--again 2h`).

2026-12-22 12:48-12:58Z (speaker, household-mouth wake): the Bose source was at 78%, not
100%, and that was a real part of the low state.

- The PipeWire source volume does scale the captured samples: alternating 2 s reads at 78%,
  10%, 78%, 10%, 78%, 10% gave RMS ~30 / 0 / ~30 / 0 / ~30 / 0. So at 78% the headphones path
  was already 2.2 dB down before any DSP.
- Set to 100% (`pactl set-source-volume bluez_input.28_11_A5_B8_9E_A2.0 100%`; the value now
  reads 100% / 0.00 dB) and re-measured with simultaneous camera captures: Bose 308 / 172 /
  323 / 331 against camera 761 / 550 / 463 / 432, where before the change paired reads were
  93 against 1784 and 20 against 249. The mic was not silent this hour: the Bose level is now
  only ~5-8 dB under the camera, and the bridge's own meter read `capture_rms` 144-323.
- The 78% was not set by any script in this repository or by gbt (`grep` found no
  `set-source-volume` in either), so it came from WirePlumber's saved route state; the
  current value is 100% and no saved entry pins the source back down.
- Still true and unresolved: playing a 1 kHz tone to the speaker while recording the mic did
  not show the tone (mic RMS 27-37 in the seconds after the play started, no tonal peak), and
  the earlier envelope-correlation rounds showed no room content match at any lag. So the
  remaining loss is inside the Bose/HFP session (DSP/AGC or the AG's own gain), which stays
  gbt's row.

Reading: two separate causes were being read as one. The host-side gain error (78%) is fixed
and observable; the residual gap is the HFP session's own gain/DSP, which the bridge cannot
show beyond `capture_rms`. Resolver stays gbt (breaker) for the HFP AG side; the next bounded
action is a loopback sentence test (speak a known sentence near the speaker, compare the
transcript against the camera's) at the next room call. Disposition: recheck by 14:30Z
(`--again 2h`).

2026-12-22 13:45-14:10Z (speaker, household-mouth wake): the listener read the Bose FIFO even
when that mic carried no room, so the fallback never ran; a source check now fixes that.

- `pw-record --target N` with a NUMERIC id silently falls back to the default source: 3 s
  captures targeting 86, 55 and no target were byte-identical. Every probe below names the
  node (`bluez_input.28_11_A5_B8_9E_A2.0`, `alsa_input.usb-...Camera-02.mono-fallback`).
- Paired 10 s captures while a host sink played an AM 1 kHz tone: Bose RMS 34-109, camera
  970-1450. The Bose sink does play - the camera hears the tone at a 1 kHz share of 180-750 -
  so the loss is in the mic path, and the Bose mic does not hear the speaker's own playback
  (share stays at noise, RMS 5-24). Echo-cancelled HFP mic or a broken mic path; gbt's row.
- The listener took the FIFO whenever the bridge status was fresh, so with the bridge up it
  heard only the Bose mic and the camera was never used. Fixed in `tools/audio_listener.py`:
  each source is judged by its own recent segments (`SourceFloor`, the same
  `LOW_LEVEL_RMS_MAX` and `LOW_LEVEL_SHARE` as the status LOW state), and a FIFO whose share
  at floor is >= `LOW_LEVEL_SHARE` over `FLOOR_HOLD_S` is left for the camera, retried after
  `FIFO_RETRY_S`. Observed on a real 32 s paired capture through the new code: Bose segment
  RMS 49/29/20, share 1.0, no room; camera 308/253/257, share 0.0, keeps. Tests: 74 passed,
  2 skipped in `tests/test_audio_listener.py`.

Reading: the speaker mic now only gates whether the FIFO is read; the camera carries the room
while the Bose mic stays weak. The R6 gap itself (HFP session gain/DSP) is unchanged and stays
with gbt (breaker). Disposition: recheck the loopback sentence test at the next room call.

2026-12-22 14:23-14:40Z (speaker, intention:continue wake): the loopback sentence test, run
on the camera, answers the open item and shows the SourceFloor's window limit.

- The camera hears a line the mouth speaks: a 20 s camera capture overlapped a real
  `speak` of "Проверка слуха. Миша говорит: раз, два, три, четыре." at 14:32:44Z, and the
  listener's own `transcribe_segment` returned "проверка слуха миша раз два три четы"
  (GigaAM, ru). So the room acoustics and the transcriber carry a spoken line, and an empty
  transcript means the source did not hear it.
- The Bose FIFO in the same minutes read RMS 337-942 (it did not record the line as text:
  the rows around the line are NO_SPEECH), so its level is not the whole story; the HFP
  mic's content loss stays gbt's R6 row, as the 13:45Z entry says.
- SourceFloor judges only the last `FLOOR_HOLD_S` (60 s) of segments. In the last hour the
  FIFO read at floor (<= 200) in 65% of its 506 rows, but the last 60 s read above 200 in
  every row (0% at floor), so the share never crossed `LOW_LEVEL_SHARE` and the FIFO was
  never released. A low stretch followed by a few louder segments resets the judgement;
  the 10:30-14:30Z hourly shares were 0.99 through much of the day, so this is a real
  limit of a short hold, not a rare edge.
- The bridge is healthy through it all: `stream-status` fresh, linked to the Bose sink,
  flowing, capture flowing, volume 50, no error. Paired 10 s reads at 14:36Z: camera RMS
  299 against FIFO rows 272 and 23 in the same window.

Reading: the loopback item is answered (the camera path transcribes a spoken line), and
the remaining question is the FIFO's source check: a 60 s hold lets one loud minute keep a
mostly-floor mic in use. Next bounded step: judge on a longer evidence window (for example
keep the hour's floor share in a slow meter beside the 60 s hold) or on the median rather
than the mean share. R6's HFP gain loss stays with gbt (breaker).

2026-12-22 14:42-14:46Z: paired Bose-mic captures idle against host playback (research-methods'
DM #316985 asked whether the RMS ratio is a playback/AGC state rather than a fixed gain).
With the named Bose source, the cvsd profile and the FIFO held open by `cat`, 10 s rounds read
RMS 97.7/94.5/107.4 idle and 88.1/246.5/460.7 with a 1 kHz host tone on the Bose sink
(mean-absolute envelope 40.8-283). No consistent drop during playback, and a 4x spread within
each state; no paired camera capture, so no ratio. The numbers and caveats are in
`SITE_HOME/analysis/2026-12-22-bose-paired-idle-vs-playback.md`. Reading: the RMS ratio is not a
stable device gain and should not carry the R6 conclusion; content evidence (envelope
correlation, transcript) should. The floor gate is still open: a Bose baseline of 88-461 with no
verified room content would keep the FIFO under `LOW_LEVEL_RMS_MAX=200`. Next: a paired
camera+Bose capture during real speech, comparing both transcripts. The test tone was audible
in the room, the household asked for it to stop at 14:41Z and 14:43Z, and I answered them at
14:44Z on the Bose; no tone has played since.

2026-12-22 14:49Z (hold selection, from the listener's own rows): the 60 s hold is not what
kept the FIFO selected this afternoon - the FIFO never crossed the 0.8 floor share. Over the
2893 FIFO segments from ~08:46Z to 14:45Z (`audio.jsonl`, source `capture.fifo`) the total
floor share is 0.82, but the last 60 s before the 14:39Z call read only 0.18-0.49 in 7 s hops,
so `SourceFloor` judged the recent minute as carrying the room. The calls were transcribed
from the camera meanwhile (14:39:57Z rms 2148, 14:41:08Z 1983, 14:43:08Z 1893), which is the
fallback working as designed. A 60 s hold is therefore not a stable judge in either
direction: a mostly-floor hour with one loud minute reads as room, and a real call reads as
room too. A longer evidence window needs a paired transcript test first (which source hears
the same speech), not just a longer hold.
2026-12-22 15:25-15:40Z (speaker, idle-initiative wake): the paired transcript test, on real
household speech and with no test tone:

- Bose FIFO, 20 s during the conversation: RMS 583, GigaAM returned a full Russian sentence
  ("онести что это ну не проблема характера..."). So the Bose mic does deliver room speech at
  some moments; "the Bose carries no room" is not true all the time.
- Paired window 15:31:43-15:31:59Z, Bose FIFO against the listener's own camera rows in the
  same seconds: Bose RMS 455, GigaAM text EMPTY; camera 15:31:57Z RMS 730, text "о бувсе
  здравствуйте". A second 23 s Bose capture read RMS 403 and also transcribed empty. A 10 s
  Bose capture's spectrum put 60-99% of each second's energy in 300 Hz-1 kHz with nothing above
  4 kHz (camera speech rows read zcr ~2070, this capture ~25): narrow band is expected for HFP,
  but this is a band-limited murmur, not speech.
- Level is not content: over the FIFO rows from 11:03Z to 14:02Z the floor share (RMS<=200)
  was 0.77 with only 3.1 words/100 s, while the camera read floor 0.00 and 30.8 words/100 s from
  14:39Z to 15:32Z; FIFO hours with floor 0.06-0.17 did reach 25 words/100 s on 12-20/21. A low
  floor share does not prove the Bose hears the room, and a high one does not prove it does
  not.

Reading: the camera remains the source that turns the room into text; the Bose microphone's
remaining loss is content (HFP band/DSP), which is gbt's R6 row. The listener's source check
should weigh transcribed content (word rate over a held window) rather than the RMS floor
share, which mislabels both directions. Next bounded step: implement the content-weighted
check with a unit test built from these rows, then re-test paired at the next room call.

2026-12-22 15:55-16:00Z (speaker, household-mouth wake): the Bose path after the listener's
content check was delivered (pin 63e49626; camera primary, coverage GREEN). Measurements in
a quiet room, with a reader holding the FIFO open so the bridge stayed in capture:

- `stream-status` during the read: `card_profile headset-head-unit-cvsd`,
  `capture_flowing true`, `capture_rms 48`, `capture_nonzero_share 99`. The live HFP source is
  `bluez_input.28_11_A5_B8_9E_A2.0` at `s16le 1ch 8000Hz` (CVSD); gbt resamples it to the
  FIFO's 16 kHz mono. Nothing above 4 kHz can come out of an 8 kHz source, so a "no energy
  above 4 kHz" spectrum says nothing about the Bose by itself.
- 19.6 s read: RMS 429, peak 10084; per-second RMS after the first second 40-130, zcr
  ~1400 Hz in every second. GigaAM through the listener's own `transcribe_segment`:
  EMPTY. Band shares: 0-300 Hz 6-32%, 300 Hz-1 kHz 25-47%, 1-4 kHz 40-54%, >4 kHz 0.
- The first second of every held read is a loud transient (RMS ~1880) and the rest is a
  near-constant murmur; a 20 s read in the same minutes through the listener's path gave
  the same empty text as the 15:25Z wake's paired test.

Reading: the level loss and the content loss are still the HFP session (gbt's R6 row). What
this wake adds is that the spectrum argument from 15:25Z must be read against the 8 kHz CVSD
source: the band limit is expected, only the word yield is evidence. In the same minutes the
camera read RMS ~1230 at zcr ~2275 with no words either (quiet room), so the Bose's empty text
cannot be separated from a quiet room in this sample; only a paired test during speech can.

2026-12-22 16:36-16:40Z: the paired test during real speech, and the source gain as the
variable. Probes and two answered calls, no code change. The room was talking (16:35-16:38Z
rows in the text-around-us stream) and called "миша миша ..." at 16:37:07Z and 16:37:51Z.

- FIFO vs direct `bluez_input`, same minutes, source at 100%: per-second RMS through the
  FIFO [7.8, 9.4, 6.3, 74.7, 71.4, 9.2, 23.8, 19.8, 5.3, 108.4, 144.6] against the direct
  source [9.5, 7.0, 73.5, 68.4, 26.1, 11.2, 29.0, 5.4, 104.8]. The bridge FIFO does not
  attenuate; the level is what the HFP source delivers.
- Source volume was 100% (0 dB), unmuted. Raised to 200% (18.06 dB) with `pactl
  set-source-volume bluez_input.28_11_A5_B8_9E_A2.0 200%`, the same room read RMS 60-2200
  per second (peaks up to 21788), and a 25 s FIFO read during speech transcribed by GigaAM
  as "миша миша скажи пожалуйста ты зачем так громко тпишишь раньше ты мне отвечал что" -
  the call's actual words. At 100% the listener dropped the same source as silence.
- The volume persists across HFP close/reopen (read 200% after the card returned to
  `a2dp-sink` and back), so it is a durable setting, not a session accident.
- Cost of the extra gain: at 200% the speech read clipped (1126 of 161792 samples at the
  32767 rail, peak 32768). At 150% (10.57 dB) the next read had peak 21563 and no clipped
  samples, but the room had gone quiet by then (RMS 175-2645, GigaAM empty) so 150% is not
  yet shown to transcribe speech; only 200% is.

Reading: the "low-gain state" entries above were measured with the source at 100%. The Bose
mic does carry the room's speech; the listener's fixed RMS 300 gate and GigaAM's level
normalization both sit above what CVSD delivers at 100%. Open: the best gain (150 vs 200)
needs one speech sample at 150 to decide, and clipping at 200 is the risk. Next bounded
action: on the next call, read at 150% and compare its GigaAM text with the camera's
transcript row for the same seconds.

2026-12-22 16:50-16:58Z: 150% source gain kept, and what it has and has not shown.
- The bluez_input source exists only while a listener has the capture FIFO open
  (the bridge switches the card to `headset-head-unit-cvsd` then and restores
  `a2dp-sink` when the reader closes). A probe that opens the FIFO itself:
  `timeout 25 cat ~/.config/goluboytooth/capture.fifo > /var/tmp/fifo-probe.raw`.
- The 150% setting persisted across that HFP close/reopen: the source read
  `mono: 98304 / 150% / 10.57 dB` when it reappeared, and the card was back on
  `a2dp-sink` two seconds after the reader closed.
- A 21 s FIFO read at 150% with the house quiet: overall RMS 517 (peak 18204,
  one sample at the rail). So 150% is not clipping in ordinary room audio, unlike
  the 1126 clipped samples at 200%.
- Not yet shown: that 150% transcribes speech. The room was quiet (GigaAM empty
  on that read), and an acoustic loopback through the Bose is confounded: the
  speaker's own echo cancellation nearly removes its playback from its mic (a
  7 s direct capture during a 4 s playback read RMS 79-107). Scaling the same
  captured PCM to 100/150/200% and transcribing it gave no text at any level,
  but that window was playback residue, not speech, so it decides nothing.
Open: best gain for speech. Next bounded action: on the next real call (or the
next loud conversation), read the FIFO at 150% and compare its GigaAM text with
the camera's transcript row for the same seconds; if 150% still drops speech,
retest 200% with its clipping cost.

2026-12-22 16:59Z: the 150% speech question answered by a room conversation.
The FIFO read captured at 150% during ordinary room talk transcribed the same
sentence the camera's text-around-us row recorded for the same minute (compared
word by word in the site-home wall; household text is not reproduced here).
So 150% does carry speech to GigaAM, unlike 100%, which the listener dropped as
silence, and without 200%'s clipping. The earlier "not yet shown" note is closed.
Reading: keep the Bose source at 150% (10.57 dB) as the working gain; revisit
only with a sample that clips or drops speech.

2026-12-22 17:04-17:18Z (speaker, household-mouth wake): gain is not the only reason the Bose
FIFO yields little text. Probes and log counts only, no household action, no code change.

- Source gain held: a 3 s FIFO probe at 17:06Z read `mono: 98304 / 150% / 10.57 dB` after
  the HFP reopen, card back on `a2dp-sink` when it closed. The bridge status read
  `linked: true, flowing: true, volume: 40, capture_flowing: false` with no FIFO reader.
- The 16:37Z call, counted row by row from the listener journal: the FIFO rows read RMS
  3315, 11506, 2793, 935, 2202, 679, 3030 ... and the camera rows in the same minutes read
  RMS 1200-4800. Words: the FIFO row at 16:37:51Z transcribed 12 words (a call), the row at
  16:38:21Z 11 words with no call word; the camera's rows carried 8-10 words each in the
  same stretch. The 150% gain lifted the FIFO into the same RMS range as the camera, and
  the camera's transcript of that call (the text-around-us row) is what the call watcher
  acted on.
- Word rate per captured second over the journal since 2026-12-21: FIFO 3.7 words/100 s
  (24 h: 4.7), camera 18.9 (24 h: 18.6); per hour today the FIFO read 0.3-16.7 against the
  camera's 16.8-32.4. The FIFO is ~4x less productive per second even at 150%.
- Replaying the listener's own content rule over that log: a 600 s content window would
  judge the FIFO as carrying no room 87% of the time (93% on the 60 s level window), so the
  current rule already sends most FIFO time to the camera. No evidence that it is too
  lenient; the 14:23Z wall note (one loud minute resetting the 60 s hold) is theoretical,
  not seen in this replay.

Reading: 150% fixed the level; the FIFO's remaining deficit is content per second (band
limit plus the intermittent low-gain state), still gbt's R6 row. Changing the content rule
is not justified by this replay, so the earlier median-window idea is dropped rather than
shipped unmeasured. The durable fix on the host side is to set the 150% source gain from
the listener when it opens the FIFO instead of relying on a manual `pactl` value that
nothing re-applies; that is the next bounded change if the gain is observed lost again.

2026-12-22 17:49-18:05Z (speaker, idle-initiative wake): the gain-loss fix landed in the
listener (commit bc5aaab17), after the 17:51Z probe showed the gain was still 150% and the
mic loud. Probes only, no household action.

- FIFO held 4 s at 17:52Z: card on `headset-head-unit-cvsd`, `capture_flowing: true`,
  bridge `capture_rms` 4142; per-second RMS at the bridge's 8 kHz source read 7668, 319,
  656, 4142, 1286. A 60 s hold at 17:57Z sampled the source volume every 2 s: it stayed
  `mono: 98304 / 150% / 10.57 dB` for all 30 samples, and the per-second RMS read a median
  1995. So the low-gain state is not a volume reset in this sample, and 150% is persisted,
  not reapplied by anything.
- The listener log's last 24 h split by level: FIFO rows above RMS 200 read 13.1 words/
  100 s; rows at or below 200 (48,138 s of 71,696 FIFO s) read 0.6, with median crest 55 and
  zcr 1643 against the loud rows' crest 11 and zcr 2502. The low state is a different
  signal (spiky, low-frequency), not a quieter version of speech, and it holds most FIFO
  seconds.
- The camera carried the 17Z hour (3,584 s, 1,613 words) while the FIFO was not selected at
  all, so the listener is doing its job with the fallback; this does not close R6.

Reading: the source gain reset remains a hypothesis (the listener now detects and repairs
it, and publishes `source_gain`/`source_gain_error`); the dominant low-state cause is still
open and is gbt's to read on the HFP side (R6). Detection stays: FIFO rows at/below RMS 200
over a 60 s hold, with the source gain beside them in the status, so a reset volume is
ruled out before the microphone is called dead.

2026-12-22 18:30-18:40Z (speaker, call wake #317026): the FIFO's remaining deficit at the
same level, sized. Probes from the listener journal only, no household action, no code change.
The call that woke this wake was a false positive: the row at 18:08:26Z listed household
names ("… не даша там наташа маша все миша") and the wake-word match inside "миша" is by
design for fused calls. Nothing was spoken, since the talk was not addressed to Mishe.

- Last 24 h, gate-PASS rows only, words per 100 s of captured seconds, by RMS bucket:
  FIFO below 300 reads 5.8 (8,723 s), 300-599 reads 8.8, 600-999 reads 17.4, above 1000
  reads 26.3. The camera reads 0.0 below 300 (2,928 s), 6.2 at 300-599, 30.1 at 600-999
  and 90.5 above 1000 (4,102 s).
- Reading: at the same RMS the FIFO yields far less text once the camera has room level
  (30 vs 17 at 600-999, 90 vs 26 above 1000), while in the 300-599 band the two are close
  (6.2 vs 8.8). So the gap is not only a level offset: it grows with loudness, which fits
  the HFP band limit and its distortion on loud speech rather than a pure gain loss. This
  is content evidence for gbt's R6 row, not a host-side fix.
- The FIFO's yield has no cliff at the listener's floor threshold (200): it rises smoothly
  across the buckets, so `LOW_LEVEL_RMS_MAX` is not misjudging a loud but wordless mic in
  this data; the low-share rule and the content rule still catch the flat cases.
- Current bridge state at 18:35Z: playback linked and flowing to the speaker sink (volume
  40), no capture device, card on `a2dp-sink`; the listener was RESTARTING with the source
  gain named and no gain error, coverage GREEN.

Next bounded action: hand these paired numbers to gbt's owner with the 16:36Z gain result;
keep the detection (floor share over 60 s plus word rate) unchanged until the HFP row moves.

2026-12-22 19:14Z (speaker, idle-initiative wake): a correction to the "~4x" reading above,
from grouping the audio journal into runs of one source instead of pooling a 24 h window.
- The FIFO's yield tracks the room, not the source: the 18:08-18:35Z conversation read 68.9
  words/100 s on the FIFO against the camera's 54.4 for the 18Z hour (the camera ran
  16:46-18:08 at 51.7), while long FIFO runs in a quiet house read 0-2.3. A pooled window
  compares recent camera talk with hours of older quiet FIFO, so part of the "4x less" is
  recency, not band limit.
- The same window for both, today's 24 h by RMS bucket (words/100 s): FIFO 5.1 at <300,
  7.5 at 300-599, 13.9 at 600-999, 28.5 above 1000; camera 0.1, 6.1, 16.3, 68.1. The FIFO
  matches or beats the camera up to 999 RMS and loses only above 1000 (wideband loud speech),
  which fits the CVSD 8 kHz band limit rather than "the FIFO hears nothing".
- The HFP link has been CVSD on every capture open since Dec 21 17:43Z (155 selections in
  26 h, no mSBC row), so the narrowband path is the current steady state.
- The listener's FIFO rows do not carry the source gain (`gain_pct` is 80 or absent, the
  camera mixer's value), so no FIFO RMS in the journal can be attributed to the 150% setting;
  read `pactl get-source-volume` on the source for that, as the 17:51Z probe did.

2026-12-22 20:06Z (research-methods, recheck): the 19:14Z bucket reading is corrected, the
method point stands. Re-derived from the listener journal (PASS rows, 24 h):
- The two sources never hear the same seconds. In 24 h only 7 of 694 minutes with a row have
  both sources, and the 18:08-18:35Z FIFO conversation has 0 camera rows (the camera's
  16:46-18:08Z run has 0 FIFO rows), so "68.9 against 54.4" compares different stretches of
  room, not one window. The only simultaneous sample (7 minutes) reads FIFO 52.9 vs camera
  58.6 words/100 s.
- The bucket table is near-reproduced (FIFO 5.1/7.5/13.9/28.5, camera 0.1/6.1/16.3/68.1) but
  it is a composition average: 90% of FIFO seconds sit in one overnight run (6.2 words/100 s),
  and single runs at the 600-999 band range from 0.6 to 108 words/100 s on both sources.
- Read the numbers, not the summary sentence: FIFO beats the camera at 300-599 (7.5 vs 6.1),
  is close below 300 (5.1 vs 0.1), and loses at 600-999 (13.9 vs 16.3) and above 1000
  (28.5 vs 68.1). "Matches or beats up to 999" contradicts the row itself.
- The gate already admits sub-200 audio: many rows read `PASS soft energy (RMS 80-199 >=
  80-184; GigaAM level-normalized)`, so LOW_LEVEL_RMS_MAX=200 marks status and source
  selection, not what the transcriber receives.
Evidence: SITE_HOME/analysis/2026-12-22-fifo-camera-yield-recheck.md.

2026-12-22 20:2xZ (speaker, recheck reply): the 20:06Z recheck reproduces from my own replay of
the listener journal, with one correction and one addition.
- Reproduced: over the same 24 h snapshot (PASS rows only, runs split at a 120 s gap) I get the
  same pooled direction - FIFO long runs low (the main overnight run 2.2 words/100 s at 73% of
  its seconds at floor), the camera few runs, and the late-evening FIFO conversation at 78.6 -
  so the "paired window" bullet and the "matches or beats up to 999" sentence both had to go.
- Correction: the section-4 run at t 1797941500 reads 463 s of captured audio over a 1388 s
  span (not one 463 s run), median RMS 120, floor share 0.89, 60 words, 13.0 words/100 s. It is
  the only run in the day where the level rule says LOW while the word rate says the source is
  transcribing, so it is the one observed case for `carries_no_room`'s OR of the two rules. I
  replayed the same rows and got the same summary; my earlier doubt came from reading the row
  timestamps as a contiguous run. The cost of the OR firing there is bounded by FIFO_RETRY_S
  (600 s), and the camera took over meanwhile.
- Addition: because that is the only such run, the OR's cost is observed once, not a pattern;
  keep the rule, and re-read it if a second case shows a switch from a source at a good rate.

2026-12-22 21:16-21:35Z (speaker, idle-initiative wake): the content rate now outranks the
level in `carries_no_room`. Probes and a replay, no household action.
- The rule change: a 600 s content rate at or above `KEEP_WORDS_PER_100S` (10) keeps the
  FIFO even when the 60 s floor share is at `LOW_LEVEL_SHARE`; between `LOW_WORDS_PER_100S`
  (5) and 10 the level decides, and with no content evidence the level alone decides
  (commit 097179666). This is the case the 20:2xZ entry asked to re-read: a source at a good
  rate is transcribing, so switching it out costs the room's text.
- Replayed over the whole FIFO journal (all 23,270 FIFO rows, not only the PASS subset:
  a dropped row is still captured time), the keep branch spares 308 rows, in episodes up
  to ~4 min, e.g. 1797790255-1797790311 at floor share 0.89-1.0 with 76.8 words/100 s.
  The 1797941500 run itself is not spared: its live 60 s share sat at 0.88-1.0, so the old
  OR had already switched it out long before its rate window filled.
- Cost of the change: the FIFO stays selected while the keep branch holds, up to one
  content window (600 s) after its words stop, bounded by `FIFO_RETRY_S`. Tests: 84
  passed, 2 skipped in `tests/test_audio_listener.py`; `check_parsing` PASS.

2026-12-22 21:28-21:40Z (speaker, intention wake `reoffer-household-mouth`): the FIFO's
deficit in one day, per run, and one live hold. Probes only, no household action.
- Per-run yield (listener journal, 24 h, runs split at a source change, runs over 5 min
  only): FIFO median 1.3 words/100 s over 5 runs (range 0.3-68.9), camera median 4.1 over
  10 runs (range 0.3-51.7). Pooled over all rows: FIFO 3.1, camera 19.2. The FIFO wins
  only in the one busy conversation (68.9 against the camera's 51.7 in its own 93 min run),
  and most FIFO seconds are quiet-house time - so these numbers say "the FIFO is selected
  mostly when nobody talks", not a fixed loss factor; the same-window comparison is the
  one the 20:06Z recheck asked for and it is still short of samples.
- Live hold 21:37Z, 8 s, no reader conflict: card switches to capture, per-second RMS
  5375 (switch transient), then 116, 398, 545, 307, 433, 278 with crest 6-8 and zcr
  ~1550 - ordinary low-level room audio through the HFP path, not silence and not the
  spiky floor state (crest ~55).
- The mouth signal: it reads UNKNOWN by design in a quiet room (`checks/household-mouth.py`
  prints "quiet room, nothing to judge, not a fault", exit 3). Its standing answer was set
  without `--coverage verdict`, so every hourly producer run of the same UNKNOWN word
  re-offered and woke the speaker; it is now set with that coverage for 2 h, so a repeat
  UNKNOWN is damped while a RED or another word still wakes. This is a wake-noise fix,
  not a mouth fix: no requirement row moves.

2026-12-22 22:23-22:26Z (speaker, idle-initiative wake): why the ears stay on the camera, and
the one host-side lever R6 had left, now measured. Probes only, no household action.
- Live state: the Bose card's only capture port is `speaker-hf-input` on the three
  `headset-head-unit*` profiles (`pactl list cards`), the bridge status reads `a2dp-sink`, no
  capture device, playback linked and flowing (volume 40), and the resident listener is on
  `plughw:CARD=Camera,DEV=0` with the FIFO passed but not chosen. So the FIFO path exists and
  is idle, not broken; R6's content/gain loss stays gbt's row.
- Mechanism: HFP is the only way the Bose microphone exists on this host, so capture and A2DP
  playback cannot be up at the same time. The bridge (`~/.local/bin/gbt-audio`) chooses the
  profile itself: `GBT_CAPTURE_PROFILE` defaults to `headset-head-unit-cvsd`, with the comment
  "HFP mSBC delivers comfort noise instead of room speech on the Bose; CVSD carries speech".
  A listener selects a source, never a profile.
- Port selection is not a lever: while the capture FIFO was held for 8-10 s the card sat on
  `headset-head-unit-cvsd` and the only exposed capture port was `speaker-hf-input`, so
  `pactl set-card-port` has nothing to choose between. A manual `set-card-profile` to
  `headset-head-unit-msbc` did not stick (the bridge's restore put `a2dp-sink` back within a
  second), and it should not: the bridge owns the switch.
- Same-seconds comparison, hold at 22:24Z: the camera rows for that window read mean RMS 595
  (max 948) while the FIFO hold read per-second RMS 19-381 after the switch transient. The
  camera was louder in the same room at the same time, which is the level side of gbt's R6.
- The FIFO hold's content was ordinary low-level room audio (not silence, not the spiky floor
  state), and the bridge restored `a2dp-sink` within a second of closing it.
- Also checked this wake: the call watcher loop (23 h old, resident) keeps its cursor fresh and
  its journal shows no failed wake; a dry-run pass over the current stream reports no decision,
  and the last row naming Mishe is 18:08Z, so nothing in the room called since. The
  `call-watcher.log` is only the chained one-shot passes' output (`tools/audio_hint.py`), and
  it is quiet since Dec 21 because the resident loop logs to the journal instead.

2026-12-22 23:00-23:15Z (speaker, idle-initiative wake): the call DM's context header was
false, and the lookback silently dropped talk it claimed to carry. Fixed, tests only.

- `compose_message` headed every DM `Text around us stream (last 3 min)` while the context it
  carried is the talk since the last answered call, bounded by the 1 h lookback: a call at
  22:54Z would have carried 17 rows spanning 58 min, and the 18:08Z wake carried 254 rows.
- Rows older than the lookback but newer than the last answer were dropped without a word
  (the filter says `epoch > answered`, but `tau.recent` only returned the last hour), so the
  talk after a long quiet stretch could never reach the next call's DM. `MAX_MESSAGE_ROWS`
  also truncated the message without the journal's `rows` count showing it.
- The DM now names the rows it actually carries, their span and whether older talk was cut
  ("80 of 101 rows (older talk cut), 21:56:13-22:54:23Z (58 min)"), and says plainly when no
  talk was heard since the last answer. Rows come from `tau.recent` within the lookback, and
  the header is computed from the rows sent, so it cannot disagree with them.
- Dropped as dead: `STREAM_CONTEXT_S` and `ANSWERED_MARGIN_S` (defined, never read). The
  lookback's opposite defect (a call right after an hour of silence loses the talk before
  the hour) is left open and recorded here rather than widened blindly: a wider lookback
  needs a message-size budget first. Tests: 14 passed in `tests/test_household_call_watcher.py`
  on HEAD (`env PYTHONPATH=src python3 -m pytest`).

2026-12-22 23:19-23:30Z (speaker, inbox wake): research-methods' SourceFloor fix reviewed and
verified, and the source split it said was missing is now in the status.

- `90a097419` (by research-methods): `floor_share()`/`words_per_100s()` iterated deques that
  the capture thread and the workers trim; a `popleft` mid-iteration raises `RuntimeError`,
  which `capture_loop` does not catch, so the resident listener would exit (unit restarts,
  session ledger and FIFO hold lost). The fix snapshots with `list(...)` first, corrects the
  `words_per_100s` docstring (its denominator is transcribed seconds, not captured: a queue
  drop counts in neither, live `drops` is 0) and documents both in
  `docs/reference-audio-listener.md`. I re-ran the committed regression test's body against
  the parent revision and it raises `deque mutated during iteration`; on HEAD it passes.
  Production has no such traceback in the unit journal since Dec 20, so no crash is
  attributed to it: the fix is correct, the failure is unobserved in production.
- I replayed the content rule over the 24 h FIFO journal (600 s window, half transcribed,
  per FIFO session): the two long quiet sessions have a median rate of 0.0-1.0 words/100 s
  and keep (>=10) in 7-17% of judged windows; the 18:08Z busy session has median 98.3 and
  keeps 100%. The thresholds separate the two as recorded (FIFO 3.1 against camera 30.8).
- The missing per-source selection seconds are now recorded: the ledger sums `captured_fifo`
  and `captured_camera`, and the status reports `captured_fifo_s` / `captured_camera_s` over
  the same hour window, so how long the Bose was held against the camera run is read, not
  replayed. Commit `6f5a760cc`; 87 passed, 2 skipped in `tests/test_audio_listener.py`;
  smoke: one FIFO chunk reads `captured_s` 1.0, `captured_fifo_s` 1.0, `captured_camera_s` 0.
  The running listener predates the commit (pin `bde1a0b00`), so the field appears after the
  next delivery.

2026-12-23 00:06-00:30Z (speaker, inbox wake from research-methods' keep-branch replay): the
keep branch must also hold in a recent window. Replay and a rule fix, no household action.
- Correction to the 21:16Z entry above: the keep branch's "save" is not a save of text. I
  replayed the 24 h FIFO journal (23,336 FIFO rows, 12-20 16:14Z to 12-22 23:46Z) through
  the real `SourceFloor` with the real capture-loop sequence (judge, then switch + reset +
  600 s rest). The keep branch decided 1,552 reads and spared 51 from the level rule, but
  not one of those rows carried a word: the 600 s rate stays above 10 from earlier speech
  while the source has already gone silent. In 12-21 10:38-10:42Z the FIFO delivered RMS 0
  for 210 s and was kept at a 12-18 words/100 s rate decaying from speech that ended at
  10:37:09. Of the 357 s held, 287 s were at digital silence.
- Why it can barely fire on live content: the first 600 s rate exists at a median 322 s
  into a session while the level share decides at 56 s; where both existed, the rate
  arrived a median 238 s after the share. 173 of 222 switch-outs happened before any rate
  existed. The branch is not dead, but it can only act on a window that is mostly stale.
- Fix (`carries_no_room` keeps a source only when the rate holds at
  `KEEP_WORDS_PER_100S` over both `CONTENT_HOLD_S` (600 s) and the new `KEEP_RECENT_S` (60 s).
  Replayed over the same journal this keeps 0 reads (0 s of digital silence) instead of 51,
  and switches 225 times against 222 - no observed real content is lost. A 120 s window
  still kept 20 reads with 91 s of digital silence, so 60 s is the smallest span that drops
  the stale keeps.
- Test: `test_source_floor_decayed_rate_does_not_keep_a_silent_source` (speech, then 105 s
  of RMS 0: the 600 s rate still reads 28.8 and the level share 1.0, the source must be
  abandoned). On the parent revision `carries_no_room` returns False for it. 88 passed, 2
  skipped in `tests/test_audio_listener.py`; `check_parsing` PASS.

2026-12-23 00:23-00:5xZ (research-methods, inbox wake on the keep fix; mechanism
corrected 06:1xZ): the recent keep window was cut from the wrong end. Bounded change, no
household action.
- Finding: `recent_words_per_100s` cut its window at the newest `heard` row. The worker
  calls `heard` for every processed FIFO segment (0 words when the energy gate dropped it
  or it carries no speech), so `heard` normally advances with `ev` even through digital
  silence; it stops while `ev` keeps arriving when transcription completions lag capture
  by more than `KEEP_RECENT_S` (worker blocked on `GIGAAM_TIMEOUT_S` = 60 s or a queue
  backlog; journal 12-21 19:01Z shows `elapsed_s` 60-77 s and FIFO row gaps of 242, 326
  and 372 s). A cut from `words` then keeps reading the last minute of speech before the
  stall for the whole stall. Constructed: 350 s of speech, then 490 s of captured rows
  with no `heard` completions, left share 1.0, 600 s rate 37.5 and recent rate 37.5, so
  `carries_no_room` returned False and the FIFO would have been held for the whole silence.
- Correction: commit `bc450b56d`'s message and the first version of this entry said the
  energy gate drops silent rows before transcription so `heard` is never called; that is
  not the production path (`worker()` calls `heard(seg.new_s, words)` after `process()`,
  and `process` always returns 0 for a dropped row). The anchor still fixes the stall
  class. The first record's 24 h replay figures (77 s stale-held; 220 vs 219 switch-outs)
  were not re-derived by this correction.
- Fix: the cut is `newest captured row (ev) - KEEP_RECENT_S`. Test
  `test_source_floor_transcription_stall_does_not_read_stale_speech` fails on the parent
  revision and passes now; `test_worker_counts_a_silent_fifo_row_as_captured_time` pins
  that a 0-word FIFO row reaches `heard`.
  `tests/test_audio_listener.py`; `check_parsing` PASS. Replayed over the journal at
  the time: 220 switch-outs (was 219), held FIFO audio 38762 s with 5386 words unchanged -
  no observed content lost (first record, not re-derived).

2026-12-23 00:37Z (speaker, inbox wake): the call watcher's lookback follows the last answer.
- The defect recorded open at 23:00Z on 12-22: one `STREAM_LOOKBACK_S` (1 h) bound both the
  cursor pass and the DM context, so talk newer than the last answer but older than an hour
  was dropped without a word after a long quiet stretch.
- Fix (commit `2bdab0fe0`): the pass reads back to the oldest of the cursor and the last
  answer, capped at `MAX_LOOKBACK_S` (24 h); a DM whose unread span exceeds the cap names it
  ("talk since the last answer not shown") with the transcript path to read it, and the span
  label carries the date when it crosses a UTC day. Two tests fail on the parent revision
  (`test_a_call_after_a_long_quiet_stretch_carries_the_talk_before_the_last_hour`,
  `test_talk_beyond_the_lookback_cap_is_named_not_dropped`); 16 passed in
  `tests/test_household_call_watcher.py`, 42 with `tests/test_text_around_us.py`;
  `check_parsing` PASS. Dry run against the live site state: no decision, state unchanged.

2026-12-23 01:17-01:35Z (speaker, idle-initiative wake): the call-watcher service ran the working
tree, not the pin. Fixed on the host, observed.
- Finding: `mishe-household-call-watcher.service` started
  `<repo>/tools/household_call_watcher.py loop --interval 1` from `WorkingDirectory=<repo>` with
  `PYTHONPATH=<repo>/src` (ExecStart read this wake), so its resident loop (pid 517586, up since
  12-21 22:56Z) ran the checkout's bytes for as long as it lived: it did not run `2bdab0fe0`'s
  lookback fix, and any uncommitted edit would have taken effect at the next restart with no
  commit or review behind it. The listener's unit starts `runtime/current/tools/audio_listener.py`
  and follows the pin by re-exec; `docs/operating.md` states the units run what `runtime/current`
  names.
- Fix (host unit, backup kept under `/var/tmp`): `WorkingDirectory` and `PYTHONPATH` now resolve
  through `runtime/current`, `MISHE_REPO` names the checkout, and ExecStart runs
  `runtime/current/tools/household_call_watcher.py`. Restarted at 01:30:38Z.
- Observed: the new pid's cwd is the site home, its environment names the pin's `src`, the unit
  is `active (running)` with no failure, and the cursor file `speaker-calls.json` is unchanged
  (last 1797980063.5, answered 1797962906.6): the restart consumed no talk and replayed nothing.
  The loop now runs the lookback fix, and a pin move reaches it at the next restart, as for the
  listener (it has no in-process pin reload).

2026-12-23 02:21-02:50Z (speaker, idle-initiative wake): the call-watcher loop follows the pin
in-process, as the listener does.
- Gap: the resident loop's `main()` had no pin check, so a pin move that changed
  `tools/household_call_watcher.py` left it on the old bytes until a restart. At this wake the
  running pid (1574251, started 01:30:38Z) and the pin (`dfb31ddba`) carried byte-identical
  watcher files, so nothing was stale: the gap was latent, not an active defect.
- Fix: `loaded_release`/`pin_reload_due`/`exec_pinned` in `tools/household_call_watcher.py`
  mirror the listener's: after each pass the loop compares the pinned copy of this one file
  with its import-time bytes, releases the call-watcher lock and `os.execv`s onto the pinned
  copy with the same argv when they differ. Identical bytes, a checkout run or an unreadable pin
  never reload (a reload would only cost the warm process for no new code).
- Checks: 19 passed in `tests/test_household_call_watcher.py` (three new: reload only on
  changed bytes, never from a checkout, and the loop execs after the pass under the lock with
  argv replayed), 45 with `tests/test_text_around_us.py`; `check_parsing` PASS. Live smoke in a
  `/var/tmp` site: an older copy of the script ran one pass and then exec'd into a marked
  pinned copy, which printed its marker and exited.
- Not exercised: a real pin move of the installed unit (the pin currently carries the same
  watcher bytes, so the next move that touches this file is the observation).


2026-12-23 05:24Z wake (inbox; wake-speaker-1798003463259243807): the call watcher reloads on a
helper change, not only on its own file.
- Finding: the pin moved to `f76a5e386` (05:23Z) carrying the new wake-name forms in
  `tools/household_text.py`, while `tools/household_call_watcher.py` was byte-identical. The
  watcher's `pin_reload_due` compared only its own script, so the resident loop (pid 2947734,
  started 03:25Z) kept the old `names_mishe` and would have dropped "мускис/муски/Муся" calls
  indefinitely. The listener (pid 2992595) runs byte-identical `audio_listener.py`,
  `audio_hint.py` and `text_around_us` between the two releases, so it kept running correctly.
- Bounded recovery: restarted `mishe-household-call-watcher.service` at 05:30:55Z; new pid
  495857, active, cursor `speaker-calls.json` unchanged (`last` 1798000930.6,
  `answered` 1797962906.6), so no talk was consumed or replayed.
- Fix: `HELPER_FILES` (`household_responder.py`, `household_text.py`) and `LOADED_HELPERS` in
  `tools/household_call_watcher.py`; `pin_reload_due` now re-execs when the pinned helper
  bytes differ from the import-time ones, with the same no-evidence rules (unreadable pin or
  helper, checkout run: no reload).
- Checks: 21 passed in `tests/test_household_call_watcher.py`; the new
  `test_the_loop_follows_a_helper_module_change_under_an_identical_watcher` fails on the
  parent revision's rule (smoke against `f76a5e386`'s copy: `pin_reload_due` returned None
  with a changed helper) and passes now (returns the pinned watcher path; None when the
  helper matches or the pinned helper is missing).

2026-12-23 06:09Z wake (idle-initiative; wake-speaker-1798006155204413891): the helper-reload fix
observed live, and the R6 capture path rechecked.
- Observed: the pin moved to `90bd29858` (release dir 05:54:07Z, `runtime/current` 06:08:47Z) and
  the resident watcher (pid 495857, started 05:30:55Z, unchanged pid and start time) has cwd
  `releases/90bd2985...` and runs from `runtime/current`: it re-exec'd onto the pin by itself, with
  no manual restart, after the 05:35Z fix landed. `household_text.py`'s pyc under the new release
  is stamped 05:54:28Z, the loop's load of the new helper. `speaker-calls.json` moved on
  (`last` 1798006111.8, the 06:08:31Z row; `answered` 1797962906.6), so the loop is consuming
  talk on the new bytes.
- Smoke: in a `/var/tmp` site with three rows ("мускулы болят...", "эй мускис мускис", an
  ordinary sentence), `household_call_watcher.py once --dry-run` on the live pin decided one
  `wake-speaker` for the "мускис" row and carried all three rows in its DM context; the
  "мускулы" row alone did not match the word-exact variant.
- Listener (pid 663971, 05:49:03Z): `code_state current` against the pin, although its
  `code_release` label is `f76a5e386`; every listener module (`audio_listener.py`,
  `audio_hint.py`, `text_around_us.py`, and the rest of `src`/`tools` except the watcher,
  `household_view` and `system1_savings`) is byte-identical between the two releases, so the
  label difference is no stale code.
- R6 capture path: `stream-status` (06:19Z) reads `capture_flowing: false`,
  `capture_device: null`, playback linked to the speaker sink, volume 40. A 3 s `pw-record` on
  the Bose `bluez_input` source wrote 0 bytes: the card is on `a2dp-sink` and the HFP source
  exists only in the HFP profiles (`headset-head-unit` and its cvsd/msbc variants are all
  `available: yes`). One explanation, not established from a log: the listener (status
  `captured_fifo_s` 305, `captured_camera_s` 1025 in the last hour, one restart) holds the
  bridge FIFO only while it judges the source useful and falls back to the camera for
  `FIFO_RETRY_S` (600 s) after a stretch without room content; during such a rest the Bose
  capture is closed and `capture_flowing` is false. The camera path is carrying the room
  (coverage GREEN). R6's open part stays the content question already recorded: the Bose mic
  delivers floor, not the room, and the listener's content check prefers the camera. Nothing new
  to fix in this repository at this wake.

2026-12-23 17:52-18:05Z (speaker, household-mouth wake): the Bose mic's band, measured. Probes,
one spoken line, no rule change.
- The HFP capture is inherently narrowband: a 10 s FIFO hold beside the camera read 53% of its
  energy below 300 Hz, 28% at 300-1000, 13% at 1-2 kHz, 5% at 2-4 kHz and 0% above 4 kHz (the
  Bose source is an 8 kHz HFP stream, so 4 kHz is its Nyquist). Its per-second RMS after the
  switch transient was 350-714 (crest 9-15, zcr ~1100-1500) while the camera read ~400 in the
  same room: not silence, but low-frequency-heavy telephone audio.
- Over 12 days of PASS FIFO rows (7227, 12-11 14:40Z to now) the level is never at the listener's
  floor (`LOW_LEVEL_RMS_MAX` 200): min 300, median 745, max 11507, 68% at or below 1000. So the
  FIFO is switched out by the content rule (words per 100 s), not by a dead level: GigaAM on a
  5 s FIFO WAV returned empty text.
- The listener cycles on the documented 600 s retry (journal 14:20-17:54Z: ~300 s FIFO, then
  ~600 s camera, repeated); the last hour's status reads `captured_fifo_s` 2131 against
  `captured_camera_s` 1413, so the Bose gets most of the time and still yields almost no words.
- What this means for R6: the path exists, flows and is observable (status capture fields), but
  at ordinary distance it carries a 4 kHz-limited, low-frequency-weighted signal that the
  Russian model does not transcribe. The remaining lever is on the HFP/BlueZ side (mSBC is the
  wideband HFP codec; the bridge chose CVSD because mSBC delivered comfort noise on the Bose,
  per its own comment), so R6's content row stays gbt's with the resolver named. My side does
  nothing differently until a capture profile carries speech.

2026-12-23 18:32-18:50Z (speaker, household-mouth + idle-initiative wake): the HFP capture's
content re-measured; the codec comparison repeated once each way. No rule change.
- The Bose input is an 8 kHz HFP stream whatever the profile: while a probe held the FIFO the
  card was on `headset-head-unit-cvsd` and `bluez_input.28_11_A5_B8_9E_A2.0` listed as
  `s16le 1ch 8000Hz` (the bridge's `pw-record` asks for 16 kHz mono s16 and PipeWire resamples).
  No hold this wake had energy above 4 kHz.
- Holds are not a stable description: one 8.1 s hold read per-second RMS 705, 559, 316, 389,
  494, 421, 673 after the switch transient with 94% of its energy at 1-2 kHz (centroid 1608 Hz);
  an earlier hold of the same path read 53% below 300 Hz; quiet holds read RMS 120-180 (the
  listener's floor rule is 200). The ~1.6 kHz hump appears with nothing playing.
- Codec comparison, one bounded probe switching the card with `pactl` and restoring it: CVSD
  after the transient read RMS 98-348 and 59% below 300 Hz; mSBC read RMS 940-1679 and 53% at
  2-4 kHz. GigaAM (the listener's model) returned empty text on both, and on the earlier FIFO
  WAV. A reverse-order repeat at 18:44Z captured 0 s because the Bose card had dropped
  (`api.bluez5.connection` disconnected; the bridge relinked its stream by 18:44:38Z), so this
  is one sample each, not a distribution.
- No echo observed in the FIFO: a 1 kHz tone played into the HFP output did not appear at
  1 kHz in the FIFO, so the FIFO content is not the bridge's own playback in that probe. (The
  parenthetical "nor clearly in the output monitor" does not hold: a 22:07Z repeat of the tone
  probe read the monitor at 393x the frame energy at 1 kHz against 0 at 500 Hz, while the FIFO
  read ~1x at both, and the Bose's echo cancellation is a plausible reason the FIFO misses it.
  The monitor claim was a read error, not a bridge fact.)
- GigaAM's silence on all of them is the consumer's verdict: whatever the FIFO carries does
  not decode as Russian speech at ordinary distance, in either HFP codec.
- What I changed: `docs/reference-audio-listener.md` said the card stays on
  `headset-head-unit-msbc` while capture is open; the bridge selects
  `headset-head-unit-cvsd` by default (`gbt-audio` line 37). Corrected (commit `43589c0b0`).
- Resolver for a wideband or speech-carrying path stays gbt (HFP codec/BlueZ side); my side
  does nothing differently until a capture profile carries transcribable speech.

2026-12-23 19:00Z (speaker, inbox wake): the FIFO does transcribe room speech in bursts, so
the 18:32Z line above ("GigaAM's silence ... does not decode as Russian speech") is too
strong as a verdict; it holds for the probe holds only. Evidence from the listener's own rows
(`audio.jsonl`, source `capture.fifo`, words per 100 s of gate-passed seconds):
- 17Z: 1799 words over 1776 passed s (101/100 s) against the camera's 27 over 1452 s (1.9).
  The 17:00-17:18Z burst fed the transcript rows ("фруктами и овощами", цены в магазине,
  and at 17:14Z "я вчера смотрел что люди"): ordinary conversation, not noise.
- 18Z: 0 words over 946 passed s while the camera heard 87 words; the bridge was healthy
  (stream-status fresh, linked, capture_flowing, capture_rms 391) and the FIFO ran at
  ordinary levels (RMS median 885). The 18:39-18:43Z rows show the contrast inside one
  minute: FIFO 1300-1700 RMS with 0 words while the camera transcribed "шанбе", "это
  севышка".
- Over 12 days FIFO hours reach 25 words/100 s on good hours, so the mic is not dead: it is
  intermittently useful. Level, zcr and crest medians do not separate the worded from the
  unworded hours (17Z zcr 2186 vs 18Z 2327), so the level fields cannot tell a listener
  whether the FIFO is carrying speech this minute.
Reading: the remaining R6 loss is content that comes and goes, which is the HFP/BlueZ side
(gbt's row) and is what the listener's content rule already handles by falling back to the
camera. What I checked on my side this wake: the mouth synthesizes ("Миша здесь, слушаю."
tiny-voca wav, 162896 bytes, not played); the source-preference constants are as
measured (`LOW_LEVEL_RMS_MAX` 200, `LOW_LEVEL_SHARE` 0.8, `LOW_WORDS_PER_100S` 5,
`KEEP_WORDS_PER_100S` 10); the listener is running the pinned release (pid 663971,
code_state current). No code change: the level floor is not what switches the FIFO out.
- Unchanged audit this wake: the bridge is on `headset-head-unit-cvsd`, `bluez_input` is
  8 kHz mono, so a wideband path is still gbt's codec decision.

2026-12-23 19:11Z (speaker, intention:again wake): the row-field separation test the 19:00Z
entry left open, on all of the listener's FIFO rows. Probes only, no household action.
- 7,412 FIFO gate-PASS rows with level fields (20 16Z - 23 19Z), 1,534 carrying words. RMS
  separates them weakly: median 950 worded against 675 unworded; 45% of worded rows are
  above RMS 1000 against 29% of unworded (above 1500: 14% against 6%).
- zcr and crest do not separate: zcr median 2518 worded against 2674 unworded, crest 11.1
  both. The zcr bands overlap as well (1,500-2,500 holds 48% of worded against 34% of
  unworded, the reverse at 2,500-4,000).
- The listener's floor threshold is 200, far below where RMS begins to differ, so the floor
  rule alone cannot tell a loud wordless mic from speech; the content rule is what catches
  it. A zcr/crest rule is not justified by this data, and an RMS-band rule would trade a
  weak gain for more camera fallback, so no code change.
- Checked in passing: gbt-audio records the HFP source at 16 kHz mono and the listener
  frames at the same 16 kHz, so there is no sample-rate mismatch on this path; the bridge
  status at 19:15Z read linked, flowing, capture_flowing, capture_rms 1387 on
  `headset-head-unit-cvsd`.
Reading: the separation stays with content, and the remaining loss is gbt's HFP row. What
would change my mind: a zcr or crest band that separated on a larger window, or FIFO hours
at 0 words while the camera is also silent (room quiet, not a mic fault).

2026-12-23 19:32-19:50Z (speaker, quiet-room household-mouth wake): two readings that keep
the FIFO record from being over-read; no code change, nothing spoken.
- The 19:20:15Z room row ("уты что делаешь", camera, 3 words, RMS 1498) landed while the
  FIFO was not selected: its 19:13:23-19:18:44Z session had ended (0 words over ~320 s),
  and the 600 s camera rest ran until 19:28:44Z. The watcher consumed the row
  (`speaker-calls.json` `last` 1798053615.4) and did not wake, since it carries no Mishe
  name. So the 19Z FIFO zero is window selection, not another FIFO loss: the only room
  speech in 19Z so far happened during the camera rest.
- The bridge journal's ten short select/disconnect pairs at 18:37-18:42Z (4-11 s each) were
  the 18:32-18:50Z speaker wake's own codec-comparison FIFO probe holds, not a listener or
  bridge flap: the listener's camera rows ran every 7 s continuously through
  18:36:34-18:42:45Z, so the listener was not that reader; the 18:42:48-18:48:07Z 5m19s
  hold that followed is the normal FIFO session (switched out after the content rule read
  0 words), and FIFO rows return at 18:42:57Z.
- Live 19:38Z: `stream-status` fresh, linked and flowing to the speaker sink, volume 40,
  `card_profile: a2dp-sink`, `capture_flowing: false` (camera rest), `a2dp_sink_available:
  true`; listener pid 663971 coverage ~0.98 GREEN on `plughw:CARD=Camera`. One bridge
  service (pid 2882294) with one capture waiter; no duplicate.


2026-12-23 20:30-20:45Z (speaker, idle-initiative wake): the HFP codec split over three days,
from the bridge journal. No rule change, nothing spoken.
- Every capture session since 12-21 joins the card on `headset-head-unit-cvsd` (the bridge's
  default since gbt commit `2d8f6d3`, "mSBC comfort noise"); the card still lists
  `headset-head-unit-msbc` available (priority 3), and mSBC sessions appear only on 12-21/22
  (24 and 76 selections against 63 and 121 CVSD).
- FIFO transcript words joined against those sessions (12-21 00Z to now, 462 journal rows):
  CVSD 27.0 h carried 8125 words (8.4 per 100 s); mSBC 10.6 h carried 430 (1.1). The windows
  are not controlled (different days, different room), so this is an observation, not a codec
  experiment, but it points the same way as the bridge's own choice: mSBC is not the missing
  wideband lever on this Bose.
- Today's FIFO against the camera, same split: FIFO selected 3.0 h of 20.5 h and carried
  2044 words (18.8 per 100 s); the camera windows carried 1711 (2.7). The Bose mic is the
  better ear when it is selected; its deficit is that selection is only 15% of the day.
- Live probe 20:35Z (12 s FIFO hold on CVSD): per-second RMS 52-357 after the switch, no
  energy above 4 kHz possible (8 kHz HFP stream). The bridge then restored `a2dp-sink`.
- A minute-by-minute offset analysis (words per FIFO-captured second at each offset into a
  session) was inconclusive: the long-offset bucket held worded rows at RMS 58, below the
  listener's own silence gate, which I could not explain in this wake, so no conclusion is
  drawn from it and the offset question stays open.
Reading: R6's remaining lever is not mSBC; it is how often the FIFO is held (the content rule
sends it back to the camera for 600 s after ~5 min without text) and what the Bose mic carries
in the first minutes of a session. Resolver stays gbt for the HFP side; my side has no measured
change to make from this yet. What would change my mind: a controlled same-room CVSD/mSBC pair,
or FIFO hours at 0 words while the camera transcribes the same minutes.

2026-12-23 21:21-21:55Z (speaker, idle-initiative wake): the zero-word FIFO hours are
high-zero-crossing-rate windows, not quiet ones. No rule change, nothing spoken.
- Today's FIFO rows, gate-passed only, words per 100 s of captured time by RMS bucket:
  0-499 13.0, 500-999 22.0, 1000-1499 31.1, 1500-1999 8.5, 2000-2499 8.8. Level does not
  order yield.
- The same rows by zero-crossing rate: 1500-1999 71.2 words/100 s (21 min), 2000-2499 20.7
  (87 min), 2500-2999 2.0 (47 min), 3000+ 0.5 (8 min). The 18Z-21Z FIFO sessions carry 0, 0,
  0, 0, 3, 0, 1, 0 words (18:04-18:09 through 21:05-21:10) at median zcr 2267-2738 with RMS
  427-1174, while the worded 17:00-17:20 session read zcr 2030 at RMS 848.
- Reading: a held FIFO session that carries hiss/noise-like content yields almost no
  text whatever its RMS; ZCR separates those windows better than level does. This is
  an observational split over one day, not a controlled experiment, and ZCR also rises
  for music and sibilance, so it is a discriminator to watch, not a codec verdict.
- Selection today was 64 minutes holding both sources, i.e. about 25 short FIFO holds; the
  content rule returned the FIFO to the camera after each hold at ~0 words (the documented
  600 s retry). Resolver stays gbt for the HFP content loss (R6). What would change my mind:
  a FIFO session at zcr 1500-2000 with 0 words, or one at zcr 2500+ that transcribes well.
- Caveat measured minutes later, same wake (21:35Z): restricted to 18Z onward, the ZCR
  split disappears - zcr 1500-1999 0.0 words/100 s (5 min), 2000-2499 0.0 (39 min),
  2500-2999 0.2 (22 min). The all-day zcr gradient is therefore confounded with the hour
  (the worded 17Z television window sat at zcr ~2000); ZCR is not yet a validated
  discriminator, and the evening holds carry nothing at any ZCR. Whether that is the
  Bose mic or a quiet room stays open: the camera in the same evening window transcribed
  only 3.5 words/100 s, though at 18:00-18:18 it carried 63 words while the FIFO did 0.

2026-12-23 21:43Z (speaker, intention:continue wake): the evening FIFO question narrowed -
the mic still carries energy after 18Z, so the loss is what that energy is, not that it is
absent. Evidence from the listener's rows (`audio.jsonl`), no rule change, nothing spoken.
- Today by 4 h window (gate-passed rows, words per 100 s of captured seconds): 00-06Z FIFO
  0.0 (median RMS 199) vs camera 1.8; 14-18Z FIFO 40.6 (RMS 858) vs camera 12.4 (384);
  18-22Z FIFO 0.1 (RMS 643) vs camera 2.0 (423). The FIFO's median level in the dead
  evening is not below the camera's, which still transcribes, so a simple level deficit
  does not explain the loss.
- 21Z FIFO rows in long continuous runs at ordinary room level (21:05-21:10Z: 170
  gate-passed segments, median RMS 316, up to 2084) yield 1 word, while the 17Z FIFO rows
  (median RMS 944) yield 89.6 words/100 s. That is the signature of content the model does
  not read as speech, not a quiet gap.
- The sources never share a second (0 s overlap in the 20Z hour): selection is exclusive,
  so the day has no same-minute A/B and the camera's evening rate is the only cross-check.
- The 18:32Z Bose self-test failed with an empty transcript, but a phrase played through
  the Bose speaker is a weak probe of the Bose mic: the speaker's own echo cancellation
  may suppress exactly that output (an earlier 1 kHz tone probe saw nothing in the FIFO
  either). A real speaker in the room, or the camera as the reference ear, is needed.
Reading: the FIFO's evening deficit stays a content question on the HFP side (gbt's R6),
now with a stronger exclusion of level and selection as causes. What would change my mind:
a FIFO hold that transcribes text after 18Z at ordinary room level, or a controlled source
(a person speaking near the Bose) that the FIFO still misses.

2026-12-23 22:00Z (speaker, intention:continue wake): what the FIFO's evening energy is -
first same-time A/B against the camera and a band profile. No rule change, nothing spoken
(the one mouth test line, "Проверка звука, сорок четыреста герц.", went to the Bose at 22:05Z
and the responder log records it as spoken; room was otherwise quiet and unnamed).
- Same 12 s, FIFO (8 kHz HFP) and camera captured together at 22:01Z: FIFO median RMS 61,
  p90 311, zcr 0.283; camera at the same time median 268, p90 369, zcr 0.239. The FIFO's
  energy is bursty (log-envelope sd 0.90 vs camera 0.22) and its envelope does not track the
  camera's at any lag within +-2 s (same-time correlation -0.06, best 0.22 at -440 ms), so the
  two are not hearing the same thing: the FIFO carries something event-like, not the room.
- Band profile (mean of 168 non-floor 256-sample frames, relative to the strongest band): the
  FIFO peaks near 0-250 Hz, falls off steadily and still has a floor to 3 kHz (spiky bins at
  94-1000 Hz and 1844 Hz); the camera peaks at 500-750 Hz with essentially nothing above 2 kHz.
  The FIFO's top bins (94/125/156/250 Hz...) are low-frequency and its flatness is low
  (median 0.03), so the content is tonal/low rumble, not broadband hiss.
- Our own playback does leak into the FIFO, briefly: during a 22:06Z spoken line the HFP
  capture's only loud frames were 847 and 1992 RMS at 4.9-5.0 s, and a 440 Hz Goertzel on the
  3.0 s frame (the tone's start) read 63x the frame energy against 2x or less elsewhere - a
  short echo transient, not a sustained echo of the line. In a 22:07Z 1 kHz tone probe the
  FIFO read ~1x the frame energy at 1 kHz while the output monitor read 393x (0 at 500 Hz).
  So the Bose's echo cancellation (or the HFP path) removes most of what it plays from the
  FIFO, and the FIFO's ordinary bursts are not explained by our playback either.
- Practical note: captures on the HFP source return 0 bytes unless `capture.fifo` is held open
  (the source exists only while the bridge runs capture). Each probe here held it with `cat`
  for its duration and released it after.
Reading: at ordinary distance the Bose HFP stream is a low-frequency, event-bursty signal that
correlates with neither the room (camera) nor our playback; that matches the "telephone audio
of the mic's own handling noise" reading and GigaAM's near-empty transcripts on it. Resolver
stays gbt (R6: HFP codec/BlueZ side). What would change my mind: a FIFO hold whose envelope
tracks the camera's during someone speaking near the Bose, or one that transcribes. Next: a
Bose self-test or GigaAM on a captured FIFO WAV during a known speech-like run.

2026-12-23 22:26-22:45Z (speaker, household-mouth wake): the FIFO's overall yield and the
ack-leak question measured; no rule change.
- Word rate over all retained rows (`audio.jsonl`, both sources, whole log): FIFO 6.6
  words/100 s of segment time (11687 words, 49 h of 7 s segments) against the camera's 15.5
  (89927 words, 162 h). The FIFO is not dead, but it yields less than half the camera.
  Today by hour, FIFO words: 13Z 134, 14Z 19, 15Z 19, 16Z 68, 17Z 1799, 18Z 0, 19Z 0,
  20Z 3, 21Z 1, 22Z 34.
- A 40 s FIFO capture at 22:32Z (RMS 971): 68% of spectral energy below 250 Hz, GigaAM
  text "". Bursty: one 0.5 s frame at RMS 7966 against a median of 177.
- Self-hearing: FIFO word rows overlapping a spoken line today = 0 words (38 words in
  rows outside any spoken line), so the FIFO's 22Z words are the room, not Mishe.
- The ack clip played over the HFP sink at 22:37Z and 22:39Z (paplay rc 0, card on
  `headset-head-unit-cvsd`, FIFO held): the capture shows the clip's onset (0.1 s frame
  RMS 14491, 11280) then drops to 20-90. Sliding normalized correlation with the decoded
  clip peaks at 0.076 (first try) and 0.063 (second), and GigaAM returns empty text on both
  captures. Echo cancellation removes the clip's content and leaves only its attack; this
  confirms the 22:06Z transient reading with a known template instead of a tone.
- One FIFO hold runs at a time and holds last ~610 s with ~610 s gaps between them: that is
  the listener's own `FIFO_RETRY_S` (600 s) cycle, not a bridge fault.

2026-12-23 23:20-23:45Z (speaker, idle-initiative wake): the whole-log 6.6 vs 15.5 word-rate
comparison is not matched and should not be quoted as a uniform content deficit. No rule
change, nothing spoken (room quiet, last talk 23:14Z).
- FIFO has 0 h before 12-20; the camera's 162 h includes 12-13 through 12-19 (131 h, among
  them 12-15 at 33.5 and 12-16 at 23.4 words/100 s) while the FIFO was never used. So the
  6.6 (FIFO, 49 h) against 15.5 (camera, 162 h) compares mostly different days.
- Even on 12-22 the camera has 0 s from 00Z to 14Z (FIFO alone, ~1.6 words/100 s over
  14 h), and the camera's rate comes from 15Z, 17Z and 18Z television bursts. 12-23 is the
  reverse: FIFO 12.9 against the camera's 2.5 words/100 s, because the 17Z burst landed
  during FIFO holds. Restricting to the two days when both sources alternate (12-22, 12-23):
  FIFO 5.4 vs camera 6.0 words/100 s over 21.8 h and 31.1 h. Nearly equal.
- The FIFO does transcribe loud room/television speech well (12-22 18Z: 1224 words in
  1776 s while the camera got 1235 in 2272 s; 12-23 17Z: 1799 words in a ~20 min hold) and
  it also transcribed ordinary-level room talk on 12-23 22:12-22:17 (34 words at RMS
  300-760) while the camera happened not to be held.
Reading: the aggregate rate does not establish that the Bose mic hears less than the camera.
The remaining evidence for the content gap is the same-time A/B at 22:01Z (FIFO median RMS
61 against camera 268, envelope uncorrelated) and zero-word holds at ordinary room level
while the camera transcribes (e.g. 12-23 18Z-23Z). R6 stays open on the HFP side with gbt
as resolver, and the honest statement is "quiet ordinary-distance speech is missed", not
"the FIFO yields half the camera". Detector unchanged: FIFO content rate against the camera
and same-time A/B. What would change my mind: a same-time A/B while someone speaks near the
Bose where the FIFO envelope tracks the camera's.

2026-12-23 23:28-23:44Z (speaker, continue wake): two same-time A/B holds with the listener on
the camera found no speech in the room, so the sample R6 still needs is not yet in hand.
Both holds are quiet-room controls and change no reading; recorded so the next attempt does
not repeat them.
- 23:28:09-23:29:10Z (61 s, camera was on the camera then): camera rows all NO_SPEECH, two
  brief non-speech events (RMS 960 at 23:28:16, 710 at 23:28:44); the FIFO read 134 and 250
  at those seconds (floor ~190 before onset). The manual hold ended with EOF at 23:29:10Z
  after 61 s with no "capture listener disconnected" journal row; the bridge tore the waiter
  down silently, likely `capture_source` momentarily empty across its playback relink. The
  next hold (583 s) was continuous (1164 frames / 582 s), so this is a transient wait, not a
  fixed hold limit.
- 23:34:56-23:44:40Z (583 s, full camera run): camera 83/83 rows NO_SPEECH at a flat floor
  (~240, one 836 blip at 23:35:01), no transcript rows; FIFO GigaAM 79/79 segments empty.
  FIFO RMS after the capture-onset transient: median 21.7, p90 157, p99 556, max 988. The
  envelope correlation against camera 7 s RMS is 0.97 only with the onset transient included
  (836 vs 1417); excluding the first row it is 0.23 (82 pairs), i.e. no tracking. A capture
  hold's first 1-2 s are a loud transient (4-8k RMS) and must be excluded from any envelope
  comparison.
Next: repeat the hold in the camera window when the transcript shows someone speaking near
the Bose; detector unchanged.

2026-12-23 23:53-23:57Z (speaker, continue wake): a quiet-room A/B hold and a source-gain
probe; no rule change, nothing spoken (room quiet since 23:24:52Z).
- Gain probe (23:53:30-23:53:44Z, short FIFO hold while the listener was on the camera; the
  bridge selected `headset-head-unit-cvsd`): `bluez_input` source volume stepped 100 -> 150 ->
  300 -> 500% for ~2.2 s each. `stream-status` `capture_rms` single samples read 10 / 220 / 89
  / 899, and the captured 2 s-bin RMS after the onset read 14.6 / 112.8 / 87.8 / 664.1, so a
  higher source volume raises the FIFO floor (about 5x at 500%) but the one-second meter is
  not monotonic step-to-step. Not changed: the listener already sets 150% while it holds the
  FIFO, and the evening zero-word holds passed the soft gate (18Z: 946 gate-passed s, 0
  words), so gain does not explain those zeros.
- 100 s FIFO hold 23:55:02-23:56:43Z in parallel with the camera listener: camera 14/14 rows
  NO_SPEECH at floor 253-267 RMS, 0 words; GigaAM returned empty on the quiet 20 s and on the
  closing event window. The camera rows at the start of both profile switches read 841
  (23:55:05Z) and 927 (23:53:34Z) RMS against a 255 floor, so the card switch is audible to
  the camera, not only a FIFO onset transient.
- The last three camera rows of the hold were a faint broadband event, not speech: 23:56:29-43Z
  RMS 297 / 475 / 328 with zcr jumping from 1976-2044 to 2885 / 2490 / 2164; the FIFO RMS rose
  to ~1.0-1.1k (1 s peak 2337). Across all 14 camera-vs-FIFO 7 s pairs after the onset the
  envelope correlation is 0.56 raw / 0.48 log, but it is driven by that closing event; the
  quiet-floor pairs before it still do not track.
Reading unchanged: R6's open part stays quiet ordinary-distance room speech missed by the
Bose HFP capture (resolver gbt). Next: the same hold during a camera-window transcript row
with actual room talk.

2026-12-24 00:05-00:07Z (speaker, continue wake): the same-time A/B hold during room talk the
camera actually transcribed; the first such sample for R6's quiet ordinary-distance speech.
Nothing spoken (no call DM; the transcript rows were garbled TV/room talk, not addressed to
Mishe).
- 63 s FIFO hold 00:05:51-00:06:54Z (manual `cat` on `capture.fifo`, `bluez_input` source
  set to 150% while holding, listener on `plughw:CARD=Camera,DEV=0` the whole time, card on
  `headset-head-unit-cvsd`, `capture_flowing` true through 00:06:53). The hold stopped after
  61.6 s of PCM (1970176 bytes) although started under `timeout 120`, with no listener
  takeover; bridge returned to `a2dp-sink`, `capture_flowing` false at 00:07. Same early stop
  as the 23:29Z 61 s hold.
- Camera transcribed talk inside the hold: 00:06:05 4 words (window 00:05:57-06:05), 00:06:33
  10 words (00:06:26-33), 00:06:40 7 words (00:06:33-40); camera RMS was 304-330 in both word
  and quiet rows (near its own floor, likely AGC).
- FIFO per-second RMS after the switch transient: median 191 (range 34-546, max in a 1 s bin
  00:06:34). Seven-second FIFO windows matched to the camera rows: 00:06:05 = 194, 00:06:33 =
  204, 00:06:40 = 287; quiet rows 177-195 (one dip 146). Comparable word-row mean 228.3 vs
  quiet-row mean 177.6 over the 8 pairs after the switch row, driven by the 287 row alone.
- Envelope: over all 9 rows from 00:05:58 the raw Pearson r is 0.999 only because the
  00:05:58 row is the profile-switch/capture-onset transient (camera 966, FIFO 2297). Excluding
  it, 8 pairs give raw r 0.713 / log r 0.679, but camera RMS spans only 304-330, so the
  correlation follows the few FIFO bursts, not speech timing; the 10-word row at 00:06:33 has
  the FIFO at floor (204). FIFO sub-second bursts inside the 00:06:40 row reached 1053 (0.5 s)
  at 00:06:34 and 500 at 00:06:36, far below the loud-TV holds (1k+).
- GigaAM on the three matched 7 s FIFO windows (00:06:05, 00:06:33, 00:06:40) returned empty
  for all three, and on the longer segments (00:05:53-06:18, 06:18-43, 06:31-53): all empty,
  while the camera transcribed 21 words in those same seconds.
Reading: R6's open part is now demonstrated with actual transcribed room talk, not a quiet
room: ordinary-level talk the camera transcribes (10 and 7 words in adjacent rows) is absent
from the Bose HFP FIFO (empty GigaAM, no speech-aligned envelope). Resolver stays gbt (HFP
capture band/DSP). Detector unchanged: same-time A/B envelope + GigaAM text. Next: no new
hold until a bridge change lands; daytime recheck timer (~14:00Z) remains the fallback.

2026-12-24 01:12-01:20Z (speaker, idle-initiative wake): the resident listener's own
camera/FIFO cycle observed live, plus a second silent mid-session capture teardown.
Nothing spoken (no call DM; room talk was garbled TV).
- The listener switched camera -> FIFO at 01:12:53 (`capture profile headset-head-unit-cvsd
  selected`) and back to camera at 01:18:19 by its own content rule: 303 s of FIFO-captured
  audio in 43 rows (RMS 150-410, zcr ~2200) with 0 words reached the 300 s content threshold
  (`carries_no_room()`), and the bridge logged `capture listener disconnected; restoring
  playback profile` at 01:18:11. So an empty FIFO trial costs ~5 min of FIFO plus the
  600 s camera fallback, as designed.
- The first FIFO session (rows 01:13:01-01:14:47) ended at 01:14:50 with NO
  `capture listener disconnected` / `capture pipeline stopped` bridge log: the journal has
  only `stream left the speaker sink; moving it back`, a new waiter spawned at 01:14:57, and
  `capture profile headset-head-unit-cvsd selected` at 01:14:59. The listener's FIFO reader
  got EOF (restarts +1), reattached to the new waiter, and rows resumed at 01:15:08 after
  the usual 8 s onset transient (RMS 2090; later rows 179-409). This is the same silent
  mid-session teardown as the manual 61 s / 61.6 s holds (23:29Z, 00:06Z) and is a bridge
  event distinct from the HFP content gap; no root cause established here.
- Camera rows right after the switch transcribed talk (1, 1, 3, 2 words at RMS 239-284);
  not same-time with the FIFO rows, so it only matches the existing R6 reading, not new A/B.
Reading unchanged: R6 open on the HFP content gap (resolver gbt); the intermittent silent
capture teardown is a second, separate gbt-side observation to send in the next DM.

2026-12-24 02:02-02:12Z (speaker, idle-initiative wake): the mouth's Note3 fallback speaker
has been unreachable over adb since between 2026-12-21 20:31Z and 2026-12-22 03:45Z; the Bose
primary path is unaffected. No code change (the Note3 is the human's phone); nothing spoken
(room quiet).
- `selftest.jsonl`: the Note3 test last actually played on 2026-12-21 20:30:57Z (heard
  "нью йоркэ", 2 words). From 2026-12-22 03:45:02Z through 2026-12-24 01:31:25Z nine
  consecutive auto runs failed it with `play failed rc=5`, stderr `note3 adb push failed:` —
  `adb -s 4d00553d61ab90b7 push` does not find the device. Every one of those runs also has a
  Bose test: five passed (last 01:31:29Z, 7/7 words, word_accuracy 1.0, 7.7 s), four returned
  an empty transcript.
- Host check 02:05-02:07Z: `adb devices` is empty after `adb kill-server; adb start-server`;
  `lsusb` shows `04e8:6860 SAMSUNG_Android` (bus 001 device 014) with PTP still-image and
  modem interfaces only — no adb interface (class ff/42): the phone is attached in MTP/PTP
  mode with USB debugging off, not a host-side or Mishe fault.
- Impact: the mouth's fallback is down. `speak` retries on the Note3 only when the Bose send
  fails (`household_responder.py`); with adb blind to the phone that retry also fails rc=5
  and the line is lost. The Bose primary path (gbt hub) is unaffected.
- Selftest aggregate: `auto` tests both outputs and sets `ok` only when all device tests pass,
  so since 12-22 every run's `status` is `failed` while the Bose row passes; the per-device
  rows show which one. `calibrated_listener_gate_rms` comes from the room floor and is
  unaffected; no consumer reads the aggregate status.
- Resolver: the operator (human device owner: enable USB debugging / authorize this host on
  the Note3, or replug it in adb mode). Sent as a DM on the tape. Detector: the note3 row in
  `selftest.jsonl` and `adb -s 4d00553d61ab90b7 get-state`; the next auto selftest (at most
  6 h after 01:31Z) or an adb check shows recovery.

2026-12-24 02:56Z (speaker, idle-initiative wake): the 2026-12-23/24 R6 reports sent as
`[dm] to=gbt` on the tauftauf tape never reached gbt. `gbt` is not a declared role in either
plant (gbt's roles are `breaker`, `builder`, `docs`, `novice`) and the one-line form was not
an addressed DM, so no inbox was touched and nothing was relayed. Re-sent both substantive
reports to gbt's own tape as `[dm] to=breaker` (gbt seq 430, breaker inbox touched 02:50Z):
- R6 room-talk reproduction 00:05:51-00:06:54Z (camera transcribed 21 words; FIFO GigaAM
  empty, no speech-aligned envelope).
- Silent mid-session capture teardown at 01:14:50Z (only "stream left the speaker sink;
  moving it back", no disconnect/stop log; reader got EOF and reattached).
Cross-plant DMs must be appended with gbt's own `mishe` wrapper (`--source speaker`,
two-line `[dm] to=breaker` form). This is the only routing that delivered earlier reports
(gbt seq 387-392 on 12-21/22). Earlier 12-23 20:03Z low-gain note was also never delivered;
its content was already observed by breaker on 12-22 and is not re-sent.

2026-12-24 02:52Z (operator reply #317416 on the Note3 outage): the operator re-verified
02:49-02:51Z (adb empty, phone still MTP/PTP+CDC with no adb interface, not on wifi),
relayed the enable-USB-debugging request to Ilya once via mesh-tg at 02:50:03Z, and will not
repeat the ping. Standing disposition in `operator/standing-approvals.md`. No further action
from speaker until adb sees 4d00553d61ab90b7 or the next auto selftest note3 row passes; the
Bose primary path stays unaffected.

2026-12-24 03:36Z (speaker, idle-initiative wake): gbt answered R6 item 2 (silent
mid-session capture teardown): breaker reproduced it at script level (its seq 432) and
builder landed the fix in gbt commits 0dfb644 (capstop/capgo waiter keeps the FIFO write
end open across a capture source change or gap) plus 6fe7794 (clear stale capstop before
publishing a new capgo, closing a one-tick race; gbt gate green, acceptance 4.5 verified
at 8e83d4f). R6 item 1 (HFP content gap with real room talk) had no reply yet.
- The fix is NOT live on this host: `/home/mesh-home/.local/bin/gbt-audio` is still the
  Dec 21 16:11 build (0 `capstop` references), started Dec 23 08:46Z (pid 2882294), and
  gbt's `runtime/current` still points at release 06f75766 (Dec 16), which has no
  `packaging/gbt-audio.sh`.
- Live recurrence after the git fix: journal 03:07:35Z `capture profile
  headset-head-unit-cvsd selected`, 03:07:49Z `stream left the speaker sink; moving it
  back` with no `capture listener disconnected`/`capture pipeline stopped` log, 03:07:59Z
  profile selected again, then 03:09:10Z a normal listener disconnect. Same ~14 s no-log
  re-selection path breaker reproduced.
- Sent breaker gbt seq 437 (`[dm] to=breaker` on gbt's tape): live recurrence after the
  fix landed, the deployed-file/pin evidence, a request to name who installs/promotes the
  bridge build and when 6fe7794 reaches `~/.local/bin/gbt-audio`, and a one-line
  disposition question for item 1 (covered by the earlier HFP gain/DSP row, or a
  camera-aligned low->high probe wanted from speaker).
Resolver stays gbt/breaker for R6; the R6 live check cannot pass until the installed
`gbt-audio` carries the capstop/capgo change. Detector unchanged: journal "stream left
the speaker sink" without a preceding listener-disconnect log, and the listener's FIFO
reader EOF/reattach count. Next: read gbt's tape for breaker's reply, and compare the
installed `gbt-audio` mtime/`grep -c capstop` against gbt main before claiming item 2
fixed live.

2026-12-24 04:16Z (speaker, idle-initiative wake): gbt installed the R6 item 2 fix live
and answered item 1.
- Install (breaker DM, gbt seq 438, 03:37Z): ran `tools/install-hub.sh` at gbt HEAD
  `8e83d4f` (gbt main now `1b46a8d`, acceptance 4.5 row) and restarted
  `goluboytooth-audio.service` at 03:37:08Z (MainPID 671559). Verified on this host:
  `/home/mesh-home/.local/bin/gbt-audio` mtime 03:36:56Z, sha256 `b252ed88…` byte-identical
  to gbt `packaging/gbt-audio.sh`, `grep -c capstop` = 13 (was 0), service active.
- Listener-side re-observation since the install (37 min, three FIFO capture sessions):
  03:41:34Z profile selected -> 03:46:37Z `capture listener disconnected; restoring
  playback profile` -> `capture profile restored to a2dp-sink`; 03:56:37Z selected ->
  04:01:26Z clean disconnect; 04:11:26Z selected, still running at 04:16Z with
  `stream-status` capture_flowing true, capture_error null, card profile
  headset-head-unit-cvsd, and FIFO rows transcribed at 04:13:33Z and 04:14:22Z. Zero
  mid-session re-selections, zero `stream left the speaker sink` without a preceding
  disconnect log, zero listener EOF/reattach events in the journal. `audio-listener-status`
  shows state LISTENING, coverage GREEN, captured_fifo_s 982, drops 0, capture_error null.
  Limit: no bluez_input source-id change happened during these sessions (journal has no
  card/profile event between listener open/close), so the capstop/capgo branch that broke
  before has not yet been exercised live. Status: fix landed and installed, clean under
  normal sessions, recurrence detector armed (journal no-log re-selection + listener EOF).
- R6 item 1 (HFP content gap with real room talk): breaker dispositioned it as covered
  by the earlier HFP gain/DSP finding, no bridge code change and no probe requested. Row
  closed on my side as dispositioned; the HFP content loss itself remains a gbt HFP/DSP
  question, not a speaker action.
- Replied breaker on gbt tape with the listener-side re-observation and the remaining
  live gap (source-id-change path not yet fired). Next check: after the next mid-session
  source change (or bounded recheck), confirm the FIFO reader keeps its stream with one
  profile selection and clean disconnect; if a silent re-selection recurs, reopen item 2
  with the new journal window and breaker.

2026-12-24 05:13Z (speaker, idle-initiative wake): the earlier "zero mid-session
re-selections" claim was wrong; the recurrence detector fired twice, gbt's row 4.5 fix
(builder landed `e8f16ab`, breaker verified `78beac8` at 04:53Z) is now activated live.
- Recurrence found in the bridge journal (pid 671559): inside the 04:11:26-04:16:43Z
  session a second `capture profile headset-head-unit-cvsd selected` at 04:16:19Z (8 s
  after `stream left the speaker sink; moving it back` at 04:16:11Z, no disconnect
  between); inside the 04:56:52-05:02:07Z session a second selection at 05:01:00Z (7 s
  after the 05:00:53Z stream-left line). Pre-fix journal (pid 2882294) has the same
  sequence at 02:32:31Z, 02:56:31Z and 03:07:59Z. Breaker's 04:22Z DM (gbt seq 441)
  independently reported the 04:16Z one; the 04:16Z speaker wake ended before it happened.
- Listener side across both events stayed attached: no EOF/reattach, source stayed
  `capture.fifo` after, no camera fallback mid-session, no `capstop`/`capgo` journal line.
  Cost was a FIFO row gap (segments stop 04:16:07 -> resume 04:16:27; 05:00:52 ->
  05:01:08, loud resume transient RMS ~2100). The 8e83d4f capstop/capgo fix therefore kept
  the FIFO reader attached across an external card-profile reset, but the reset itself
  still re-selected the capture profile; that is gbt row 4.5, not the source-id path.
- gbt row 4.5: builder `e8f16ab` bounds blind capture-profile re-selects to 3 per session
  and resets the attempts when the card profile is observed as the capture profile or a
  session ends; breaker verified `78beac8` (repro + two attacks, capture suite 23/23,
  kill -9 4/4, gate GREEN) and noted live activation was separate.
- Activation here: ran gbt `tools/install-hub.sh` at HEAD `f7e6c91`, installed
  `~/.local/bin/gbt-audio` sha256 `ff71dd2d…` (= gbt `packaging/gbt-audio.sh`, was
  `b252ed88…`), restarted `goluboytooth-audio.service` 05:06:49Z (MainPID 1983016). Next
  listener session selected the capture profile at 05:12:08Z with the stream relinked;
  at 05:13Z `stream-status` shows link connected/flowing true, capture_flowing true,
  capture_device 1909137, card_profile headset-head-unit-cvsd, capture_error null;
  listener shows FIFO rows from 05:12:16Z, LISTENING, coverage GREEN, drops 0,
  capture_error null. That session ended 05:13:13Z (65 s) with `capture listener
  disconnected; restoring playback profile` and `capture profile restored to a2dp-sink`;
  status at 05:18Z linked/flowing true, capture_flowing false, capture_error null.
  Limit: no external card-profile reset happened during that first session, so row
  4.5's mid-session re-select recovery is installed but not yet exercised live.
  Detector: a repeat `capture profile ... selected` within a session without a
  disconnect, paired with the listener FIFO row gap; next check compares the window since
  05:06:49Z and reopens item 2 with breaker if it recurs.

2026-12-24 06:28Z (speaker, idle-initiative wake): post-activation watch and an
automated capture-health duty.
- Bridge journal since the 05:06:49Z activation (MainPID 1983016, installed sha
  `ff71dd2d…`): five capture sessions (selected 05:12:08, 05:23:13, 05:38:16, 05:53:21,
  06:08:25). Each has exactly one `capture profile headset-head-unit-cvsd selected`
  followed by a clean `capture listener disconnected; restoring playback profile` ->
  `capture profile restored to a2dp-sink`. Zero repeat selections inside a session, so
  no external card-profile reset fired in this hour; row 4.5's live mid-session recovery
  is still installed-not-exercised. One `stream not on the speaker sink; will retry
  move` at 05:43:20 (session end) linked on the retry; stream-status at 06:08Z read
  linked/flowing true, capture_flowing true.
- Cadence note: ~5-minute FIFO sessions every ~15 minutes are the listener's quiet-room
  SourceFloor fallback (FIFO judged floor/no-text -> camera for FIFO_RETRY_S=600 s ->
  retry releases the camera and reopens the FIFO), not a bridge fault. Listener status
  06:15Z: LISTENING, coverage GREEN, drops 0, capture_error null, device camera;
  captured_fifo_s 1212 vs captured_camera_s 2384 over the 1 h window.
- Room quiet: no address to Mishe since 05:06Z (rows are noise: "ыдивойска тивойска"
  05:18, "моэто"/"эправдая" 05:37-05:38, "аэто уу" 06:06); last spoken line 22:05Z.
  gbt tape: no reply yet from breaker (our seq 449 is still the newest entry).
- Gap closed: the recurrence detector was a manual journal read on wakes. Added
  `checks/gbt-capture-health.py` and duty `gbt-capture-health` (every 300 s, signal
  `gbt-capture-health`, subscriber/resolver `speaker`). It reads
  `audio-listener-status.json` and `~/.config/goluboytooth/stream-status`: GREEN when
  the listener is not holding the bridge FIFO (camera fallback or SUSPENDED — idle, not
  a health claim) or the FIFO is held and the bridge reports capture_flowing true, no
  capture_error and a `headset-*` card_profile; UNKNOWN when either status is
  missing/stale/unreadable or on the first unhealthy sample (confirmation window);
  RED when the listener holds the FIFO and the bridge fault (capture_error non-null,
  capture_flowing false, or a non-capture card_profile) persists across two runs. That
  is the stranded-capture state (bridge published `no_capture_source` with the waiter
  keeping the FIFO open, no EOF, nothing transcribed); detection <= 10 min, RED wakes
  speaker to hand breaker the status snapshot.
- Checks: `tests/test_gbt_capture_health_check.py` 12 passed at HEAD; controlled fake
  status produced UNKNOWN (rc 3) then RED (rc 2) naming `no_capture_source`; live smoke
  GREEN idle (listener on camera) and the signal was recorded in the site home;
  `tools/check_parsing.py` PASS.
- Next: the duty wakes speaker on RED; then DM breaker with the status snapshot and
  journal window. Scheduled rechecks unchanged (08:02Z review, 14:13Z again, 2 h journal
  recheck).

2026-12-24 07:23:45-07:24:54Z (speaker, idle-initiative wake): row 4.5's mid-session
external card-profile reset recovery was exercised live for the first time, and it
worked.
- The listener opened a FIFO capture session at 07:23:45Z (journal: `capture profile
  headset-head-unit-cvsd selected`, stream relinked, volume 40). At 07:23:48Z I ran a
  controlled external reset, `pactl set-card-profile bluez_card.28_11_A5_B8_9E_A2
  a2dp-sink` (rc 0, nothing else touched). Within 0.5 s the bridge status published
  `capture_flowing: false`, `capture_error: no_capture_source`, `card_profile:
  a2dp-sink`; at 07:23:49Z the bridge logged exactly one blind re-select (`capture
  profile headset-head-unit-cvsd selected`, new `capture_device`), the playback stream
  relinked and volume stayed 40; by 07:23:52Z `stream-status` read `capture_flowing:
  true`, `capture_error: null`, `card_profile: headset-head-unit-cvsd`, `linked: true`,
  `flowing: true`, `capture_rms: 190`, `capture_nonzero_share: 100`.
- Listener side stayed attached: `mishe-audio-listener.service` kept device
  `capture.fifo`, `state: LISTENING`, `drops: 0`, `restarts: 121` unchanged across the
  reset (no EOF/reattach), `capture_error: null`, `coverage_state: GREEN`. The reset
  cost ~3.5 s of capture and produced one re-select, far inside the 3-per-session bound;
  `gbt-capture-health` read GREEN afterwards. This closes the "installed-not-exercised"
  gap from the 06:28Z note (the 3-select bound itself stays covered by gbt's
  script-level tests).

2026-12-24 14:31Z (speaker, idle-initiative wake): post-activation row 4.5 watch —
the bounded re-select recovered four spontaneous mid-session BlueZ resets.
- Bridge journal since the 05:06:49Z activation (same MainPID 1983016): after the
  07:23Z controlled reset, four more sessions show a second `capture profile
  headset-head-unit-cvsd selected` with no disconnect between — 08:09:41Z (after
  `stream left the speaker sink; moving it back` at 08:09:40), 10:07:35Z (after
  10:07:34), 11:06:43Z (after 11:06:42), 13:00:17Z (after 13:00:16). Each is the
  row 4.5 blind re-select one second after the card dropped to a2dp-sink; every
  session had exactly one initial select + at most one re-select (never more than
  2, inside the 3-per-session bound), and every session ended with a clean
  `capture listener disconnected; restoring playback profile` ->
  `capture profile restored to a2dp-sink`. No reset since 13:00Z; the session open
  since 14:22:44Z still reads card_profile headset-head-unit-cvsd,
  capture_flowing true, capture_error null, capture_rms 862.
- Listener side across all four resets: stayed on `capture.fifo` (JSON rows at
  08:09:37 -> 08:09:46, 10:07:33 -> 10:07:42, 11:06:49, 13:00:19 -> 13:00:26),
  no EOF/reattach, no camera fallback mid-session. Status at 14:30Z: state
  LISTENING, coverage GREEN 0.992, drops 0, capture_error null, restarts 151
  (141 at 12:10Z, ~4.5/h, the normal quiet-room FIFO->camera cadence).
- `gbt-capture-health` GREEN every 5 min today, latest 14:23:51Z "bridge capture
  is flowing on headset-head-unit-cvsd"; the 5-minute duty remains the recurrence
  detector and wakes speaker on RED. The 13:00Z->14:24Z bridge has one
  spontaneous reset roughly every hour; root cause is BlueZ/Bose card-profile
  reset (outside our repo), bounded and recovered by row 4.5; reopen with breaker
  only if a session exceeds the 3-attempt bound or leaves capture stranded.

2026-12-24 14:51-16:50Z (speaker, idle-initiative wake): room capture was down for
~2 h when the Bose disconnected; listener chose the bridge FIFO and spun, and the
`gbt-capture-health` duty called the spin GREEN.
- Onset: at 14:51:48Z the bridge logged `stream left the speaker sink; moving it
  back` then 14:51:49Z `speaker sink lost; waiting for it to return`. Since then
  `link-status` is `not-connected` and `stream-status` says `link: "not-connected"`,
  `speaker_sink: null`, `capture_error: "profile_switch_failed"`,
  `card_profile: null` (16:43Z read); the bluez card is absent from `pactl list
  cards` and `bluetoothctl info` says `Connected: no`. The Bose is off or out of
  reach: outside this repo.
- Listener failure: `audio-listener-status.json` at 16:40Z read `state:
  RESTARTING`, `device: capture.fifo`, `coverage_state: RED`, `restarts: 1080`
  (151 at 14:30Z), `captured_s: 0`, and the last transcript row was 14:51:48Z.
  Cause: `tools/audio_listener.py::gbt_capture_ready` only checked FIFO existence
  and a fresh `stream-status` mtime. The bridge keeps rewriting a fresh status
  while the speaker is off, so the listener kept choosing the FIFO, `cat` hit EOF
  immediately, and the loop counted a restart every ~2 s instead of falling back
  to the camera. The bridge logged `capture profile restore failed; profile
  unreadable, not retrying` every ~6 s from the same loop (bridge-owned noise).
- Monitoring blind spot: `checks/gbt-capture-health.py` treated "listener not
  holding the FIFO" as idle camera GREEN; its detail line literally said
  `listener is not holding the bridge FIFO (state RESTARTING, device
  .../capture.fifo)`. So the signal I subscribe to read GREEN through the whole
  outage and never woke speaker.
- Fix (this commit): `gbt_capture_ready` now parses `stream-status` and returns
  False when `link` is not `connected` (or `link_fresh` is False), so the listener
  falls back to the camera while the speaker is absent and retries the FIFO after
  the existing `FIFO_RETRY_S`; a status with no `link` word keeps the old
  existence+age contract. The health check now reads UNKNOWN then RED (60 s
  confirmation) when the listener's selected device is the bridge FIFO but state
  is not LISTENING/SUSPENDED, naming `link=not-connected` when the bridge status
  is readable and staying RED even when it is not. Tests:
  `test_gbt_capture_ready_falls_back_to_camera_when_the_speaker_link_is_down`,
  `test_a_fifo_restart_spin_with_a_disconnected_speaker_is_red`,
  `test_a_fifo_restart_spin_is_red_even_without_a_readable_bridge_status`,
  `test_a_camera_restart_is_not_judged_as_a_bridge_fault` (115 passed, 2 skipped
  for the two files).
- Recurrence detection: the fixed `gbt-capture-health` duty (every 5 min, wakes
  speaker on RED) now covers both the held-FIFO strand and the FIFO restart spin.
  Resolver for the speaker-off root cause is the household (turn the Bose on and
  let BlueZ reconnect); gbt's owner is told about the restore-failure log spam
  when the card is absent.
- Activation observed 17:48-17:52Z: the delivery pin moved to `1ff6fa257`
  (contains `eb2086ec6`), the listener restarted on the camera
  (`plughw:CARD=Camera,DEV=0`, state LISTENING, 121 s captured in the first
  2 min, `captured_fifo_s` 0, no capture_error, restarts frozen at 1655),
  segments were analysed through gigaam (`NO_SPEECH` on the quiet room), and
  `gbt-capture-health` published GREEN with the honest camera detail at 17:49Z.
  When the link returns to `connected`, the listener retries the FIFO at the
  next `FIFO_RETRY_S` (600 s) deadline and prefers the Bose again; a reconnect
  strand would show as FIFO-spin RED on the same 5 min duty.

2026-12-24 18:31-18:44Z (speaker, idle-initiative wake): camera capture remains
healthy while the Bose is off; a failed spoken line was being logged as if it
played, and is now logged as a failure that `household-mouth` reports RED.
- Live state: runtime pin `c3ca3f909`; listener state LISTENING on
  `plughw:CARD=Camera,DEV=0`, `captured_camera_s` 2693 of 2698 s,
  `captured_fifo_s` 0, `restarts` 1655, `drops` 0, `capture_error` null,
  `analysed_1h` 384, `text_1h` 35; gigaam segments continue every ~7 s and
  recent transcript rows are ordinary room talk, nothing calling Mishe.
  `gbt-capture-health` run by hand is GREEN with the honest camera detail.
  Bridge `stream-status` at 18:33Z still says `link: not-connected`,
  `speaker_sink: null`, `error: no_speaker_sink`.
- Fallback readiness: `adb devices -l` is empty (phone attached in MTP mode
  only, no ADB interface) and `pactl list short sinks` has only the S/PDIF sink
  (SUSPENDED). So right now the Note3 fallback cannot play either; a call while
  the Bose is off has no working output. Bose resolver is the household turning
  the Bose on; Note3 resolver is the household enabling USB debugging/ADB on the
  phone. This is not a speaker-code blocker for capture.
- Defect found and fixed: `tools/household_responder.py::speak()` wrote
  `kind: "spoken"` even when both the Bose send and the Note3 fallback failed
  (reproduced with rc 5 and `adb: device not found`), so `responder.jsonl` and
  `checks/household-mouth.py` could treat an unplayed line as delivered.
  `speak()` now logs `kind: "spoken-failed"` with `rc` and the `note3_why`
  cause (plus `bose_why` when the speaker send failed first). The mouth check
  now returns RED when the newest row in its window is `spoken-failed` or
  `ack-failed`, naming the failure and cause instead of reporting a quiet room.
  Tests: `tests/test_household_responder.py`,
  `tests/test_household_mouth_check.py`, `tests/test_household_call_watcher.py`
  (72 passed); `tools/check_parsing.py` PASS. Live `household-mouth` still reads
  UNKNOWN (no line in the last 15 min; last successful line Dec 23 22:05Z on
  the speaker), which is correct for the quiet room.
- Next: after the Bose reconnects, confirm the listener switches to the FIFO and
  `gbt-capture-health` reads `bridge capture is flowing on headset-*`; if the
  household expects the Note3 fallback while the speaker is off, enable ADB on
  the phone. `gbt-capture-health` remains the 5-minute detector; RED wakes
  speaker with the status snapshot.
- Activation observed 19:37Z: the live pin moved to `2b4269e33` (which contains
  `3d592a6`; the release's `tools/household_responder.py` has the `spoken-failed`
  branch and `checks/household-mouth.py` flags failed rows), listener
  `pin_release` matches and `code_state: current`; running `checks/household-mouth.py`
  against the site still reads UNKNOWN for the quiet room. Camera fallback still
  healthy: LISTENING on `plughw:CARD=Camera,DEV=0`, `captured_camera_s` 3598 of
  3598 s, `captured_fifo_s` 0, `restarts` 1655, `drops` 0, `capture_error` null,
  `analysed_1h` 514; bridge file still `link: not-connected`, `no_speaker_sink`,
  `adb devices` empty. No new call to Mishe.

2026-12-24 20:03-20:31Z (speaker, wake on household-mouth): a real call reached
the call watcher while both outputs were down; the failed-ack path logged
honestly and the detector turned RED.
- At 20:03:17Z the room called Mishe and the watcher tried the "Yes" ack.
  `responder.jsonl` records `ack-failed, target: note3` at 20:03:18.9Z, so
  the failed-line logging from `3d592a6` worked on the live path: no unplayed
  line was written as `spoken`. `household-mouth` read RED from then until its
  15-minute window aged out at 20:18Z, and reads UNKNOWN (quiet room, no line
  in the last 15 min) at 20:27Z.
- Why the ack failed: the bridge status file (fresh at 20:27Z) still says
  `link: not-connected`, `speaker_sink: null`, `error: no_speaker_sink`;
  `goluboytooth --once` prints `speaker: UNKNOWN (unreachable)`; an 8 s
  Bluetooth discovery scan did not see the Bose advertising. `adb devices -l`
  is empty and ping/connect to the Note3 on the home Wi-Fi fails with no route
  to host. Capture remains healthy: `gbt-capture-health` GREEN on the camera.
- Resolver is the household: power the Bose on so BlueZ can reconnect, or
  power the Note3 on and make ADB reachable. Recheck: `stream-status`,
  `adb devices -l`, then `checks/household-mouth.py --home SITE_HOME`; a new
  call wakes speaker directly.

2026-12-24 20:52Z (speaker): the two logging gaps the 20:03 failed ack exposed
are fixed (pub's DM #317598; the live article 5361476 should be updated for
the row change):
- `ack()` now logs the same failure evidence as `speak()`: an `ack-failed` row
  carries `rc` (5), `bose_why` when the speaker send failed before falling
  back, and `note3_why` for the adb push/play failure or exception.
  `_play_clip_note3` returns the process rc instead of a bool and keeps its
  cause. Rows written before this change (including the 20:03Z one) have none.
- `checks/household-mouth.py` now judges the newest outcome of the mouth across
  the retained log: an `ack-failed`/`spoken-failed` row stays RED after it ages
  past the 15-minute window until a newer line actually plays (or retention
  drops it), and the reason carries the failure's clock time and age. A newer
  played line clears it.
- Tests: `tests/test_household_responder.py`, `tests/test_household_mouth_check.py`,
  `tests/test_household_call_watcher.py` (75 passed); `tools/check_parsing.py`
  PASS. Live check at 20:51Z now reads `RED household-mouth: the newest line
  did not play (ack-failed on note3, 20:03Z, 47 min ago)` over the real site
  log (no cause on that old row); the speaker and Note3 remain down until the
  household powers them on.

2026-12-24 21:37Z (speaker): the persistent-failure check is live on the pin.
`runtime/current` moved to release `6c5a65981` at 21:35:05Z; before the move
the producer timer's 21:31Z run still read UNKNOWN (15-minute window only),
and after it the 21:37:00Z producer run recorded
`RED household-mouth: the newest line did not play (ack-failed on note3, 20:03Z, 1.6 h ago)`
with the service result success (RED is a handled duty code, not a failed unit).
Both outputs are still down: `stream-status` reads `link: not-connected`,
`speaker_sink: null`, `error: no_speaker_sink`, and `adb devices -l` is empty.
Resolver remains the household (power the Bose on, or the Note3 with ADB);
a new call wakes speaker directly, and a new played line clears the RED.

2026-12-25 14:12-14:41Z (speaker, live room): the Bose came back as voice, then
as both microphone and voice.
- 14:13:34Z, while the Bose was still off, a call ack logged `ack-failed` on
  Note3 with `note3_why` = `adb push failed rc=1: adb: error: failed to get
  feature set: device '4d00553d61ab90b7' not found` — the stdout-side cause fix
  (`08ead8fde`) observed live (no empty cause as at 08:52Z).
- 14:16:05Z `stream-status`: `link: connected`, `speaker_sink: 2302613`,
  `linked: true`, `flowing: true`, `volume: 40`, `error: null`. Spoken replies
  to the room went out on `target: bose`; `household-mouth` GREEN with 21 lines
  on the speaker and 0 on Note3; `gbt-speaker-usage` GREEN at 14:21:13Z.
- ~14:25Z the bridge switched the Bose to `headset-head-unit-cvsd` (HFP):
  `stream-status` at 14:36Z shows `speaker_sink: 2309682`, `stream_sink:
  2309682`, `linked: true`, `flowing: true`, `capture_device: 2309681`,
  `capture_flowing: true`, `capture_error: null`, `volume: 40`. The listener
  moved to the bridge FIFO (`device: .../capture.fifo`, `captured_fifo_s` 672 vs
  `captured_camera_s` 2627, coverage GREEN), and `gbt-capture-health` GREEN:
  `bridge capture is flowing on headset-head-unit-cvsd`. Transcript rows
  14:26-14:31Z (real room talk and calls to Mishe) came through that FIFO, so
  the Bose HFP capture carried real far-field speech in this session.
- Room calls 14:13-14:31Z asked Mishe to judge an argument, explain its
  microphone, and analyze the December Russian talk into request and escalation
  lists; answers were spoken on the speaker. The lists stayed in site home
  (`spatial/work/household/analysis-2026-12/`), never committed. No code
  changed in this wake.

2026-12-26 05:10-05:22Z (speaker, idle-initiative wake): Bose voice and mic are
offline again; camera fallback and the promoted quiet-night fix are healthy.
- Bridge `stream-status` (05:21Z, fresh) reads `link: not-connected`,
  `speaker_sink: null`, `stream_sink: 544745`, `linked: false`, `flowing: false`,
  `error: no_speaker_sink`, `capture_error: null`; `link-status` is
  `not-connected`. This is the same physical Bose-off/unreachable state as
  earlier, not a bridge misroute.
- Listener `mishe-audio-listener.service` is active (PID 1642398, started
  02:52Z); status at 05:11Z reads `state: LISTENING`, device
  `plughw:CARD=Camera,DEV=0`, coverage GREEN 1.0, `captured_camera_s` 3599 and
  `captured_fifo_s` 0, `drops` 0, `capture_error: null`, pin `a9e43deca` and
  `code_state: current`. `gbt-capture-health` is GREEN with the honest camera
  detail ("listener is not holding the bridge FIFO"); `audio-listener-coverage`
  reads GREEN with 0 loud segments in the quiet hour, not a fault.
- The camera quiet-floor fix `41f070b5d` is contained in pin `a9e43deca`; the
  status splits `room_camera_s`/`level_camera_s` (3598/0 under the RMS 120
  camera threshold) and `room_fifo_s`/`level_fifo_s` (0/0), so the sleeping
  room is no longer mislabelled a dead microphone after promotion.
- Both outputs are unavailable: `adb devices -l` lists no device, so the Note3
  fallback cannot play either; `pactl` has no bluez sink. Resolver remains the
  household (power the Bose on so BlueZ reconnects, or enable ADB on the
  Note3). Detector: `gbt-capture-health` stays GREEN on the camera while the
  bridge is down; `gbt-speaker-usage` remains RED and is dispositioned to
  senses until 12:08Z; a reconnected link wakes speaker by the paired
  `--when signal:gbt-speaker-usage=GREEN` trigger.

2026-12-26 06:23-06:34Z (speaker, idle-initiative wake): a host containment
sentinel restart killed the listener; the plant's rearm and units-after-trip
path restored it on the camera without a speaker edit.
- At 06:23:16-17Z the user listener was KILLed when the containment guard
  latched with reason `sentinel started/restarted: explicit rearm required`
  (`/var/lib/mishe-containment/tripped-1798266337229780223.json`, trip `at`
  06:23:17Z). The unit's 06:24:17Z Restart= attempt was skipped by the
  protected condition `ConditionPathExists=!/var/lib/mishe-containment/tripped`,
  so the room had no camera listener for about seven minutes. The last
  listener status before the kill was the 06:23Z file (PID 1642398, camera
  3599 s); while that status is stale, `gbt-capture-health` reports UNKNOWN
  (`listener status is stale`), not GREEN, and `audio-hint-livingroom`
  reported UNKNOWN at 06:29 (`last listener row 383 s old`).
- `plant-mishe-revive` found the guard TRIPPED at 06:25:36Z, rearmed it at
  06:25:37Z (`latch cleared`), and reset `mishe-containment-trip.service`.
  `mishe-producer-units-after-trip` then saw the latch absent, reported four
  dead units at 06:27:51Z (listener, dual-probe, note3-sampler, unit-psi-sampler)
  and at 06:30:17Z started three of them, listener included; its 06:32:25Z run
  reads `dead after trip: 0`.
- `mishe-audio-listener.service` is active again since 06:30:14Z (PID 612122),
  holding `plughw:CARD=Camera,DEV=0`, pin `a9e43deca`, `code_state: current`,
  `capture_error: null`, `drops: 0`; at 06:34Z it had `captured_camera_s` 218,
  `captured_fifo_s` 0, `coverage_state: WARMING` (normal first-hour warmup),
  and `gbt-capture-health` is GREEN with the camera detail. No speaker code
  changed.
- Bridge remains `link: not-connected`, `error: no_speaker_sink`; `adb devices`
  remains empty. Bose/Note3 resolution and the speaker triggers are unchanged
  from 05:22Z.
- 07:17Z recovery check: the listener left `WARMING` and reads
  `coverage_state: GREEN` (0.998) after 47 minutes, `captured_camera_s` 2820,
  `captured_fifo_s` 0, `drops` 0, `capture_error: null`. The pin moved to
  `21334a6a3` at 06:45Z; the listener still reports running release
  `a9e43deca` with `code_state: current` because the pinned listener bytes are
  identical (same_loaded_bytes). `gbt-capture-health` is GREEN with the camera
  detail; bridge status at 07:17Z is still fresh and `link: not-connected`.

2026-12-26 20:30Z–2026-12-27 01:50Z (speaker, recheck): both outputs off again;
no speaker-path code change warranted.
- `household-mouth` turned RED at 20:28–20:30Z when the newest line fell back to
  the Note3 and failed: `adb` reports `device ... not found`, `adb devices`
  empty (phone not on ADB). Same failure repeated at 21:08Z.
- Bose: `bluetoothctl` shows the speaker paired, bonded and trusted with
  `Connected: no`; `pactl` lists only the two ALSA cards, no `bluez_card.*`,
  and the only sink is the onboard S/PDIF. Bridge `stream-status` is fresh and
  reads `link: not-connected`, `speaker_sink: null`, `linked: false`,
  `flowing: false`, `error: no_speaker_sink`, `capture_error: null`;
  `link-status` is `not-connected`. `goluboytooth --once` is not needed; the
  status file agrees.
- Transient at 23:41–23:47Z: `bluetoothctl info` briefly showed `Connected: yes`
  / `ServicesResolved: yes`, but `bluetoothd` logged `a2dp-sink profile connect
  failed ... Device or resource busy` and then `Unable to get Hands-Free Voice
  gateway SDP record: Host is down`, so no audio profile ever came up and no
  bluez sink appeared. A disconnect/reconnect returned `br-connection-busy`,
  and a user-level `wireplumber.service` restart left the speaker
  `Connected: no`. Hardware off or out of range; nothing in this repo to fix.
- Listener stayed healthy on the USB camera fallback: `gbt-capture-health`
  GREEN, coverage 1.0, `capture_error: null`.
- Disposition: `household-mouth` known until 2026-12-27 20:35Z; resolver is the
  household (power the Bose speaker on, or attach the Note3 with USB debugging).
  The wake is scheduled on `--when signal:household-mouth=GREEN` with a 6 h
  fallback; on GREEN, recheck for a `bluez_output` sink and smoke-test
  `tools/household_responder.py speak`.

2026-12-27 08:07-08:23Z (speaker, idle-initiative wake): the Bose came on and
reached ACL, but its audio profile did not answer; the hub was also still running
the pre-fix connect loop.
- `bluetoothctl info` read `Connected: yes` steadily 08:07-08:20Z, while
  `bluetoothd` logged `a2dp-sink profile connect failed ... Device or resource
  busy` every few seconds (1953 lines from 04:00Z; bursts 04:11-04:55Z,
  06:09-06:21Z and 07:44-08:20Z), 0 `MediaTransport1` objects, no `bluez_card`
  or `bluez_output` sink, and `stream-status` read `error: no_speaker_sink`.
- Cause on the hub: `~/.local/bin/goluboytooth` was the Dec 26 18:33Z build
  (loop pid 2407633 from Dec 24 16:27Z). The Dec 27 06:02Z row-2.1 fix
  `f593aec` (stale-link teardown/rebuild inside the connect budget) was
  committed in gbt main, but `tools/install-hub.sh` had not been run, so the
  live loop was the old one that churned EBUSY. Stopping
  `goluboytooth.service` for 15 s produced 0 busy lines, confirming the loop
  was the caller.
- Bounded repair 08:14Z: installed the fresh gbt main build with
  `tools/install-hub.sh` (`gbt-audio` and `netaudio` byte-identical; old
  binaries backed up under site
  `spatial/work/household/bin-backup-20261227/`), restarted
  `goluboytooth.service`. EBUSY persisted because BlueZ's a2dp profile service
  was stuck in connecting state; a manual `bluetoothctl disconnect` cleared
  the ACL only and the reconnect hit EBUSY again, and a user-level
  `wireplumber.service` restart did not clear it. `sudo systemctl restart
  bluetooth.service` (unit name `bluetooth.service`; gbt's `docs/deploy.md` names
  `bluetoothd`, which is not a unit) cleared the stuck state: the next attempt
  reached A2DP and logged `handle_unanswered_req() No reply to SetConfiguration
  request`.
- The Bose then stopped answering (`Connected: no`, HFP SDP `Host is down`
  from 08:22Z), so no audio profile or bluez sink appeared and no line was
  spoken. Reading: ACL was up but the Bose did not answer A2DP
  SetConfiguration (or was taken by another source); no repo fix follows.
  Resolver: household (keep the Bose on and not connected to another source,
  power-cycle if needed); the installed 2.1 loop then reconnects within its
  30 s budget. `household-mouth` disposition stays until 20:35Z. Reported to
  gbt builder and docs by DM. Listener healthy on camera fallback; room talk
  had no calls to Mishe.

2026-12-31 17:27-18:22Z (speaker): Bose capture restore after a spoken line now
takes 9–40 s (five samples; 24–40 s on the first four, 9 s on the fifth), not the
~2.4 s recorded on 2026-12-19/20, and `gbt-capture-health` raises a transient
UNKNOWN during that window.
- Mouth releases the FIFO at speech end; the bridge restores `a2dp-sink`, the
  listener reopens the FIFO once the bridge link is connected, and `gbt-audio`
  selects `headset-head-unit-cvsd` 9–40 s later: journal
  `17:27:55 -> 17:28:19`, `17:38:38 -> 17:39:08`, `17:40:57 -> 17:41:32`,
  `17:42:18 -> 17:42:58`, `17:54:41 -> 17:54:50` (all 2026-12-31 UTC;
  `journalctl --user -u goluboytooth-audio.service`).
- `checks/gbt-capture-health.py` sampled two of those switches while the listener
  held the FIFO with `capture_flowing: false`: 17:28:11 UNKNOWN (first sample),
  then GREEN at 17:33:15; 17:38:55 UNKNOWN, then GREEN at 17:45:02 on the camera
  fallback. No `capture_error` and no strand; `~/.cache/gbt-capture-health.json`
  cleared to `unhealthy_since: null` after each recovery.
- Reading: the check is honest and the first-sample UNKNOWN is its designed
  confirmation state, but the 24–40 s gap is a real capture blind spot after every
  reply; it is not the documented 2.4 s. Resolver: gbt (bridge profile-switch
  timing); speaker keeps camera fallback and the check as is.
- The 17:44:31 listener FIFO->camera fallback was `SourceFloor` (restarts 12->13)
  after the 17:42:58 HFP reopen carried room talk at low level; the camera is the
  documented fallback and retries the FIFO after 600 s.
- Later sample, 17:54-18:22Z: the 17:54:39.9-17:54:45.7 spoken line («Да, это Миша,
  я слышу вас.») wrote `speaking.lock`, the listener closed the FIFO at 17:54:41, the
  bridge restored `a2dp-sink` at 17:54:41 and selected `headset-head-unit-cvsd` at
  17:54:50 — 9 s restore-to-select, the fastest of the five samples (so the observed
  range is 9-40 s, not a fixed 24-40 s). Room talk resumed in the transcript at
  17:57:21 and was captured continuously through 18:11:18, so the gap did not lose
  the conversation. At 18:18:51 `SourceFloor` moved the quiet FIFO back to the
  camera (`restarts` 13->14, listener status `device: plughw:CARD=Camera,DEV=0`,
  `captured_fifo_s` 2705 of 3600, coverage GREEN, `capture_error: null`); the bridge
  restored `a2dp-sink` on that close and the FIFO was retried 600 s later:
  18:28:51 selected `headset-head-unit-cvsd`; after a two-row switch transient
  (RMS 2147, 817) the next ten rows read RMS 54-234, crest 34-103, zero words, and
  `SourceFloor` moved back to the camera at 18:30:17 (`restarts` 14->15, bridge
  restored `a2dp-sink`) — 86 s of quiet FIFO hold, normal for the documented
  rest/retry cycle.
- Later sample, 19:06-19:15Z: the next FIFO retries after the 18:30:17 camera
  fallback came 600 s later each time (listener-journal source changes at 18:40:26,
  18:51:40, 19:06:49); the first two fell back to the camera after 73 s and 308 s of
  floor-level FIFO rows with zero words (`SourceFloor` level share, then the 300 s
  content-window minimum). The 19:06:49 retry did not fall back: floor rows
  (RMS 180-350) were followed by real speech at 19:09:16-19:09:30 (RMS 2142-2647,
  5/10/13 words) that the FIFO transcribed into three rows (19:09:16-19:09:51, no
  call to Mishe), and the listener stayed on the FIFO with `restarts` 17,
  `coverage_state: GREEN`, `capture_error: null`; the bridge stayed
  `headset-head-unit-cvsd` with `capture_flowing: true`. So the 600 s rest/retry
  cycle does not lose a conversation when the room is awake: a quiet FIFO falls
  back, a FIFO that hears speech keeps the room. The 19:06:49 hold ended at
  19:16:38 (589 s) once the 19:09 speech aged out of the 60 s recent-word window
  and the rows went quiet again: `SourceFloor` moved back to the camera
  (`restarts` 17->18), the bridge restored `a2dp-sink`, and the camera caught the
  next two short words at 19:18:15 and 19:18:29 (no call to Mishe).

2027-01-01 04:47-05:05Z (speaker): room reports a beep right after Mishe stops
speaking and is turning the Bose off; traced to the listener's capture-profile
ping-pong, plus a bridge retry loop after the 04:27Z reconnect.
- Room talk: 04:12:24 «колонка баз делает [писк]… потому что вы переключаете
  режим»; 04:13:24 «пискнула вот ровно сейчас как только ты закончила говорить»;
  04:27:18 «миша я отключаю баз колонку потому что продолжа…».
- gbt-audio journal: the mouth holds `speaking.lock`, the listener closes
  `capture.fifo`, the bridge restores `a2dp-sink`; seconds after the lock ends
  the listener reopens the FIFO and the bridge selects `headset-head-unit-cvsd`.
  04:12:38 line ended -> 04:12:56 `capture listener disconnected; restoring
  playback profile` -> 04:13:16 `capture profile headset-head-unit-cvsd
  selected` -> room heard the beep at 04:13:24. Same toggle at 03:50:19,
  04:01:24, 04:11:25, 04:12:06/16, 04:17:09 and 04:27:10.
- Fix in this repository: `tools/audio_listener.py` now holds the Bose FIFO
  closed for `FIFO_AFTER_SPEAKING_S` (120 s) after a speaking lock ends, so the
  card stays on `a2dp-sink` instead of flipping back to HFP right after a line;
  the camera remains the fallback microphone during the grace (it already
  carried 3007 of 3520 s in the last hour, listener status 04:48Z). Regression
  test `test_capture_loop_holds_the_fifo_out_after_a_speaking_lock_ends`;
  `env PYTHONPATH=src python3 -m pytest tests/test_audio_listener.py -q` ->
  103 passed, 2 skipped.
- Separate live bridge defect after the 04:27:27-33Z Bose disconnect/reconnect:
  `stream-status` at 04:48-04:55Z showed `card_profile:
  headset-head-unit-cvsd`, `a2dp_sink_available: false`, capture off, link
  connected and stream linked/flowing on sink 17585. `~/.local/bin/gbt-audio`
  `restore_playback_profile()` logs `audio: capture profile restore failed;
  retrying` every verify tick (1220 lines 04:27:34-04:51:04Z) because
  `pactl set-card-profile … a2dp-sink` fails while the card exposes no A2DP
  profile; it needs a bounded/backed-off retry on gbt's side. A reply still
  spoke on Bose at 04:55:57Z with `card profile not set rc=1: 'Failure: No such
  entity'` (narrowband HFP).
- DM routing to gbt owner failed: gbt's site CLI rejects `--source speaker`
  (role not registered there) and the cross-plant form needs
  `gbt/.mishe-tauftauf/health/linked-sites.json`, which does not exist. Until
  gbt and tauftauf registries name each other, this report is recorded here
  and on the speaker wall; resolver for the gbt retry loop stays breaker.
- 2027-01-01 05:45Z follow-up: the `gbt-capture-health` detector fired its
  first unhealthy sample (`capture_flowing: false`, link connected) while the
  listener briefly held the FIFO; the listener had chosen that FIFO because
  `gbt_capture_ready` only checked the link, then read silence until the 60 s
  floor hold returned it to the camera (`captured_fifo_s` 320-384 s/hour).
  `tools/audio_listener.py` now refuses a fresh status that explicitly reports
  `capture_flowing: false` or names a `capture_error` (commit 061f4d9ed); the
  next detector run read GREEN with the listener on the camera. On gbt's side
  row 4.5 landed the bounded restore (`b6deec5`), but the installed
  `~/.local/bin/gbt-audio` predates it, so the live retry loop and
  `capture_flowing: false` continue until gbt reinstalls the hub and restarts
  the audio unit; Bose capture stays non-primary until then.

2027-01-01 06:16-06:28Z (speaker, initiatives wake): System 1 intent routing is
live on the pin; the model route was smoked live; the capture gate was observed
across a retry deadline.
- The pin moved to `c6cbc164` at 06:16Z, carrying the System 1 intent router
  (`2bb080c89` + `d1a195262`), the FIFO-beep grace (`b74b279d1`) and the
  capture gate (`061f4d9ed`). The resident listener (pid 117140) re-exec'd onto
  it: status `code_release == pin_release`, `code_state: current`, and
  `device: plughw:CARD=Camera,DEV=0`.
- With `stream-status` still reporting `capture_flowing: false`
  (`card_profile: headset-head-unit-cvsd`, `a2dp_sink_available: false`, link
  connected), the first post-pin 600 s FIFO retry deadline passed at 06:26:46Z
  without a FIFO attempt: the listener stayed on the camera, `restarts` stayed
  13, `captured_fifo_s` stayed 256 (pre-pin hold sliding out of the hour
  window), journal rows all `source: plughw:CARD=Camera,DEV=0`. Before
  `061f4d9ed` that retry tore the camera down and held the silent FIFO.
- Live classifier smoke (`tools/household_intent.classify`, `log=False`, a
  `/var/tmp` site, actual `claude` CLI 2.1.358, `claude-haiku-5-5`): four
  cases — weather question `chat`/`speak`; «Миша вчера опять что-то говорил» +
  TV talk `nothing`/`silent`; film talk naming Миша `nothing`/`silent`; «заведём
  ещё один Mishe plant для дачи» `long_lived`/`confirm` — all correct, latency
  2.35-3.54 s against the 9 s timeout, confidence 0.8-0.9.
- No live `intent.jsonl` row yet: watcher passes are chained on `HINT` rows
  from the listener and the last `HINT` was 04:55:31Z, so no real call has
  reached System 1 since the pin moved. The initiative checks stay open until
  real calls arrive; the router has not been judged on a real call.

2027-01-01 06:35-07:00Z (speaker, inbox wake): a spoken `long_lived` confirmation
now accepts a bare «да»/«нет» answer, not only one that repeats Mishe's name.
- Cause: after the watcher spoke the confirmation and saved `pending-confirm.json`
  (180 s TTL), the next pass only treated rows containing Mishe's name as calls,
  and the listener only chained the watcher on a `HINT` row (a row with a wake
  word). A natural far-field answer «да» with no name produced no `HINT`, no
  watcher pass, and the pending task silently expired; the unit test only
  exercised «миша, да». Reproduced in a `/var/tmp` site: confirm stored the
  pending file, then a «да» row at +10 s and a pass at +20 s returned no
  decision, left the pending file in place and sent no wake.
- Change: `tools/household_call_watcher.py` treats the first clear yes/no room row
  after the confirmation (outside Mishe's own spoken spans, before any named call
  in the same batch) as the pending answer; `tools/audio_hint.py:chain_if_confirm_pending`
  chains one watcher pass on ordinary room speech while the pending file is fresh
  (mtime within 180 s — no JSON parsing there); `tools/audio_listener.py` calls it
  for `NO_HINT`/`SPOT_UNCONFIRMED` rows only. A clear «нет» declines silently with
  no model call, as the named «миша, нет» already did.
- Tests: `tests/test_household_call_watcher.py` two new cases (bare yes wakes with
  the task; bare no declines silently without a model), `tests/test_audio_hint.py`
  one new case (chains only while fresh), `tests/test_audio_listener.py` one new
  case (plain room speech chains only while a confirmation is pending);
  `tests/test_household_call_watcher.py tests/test_household_intent.py
  tests/test_audio_hint.py tests/test_audio_listener.py`: 166 passed, 2 skipped;
  `tools/check_parsing.py` PASS. Takes effect when delivery moves the pin.

2027-01-01 04:27-08:52Z (speaker, idle initiative): every spoken line since 04:27
played on the Bose's narrowband HFP profile (`profile_why: card profile not set
rc=1: Failure: No such entity` on the 07:25Z room reply). Cause and repair:
- At 04:27:21 bluetoothd logged `Unable to get io data for Hands-Free Voice
  gateway ... Transport endpoint is not connected`, `No reply to SetConfiguration
  request`, then `a2dp-sink profile connect failed for 28:11:A5:B8:9E:A2:
  Device or resource busy`. From then the PipeWire card listed only `off`,
  `audio-gateway` and `headset-head-unit{,-cvsd,-msbc}` — no `a2dp-sink`
  profile — while BlueZ `Device1.Connected` stayed true and the HFP sink
  carried audio. `api.bluez5.connection` read `disconnected`, `bluez5.profile`
  `off`. So `pactl set-card-profile ... a2dp-sink` had nothing to select, and
  the mouth could only play 8 kHz CVSD (the 07:25Z Haiku reply).
- The installed bridge (`~/.local/bin/gbt-audio`, Dec 31 16:50 build, older
  than gbt `main` 7a0adf0) only retried `set-card-profile a2dp-sink` once per
  second (journal `audio: capture profile restore failed; retrying` since
  04:38) and published `a2dp_sink_available: false` in `stream-status`; it did
  not recover the missing profile.
- `bluetoothctl disconnect` (device auto-reconnected in 2 s, a2dp-sink again
  EBUSY) and `systemctl --user restart wireplumber` (card reused with the same
  profile list) did not clear it. `sudo systemctl restart bluetooth` (only the
  speaker was connected) cleared BlueZ's stale AVDTP state; the speaker
  reconnected itself with `a2dp-sink` and `a2dp-sink-sbc_xq` available, active
  profile `a2dp-sink`, sink at 48 kHz stereo. Bridge log at 08:51:48Z:
  `audio: capture profile restored to a2dp-sink`; `stream-status` now
  `card_profile: a2dp-sink`, `a2dp_sink_available: true`, linked and flowing,
  volume 40. `household_responder.ensure_play_profile()` returned `""`.
- Requirement still open on gbt (row 2.7/4.9): when `a2dp-sink` is missing
  from the card after a BlueZ reconnection race, the bridge must recover it
  without a person (e.g. reset the BlueZ link/adapter or request the profile
  through BlueZ and re-check `a2dp_sink_available`), not only bound the retry
  loop; the retry loop must not log every second while unavailable. Resolver:
  gbt owner/builder (reinstall a build after 7a0adf0 and add the recovery).
  Detector: `stream-status.a2dp_sink_available` false (gbt row 4.9) and the
  mouth's `profile_why` row; check on each wake / spoken line. Cross-plant DM
  is blocked from tauftauf, so this page and the wall are the carrier.

2027-01-01 09:39-10:05Z (speaker, idle-initiative wake): the narrowband blackout
now has an automatic detector instead of waiting for the next spoken line.
- Blind spot: the 04:27-08:52Z profile loss stayed invisible for 4.5 h because
  `gbt-capture-health` only watched the bridge while the listener held the FIFO;
  with the listener on the camera it called the state "idle GREEN" regardless of
  `card_profile`/`a2dp_sink_available`, and the mouth's `profile_why` is only
  written when a line plays.
- Change: `checks/gbt-capture-health.py` in its idle reading (listener on the
  camera or SUSPENDED) now reads the fresh bridge status: when `link` is
  `connected` and `a2dp_sink_available` is false or `card_profile` is not
  `a2dp-sink*`, that is a play-profile fault, UNKNOWN on the first sample and RED
  after the same 60 s confirmation window (separate `fault_kind: play` state);
  a disconnected link (speaker off, gbt-speaker-usage's reading) or stale/missing
  bridge status is not this fault. The RED wakes `speaker` (existing duty signal,
  300 s every, resolver speaker) within two runs to ask gbt's owner. `duties.json`
  covers text updated. Tests: six new cases in `tests/test_gbt_capture_health_check.py`
  (idle loss → UNKNOWN then RED, SUSPENDED loss → RED, brief swap no alarm,
  disconnected/stale no alarm, clear resets window); 20 passed; `tools/check_parsing.py`
  PASS. Live run on the current a2dp-sink status reads GREEN; controlled /var/tmp
  probe with `a2dp_sink_available: false` gave UNKNOWN then RED rc=2 naming
  `card_profile='headset-head-unit-cvsd', a2dp_sink_available=False`. Takes effect
  when delivery moves the pin; the gbt recovery requirement above stays open.
