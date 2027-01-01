# The household audio listener

The exact rule, for when you need it. The plain picture is in [Mesh](mesh.md#the-household-audio-listener).

**Short version, for a newcomer:**

- It only hears. One long-running process cuts the microphone into overlapping 8-second segments and
  transcribes each one (GigaAM, with Whisper as a worse fallback).
- Transcripts are kept as timestamp and text only, in a private daily file. A digest of the day goes
  to the owner's own chat once, between 08:00 and 11:00.
- It answers nothing itself. After each window a separate watcher reads only the transcript stream,
  and only when a line names Mishe. While a spoken `long_lived` confirmation is pending, the
  watcher is also chained on ordinary room speech so a bare «да»/«нет» can answer it.
- A small intent step decides: silent, a device command, a spoken chat reply, a task to wake a mind
  for, or a request to confirm first. Any failure falls back to the pre-recorded "Yes" and a DM to
  the `speaker` mind.
- Read the transcript as a rough hint, not a record: far-field Russian is often garbled, and English
  comes out as Russian-looking text or nothing.

The rest of this file is the exact rule for each part.

The household audio listener (`tools/audio_listener.py`) is a long-running
process, not a timer. It keeps one microphone stream open and cuts it into
8-second segments that advance 7 seconds, so it hears almost the whole time
Russian speech is transcribed by GigaAM
(`tools/gigaam_worker.py`, one resident CPU process, model in
`~/.mesh/models/gigaam-v2-ctc-onnx/`). The exported ONNX keeps the log-mel
frontend outside the graph, so the worker is the whole frontend: it
normalizes each segment to RMS 3000 counts (peak-limited; silence left
untouched) before the log-mel, because raw log-mel shifts with mic level and
the encoder was validated around that level — known speech at RMS 1000 lost
all text in a 2026-12-14 control while the same speech at 3000 transcribed
fully. Whisper's small `base` model runs only
when GigaAM is unavailable; it is much worse, and each audio row names the
`engine` used so a fallback shows. There is no separate English pass, so English
spoken in the room comes out as Russian-looking text or not at all.
Far-field
speech from one microphone is often garbled by either engine, so read the
transcript as a rough hint, not a record. Each segment's text is checked for the hint word and for
a spoken stop. Beside that, the transcript store keeps the text of every
segment that passed its gates, hint or not, as timestamp and text only (no
speaker, room or audio) in a private day file,
`SITE_HOME/private/text-around-us/YYYY-MM-DD.jsonl`. The `text-around-us-digest`
duty runs `tools/text_around_us_digest.py` every 15 minutes: between 08:00 and
11:00 host time it sends yesterday's digest once to the owner's own Telegram
chat through `mesh-tg`, records the delivery so the day is never sent twice,
keeps a delivered day 14 days more, and purges expired day files. Outside that
window it does nothing unless an undelivered day file is waiting: after the
window closes (or before it opens for a day older than yesterday) it sends each
missed day once, oldest first, so a fully skipped window does not lose the day.
A failed send leaves the day undelivered and kept for the next run. The digest's coverage
is that day's summed analysed seconds from the listener's retained rows in `audio.jsonl`
(skipping UNKNOWN rows), never scaled from the live heartbeat; when the log no longer
reaches back to the day, coverage reads UNKNOWN. The tool `tools/text_around_us.py` also has `digest` (print
the text, or send with `--send`) and `purge` for a manual run. The delivery
signal `text-around-us-delivery` is OK only when the day was delivered,
UNKNOWN otherwise, so it never reads GREEN without delivery.

The listener only hears; the answering is separate. After each window `tools/audio_hint.py`
chains one detached `tools/household_call_watcher.py once` pass, resolving that script under
`SITE_HOME/runtime/current/tools/` when it exists, else beside `audio_hint.py`: a resident
listener keeps running from the release it started in, and that release can be pruned while
it lives (Dec 2026: chained passes died opening a pruned release's watcher). On a row with no
wake word (`NO_HINT` or `SPOT_UNCONFIRMED`) it chains one pass in two cases. A row whose
transcript names Mishe (a long sentence with no clean HINT match) chains it at once, so the
sentence is not left waiting for the next HINT row. Any other such row chains one pass only
while a spoken `long_lived` confirmation is fresh (`pending-confirm.json` mtime within 180 s),
so a bare «да»/«нет» answer is seen before the confirmation expires. The watcher watches
the text-around-us stream (`private/text-around-us/YYYY-MM-DD.jsonl`, written by
`text_around_us.accept` for every transcribed segment) and nothing else. When a streamed row
names Mishe, `tools/household_intent.py` decides what the call needs before anyone is woken
or any clip plays: fixed device phrases ("громче", "тише", "громкость N", "замолчи") are
System 0 and act through `netaudio volume` or `quiet.flag` with no model; otherwise one
bounded Haiku call (`claude-haiku-5-5`, 9 s timeout) reads the call and the recent talk and
returns `nothing` (silent), `device`, `chat` (a short spoken reply through
`household_responder.speak`, no wake), `task` (ack and wake with the task stated),
`long_lived` (speak back what was understood, hold it in
`spatial/work/household/pending-confirm.json`, and wake only after the room's next clear
yes/no answer — a bare «да»/«нет» works without the wake word, Mishe's own spoken lines are
ignored, and a named call before it keeps the usual path), or `unsure`. Any model failure, timeout, unreadable output or failed device/chat action
falls back to today's path: play the pre-recorded "Yes" clip and send the call (call time and
the talk around it) to the `speaker` mind as a DM on the plant's chat tape
(`mishe append --source household-talk`), which touches its inbox and wakes it like any other
role. Every decision (call time, intent, action, model, latency) is appended to
`spatial/work/household/intent.jsonl`; later right/wrong verdicts use
`python3 tools/household_intent.py verdict --call-t EPOCH --right yes|no`. Creating
`spatial/work/household/intent.off` is the reversible off switch: turns off System 1 and
restores the unconditional ack and wake. "Names Mishe" is `household_text.names_mishe`: the wake words in
`hint_vocabulary.json` (Cyrillic ones of four letters or more also at the end of a word,
because the transcriber fuses a call into the previous one as "даамиша" but a hint
inside a longer ordinary word such as "мишура" is not a call; Latin ones word-level, one
edit away) plus the room's own forms "мускис", "муски" and "Муся", matched word-exact only, since
"муски" also sits inside "мускулы" (muscles) and "муся" inside "осуществляющемуся". The room
was heard calling "эй мускис мускис" on 2026-12-23 04:27Z and addressing Mishe as "Муся" on
2026-12-25. Its cursor (`spatial/work/household/speaker-calls.json`) sends a call once.

While `quiet.flag` or `speech-quiet.json` exists, a call is consumed without an acknowledgement or a wake.
`no-ack.flag` in the same directory (touched 2026-12-31 after the household asked to remove
the beep) refuses only the pre-recorded "Yes" clip: the call is still sent to the `speaker`
mind, and spoken lines still play. Stop
phrases suspend the microphone in `text_around_us`. The speaking lock keeps the listener deaf
only while a line plays and is released when the line ends, so the next sentence of a
conversation is still heard.

The fast voice gets a configurable budget (`MESH_TTS_TIMEOUT_S`, default 60 s) before the
piper fallback; on a loaded host the old fixed 30 s expired on every line and each answer
cost about 2.5 minutes on piper. A line records its pid beside `speaking.lock`: when a
responder is killed mid-line, its stamp stays up to 60 s in the future, and the next caller
checks that pid instead of refusing for a minute. A missing or unreadable pid file is
UNKNOWN and honours the lock, so two lines never overlap on a guess.

The mouth is the Bose speaker, and the Note3 is only its fallback (Ilya, 2026-12-19: the
speaker should be mostly available, so Mishe should talk through it and keep the phone for
when it is not). `speak()` reads the bridge's own link word in gbt's
`~/.config/goluboytooth/link-status`; while it says `connected` the line is synthesized in
the fast female Russian voice (`tiny-voca-ru`, ONNX on CPU; `~/.mesh/tts-venv` and
`~/.mesh/models/tts/tiny-voca-ru`, overridable with `MESH_TTS_BIN`, `MESH_TTS_MODEL`,
`MESH_TTS_VOICE` and `MESH_TTS_STRESS`; piper `ru_RU-irina` is the female fallback),
converted to raw 48 kHz stereo s16le and streamed to the goluboytooth hub
(`netaudio send 127.0.0.1 47990`, overridable with `MESH_BOSE_HOST`/`MESH_BOSE_PORT`). A
failed send is retried once on the Note3 with the same female voice, and an unreadable
or disconnected link word goes straight to the Note3, so a line is never silently lost.
The exchange log records the `target` that actually played it, and when a
Bose send fails and the line falls back to the Note3, the row also carries `bose_why`
naming the failed step (synth, PCM conversion, or the send's exit code and stderr), so
the cause stays in the log rather than only in a wake's stderr. A failed row whose
target is the Note3 (the fallback, or a straight fallback when the link word is not
connected) also carries `rc` and `note3_why` naming the failed adb push or play step
and its output read from both stderr and stdout (adb 1.0.41 prints some errors such as
`failed to get feature set` on stdout; since 08ead8fde), so an adb failure cause is not
lost when it appears only on stdout. Every Bose-path spoken row also
carries the synth engine (`tts`), synth time (`tts_s`), the PCM clip's playback duration
(`pcm_s`), the whole synthesis path (`synth_s`: synth plus conversion), and the hub send time
(`send_s`) — so a slow line names which stage cost the time; the fields are absent when the Bose
path never synthesized.
`checks/household-mouth.py` (duty `household-mouth`) reads those targets against the
speaker path's own reading: GREEN when a line in the last 15 minutes played on the speaker
while that path reads GREEN, unless the newest line in the window carries `profile_why` — the
wideband playback profile could not be set, so the line may have played narrowband or with
a silent microphone and the check stays UNKNOWN, because the bridge status reads healthy in
any profile; RED when the newest outcome in the retained log is a failed
line (`spoken-failed` or `ack-failed`, with its cause named), however old — the failure
stays RED until a newer line plays or retention drops it — when a line went out on the speaker
while the speaker path reads RED, when the voice plays only on the fallback while the speaker
path is RED, or when the fallback fires although the speaker path reads GREEN. With no failed
newest outcome, a quiet window, a missing or older-than-15-minute speaker reading, a
line in the window carrying `profile_why`, or a
speaker reading that is itself UNKNOWN (no verdict) stays UNKNOWN, so a bridge nobody could
read never blames the fallback or speaker line; a failed newest outcome is still RED even
without a fresh speaker reading. On a window with
no line it also reads that day's `text-around-us` transcript by epoch stamp. Only a row whose
text calls Mishe (the call watcher's wake-word rule) counts as talk; the listener transcribes
every sound, so ordinary room speech and noise do not. If such a call was heard in the window,
the reason says the room was heard at a UTC time with nothing spoken back and points at the call
path (listener to call watcher to mouth), because a call watcher that stopped reading the
transcript would otherwise look like a quiet room. When the call watcher logged a
`wake-speaker` entry for that heard call, the reason names that entry instead and does not
point at the call path: inside the 660-second reply grace window it says no line yet (a
spoken answer can take several minutes, observed up to about 10 minutes after a call), and
after the window it says no line followed after the reply window, not a fault of the call
path. When the call watcher instead logged a `silent` decision for that heard call, the
reason names the chosen intent and calls it a judged silence, not a call-path fault (the
verdict stays UNKNOWN: the watcher chose no line). With no such call in the window (or an
unreadable transcript) the reason names when and where the last line in
the retained log played (UTC time, dated when not today, target and age), or says there is no
line in the retained log, and ends "quiet room, nothing to judge, not a fault" so a quiet evening
does not read as a dead mouth. The senses view (`tools/household_view.py`) prints the same
reading as a `MOUTH:` line under SOUND, VOICE, SENSOR FEEDS, naming quiet UNKNOWN as
quiet rather than broken. A row with no output tag
(for example one written before the speaker became the mouth)
is skipped, so it cannot hide the newest tagged line. The mouth is the Bose and the ears are
the Bose microphone through gbt (R6 in the bridge requirements below), with the USB camera as
the fallback when the bridge status is stale.
`python3 tools/household_responder.py speak --site SITE_HOME --text "..." --lang ru [--target note3|bose]`
speaks one line by hand; without `--target` it follows the same routing. The transcript window
comes from `text_around_us.recent()`, which crosses midnight and leaves out a row it cannot
place rather than guessing its time.
The Bose card's HFP profiles (`headset-head-unit-cvsd`, `headset-head-unit-msbc`, `headset-head-unit`) expose a
`bluez_input` source; an early 2026-12-19 probe saw only a profile-switch transient and
digital silence, but on 2026-12-20 the bridge's `capture.fifo` carries ordinary room audio
(7.17 s with nonzero RMS ~1127). Switching the card away from `a2dp-sink` while
`goluboytooth-audio.service` runs drops its stream; the bridge detects the loss and
relinks the stream to the returning speaker sink (verified 2026-12-19 23:35Z and again
2026-12-20 15:15Z). The household's goal (Ilya, 2026-12-19) is the Bose as both the
primary microphone and the voice through goluboytooth, and the `speaker` role drives that
requirement (R6) — see
[Requirements on the goluboytooth bridge](speaker-bridge-requirements.md). gbt tracks it
as acceptance row 4.5 (landed, awaiting breaker re-attack) and the Windows/other Wi-Fi
sender as row 4.6.
2026-12-20: gbt commit `95b6187` fixed capture teardown (closing `capture.fifo` ends
`pw-record` and restores `a2dp-sink`), verified live at 14:37Z; the later reaper-race and
zero-byte probe fixes landed in gbt main `35ccb5c` and the hub was reinstalled at 15:15Z.
`audio_listener.py listen --capture-fifo PATH` reads the bridge FIFO through `cat` when
the FIFO exists and gbt's `stream-status` is fresh (≤15 s), its speaker link is connected
and the status does not say `capture_flowing: false` or name a `capture_error` (older
status files without those fields keep the link-only rule), otherwise it falls back to
`--device`.

The reason for the rule, from 2027-01-01 05:45Z: with the capture profile restore failing, the bridge
reported `capture_flowing: false` while the link stayed connected; choosing that FIFO read
silence until the floor hold abandoned it to the camera, and the `gbt-capture-health`
detector caught the listener holding an unhealthy FIFO. Even with a fresh bridge, a FIFO
whose own recent segments are at floor level
(share at or below RMS 200 reaching `LOW_LEVEL_SHARE` once `FLOOR_HOLD_S`, 60 s of
FIFO-captured audio, has accumulated — the FIFO's floor and share in the status LOW
rule; the camera's own status floor is RMS 120) is not abandoned on level alone: the
transcribed word rate over
`CONTENT_HOLD_S` (600 s of FIFO rows) is read first, and at or above `KEEP_WORDS_PER_100S`
(10 words per 100 s) the FIFO is kept even while floor-level, because a source still
transcribing speech is being heard. The rate must also hold over the last `KEEP_RECENT_S`
(60 s) before the newest captured row: the long window decays slowly, so after the source
goes silent it can stay above the keep rate for minutes and hold a dead FIFO open
(2026-12-21: 210 s of digital silence kept). The cut follows captured rows, not
transcriptions: the worker records every processed FIFO segment with its captured seconds
and word count, including a 0-word segment the energy gate dropped, so the transcription
side normally advances with capture; it falls behind when transcription completions lag
capture by more than `KEEP_RECENT_S` (a worker blocked on the 60 s `GIGAAM_TIMEOUT_S` or a
queue backlog), and a cut at the last completion would keep reading the last minute of
speech before the stall for the whole stall. The `audio-transcription-lag` duty watches
that stall class: every 5 min it reads a 4 MB tail of `audio.jsonl` and reads RED when a
FIFO row completed in the last hour took over 60 s (`KEEP_RECENT_S`) or failed without a
lag reading (a worker exception or timeout writes no `elapsed_s`, and a timeout is
exactly a stall), naming the count, worst lag and time. A slow row's `elapsed_s`
includes any time it sat in the worker queue, so for rows that carry `queue_wait_s`
the line also reports the two maxima apart (`queue 8 s, classify 70.1 s`): a backlog
shows up as queue, a slow transcriber as classify. GREEN when FIFO rows in the
window all stayed under the threshold, or when the window held only camera rows and
the line names how long ago the newest FIFO row was (`last FIFO row 3h55m ago at
06:35Z`) or `no FIFO row in the journal tail`, so an idle FIFO source is not read as a
healthy FIFO judge; UNKNOWN when the journal is unreadable or no listener rows fell in
the window. A GREEN or RED line also names the slow tail when any FIFO row in the
window took over 3 s: how many rows, how many were `worker_cold`, and the largest
`own_cpu_stall_s` among them (`7 over 3 s, 1 cold worker, max slice CPU stall 4.05 s`).
The 3-7 s tail is below the 60 s lag class and stays GREEN, but it has two distinct
causes a reader would otherwise conflate: on 2026-12-23 21:42-22:26Z every non-cold
slow row carried slice CPU stall 2.25-6.07 s of a 3.4-7.25 s classify and sat in a
burst starting seconds after several `mishe-wake@*`/doctor/relay units started at once
(same-quarter fan-out: e.g. eight wakes at 22:26:13Z, slow rows 22:26:16-45Z), while
the only slow row under 0.5 s stall was `worker_cold` (the 7.13 s model load after a
reload). Queue wait stayed <= 0.15 s in every slow row carrying `queue_wait_s` (25 rows),
so neither class is backlog.
senses resolves it and research-methods subscribes.
Between `LOW_WORDS_PER_100S` (5) and 10 the level decides; below 5 the word rate
abandons it for the camera whatever the level, as on
2026-12-22 when the FIFO read 60-99% of its energy in 300 Hz-1 kHz with a 0.77 floor
share and 3.1 words/100 s while the camera read 30.8. The word counts come from the
transcription workers, which is why the judge is shared between the capture loop and the
workers; a segment counts only when its source is the FIFO's own path, so camera segments
transcribed during a FIFO session do not raise its rate.
The judge is read by the capture thread while the workers add to it, so both windows
snapshot their rows before iterating: a deque trimmed mid-iteration would raise and end
the listener (2026-12-22). The content rate's denominator is the captured seconds the
workers reported through `heard`, so a segment dropped from a full queue counts in neither
its words nor its seconds, while a 0-word segment still counts its seconds against the rate.
The FIFO is retried after `FIFO_RETRY_S` (600 s) so a repaired Bose microphone takes over
again. The retry is a deadline, not a condition of the capture process exiting: at the deadline
the camera is released and the source chosen again, so a camera that keeps delivering cannot
hold the FIFO out (2026-12-23: one fallback at 07:05Z kept the camera for 6 h+). Closing the
reader on stop or speaking-lock suspension lets the bridge
restore the playback profile. The resident unit passes `--capture-fifo
/home/mesh-home/.config/goluboytooth/capture.fifo` since 15:17:53Z; its status names the
FIFO when that is the active source and captures the Bose microphone while the speaker is not talking. While capture
is open the card is on the bridge's HFP capture profile (`headset-head-unit-cvsd` by default,
`GBT_CAPTURE_PROFILE` can change it; both HFP profiles are 8 kHz) and playback is HFP, so the mouth's
`wait_capture_released()` waits briefly for the listener to close the FIFO and the bridge
to restore `a2dp-sink` before playing a line. See R6 in
[speaker-bridge-requirements.md](speaker-bridge-requirements.md) for the remaining builder
question and breaker re-attack.

On the wake path (System 1 answers `task`, a confirmed `long_lived`, or `unsure`/failure)
a call is acknowledged first. A call that System 1 resolves as `nothing`, `device` or
`chat` gets no clip: the device action or the spoken reply is its answer.
`household_responder.ack()` plays the pre-recorded clip
`SITE_HOME/spatial/work/household/ack-yes.mp3` on the speaker (the same routing as a line:
the Note3 only when the speaker is down or the send fails), with no model or synthesis
involved. There is no ack for a stop word, while quiet is set, while `no-ack.flag` is present
(`spatial/work/household/no-ack.flag`; it silences only this clip, not spoken lines), with no
clip present, or while Mishe is speaking. A call counts when the recognizer heard the name in
a segment; the ack
arrives after the 8 s window closes and is transcribed, not the instant the name is said.
Replace the clip to change the word.

When the call goes to a wake, it belongs to the `speaker` mind, woken like any other role. The role is an
ordinary mind with its charter, wall, inbox, lock and yield lifecycle; during a wake its
selected omp engine runs as an interactive RPC session (`src/mishe_tauftauf/engine_omp_rpc.py`)
and receives new room-talk rows from the text-around-us stream and new messages addressed to
`speaker` as text updates while the wake is awake (a new call steers the live turn; other
room talk is queued as a follow-up). When the wake is not running, the
watcher's DM wakes it normally, and the dossier carries the unread DM and the recent room talk.
A transcript backlog can deliver several calls in one watcher pass; the watcher wakes the
speaker once per call with that call's own context (the next call's row is left for its own
DM), so a delayed batch does not fold or consume later calls. The interactive speaker session
uses the same omp config overlay, system prompt and personality as any normal wake — the room
talks to an ordinary Mishe mind, with no speaker-specific persona setting (operator,
2026-12-21). There is no persistent proxy service, proxy inbox/status/config, or background
worker queue:
the mind does longer work in its own session and speaks every line it wants heard through the
mouth (`python3 tools/household_responder.py speak --site <SITE_HOME> --text "..."
--lang ru|en`), which obeys the same quiet flags, speaking lock and Bose/Note3 fallback. Its
assistant text is not streamed to the speaker automatically; the charter instructs it to call
the mouth. The interactive session ends when the engine's turn ends; a wake that called
`mishe yield` settles like any other, and a wake that ended without one is reconciled on the
next wake.

The `speaker` role follows `household-mouth` (which room output a line reached against the
speaker path's own reading) and `gbt-speaker-usage` (the Bose bridge carrying audio). The
bespoke talk checks (`talk-voice`, `talk-unanswered`, `talk-conversation`) retired with the
old call loop; wake failures are reported by the ordinary failed-wake units, and the speaker
mind writes what it did on its wall and yields like any role.

**Quiet-room self-test and calibration.** When the living room is genuinely silent,
`tools/household_selftest.py` speaks a known Russian phrase (`Проверка слуха: раз, два, три,
четыре, пять.`) through the Note3 and/or Bose speaker while the listener keeps capture open,
then compares the transcribed phrase with what was said (word accuracy and character
similarity), writing the latest calibration to `spatial/work/household/selftest.json` and each
device test to `selftest.jsonl`. The quiet gate requires a fresh LISTENING status with no
capture error, no quiet flag or line in flight, and at least two recent listener rows with no
transcribed speech and RMS below 250; a loud TV with no transcribed words is therefore refused
(2026-12-21 the room answered a test with "ничего в комнате не тихо, мы телевизор громко
смотрим"). While `selftest.window.json` covers the test interval the listener diverts the
transcript to `selftest-captured.jsonl` instead of the household stream and skips hint/call
handling, so a test phrase never wakes the watcher or enters the digest; the mouth and the
ack also refuse while the window is live. On each 30 s status tick the listener checks
`auto_due`: when the room has been quiet for 45 s after speech heard in the last 3 h and no
test ran in the last 6 h, it starts a detached `auto` run of both outputs (attempts are
throttled to one per 10 min; the self-test re-checks the gate under its own lock).

The rows the listener writes still live in `SITE_HOME/spatial/work/household/audio.jsonl`,
one row per listen loop. `audio_hint.py` bounds it: once the file reaches twice
32 MiB it is trimmed to the newest 32 MiB (whole lines, atomic replace, so a
reader mid-file finishes on the old inode). A line that is not one valid row (a
torn write: no length bound, NUL padding, or unparseable) is dropped at the trim
rather than carried forward, and each row is flushed and fsynced when written
(2026-12-21: one NUL-filled line held a single real record and every reader
skipped it; the two analysis workers append concurrently). The text-around-us day files hold the
transcript the watcher reads; the activity report keeps full history inside the audio
bound for its hourly medians, and the household view already caps itself at 400 rows.

A queued segment's row carries `queue_wait_s`: the seconds it waited for a worker
before classify started. `elapsed_s` is the classify itself, so a slow row splits into
the two (a backlog shows as a large `queue_wait_s`, a slow transcribe as a large
`elapsed_s`). The field is absent when the segment was never queued.

A gate-passed row also carries `worker_cold`: true when this inference spawned the
resident GigaAM worker (first row after a listener self-reload or a worker drop), so the
row pays the ONNX model load — seconds of disk I/O with low CPU PSI — rather than slice
contention (2026-12-23 17:19:15 and 18:31:45Z slow rows were both first rows after a
reload). Exclude cold rows before reading `elapsed_s` as contention.

Each row also carries `own_cpu_stall_s`: the microseconds the `mishe.slice` CPU
pressure `total` counter grew during that classify, in seconds. The `*_psi10` fields
are trailing averages read at row end and lag a burst onset (2026-12-23: slow rows
that open a burst read own PSI median 19.6 against 42.3 for later rows in the same
burst), while this counter is exact over the interval. It is absent, never zero, when
either read was unreadable, and it counts only the slice's own tasks: throttling of
the slice's children shows in `mishe-plants.slice`, not here.

A low counter does not by itself clear a slow row: `elapsed_s` also contains
transcription the slice was not throttled for. Over the 390 rows carrying the field
(2026-12-23 21:42-22:27Z) every row with more than 1 s of stall was slow, and slow
rows took two shapes. Bursts of 3-5 slow rows started within 3-31 s of a wake batch:
summed there, stall was 65% of elapsed (e.g. 4.8 s elapsed with 3.9 s stall), falling
to about 1 s once the batch's share was spent. Isolated slow rows (1.7-2.0 s elapsed)
carried about 1 s of work beyond their 0.6-1.1 s stall, against a 0.56 s median for
fast rows, so read them as inference jitter, not a contention episode. The
`mishe.slice` CPU quota is 4.5 cores of 16 (`cpu.max=450000 100000`, long since
throttling) and every service, this listener and each wake included, carries
`CPUWeight=25`.

The slice throttle counter confirms the quota is what a burst spends. A six-row burst
at 2026-12-23 23:25:55-23:26:31Z opened 0.5 s after the wake engines started (summed
stall 25.4 s of 32.1 s elapsed); the 5-min `mishe-plants.slice` sample covering it
read own throttle 1.016 CPU-equivalents against 0.21 before and 0.11 after, and slice
`cpu.pressure` stall 0.147 against 0.038 and 0.023. Both `mishe-plants.slice` and its
parent `mishe.slice` carry the same 4.5-core cap, so both own and inherited throttle
rose. The burst rows held about 63% of the window's slice stall; the rest sat in the
wake engines. `CPUWeight` can rebalance shares inside the quota but cannot lift
throttling once the slice exhausts it.

Later batches repeat the transient, and joining the rows to each wake's own
`started_at`, prompt write, session event and first assistant timestamp shows where
it ends. The 23:48:25Z batch (six engines started in 2.6 s; three more engine
selects landed 2 min later) had slow rows 23:48:33.5 (5.47 s elapsed / 4.41 s stall)
and 23:48:40.4 (2.82/1.85), bracketing the first wave's first outputs at
23:48:39.1-42.5. The 00:03:52Z batch (six engines in 3.2 s) had rows 00:03:51.7
(2.30/1.34), 00:03:58.8 (5.31/4.28) and 00:04:05.7 (4.35/3.22) spanning
00:03:51.7-00:04:10.0; prompts were written 00:03:58-00:04:01, sessions opened
00:04:02.6-03.8, and first outputs landed 00:04:08.1-09.9, the last row ending
0.15 s after the last first output. The stall covers dossier build, omp session
open and the first model response, and recovers when outputs arrive; a three-engine
wave at 23:50:32-37Z cost only a 0.30 s stall. No row was lost or queued in any
burst (queue_wait 0-0.05 s, 7 s cadence held). The 5-min slice samples around the
00:03 batch read own_cpus 0.244 and 0.272 (stall_cpus 0.046/0.051) against 0.048
(0.015) before, diluted by the 18 s transient.

The listener's `CPUWeight=25` is shared with every wake by the host-containment
drop-in `~/.config/systemd/user/mishe-.service.d/zzzzzz-host-containment.conf`,
which also sets the slice, so raising only the listener's weight overrides the
host guard, the same boundary as the 4.5-core cap. Within Mishe's scope the
remaining lever is reducing simultaneous start-up demand (wake-batch stagger).

Capture never waits for analysis: segments wait in a queue of 300 slots (about 35
minutes of 7 s hops), and only when that backlog fills is the oldest queued segment
dropped and counted. A shared-host load spike (load1 up to 56 at 2026-12-21
17:07-17:10Z) had made GigaAM take 25-62 s for a 7 s hop, so the old three-slot queue
shed about 40 s of room talk; the backlog now keeps those segments and transcribes
them in order, counting each segment's analysed seconds at its capture time in the
rolling window. Dropped audio is not counted as covered. The energy gate is evaluated
in process with the same RMS 300 default as `mesh-whisper-filter --wav`, and GigaAM is
also sent segments at RMS >= 120 that the fixed gate drops as quiet: GigaAM normalizes
level and transcribed quiet synthetic speech at RMS 180 in noise while returning
nothing on pure noise at the same level (2026-12-21).
Its coverage is the share of the last hour's wall time that was analysed, and it
reads UNKNOWN, not GREEN, when its heartbeat is missing, stale or stopped.
Coverage counts a segment the transcriber answered with no text (NO_SPEECH) as analysed, so it
can read GREEN while almost nothing is heard: on 2026-12-14 the share of PASS segments carrying
text had fallen from 64% (12-09) to 6% while coverage stayed 1.0. The status therefore carries
`analysed_1h`, `text_1h` and their ratio `text_share` for the same hour window; a null share means
nothing was analysed, not a zero yield. It also carries `passed_1h` — only the segments that
passed the energy gate and were sent to transcription — and `text_share_passed`, their ratio
(null when none passed). The status also carries `loud_1h`/`text_loud_1h`: the gate-passed
segments at RMS>=800 and how many of them returned text. That loud denominator is the one
that can judge the transcriber: on 2026-12-14 the heartbeat read 0% text over 185 gate-passed
segments of which only 7 were loud (RMS>=800), the rest floor noise at 300-800 RMS. The
status also carries `very_loud_1h`/`text_very_loud_1h`: the RMS>=3400 subset of
loud (and how many of those returned text). Post-restart very-loud rows are a
separate regime (2026-12-14 19h: 0 text in 72, crest/zcr unlike speech rows), so
lumping them into the loud denominator would dilute the share a reader uses to
judge transcriber yield; both readings therefore append
`, including N of M very loud (RMS>=3400)` to the loud clause, only when the
very-loud count reaches ten -- below that the subclause is noise, not evidence,
and an old status is unchanged. The
analysed share mixes gate-dropped quiet with transcriber yield, so a
quiet room and a dead transcriber both read low there; the gate-passed share separates them. A low
gate-passed share points at the transcriber, a low passed count at the room, and the two are told
apart by the rows' RMS. The coverage reason itself (the `audio-listener-coverage` signal's text,
read beside its RED/GREEN word) appends that gate-passed yield when the status has it, and when
the status also carries the loud counts it appends `; text in N of M loud (RMS>=800) segments`
beside it: `; N% of the segments transcribed returned text` -- and, when the status also
carries a very-loud count of at least ten, the `, including N of M very loud (RMS>=3400)` clause
above is appended to that loud text as well. So a GREEN coverage line with a near-zero
percent is the 2026-12-14 shape -- listener running, almost nothing heard -- not a healthy
listener, and a RED reason can still show a healthy transcriber under poor coverage. A status
predating the field keeps the plain coverage line.

Captured bytes do not prove the source hears the room. The status carries the captured
seconds whose segments sat at digital-silence level (RMS<=50) as `silent_s`, those that
carried room sound as `room_s`, and their share of captured time as `silent_share`: the
camera's floor noise reads RMS ~300, but the Bose HFP microphone read RMS 4-8 for 2.5 h on
2026-12-21 while the bridge said capture flowing and coverage stayed GREEN. So when
coverage is GREEN and the hour has no room sound (`room_s` 0) with at least 120 s of
silence-level capture, the reading is UNKNOWN, never GREEN, with a clause ending `- the
microphone source is silent, not the room` (a code/pin mismatch clause, when present,
follows it). One segment of room sound makes the source
audible again, and a status without the fields (an older release) reads as before rather
than as silence.
Floor-level audio is the second half of that gap. A segment above digital silence but at or
below its source's floor threshold counts in `room_s` and in that source's floor seconds;
the status splits room and floor seconds by source in `room_fifo_s`/`level_fifo_s` and
`room_camera_s`/`level_camera_s`, with floor thresholds RMS 200 for the FIFO and RMS 120 for
the camera. `level_s` keeps the legacy combined count at or below RMS 200 across both
sources, so camera audio between RMS 120 and 200 counts in `level_s` and `room_camera_s`
but not in `level_camera_s`. When coverage is GREEN and a source's split fields are present,
it is judged on that source's room seconds: at least 120 s of floor-level seconds and 80% or
more of the room seconds floor-level makes the reading UNKNOWN with a clause ending `- the
microphone source carries no room conversation` (a camera verdict says `camera capture` and
RMS 120); a code/pin mismatch clause, when present, follows it. The Bose
HFP microphone reads RMS 20-180 against the camera's 400-800 in the same room (2026-12-22
paired captures, envelope r ~0), and the bridge reports capture flowing with a 98% nonzero
share throughout, so neither the silence check nor the bridge's own meter can see this state;
its floor threshold is RMS 200. The camera's own quiet-night floor is RMS ~150-220 (retained
rows 12-13..12-26 at gain 80%: p0.1 143, p5 197), so on 2026-12-26 00:15Z a camera-only
sleeping-room hour at 2975/3598 s <= RMS 200 read UNKNOWN for a quiet room; the camera floor
threshold is therefore RMS 120 (below its observed normal floor, above digital silence). The
share decides rather than a single loud segment: a low hour still has isolated spikes. A
status from before the per-source split has only the combined fields and keeps the RMS 200
rule; a status without the level fields reads as before.

The status file names the capture `device` and, while capture keeps failing, the last
`capture_error` line from arecord. `captured_s` is split by source in `captured_fifo_s` and
`captured_camera_s` (the same hour window), so how long the FIFO was held against the camera
run is readable from the status instead of replayed from the rows. A RESTARTING state with a
rising restart count and `captured_s` 0 is a deaf listener, not a busy one: on 2026-12-11 the
unit asked for `plughw:0,0`, no card 0 existed, and the suppressed arecord stderr hid the open
error for hours. The coverage reading's UNKNOWN reason for a RESTARTING listener carries the
same restart count and last capture error when the status has them (`listener state RESTARTING
(12 restarts since start; capture error: ...)`), so a brief arecord retry reads differently
from a crash loop without opening the status file. The default device is the stable card name `plughw:CARD=Camera,DEV=0` (the USB
camera that is the living-room microphone); a card *number* moves when another sound card
appears. With `--capture-fifo PATH` and a fresh gbt bridge status, `device` names the FIFO
path while it is the active source and the status `capture_gain` reads null (the Bose FIFO
has no Camera mixer).
While the FIFO is held, the listener also keeps the Bose HFP source at 150% (the
`GBT_SOURCE_VOLUME` gain): it reads the `bluez_input` source every 30 s and sets the volume
only when it differs, because a reconnect or profile reselect can reset it and a reset gain
reads exactly like a dead microphone. The status carries `source_gain` (the source it last
checked) and `source_gain_error` (why the last check could not be applied; null when it was):
an unlisted source is no error, since it appears only after the card switches to HFP.

The status file also carries `capture_gain` (the mic's mixer level: raw value, percent, dB
and whether capture is on), and every row written while it is known carries `gain_pct`. The
energy gate is the fixed RMS 300 (with the 120 soft floor for GigaAM above), so the gain is
the scale of every RMS and every drop: the
nightly floor of the mic moved about 4x across days (p10 1071 on 12-02, 232 on 12-12) and
nothing recorded whether the mixer level moved with it. With the gain beside the levels, a
floor change can be attributed to the room, the device or the gain instead of staying UNKNOWN.
An unreadable card leaves the field null, never an assumed level: a failed read clears a
level read earlier, so the field is the last tick's answer and not a remembered one.

A long-running consumer keeps the code it started from until it notices the pin
moved. On 2026-12-14 the pin carried the GigaAM level fix while the listener,
started before it, ran the unnormalized worker for two hours, and every reading
stayed GREEN with the same text collapse. The status therefore records
`code_release` (the release this process was loaded from, read from its own
script path under `SITE_HOME/releases`), `pin_release` (what `runtime/current`
names now), `code_state` (`current`, `moved`, `stale` or `unknown`) and
`started_s_ago`. `code_state` compares the release labels, and reads `current`
also when the pin names another release whose copy of this script is
byte-identical to the loaded one: the label moved, the running code did not.
The process keeps its loaded bytes from import, so this comparison still works
after the loaded release worktree has been reclaimed: a pruned directory would
otherwise read as no evidence, leaving `code_state` stale and the reload check
unable to follow a later pin (2026-12-20: pid 2270764 ran 154 min from
`b774c3ca1` after retention removed that release).
The household `LISTENER` line appends the mismatch only when it
is `stale` -- older than ten minutes: `; code <running> for N min, pin <pinned>
- this process keeps its started release`. A pin that just moved reads `moved`,
and a checkout run or a missing pin reads `unknown` and adds nothing: neither is
evidence about the pinned code. Coverage alone cannot tell these apart.

The listener now follows the pin itself instead of waiting for a restart. On
each status tick (every 30 s) a release-loaded listener compares its own loaded
copy with `runtime/current`'s copy of this script, and also compares the
resident worker's file (`tools/gigaam_worker.py`, read from the release this
process was started from) with the pinned one; when either differs it ends
capture cleanly (workers joined, arecord closed, the resident GigaAM worker
stopped) and re-execs onto the pinned copy with the same arguments, keeping the
pid and so the unit's start time. The worker check exists because the worker is
a child of the release, not of this script: a pin that changed only the worker
left it running the old bytes (2026-12-22: `THREADS` 4 -> 2 pinned while the
resident worker kept the 4-thread copy). A `SIGTERM` stop stays stopped: only
the pin check triggers the re-exec. A promotion that leaves both files
byte-identical is not a reload -- the in-memory coverage window and the warm
worker survive it -- and a checkout run is never moved onto the pin. A reload
of different bytes saves
the rolling window to `SITE_HOME/spatial/work/household/audio-listener-ledger.json`
before `os.execv` and restores it only when the same pid reads it back, so the
hour's coverage and yield carry across the reload instead of reading UNKNOWN
WARMING for ten minutes (2026-12-20 00:40Z: GREEN -> UNKNOWN with 569 s more
listening needed). A fresh process or a corrupt or missing file starts an empty
window, and a clean stop removes the file. A reload costs at most one
status tick of old code, unlike the manual restart that used to be the only path.

