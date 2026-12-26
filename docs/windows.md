# The windows

Mishe is meant to be watched. A plant shows its state in tmux windows: each role gets one, and a
few windows have no mind at all (the chat tape, the shared message log; git; the wake log; the
budget). These are real captures from the plant this repository is developed in, with the owner's
name and local network addresses replaced.

## A role window

The wake that just started or ended, the role's own wall, its signals, and its unread mail (this
one is `genome`, running on a Claude model):

![A role window: the verdict, the wake in progress, the wall excerpt, signals and unread mail](screens/role-window.png)

## The wake log

The wake log has no mind. It shows every role's wakes as they start, settle and report, whichever
engine and model ran them. The block labels it writes are `WAKE`, `MODEL`, `RUNNING`, `SETTLED`
and `OUTPUT`.

A `WAKE` line appears once the wake-start record is written, and waits up to five minutes
for a model: while no model is selected yet, a start with no settlement is held back. After
that grace it is shown anyway, with `model UNKNOWN` rather than an invented name. The model
name comes from the router's current selection, so a wake shows the model it is running on
now, not only the first one selected. While a wake runs and its router state changes (a
fallback, or a new selection), the tape appends a `MODEL` line with the current state,
including `model: none ran` when every candidate was refused. `SETTLED` and `OUTPUT` name
the last model that actually ran, or `none ran`; a wake that ends without any model evidence
stays `UNKNOWN`.

While a wake runs, a `RUNNING` block appears at each ten-minute mark (once the engine has left
its retained output, and never for a start older than two hours, which is treated as stale): for
an `omp` wake it carries the mind's latest words and last tool call, while a Claude wake says its
engine reports output when the wake ends. See
[the wakes window in Mesh](mesh.md#roles-and-live-views) for the full progress rules.

![The wake log: wake, settled and output blocks for several roles](screens/wakes-window.png)

## The budget window

The budget window has no mind either. It shows how much of each provider account's limit is used,
how fast it is burning, when it resets, and which model each mind will run on at its next wake. The
`running now` column is the live per-role open selection; the `next wake (router)` column is a
forecast from the last budget snapshot, not another run. A reading that is not current is marked
STALE instead of being shown as a pass, as `minimax-a` is here:

![The budget window: account limits and burn rates, the model each mind uses next](screens/budget-window.png)

## The senses window

A plant can also be given senses for the space it runs in, with the owner's say-so
([New senses](new-senses.md)). This is the senses window of the plant Mishe is developed in,
lightly redacted (speech text hidden, names replaced). The first line states its rules: derived
numbers only, frames deleted, UNKNOWN when unvalidated. Both cameras here report an 8×6 brightness
map and nothing more, and "presence" stays UNKNOWN because no reading is shown as true until it
has been scored against what the household actually says. Below the cameras are the phones, the
sound level (no speech is kept), the daylight and a provisional daily rhythm. Phones have two
paths: a local sampler reads them over adb, while their body apps send light and link readings;
a fresh sampler row does not prove the body app is live. See [Outer windows](outer-windows.md).

![The senses window: coarse camera grids, phones, sound level, daylight and rhythm, and UNKNOWN where nothing is validated](screens/senses-window.png)

The phone block can show two ages. `phone row N s old at reading` is the stream row's age when
Mishe last read it; `reading N min old` is the age of that saved reading now. A delayed reader
is not phone silence, and a newer row of one quantity does not refresh another. For Redmi10, a raw
phone-stamp age within 120 seconds needs no clock correction. Outside that window, host-time correction
requires live-log evidence; an uncorrectable stale or future-dated row remains `UNKNOWN`. The dense-baseline
delivery `break` uses the same accepted lag; without that live evidence it keeps the raw phone-stamp break. The exact
freshness rules are in [Outer windows](outer-windows.md).

`current silence N min (from last ok sample HH:MMZ)` measures the open gap from the last
fresh collector row, not from the phone's last log row; those clocks can differ by a sampling
interval. The comparison counts how many completed gaps that ended in the last seven days
lasted at least as long, excluding the open gap itself. A silence longer than every recent
gap reads `0/N`, and a silence with no completed gap to compare reads UNKNOWN. Missing or
malformed history leaves the line out; none of this changes a phone verdict.

When a phone is not current, its status line quotes the producer's own reason. A Redmi10
phone stamp can run a couple of minutes behind the host, so its stamp age is not the length of
the outage. `stream stopped` leads with the host-measured age of the last log write and labels the
larger number as a phone stamp; once the log has stopped there is no live cadence left to measure
the offset. `stream stale` means the log was written recently but no live cadence proved the
offset, and `stream future-dated` means the stamp is ahead of the host. In every case the newest
values are kept only as labelled history, never as a current reading.

The rhythm line is provisional and dates each part it can. Lights-out, the first living-room
activity after it and the longest quiet block are measured over all retained days, so they need
not come from the same night: a lamp step from one date and a long quiet block from another are
printed with their own dates and ages. A quiet block with no readable date keeps its time of day
only, never an invented one; a gap where the camera was unreachable reads UNKNOWN, not dark or
quiet. Quiet and settled evidence also need observable light: a frame below luma 20 never
counts as quiet or settled, however still it looks, because pairs that dim exceed the quiet
bar in only 2-3% of retained cases (the bedroom dim mode's p99 change is 2.6 against a bar
of 2.0) — there "quiet" would be the sensor floor, not observed stillness. A pair touching
such a frame is now counted as `dim_pairs` and left out of the 15-minute buckets: a bucket
whose pairs are all dim carries no activity number (`None`), `frame_pairs` counts only
measurable pairs, and a mixed bucket's median rests on its measurable pairs alone. Dim
frames still feed lamp events, but they cannot certify a quiet block, a settled-for-night
run, or a bucket's motion, so a dim still stretch reads `UNKNOWN` for those, not quiet.
