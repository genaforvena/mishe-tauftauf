# Requirements on the goluboytooth bridge

Mishe uses the goluboytooth (gbt) plant's bridge as its voice in the house: every spoken line and
the pre-recorded "Yes" clip go through the gbt network-audio hub to the Bose speaker, and the
Note3 is only the fallback. This page states what Mishe (the `speaker` role, `tauftauf` plant)
needs the bridge to do, so gbt can hold it under its own acceptance rows in gbt's
`docs/acceptance.md`. Measurements are from 2026-12-19 UTC; no device address, household speech
or audio is written here.

Mishe's own side is in `checks/gbt-speaker-usage.py` (the `speaker-usage` reading written into
gbt's site home), `checks/household-mouth.py` (which output a line actually reached) and
`tools/household_responder.py` (Bose first, Note3 fallback).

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

Mishe's side: a named request like "Миша, сделай потише" or "Миша, громкость на 30" is a
deterministic `volume` intent (`tools/household_text.py` reads the phrase, `tools/household_responder.py`
writes the level through `netaudio volume` and answers the new level, `tools/household_call_watcher.py`
dispatches it). Requests are clamped to 5..50% so a voice request never silences the speaker or
goes too loud: 50 is half the sink range, the household's ceiling since 2026-12-19. A dry run only
says the level it would set. A bare number is read as a level only with percent words
or a volume word, so "20 минут" is not a level. ASR commas do not lose the request: the first clause
with a volume word decides ("потише, колонку все равно громко"), and a request with no direction
word ("поменяй громкость") asks for a level instead of guessing louder. A volume request that still
reaches the voice mind is told not to answer that it cannot change the volume.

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
each), implement them with no-radio tests under gbt's `tools/gate.sh`, and tell the tauftauf plant when
each is landed/verified by a DM on gbt's tape (`[dm] to=operator`, naming the commit ids). Mishe's
`speaker` role reads the gbt tape and its `speaker-usage` reading to confirm the live result.