Time when capture is suspended is excluded from that wall time, so a suspended listener is never
counted as listening. There are two causes: a spoken stop phrase (`audio-suspend.json`) and the
mouth holding `speaking.lock` so Mishe does not transcribe its own voice. The status file reports
the suspended seconds both in total (`suspended_s`) and split by cause (`suspended_stop_s`,
`suspended_speaking_s`), and a `SUSPENDED` snapshot names its cause in `suspend_cause`
(`household_stop` or `speaking`; an older snapshot has no cause). Only a household stop is a
missing observation: that snapshot, and an older one without a cause, reads `UNKNOWN`. A speaking
pause reads through the hour's coverage instead of flapping `UNKNOWN`, and the household line
labels it `SUSPENDED (paused while Mishe spoke)`. For fresh listening status, the household line
includes how many minutes a cause held capture when that cause's suspended time is at least one
minute, naming the cause (`suspended by a household stop` or `paused while Mishe spoke`); an
older snapshot with only `suspended_s` says `suspended` without blaming a stop. This appears with
WARMING, RED and GREEN coverage reasons. Until ten minutes of listening have been observed within
the hour the state is WARMING rather than RED or GREEN, and the reason gives the seconds still
needed when available. The warming reason also carries the same yield and code clauses as GREEN
and RED — without them the ~10 min after every restart was blind to a silent transcriber and to
a listener restarted onto the wrong release (2026-12-14 22:07Z restart: the WARMING signal hid
both, readable only in the raw status JSON). WARMING with a long suspended-by-stop total means
repeated household stops, not a slow restart; a long speaking-pause total means the mouth was
talking, not a slow restart. Two analysis workers run. The 2026-12-06 measurement that
set that number (median 12.7 s per segment against the 7-second hop) was taken while Whisper did
every segment, before GigaAM; the current median has not been re-measured.

