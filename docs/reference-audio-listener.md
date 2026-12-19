# The household audio listener

The exact rule, for when you need it. The plain picture is in [Mesh](mesh.md#signals-and-recovery).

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
it lives (Dec 2026: chained passes died opening a pruned release's watcher). The watcher
answers a spoken call to Mishe and nothing else: it reads the recent `HINT` rows, strips the
hint word, and answers only a short one-clause request it can (time, where people are, a
greeting, small talk). With recent transcript as context it also answers a single-clause
asks-about question about recent talk: it quotes the newest relevant row from the last
15 minutes with its time, says Mishe may have misheard, and asks who said that — it never
invents a speaker (transcript rows carry none), and with no relevant row it says honestly
that it made nothing out. Template replies are unchanged; room talk, multi-clause
collisions, stop words and quiet keep skipping or refusing exactly as before. A stop word
sets the quiet flag for the whole room. Ordinary conversation and media otherwise are
marked handled and left alone, and the responder's own gates (quiet flag, the speaking
lock, the room output) still decide whether a reply is spoken. The speaking lock keeps the
listener deaf only while a line plays: it is released when the line ends, so the next
sentence of the same conversation is still heard and answered.

The mouth is the Bose speaker, and the Note3 is only its fallback (Ilya, 2026-12-19: the
speaker should be mostly available, so Mishe should talk through it and keep the phone for
when it is not). `speak()` reads the bridge's own link word in gbt's
`~/.config/goluboytooth/link-status`; while it says `connected` the line is synthesized in
the clone voice (piper fallback), converted to raw 48 kHz stereo s16le and streamed to the
goluboytooth hub (`netaudio send 127.0.0.1 47990`, overridable with
`MESH_BOSE_HOST`/`MESH_BOSE_PORT`). A failed send is retried once on the Note3, and an
unreadable or disconnected link word goes straight to the Note3, so a line is never
silently lost. The exchange log records the `target` that actually played it, and when a
Bose send fails and the line falls back to the Note3, the row also carries `bose_why`
naming the failed step (synth, PCM conversion, or the send's exit code and stderr), so
the cause stays in the log rather than only in a wake's stderr.
`checks/household-mouth.py` (duty `household-mouth`) reads those targets against the
speaker path's own reading: GREEN when a line in the last 15 minutes played on the speaker
while that path reads GREEN; RED when a line went out on the speaker while the speaker path
reads RED, when the voice plays only on the fallback while the speaker path is RED, or when
the fallback fires although the speaker path reads GREEN. A quiet window, a missing or
older-than-15-minute speaker reading, or a speaker reading that is itself UNKNOWN (no
verdict) stays UNKNOWN, so a bridge nobody could read never blames the fallback or speaker
line. On a quiet window the reason names when and where the last line in the retained log
played (UTC time, dated when not today, target and age), or says there is no line in the
retained log, so a quiet evening does not read as a dead mouth. A row with no output tag
(for example one written before the speaker became the mouth)
is skipped, so it cannot hide the newest tagged line. The ears do not change with the mouth:
the Bose card's own microphone path is silent (below), so the listener keeps the USB camera
in the living room.
`python3 tools/household_responder.py speak --text "..." --lang ru [--target note3|bose]`
speaks one line by hand; without `--target` it follows the same routing. Its
`replay --text TEXT [--window-minutes 15] [--dry-run]` judges invented text as a fresh
call by the same rules, with the last window of the real transcript appended as context
and no sound; it never writes the handled state, so a replayed row cannot retire a live
call, nor the reverse. The transcript window comes from `text_around_us.recent()`,
which crosses midnight and leaves out a row it cannot place rather than guessing its time.
The Bose card also exposes HFP profiles (`headset-head-unit-msbc`, `headset-head-unit`)
with a `bluez_input` source, but that source is not a usable microphone: measured
2026-12-19, both codecs deliver only a ~0.5 s profile-switch transient and then digital
silence (RMS ~13 of 32768 over the rest of a 4 s capture), so it cannot calibrate the
speaker's output; use an external microphone (Note3 or the USB camera). Switching the
card away from `a2dp-sink` while `goluboytooth-audio.service` runs also drops its stream
onto the default S/PDIF sink (the same startup-race fallback, detected by
`checks/gbt-speaker-usage.py`); restart that service after any manual profile change.
Mishe's requirements on the goluboytooth bridge (volume control, truthful stream status, a
failed send's cause, recovery without a person) are in
[Requirements on the goluboytooth bridge](speaker-bridge-requirements.md).

Before any judgement, that pass acknowledges a live call: `household_responder.ack()` plays
the pre-recorded clip `SITE_HOME/spatial/work/household/ack-yes.mp3` on the speaker (the same
routing as a line: the Note3 only when the speaker is down or the send fails), with no
model or synthesis involved. Only then is the transcript checked for an answerable request.
There is no ack for a stop word, while quiet is set, with no clip present, while Mishe is
speaking, or for a second window of the same call. A bare name counts as a call when GigaAM
heard it; the bare-name rejection applies only to the prompted fallback recognizer, which
can echo the name it was primed with. The ack arrives after the 8 s window closes and is
transcribed, not the instant the name is said. Replace the clip to change the word.

A bare name ("Миша", "Mishe") gets the "Yes" clip and opens an exchange window of 60 s (about
eight ~7 s listen windows): the next transcript row after the call that is not Mishe's own
voice is taken as the request and answered by the same template or voice-mind path. The
exchange then stays open: every answer reopens the window for 60 s, and only rows newer than
the last one taken are read, so the person can talk on without saying the name again and no
sentence is answered twice. The exchange is bounded: after 12 taken rows or 15 minutes from its
first call (`MAX_TURNS`, `MAX_EXCHANGE_S` in `tools/household_call_watcher.py`) it closes with
the reason `exchange limit reached`, the same path as silence, so room talk cannot keep it
answering. A stop word ends the exchange, with or without the name, and so does a halt word
anywhere in the sentence ("остановитесь", "перестаньте" and the same stems). If the
window passes with no new row, the call watcher records a `name-only` closure in
`responder.jsonl`; a bare name that the caller never followed up is not a fault. The exchange
is how the two-utterance call (name, pause, request) and the sentences that follow it reach
Mishe (measured 2026-12-19: "мише" at 16:35:31Z, the request at 16:35:38Z, followed by four
requests in a row about the speaker volume).

A call that names Mishe and says something the code cannot answer itself goes to
`household_voice_mind.py`. It runs in its own unit and asks `claude-haiku-5-5` once, with
the call and the last 15 minutes of transcript; the model may only read files under the
private transcript folder. It answers aloud, or replies `SILENCE` when the words were not
addressed to it, which is logged and not spoken. A bare name wakes nothing. At most 20
such calls run per hour and one at a time; quiet is honoured. The answered call then stays open
for 60 s for follow-ups, as a bare-name exchange does, so its end is written to
`exchanges.jsonl` (before 2026-12-19 21:26Z a free-form call closed at once and left no record). A failure or a call with no
result after 7 minutes turns the `talk-voice` signal RED, and a failed call says
"Не получилось". A spent model limit is named in the RED reason and in the exchange's `why`
("the model's 5-hour limit is reached until 3:10pm (UTC)"), not reduced to an exit code;
any other nonzero model exit names its last non-empty stderr line.
Each exchange is one private record in `private/talk/exchanges.jsonl`.
The `speaker` role owns this area: its window and wall show the voice signals (`talk-voice`,
`talk-unanswered`, `household-mouth`, `gbt-speaker-usage`) and the latest exchanges, and it
promotes frequent phrasings into deterministic replies and tunes the per-call prompt. The duty
`talk-unanswered` (`checks/talk-unanswered.py`, every 300 s, resolver `speaker`) reads the
responder log, `private/talk/exchanges.jsonl` and `private/talk/pending-*.json`: GREEN when
every acknowledged call older than 150 s in the 15 min window got a spoken line or a recorded
decision (exchange row, `name-only` closure, or a pending answer younger than 7 min), RED when
one did not or a pending answer is older than 7 min, UNKNOWN on a quiet window or unreadable
logs. It wakes `speaker` on RED or UNKNOWN; the mouth detector `household-mouth` also lists
`speaker` as a subscriber.

`python3 tools/household_voice_mind.py score --site SITE_HOME` then judges the talk in the
minute after each spoken answer: a correction or a follow-up call sets `corrected` or
`took_up`, "не то" or "ты не слышала" sets `brushed_off`, and silence, mixed talk or a
window the transcript does not cover stays `unknown` — never success. An exchange that was
not answered, or was already judged, is not scored. To check the model
without sound: `python3 tools/household_voice_mind.py try --site SITE_HOME --text "..."`.

Feedback can be given by talking to Mishe (Ilya, 2026-12-19). "Миша, передай ..." or
"Миша, запиши ..." puts the person's own words on the plant's chat tape as a DM to the
operator (`--source household-talk`) and answers "Записала."; a correction within five
minutes of an answer — "не то", "ты не слышала" — is carried the same way and answered with
a short sentence that names the answer being corrected, instead of a new free-form call.
The words go to the tape once per utterance; a failed append says "Не получилось" and turns
`talk-voice` RED rather than recording the feedback as delivered. Forwarding makes no sound,
so it also happens while the room is quiet; the spoken acknowledgement does not.

The rows those tools read live in `SITE_HOME/spatial/work/household/audio.jsonl`,
one row per listen loop. `audio_hint.py` bounds it: once the file reaches twice
32 MiB it is trimmed to the newest 32 MiB (whole lines, atomic replace, so a
reader mid-file finishes on the old inode). The call watcher reads only the
newest 1 MiB, since a call is answerable only for its first 120 seconds. The
activity report keeps full history inside that bound for its hourly medians,
and the household view already caps itself at 400 rows.

Capture never waits for analysis: segments wait in a queue of three, and when the analysers fall
behind the oldest queued segment is dropped and counted. Dropped audio is not counted as covered.
Its coverage is the share of the last hour's wall time that was analysed, and it reads UNKNOWN,
not GREEN, when its heartbeat is missing, stale or stopped.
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

The status file names the capture `device` and, while capture keeps failing, the last
`capture_error` line from arecord. A RESTARTING state with a rising restart count and
`captured_s` 0 is a deaf listener, not a busy one: on 2026-12-11 the unit asked for
`plughw:0,0`, no card 0 existed, and the suppressed arecord stderr hid the open error for
hours. The default device is the stable card name `plughw:CARD=Camera,DEV=0` (the USB
camera that is the living-room microphone); a card *number* moves when another sound card
appears.

The status file also carries `capture_gain` (the mic's mixer level: raw value, percent, dB
and whether capture is on), and every row written while it is known carries `gain_pct`. The
energy gate is a fixed RMS 300, so the gain is the scale of every RMS and every drop: the
nightly floor of the mic moved about 4x across days (p10 1071 on 12-02, 232 on 12-12) and
nothing recorded whether the mixer level moved with it. With the gain beside the levels, a
floor change can be attributed to the room, the device or the gain instead of staying UNKNOWN.
An unreadable card leaves the field null, never an assumed level: a failed read clears a
level read earlier, so the field is the last tick's answer and not a remembered one.

A long-running consumer keeps the code it started from: moving the pin does not
restart it. On 2026-12-14 the pin carried the GigaAM level fix while the
listener, started before it, ran the unnormalized worker for two hours, and
every reading stayed GREEN with the same text collapse. The status therefore
records `code_release` (the release this process was loaded from, read from its
own script path under `SITE_HOME/releases`), `pin_release` (what
`runtime/current` names now), `code_state` (`current`, `moved`, `stale` or
`unknown`) and `started_s_ago`. The household `LISTENER` line appends the
mismatch only when it is `stale` -- older than ten minutes -- because a pin move
and the restart that follows it take a moment: `; code <running> for N min, pin
<pinned> - restart to follow`. A pin that just moved reads `moved`, and a
checkout run or a missing pin reads `unknown` and adds nothing: neither is
evidence about the pinned code. Coverage alone cannot tell these apart.

Time when a spoken stop phrase has suspended capture is excluded from that wall time, so a
stopped listener is never counted as listening. The status file reports the suspended seconds
separately. For fresh listening status, the household line includes how many minutes a stop held
capture when the suspended time is at least one minute; this appears with WARMING, RED and GREEN
coverage reasons. Until ten minutes of listening have been observed within the hour the state is
WARMING rather than RED or GREEN, and the reason gives the seconds still needed when available.
The warming reason also carries the same yield and code clauses as GREEN and RED — without them
the ~10 min after every restart was blind to a silent transcriber and to a listener restarted
onto the wrong release (2026-12-14 22:07Z restart: the WARMING signal hid both, readable only
in the raw status JSON).
WARMING with a long suspended total means repeated household stops, not a slow restart. Two
analysis workers run. The 2026-12-06 measurement that
set that number (median 12.7 s per segment against the 7-second hop) was taken while Whisper did
every segment, before GigaAM; the current median has not been re-measured.

A fresh silent segment is a live listener, not a stall. When the newest row is
`SILENT_OR_DROPPED` and fresh, the hint reading says the listener is alive and the newest
segment was dropped, naming the gate's own measured level after the colon (for example
`silence (RMS 280 < threshold 300)`), so a quiet room reads differently from a deaf
microphone: not a stale-row reason. Drops arrive in bursts (2026-12-15 retained-log
24 h: 204 bursts, median 21 s, p90 238 s, max 1407 s), so while a segment was analysed
within the last 300 s the verdict is GREEN and names both facts — `listener analysed a
segment recently (last analysed N s ago); newest segment dropped as ...` — and only past
that window does the newest-drop UNKNOWN stand, now carrying the gap clause below. A
drop never refreshes GREEN by itself, and a transcriber failure writes `UNKNOWN` rows,
which the analysed-age walk excludes, so the window cannot mask a dead transcriber.
The reason then names how long the listener has analysed nothing — `last analysed
N s ago` under two minutes, `N min ago` under two hours, `N h ago` past that
(then `over 24 h ago`), walked from a bounded 4 MB tail of the log (or
`no analysed segment in the last 4 MB of the log` when the tail holds none) — so one
quiet segment does not read the same as an hour of quiet. The clause is added only
for this fresh dropped-silence reason, never for a stale row or an active household stop.
A drop by itself never turns it GREEN: the newest segment must be analysed, or a segment
must have been analysed within the 300 s window above. An old silent row reads as a
stall by its age, unless an active household stop takes precedence and reports the
suspension. The age bound is the hint signal's own registered `max_age` (150 s in
`duties.json`), not a second number in the tool, so the line's "s old" verdict and
the signal's expiry agree. This matters in a quiet room, where the newest row is a drop often
(2026-12-11 03:57Z: 65% of the last hour's segments were drops).

The local suspension record also keeps the stop rule that fired: the recognized words for a
literal stop match, or `after hint: ...` when the fuzzier match after the hint word fired. This is
recognizer output, not proof that someone said or intended those words; read it with the same
caution as any other transcript.
