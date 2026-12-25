# House predictions

Mishe treats the house as one living system and tries to predict it. A pattern is only believed
once it has predicted something that then happened, so every forecast is written down before the hour
it is about, and scored after.

**What is predicted.** Seven numbers from the [household feature store](household-features.md): light
and motion in the living room and the bedroom, and in the living room the median and loud end of the sound
level and the share of silent listening windows. Rooms, never people.

**Two plain guesses come first.** `last-value` assumes the next hour looks like the last complete one.
`same-hour` uses the usual value for that hour of the week (for that hour of the day until there are three
weeks of history). Each run forecasts the next hour and the same hour tomorrow. Any later net has to beat
both, on forecasts made in advance, before it counts.

**The first later net is `damped`.** It starts from `last-value` and moves a fraction of the way toward
`same-hour`: `last-value + a × (same-hour − last-value)`. The fraction `a` (between 0 and 1) is fitted by least
squares on the last 168 forecasts it could have made. Its edge is read only on the hours where all three nets
forecast, against the better of the two guesses, and it counts only once there are at least 24 such hours.
A net that cannot forecast an hour does not block the two guesses from being scored.

**A win needs paired uncertainty, not just a point edge.** The hours are autocorrelated, so a
5% edge on a few hundred hourly pairs can easily be noise. Every edge is shown with a 95% interval
from a day-clustered paired bootstrap: the scored hours are grouped by UTC date (one cluster per day,
carrying that day's per-net absolute-error sums), dates are resampled with replacement (2000 draws,
seed 7), and the pooled edge is recomputed on each draw. A verdict says
`same-hour beats last-value`, `last-value beats same-hour`, `damped beats the better baseline` or
`damped loses to the better baseline` only when the edge is at least 5% in magnitude AND the interval
excludes 0 (and at least three distinct UTC days exist; with fewer it reads `too few days`). A >=5%
edge whose interval crosses 0 reads `not robust`; anything under 5% reads `no difference`. The window
prints the edge (`e`) and interval (`CI[lo,hi]`) next to the verdict, and its Reading line counts
only robust wins. Spoken labels use the same gate in the form of Wilson bounds.

**The log cannot be quietly changed.** `features/predictions.jsonl` is append-only and every line carries
the hash of the line before it. If a line is edited or removed the chain reads `BROKEN` in the window. A
forecast is never made from missing data, and an hour that was not measured is `unobserved`, never an error
of zero. For a motion target, a pre-fix all-dim hour (written before the producer excluded
sensor-floor pairs: no `dim_pairs` key, `luma_max` below 20): its motion is unmeasurable there, so the hour
is `unobserved`, not still (see [Household feature store](household-features.md)). A store whose newest
hour is over four hours old makes no forecast and reports UNKNOWN, with
the reason naming the newest hour, how many hours behind it is, and that a host outage and a stopped
features producer both leave the same gap (the duty detail says which hour it saw, not which cause).

**Live and replay stay apart.** The replay walks through stored history using only earlier hours. It gives
the first scoreboard immediately, but it is retrospective and says nothing about live skill. The live board
fills one hour at a time.

**A surprise** is a miss of at least three times a net's usual error, by a net that already has 24 scored
forecasts. The window lists the latest ones; they are where to look for something the house did that the
usual pattern did not expect.

**Where to look.** The outer `house` window (see [Outer windows](outer-windows.md)) prints the scoreboard.
The files are in `features/`: `predictions.jsonl` (the log), `predictions.state.json` and
`predictions-score.json` (both derived and rebuildable from the log). The duty `house-predictions` runs the
tool `tools/house_predict.py` every 15 minutes.
**Spoken labels are scored, not trusted.** The listener also writes derived labels to
a file in the site's local, gitignored analysis directory (see [the mesh overview](mesh.md#signals-and-recovery)):
a category such as `cold` or `device_off`, a room when the line names one, and the addressed hint
word. The sentence, speaker and person are never written. Each house label is a held-out
prediction: for every hour it was said, did that room's camera motion beat the room's median hour?
The prior is the share of hits over all such hours, so a category that says nothing scores its base
rate. A label is `kept` when its lower 95% bound beats the prior, `dropped` when its upper bound is
under it, else `open`; under eight hours it is `thin`. An hour counts once per label, an hour with
no camera row — or, for motion, a pre-fix all-dim hour whose motion is unmeasurable — is unobserved
(not a miss), and hint labels are not house predictions. The result is
the `labels` section of `predictions-score.json` and `labels_kept` in the duty detail. Labels never
feed a forecast.

**Limits.** The date-cluster bootstrap treats each UTC day as one block, so within-day
autocorrelation is not counted; a weekly rhythm shared across days would still look tighter than it
is. Two baselines and seven targets are a start, not a finding — 14 series are tested per family, so
multiple-comparison and weekly-clustering marginality matter: as of 2026-12-25, `lr_loud|24` (same-hour
beats last-value) crosses 0 under ISO-week clustering and in 3 of 6 leave-one-week-out folds, and
`lr_light|1` (damped loses) is dropped by Benjamini-Hochberg across the 14 and crosses 0 in 2 of 6 folds.
Both are marginal, not settled; five other robust verdicts survive every fold/BH check. Recheck on
2027-01-01; a series whose day CI crosses 0 or whose fold fails twice should be downgraded. With about
two weeks of history the weekly rhythm is not yet visible, so `same-hour` is mostly a daily rhythm. A forecast made while a
sensor was down is simply absent. The log and score are derived numbers only.