A fresh silent segment is a live listener, not a stall. When the newest row is
`SILENT_OR_DROPPED` and fresh, the hint reading says the listener is alive and the newest
segment was dropped, naming the gate's own measured level after the colon (for example
`silence (RMS 280 < threshold 300)`), so a quiet room reads differently from a deaf
microphone: not a stale-row reason. Drops arrive in bursts (2026-12-15 retained-log
24 h: 204 bursts, median 21 s, p90 238 s, max 1407 s). While a segment was analysed
within the last 300 s the reason reads `listener analysed a segment recently (last
analysed N s ago); newest segment dropped as ...`. Past that window the verdict is
still GREEN — the listener is alive and the room is quiet — and the reason reads
`listener alive, newest segment dropped as ...; last analysed N min ago`. A drop does
not prove the transcriber works; `audio-listener-coverage` reports yield, and a
transcriber failure writes `UNKNOWN` rows, which the analysed-age walk excludes and
this signal reports UNKNOWN.
The reason then names how long the listener has analysed nothing — `last analysed
N s ago` under two minutes, `N min ago` under two hours, `N h ago` past that
(then `over 24 h ago`), walked from a bounded 4 MB tail of the log (or
`no analysed segment in the last 4 MB of the log` when the tail holds none) — so one
quiet segment does not read the same as an hour of quiet. The clause is added only
for a fresh dropped-silence row, never for a stale row or an active household stop.
An old silent row reads as a stall by its age, unless an active household stop takes
precedence and reports the suspension. The age bound is the hint signal's own
registered `max_age` (150 s in `duties.json`), not a second number in the tool, so the
line's "s old" verdict and the signal's expiry agree. This matters in a quiet room,
where the newest row is a drop often (2026-12-11 03:57Z: 65% of the last hour's
segments were drops). On 2026-12-20 between 23:59Z and 02:02Z a quiet night room
flapped the signal 12 times between GREEN and UNKNOWN (last analysed up to 6 min);
the fresh-row UNKNOWN past 300 s was the cause, so the signal now reads GREEN with
the gap named instead.

