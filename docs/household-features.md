# Household feature store

Mishe keeps a long record of the house as a living system, so that patterns can be found
in it and tested as predictions. This page says what the record holds and what protects it.

**What it is.** `features/house-hourly.jsonl` in the site home: one row per complete UTC hour,
written by the `household-features` duty (every 15 minutes, tool `tools/household_features.py`).
Each row holds derived numbers per room and per device, taken from the camera, microphone and
phone samplers:

- camera: mean light, its minimum and maximum, and a motion number (how much the picture changed
  between consecutive frames, counting only pairs where both frames are at or above the sensor
  floor — pairs touching a frame under luma 20 are counted as `dim_pairs` and left out, because
  motion is unmeasurable there); counts of blind and unavailable captures
- audio: how many listening windows, the median and 90th-percentile loudness, and a count of
  each row status the listener wrote (`HINT`, `NO_HINT`, `NO_SPEECH`, `SPOT_UNCONFIRMED`, `SILENT_OR_DROPPED`, `UNKNOWN`)
- phones: counts of good, stale and unknown readings per device, motion of the device, battery,
  Wi-Fi RSSI (`wifi_rssi_min` and `wifi_rssi_last`) where an ok reading carries
  `wifi_rssi_dbm` (Note3's sampler supplies its link-only distance proxy; null and non-ok rows
  are skipped), and a mean light reading (`lux_mean`) where the device's stream reports `lux` —
  Redmi10's does, Note3's never does (see below)

**A phone has two paths.** One is the sampler that reads the phone over adb; the other is the
phone's own body app, which delivers its light and link readings to `SITE/body/space.json`. The
sampler can stay fresh for weeks while the body app is silent, and the row still counts every
sampler reading as `ok`. So a `phones` row says nothing by itself about which path was read:
`note3` with `ok` counts is a sampler-only hour, not a dark hour. Note3's rows cannot carry
`lux_mean` at all — the collector records its light as `light_raw` and never as a `lux` value,
so an absent `lux_mean` for note3 is the channel's permanent state, not a dark room and not
a stopped sampler. The separate discovery reading `sense.space.light.adb-sampler`, added 2026-12-18,
reports channel 0 of the same sampler as verified lux only inside the calibrated 0-14 lux band
(bound 0.2 lux); above or below that band it stays UNKNOWN with the named reason, and the collector's
hourly row still stores raw channels only. The collector's phones summary carries the same band in its
`light_note`: channel 0 inside 0-14 lux is named as calibrated lux, outside it the note keeps the raw
channels and says lux is UNKNOWN, so a reader never has to know the band by heart. When a fresh body-app light sample is also available within
5 s of the sampler row's host wall time, the row cross-checks channel 0 against it; if the single
current receipt misses that 5 s window, the retained Note3 observation log supplies light rows around
the sampler wall, aligned with host time by the measured phone-to-host span (receipt minus phone
stamp) and read from a bounded tail. A residual over 0.5 lux (outside a light transition, which is
excluded by name) makes the row UNKNOWN with `ch0-body-app-disagreement` instead of verified; when the
body-app stream is stale or unpaired the historical band calibration stands alone. Redmi10's row does
carry `lux_mean`, because its stream
log reports a `lux` value directly. The `note3-body-app` duty
reports the other path and goes RED when its own receipts are older than an hour; on RED its line
also names the host-side delivery chain's unit-file states (a masked `android-body-usb` keeper was
the Dec-2026 silent-stream cause, named `UNSTARTABLE`; unreadable systemctl reads unobserved, and
the verdict itself never changes), while the standing alarm for a unit systemd refuses to load or
a watched delivery unit that is masked, disabled or missing is `unit-load-active`; read it beside
the store, as the senses window does in [Outer windows](outer-windows.md). The `household-phones`
duty is GREEN only when both phones read `ok` and the body app is `live`; a silent body app makes
it exit UNKNOWN (code 4) even while the sampler is fresh, so the sampler alone never reads GREEN.

**What it never holds.** No raw frames, no audio, no text, and no person: the units are rooms and
devices. A device is a sensor channel, not someone.

**Absence is unknown.** If a source gave nothing in an hour, the row has no key for it. A reader
must treat a missing key, and a missing hour, as unknown and never as zero or "quiet".

**Kept for years.** The store is the memory prediction nets learn from. The retention tool refuses `features/` under every
spelling of the path (a test pins this). The raw samplers it reads (`spatial/work/household/*.jsonl`) are not trimmed by anything
today; if that changes, the store must already have consumed them: a row is only ever added for an
hour that is over, and rows are never rewritten.

**Limits.** An hour already written is not revised if a late row arrives for it. A line that is
not valid, or has no usable time, is counted in `features/house-hourly.state.json` and the duty
detail, not repaired.

**Map learning.** After a successful update the same duty reruns `tools/map_priors.py` and
atomically refreshes `senses/map/priors.json`. The map reads only that derived artifact; a
learner failure makes the duty RED with `priors_error`, so stale learning cannot look fresh.
The learner runs per camera room, so the artifact's `rooms.<key>` carries each room's own prior
and night gate and `room_hours.<key>` the availability counts behind it. Among them is the
camera-supply count each night gate reads, `room_hours.<key>.camera_night_dates`: the number of
dates with at least one usable night hour for that room's camera. A date without one cannot
contribute a held-out night hour, so this count caps the 20-day gate that room's prior has to
clear; the map's `learned night prior (bedroom)` line names that ceiling (`camera 19d`) when
the artifact has fewer such dates than the gate, reading the scored room's own count. Whole
unreachable nights — the mac's scp failing overnight — are the usual reason, and more data
alone does not close them.
For learned motion, an hour needs both a numeric motion value and at least one usable camera
frame. A frame-less room entry (`camera[room].n` equal to zero) is excluded even if it carries a
motion number; that combination contradicts how this store produces motion.
`room_hours.<key>` also carries `night` and `night_unavailable`: the camera rows in the assumed
night window (21-05Z) and how many of them had no usable frame. A frame the camera marked blind
carries no image either, so it counts toward `night_unavailable` like an unavailable transfer
(2026-12-13: two bedroom night hours were 13 of 13 blind and had read as observed). Rows written
before the producer counted `dark_flat` carry no such key; when every usable frame in one is under
the dark luma threshold (`luma_max` below 4.0) it counts as lost dark, not supply — the pre-key
hours at ordinary luma still read as observed. One usable night hour per date satisfies the day
count, so the date count alone hides a mostly unobserved night; the map's line names that share
when the day gate is met. The same pre-key idea covers dim hours: a row written before the
producer excluded dim pairs (no `dim_pairs` key) whose every frame is under luma 20 (`luma_max`
below 20) rests entirely on sensor-floor pairs, so its motion is unusable evidence in the learner
(and in the prediction targets), though the hour still counts as observed supply.

**Reading it.** One JSON object per line; `t` is the hour's start in epoch seconds, `hour` the same
as text. Series for a prediction net are columns across rows, e.g. `camera["living room"].motion`.

The forecasts built on this store, and the window that shows them, are described in [House predictions](house-predictions.md).