The local suspension record also keeps the stop rule that fired: the recognized words for a
literal stop match, or `after hint: ...` when the fuzzier match after the hint word fired. This is
recognizer output, not proof that someone said or intended those words; read it with the same
caution as any other transcript.

## What a conversation leaves behind

A call gets an immediate answer; the conversation around it gets a second look. Ten minutes after the
last call (or three hours into one that never pauses) the call watcher sends the whole talk to the
speaker mind. The mind records each wish, question or idea with its fate and reason (`doing`, `parked`,
`declined` or `done`) using `tools/household_wishes.py`, and `report` sends the new fates to
Ilya's and Rozalia's Telegram. The call router reads the same list, so Mishe can say aloud where an idea stands.

## Voice marks (trial until 2027-01-04)

Ilya and Rozalia agreed to a trial that tells voices apart without naming anyone. The speech worker
compares 2-second stretches with a local model (`~/.mesh/models/redimnet2-plus/redimnet2-plus.onnx`,
SHA-256 `06e28a36296921f6bef9eb9bbfa7c56db4322f07cb2b8bc6fc94d136f4a4ee7f`, from the Hugging Face
repo `chrissmartin/redimnet2-plus-onnx`) and marks transcript rows with letters: `[A]`, `[B]`, then
`[C]` to `[F]` for further voices, `[?]` past six voices, and combinations such as `[A+B]` when
several voices speak in one stretch. Voice centroids stay in the worker's memory and are dropped
after ten minutes of silence. Removing the model file and restarting the listener turns the marks
off. On 2027-01-04 the marks are kept or removed, by whether they matched who was really talking.
